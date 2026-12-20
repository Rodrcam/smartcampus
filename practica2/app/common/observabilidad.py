"""Piezas de observabilidad compartidas por los servicios Python de SmartCampus.

Cada servicio (backend y notificaciones) copia este módulo en su imagen. Aquí
están las tres señales y el simulador de fallos:

- Logs: JSON por stdout con ts, level, service, msg, trace_id y span_id, más
  route, status, method y duration_ms en los logs de petición.
- Métricas: http_requests_total y http_request_duration_seconds, con la ruta
  PLANTILLA (/rooms/{room_id}) y nunca la URL real, para que la cardinalidad
  no crezca con cada identificador.
- Trazas: la instrumentación automática la pone opentelemetry-instrument
  (ver el CMD del Dockerfile); aquí solo se leen el trace_id y el span_id del
  span activo y se marcan los errores.
- Fallos a demanda: ERROR_RATE y LATENCY_MS por variables de entorno, y un
  endpoint /admin/fault protegido con un token para cambiarlos en caliente.
"""

from __future__ import annotations

import json
import logging
import os
import random
import re
import sys
import time
from datetime import datetime, timezone

from fastapi import APIRouter, FastAPI, Header, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse
from opentelemetry import trace
from opentelemetry.trace import Status, StatusCode
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest
from pydantic import BaseModel, Field

SERVICE_NAME = os.getenv("SERVICE_NAME", "smartcampus")

# Rutas que no cuentan como tráfico de usuario: ni métricas HTTP ni log por
# petición (los healthchecks llegarían cada pocos segundos y taparían el resto).
EXCLUDED_ROUTES = {"/metrics", "/health", "/health/live"}


# --- Logs JSON ---------------------------------------------------------------
class JsonFormatter(logging.Formatter):
    """Una línea JSON por evento, con el trace_id y el span_id del span activo."""

    def format(self, record: logging.LogRecord) -> str:
        ctx = trace.get_current_span().get_span_context()
        entry = {
            "ts": datetime.fromtimestamp(record.created, timezone.utc).isoformat(timespec="milliseconds"),
            "level": record.levelname.replace("WARNING", "WARN"),
            "service": SERVICE_NAME,
            "msg": record.getMessage(),
            # Sin traza activa se dejan vacíos; el derived field de Grafana
            # solo crea el enlace cuando hay 32 caracteres hexadecimales.
            "trace_id": format(ctx.trace_id, "032x") if ctx.is_valid else "",
            "span_id": format(ctx.span_id, "016x") if ctx.is_valid else "",
            "logger": record.name,
        }
        entry.update(getattr(record, "fields", {}))
        if record.exc_info:
            exc_type, exc, _ = record.exc_info
            entry["error_type"] = exc_type.__name__ if exc_type else None
            entry["error"] = str(exc)
        return json.dumps(entry, ensure_ascii=False, default=str)


def setup_logging() -> logging.Logger:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(os.getenv("LOG_LEVEL", "INFO").upper())
    # El log de acceso de uvicorn no es JSON ni trae la ruta plantilla: lo
    # sustituye el log por petición del middleware.
    logging.getLogger("uvicorn.access").disabled = True
    for name in ("uvicorn", "uvicorn.error"):
        logging.getLogger(name).handlers[:] = []
        logging.getLogger(name).propagate = True
    return logging.getLogger(SERVICE_NAME)


def log_fields(**fields) -> dict:
    """Atajo para logger.info("...", extra=log_fields(route=..., status=...))."""
    return {"fields": fields}


_EMAIL = re.compile(r"[^@\s]+@[^@\s]+")


def mask(value: str | None) -> str:
    """Enmascara un dato personal: 'ana.garcia' -> 'a***a'. Nunca se loguea entero."""
    if not value:
        return ""
    value = _EMAIL.sub("***@***", value)
    return value[0] + "***" + value[-1] if len(value) > 2 else "***"


# --- Métricas Prometheus -----------------------------------------------------
# Los dos nombres los fija el enunciado; el resto sigue <namespace>_<nombre>_<unidad>.
HTTP_REQUESTS = Counter(
    "http_requests_total",
    "Peticiones HTTP atendidas, por método, ruta plantilla y código de estado.",
    ["method", "route", "status"],
)
HTTP_DURATION = Histogram(
    "http_request_duration_seconds",
    "Duración de las peticiones HTTP en segundos.",
    ["method", "route"],
    # 0.5 tiene que ser un límite exacto: lo usan la alerta HighLatency y el SLO.
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0),
)
FAULT_ERROR_RATE = Gauge(
    "smartcampus_fault_injection_error_ratio",
    "Proporción de peticiones a las que el simulador de fallos responde con error (0-1).",
)
FAULT_LATENCY = Gauge(
    "smartcampus_fault_injection_latency_seconds",
    "Latencia extra que añade el simulador de fallos, en segundos.",
)


def route_template(request: Request) -> str:
    """Ruta plantilla de FastAPI (/rooms/{room_id}); 'unmatched' si no existe.

    Así una petición a /rooms/12345 cuenta en /rooms/{room_id} y un escaneo de
    URLs inventadas no crea una serie nueva por cada URL.
    """
    route = request.scope.get("route")
    return getattr(route, "path", None) or "unmatched"


def mark_span_error(exc: BaseException, span: trace.Span | None = None) -> None:
    span = span or trace.get_current_span()
    span.record_exception(exc)
    span.set_status(Status(StatusCode.ERROR, f"{type(exc).__name__}: {exc}"))


def instrument(app: FastAPI, logger: logging.Logger) -> None:
    """Middleware de métricas y logs por petición, más el endpoint /metrics."""

    @app.middleware("http")
    async def observe(request: Request, call_next):
        start = time.perf_counter()
        try:
            response = await call_next(request)
            status_code = response.status_code
        except Exception as exc:  # error no controlado: 500, traza en ERROR y log
            mark_span_error(exc)
            logger.exception(
                "Error no controlado en %s %s", request.method, route_template(request),
                extra=log_fields(route=route_template(request), method=request.method, status=500),
            )
            response = JSONResponse({"detail": "Error interno"}, status_code=500)
            status_code = 500

        route = route_template(request)
        if route in EXCLUDED_ROUTES:
            return response

        elapsed = time.perf_counter() - start
        HTTP_REQUESTS.labels(request.method, route, str(status_code)).inc()
        HTTP_DURATION.labels(request.method, route).observe(elapsed)

        level = logging.ERROR if status_code >= 500 else logging.WARNING if status_code >= 400 else logging.INFO
        logger.log(
            level,
            "%s %s -> %s", request.method, route, status_code,
            extra=log_fields(
                method=request.method,
                route=route,
                status=status_code,
                duration_ms=round(elapsed * 1000, 1),
            ),
        )
        return response

    @app.get("/metrics", include_in_schema=False)
    def metrics() -> Response:
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


# --- Simulador de fallos -----------------------------------------------------
class FaultInjected(Exception):
    """Error provocado a propósito por el simulador (ERROR_RATE)."""


class FaultConfig(BaseModel):
    error_rate: float = Field(ge=0, le=1, description="Proporción de peticiones que fallan (0-1)")
    latency_ms: int = Field(ge=0, le=30000, description="Latencia extra en milisegundos")


class FaultInjector:
    """Añade latencia y errores a demanda.

    Arranca con ERROR_RATE y LATENCY_MS del entorno y se cambia en caliente con
    POST /admin/fault (cabecera X-Admin-Token). Cada servicio decide en qué
    punto de su código lo aplica, para que el fallo aparezca en un span concreto.
    """

    def __init__(self) -> None:
        self.set(float(os.getenv("ERROR_RATE", "0")), int(os.getenv("LATENCY_MS", "0")))

    def set(self, error_rate: float, latency_ms: int) -> None:
        self.error_rate = error_rate
        self.latency_ms = latency_ms
        FAULT_ERROR_RATE.set(error_rate)
        FAULT_LATENCY.set(latency_ms / 1000)

    @property
    def active(self) -> bool:
        return self.error_rate > 0 or self.latency_ms > 0

    def apply(self, what: str) -> None:
        """Duerme LATENCY_MS y, con probabilidad ERROR_RATE, lanza FaultInjected."""
        if self.latency_ms:
            time.sleep(self.latency_ms / 1000)
        if self.error_rate and random.random() < self.error_rate:
            raise FaultInjected(what)

    def router(self, logger: logging.Logger) -> APIRouter:
        router = APIRouter(prefix="/admin", tags=["simulación de fallos"])
        token = os.getenv("ADMIN_TOKEN", "")

        def check(x_admin_token: str | None) -> None:
            # Sin ADMIN_TOKEN configurado el endpoint queda desactivado.
            if not token or x_admin_token != token:
                raise HTTPException(status.HTTP_403_FORBIDDEN, "Token de administración no válido")

        @router.get("/fault", response_model=FaultConfig)
        def get_fault(x_admin_token: str | None = Header(default=None)):
            check(x_admin_token)
            return FaultConfig(error_rate=self.error_rate, latency_ms=self.latency_ms)

        @router.post("/fault", response_model=FaultConfig)
        def set_fault(config: FaultConfig, x_admin_token: str | None = Header(default=None)):
            check(x_admin_token)
            self.set(config.error_rate, config.latency_ms)
            logger.warning(
                "Simulador de fallos: error_rate=%s latency_ms=%s", config.error_rate, config.latency_ms,
                extra=log_fields(fault_error_rate=config.error_rate, fault_latency_ms=config.latency_ms),
            )
            return config

        return router
