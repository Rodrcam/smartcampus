"""API REST de SmartCampus: gestión de aulas y reservas (Práctica 2, con observabilidad).

Respecto a la Práctica 1 se añade:
- logs JSON, métricas Prometheus y trazas OpenTelemetry (módulo observabilidad);
- un span manual "reserva.crear" con atributos de negocio;
- la llamada HTTP al servicio de notificaciones al crear una reserva, para que
  una misma traza recorra frontend -> backend -> notificaciones;
- el simulador de fallos (ERROR_RATE, LATENCY_MS y /admin/fault).
"""

import os
import socket
from contextlib import asynccontextmanager
from datetime import date, time

import httpx
import psycopg
from fastapi import Depends, FastAPI, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse
from opentelemetry import trace
from prometheus_client import Counter
from psycopg import errors
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool, PoolTimeout
from pydantic import BaseModel, Field, field_serializer, model_validator

from observabilidad import (
    FaultInjected,
    FaultInjector,
    instrument,
    log_fields,
    mark_span_error,
    setup_logging,
)

# --- Configuración ---------------------------------------------------------
APP_ENV = os.getenv("APP_ENV", "development")
HOSTNAME = socket.gethostname()
NOTIFICACIONES_URL = os.getenv("NOTIFICACIONES_URL", "http://notificaciones:8001")
NOTIFICACIONES_TIMEOUT = float(os.getenv("NOTIFICACIONES_TIMEOUT_S", "3"))

logger = setup_logging()
tracer = trace.get_tracer("smartcampus.backend")
fault = FaultInjector()

CONNINFO = make_conninfo(
    host=os.getenv("DB_HOST", "localhost"),
    port=os.getenv("DB_PORT", "5432"),
    dbname=os.getenv("DB_NAME", "smartcampus"),
    user=os.getenv("DB_USER", "smartcampus"),
    password=os.getenv("DB_PASSWORD", ""),
    connect_timeout=3,
    application_name=f"backend@{HOSTNAME}",
)

pool = ConnectionPool(
    CONNINFO,
    min_size=1,
    max_size=int(os.getenv("DB_POOL_SIZE", "5")),
    timeout=5,
    open=False,
    kwargs={"row_factory": dict_row, "autocommit": True},
    check=ConnectionPool.check_connection,
)

# Cliente HTTP reutilizable; la instrumentación automática de httpx añade la
# cabecera traceparent, así la traza continúa en el servicio de notificaciones.
http = httpx.Client(base_url=NOTIFICACIONES_URL, timeout=NOTIFICACIONES_TIMEOUT)

# --- Métricas de negocio ---------------------------------------------------
RESERVAS_CREADAS = Counter(
    "smartcampus_reservas_creadas_total",
    "Reservas de aulas creadas correctamente.",
)
RESERVAS_RECHAZADAS = Counter(
    "smartcampus_reservas_rechazadas_total",
    "Reservas rechazadas, por motivo (conjunto cerrado de valores).",
    ["motivo"],  # solape | aula_inexistente | notificacion_fallida
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    pool.open(wait=False)
    logger.info("Backend arrancado", extra=log_fields(hostname=HOSTNAME))
    yield
    pool.close()
    http.close()


app = FastAPI(
    title="SmartCampus API",
    description="Gestión de aulas y reservas de espacios universitarios.",
    version="2.0.0",
    lifespan=lifespan,
)
instrument(app, logger)
app.include_router(fault.router(logger))


@app.exception_handler(PoolTimeout)
@app.exception_handler(psycopg.OperationalError)
async def database_unavailable(request: Request, exc: Exception) -> JSONResponse:
    mark_span_error(exc)
    logger.error("Base de datos no disponible: %s", exc, extra=log_fields(error_type=type(exc).__name__))
    return JSONResponse(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        content={"detail": "Base de datos no disponible"},
    )


def simulated_fault() -> None:
    """Dependencia de las rutas de negocio: aplica el simulador de fallos."""
    if not fault.active:
        return
    with tracer.start_as_current_span(
        "backend.fallo_simulado", record_exception=False, set_status_on_exception=False
    ) as span:
        try:
            fault.apply("backend")
        except FaultInjected as exc:
            mark_span_error(exc, span)
            logger.error("Fallo simulado en el backend (ERROR_RATE=%s)", fault.error_rate)
            raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, "Fallo simulado en el backend")


business = [Depends(simulated_fault)]


class RoomNotFound(Exception):
    """El aula de la reserva no existe."""


# --- Modelos ---------------------------------------------------------------
class RoomIn(BaseModel):
    nombre: str = Field(min_length=1, max_length=100)
    edificio: str = Field(min_length=1, max_length=100)
    capacidad: int = Field(gt=0)
    equipamiento: list[str] = []


class Room(BaseModel):
    id: int
    nombre: str
    edificio: str
    capacidad: int
    equipamiento: list[str]


class BookingIn(BaseModel):
    aula_id: int
    usuario: str = Field(min_length=1, max_length=100)
    fecha: date
    hora_inicio: time
    hora_fin: time

    @model_validator(mode="after")
    def check_hours(self) -> "BookingIn":
        if self.hora_fin <= self.hora_inicio:
            raise ValueError("hora_fin debe ser posterior a hora_inicio")
        return self


class Booking(BaseModel):
    id: int
    aula_id: int
    usuario: str
    fecha: date
    hora_inicio: time
    hora_fin: time

    @field_serializer("hora_inicio", "hora_fin")
    def format_hour(self, value: time) -> str:
        return value.strftime("%H:%M")


ROOM_COLUMNS = "id, nombre, edificio, capacidad, equipamiento"
BOOKING_COLUMNS = "id, aula_id, usuario, fecha, hora_inicio, hora_fin"


# --- Salud -----------------------------------------------------------------
@app.get("/health", tags=["salud"])
def health(response: Response) -> dict:
    """Estado del servicio y de su conexión con la base de datos."""
    info = {
        "status": "ok",
        "service": "backend",
        "environment": APP_ENV,
        "hostname": HOSTNAME,
        "database": "ok",
    }
    try:
        with pool.connection(timeout=2) as conn:
            conn.execute("SELECT 1")
    except (PoolTimeout, psycopg.Error):
        info.update(status="degraded", database="unavailable")
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return info


@app.get("/health/live", tags=["salud"])
def liveness() -> dict:
    """Solo comprueba que el proceso responde (no depende de la base de datos)."""
    return {"status": "ok"}


# --- Aulas -----------------------------------------------------------------
@app.get("/rooms", response_model=list[Room], tags=["aulas"], dependencies=business)
def list_rooms():
    with pool.connection() as conn:
        return conn.execute(f"SELECT {ROOM_COLUMNS} FROM aulas ORDER BY id").fetchall()


@app.get("/rooms/{room_id}", response_model=Room, tags=["aulas"], dependencies=business)
def get_room(room_id: int):
    with pool.connection() as conn:
        room = conn.execute(
            f"SELECT {ROOM_COLUMNS} FROM aulas WHERE id = %s", (room_id,)
        ).fetchone()
    if room is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Aula {room_id} no encontrada")
    return room


@app.post("/rooms", response_model=Room, status_code=status.HTTP_201_CREATED, tags=["aulas"], dependencies=business)
def create_room(room: RoomIn):
    with pool.connection() as conn:
        return conn.execute(
            f"""INSERT INTO aulas (nombre, edificio, capacidad, equipamiento)
                VALUES (%s, %s, %s, %s) RETURNING {ROOM_COLUMNS}""",
            (room.nombre, room.edificio, room.capacidad, room.equipamiento),
        ).fetchone()


@app.delete("/rooms/{room_id}", status_code=status.HTTP_204_NO_CONTENT, tags=["aulas"], dependencies=business)
def delete_room(room_id: int):
    """Elimina el aula y, en cascada, sus reservas."""
    with pool.connection() as conn:
        deleted = conn.execute("DELETE FROM aulas WHERE id = %s", (room_id,)).rowcount
    if not deleted:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Aula {room_id} no encontrada")


# --- Reservas --------------------------------------------------------------
@app.get("/bookings", response_model=list[Booking], tags=["reservas"], dependencies=business)
def list_bookings(aula_id: int | None = None):
    query = f"SELECT {BOOKING_COLUMNS} FROM reservas"
    params: tuple = ()
    if aula_id is not None:
        query += " WHERE aula_id = %s"
        params = (aula_id,)
    with pool.connection() as conn:
        return conn.execute(query + " ORDER BY fecha, hora_inicio, id", params).fetchall()


@app.get("/bookings/{booking_id}", response_model=Booking, tags=["reservas"], dependencies=business)
def get_booking(booking_id: int):
    with pool.connection() as conn:
        booking = conn.execute(
            f"SELECT {BOOKING_COLUMNS} FROM reservas WHERE id = %s", (booking_id,)
        ).fetchone()
    if booking is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Reserva {booking_id} no encontrada")
    return booking


def notify(booking: dict, room: dict) -> None:
    """Pide al servicio de notificaciones que confirme la reserva al usuario."""
    try:
        response = http.post(
            "/notificaciones",
            json={
                "reserva_id": booking["id"],
                "usuario": booking["usuario"],  # dato personal: viaja, pero no se loguea
                "aula": room["nombre"],
                "fecha": booking["fecha"].isoformat(),
                "hora_inicio": booking["hora_inicio"].strftime("%H:%M"),
            },
        )
        response.raise_for_status()
    except httpx.HTTPStatusError as exc:
        detail = exc.response.json().get("detail", "") if exc.response.headers.get("content-type", "").startswith("application/json") else ""
        raise RuntimeError(f"notificaciones respondió {exc.response.status_code}: {detail}") from exc
    except httpx.TimeoutException as exc:
        raise RuntimeError(f"notificaciones no respondió en {NOTIFICACIONES_TIMEOUT:g} s") from exc
    except httpx.TransportError as exc:
        raise RuntimeError(f"notificaciones no accesible: {exc}") from exc


@app.post("/bookings", response_model=Booking, status_code=status.HTTP_201_CREATED, tags=["reservas"], dependencies=business)
def create_booking(booking: BookingIn):
    duration = (
        (booking.hora_fin.hour * 60 + booking.hora_fin.minute)
        - (booking.hora_inicio.hour * 60 + booking.hora_inicio.minute)
    )
    # Span manual con atributos de negocio. Nunca el usuario: es un dato personal.
    with tracer.start_as_current_span(
        "reserva.crear", record_exception=False, set_status_on_exception=False
    ) as span:
        span.set_attributes({
            "reserva.aula_id": booking.aula_id,
            "reserva.fecha": booking.fecha.isoformat(),
            "reserva.dia_semana": booking.fecha.strftime("%A").lower(),
            "reserva.duracion_minutos": duration,
        })
        try:
            with pool.connection() as conn, conn.transaction():
                room = conn.execute("SELECT id, nombre, edificio FROM aulas WHERE id = %s", (booking.aula_id,)).fetchone()
                if room is None:
                    raise RoomNotFound()
                span.set_attribute("reserva.edificio", room["edificio"])
                created = conn.execute(
                    f"""INSERT INTO reservas (aula_id, usuario, fecha, hora_inicio, hora_fin)
                        VALUES (%s, %s, %s, %s, %s) RETURNING {BOOKING_COLUMNS}""",
                    (booking.aula_id, booking.usuario, booking.fecha, booking.hora_inicio, booking.hora_fin),
                ).fetchone()
                span.set_attribute("reserva.id", created["id"])
                # Si la notificación falla se lanza la excepción dentro de la
                # transacción y la reserva se deshace: no queda a medias.
                notify(created, room)
        except (RoomNotFound, errors.ForeignKeyViolation):
            RESERVAS_RECHAZADAS.labels("aula_inexistente").inc()
            span.set_attribute("reserva.resultado", "aula_inexistente")
            raise HTTPException(status.HTTP_404_NOT_FOUND, f"Aula {booking.aula_id} no encontrada")
        except errors.ExclusionViolation:
            RESERVAS_RECHAZADAS.labels("solape").inc()
            span.set_attribute("reserva.resultado", "solape")
            raise HTTPException(status.HTTP_409_CONFLICT, "El aula ya está reservada en esa franja horaria")
        except RuntimeError as exc:
            RESERVAS_RECHAZADAS.labels("notificacion_fallida").inc()
            span.set_attribute("reserva.resultado", "notificacion_fallida")
            mark_span_error(exc, span)
            logger.error(
                "Reserva cancelada: no se pudo enviar la confirmación (%s)", exc,
                extra=log_fields(route="/bookings", aula_id=booking.aula_id, dependency="notificaciones"),
            )
            raise HTTPException(status.HTTP_502_BAD_GATEWAY, "No se pudo confirmar la reserva: servicio de notificaciones con errores")

        RESERVAS_CREADAS.inc()
        span.set_attribute("reserva.resultado", "creada")
        logger.info(
            "Reserva %s creada en %s", created["id"], room["nombre"],
            extra=log_fields(reserva_id=created["id"], aula_id=booking.aula_id, duracion_minutos=duration),
        )
        return created


@app.delete("/bookings/{booking_id}", status_code=status.HTTP_204_NO_CONTENT, tags=["reservas"], dependencies=business)
def delete_booking(booking_id: int):
    with pool.connection() as conn:
        deleted = conn.execute("DELETE FROM reservas WHERE id = %s", (booking_id,)).rowcount
    if not deleted:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Reserva {booking_id} no encontrada")
