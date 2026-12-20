"""Servicio de notificaciones de SmartCampus.

El backend lo llama por HTTP cada vez que se crea una reserva, para enviar la
confirmación al usuario. El envío real se simula (no hay servidor de correo):
lo importante es que es un segundo servicio de aplicación, con su propio
service.name, por el que pasa la traza distribuida.

Es el servicio en el que se inyecta el incidente de la práctica: con
ERROR_RATE y LATENCY_MS el "proveedor de correo" tarda y falla.
"""

import random
import time

from fastapi import FastAPI, HTTPException, status
from opentelemetry import trace
from prometheus_client import Counter
from pydantic import BaseModel, Field

from observabilidad import FaultInjected, FaultInjector, instrument, log_fields, mark_span_error, mask, setup_logging

logger = setup_logging()
tracer = trace.get_tracer("smartcampus.notificaciones")
fault = FaultInjector()

NOTIFICACIONES = Counter(
    "smartcampus_notificaciones_enviadas_total",
    "Notificaciones procesadas, por canal y resultado.",
    ["canal", "resultado"],  # canal: email | resultado: ok | error
)

app = FastAPI(title="SmartCampus Notificaciones", version="2.0.0")
instrument(app, logger)
app.include_router(fault.router(logger))


class NotificationIn(BaseModel):
    reserva_id: int
    usuario: str = Field(min_length=1, max_length=100)
    aula: str
    fecha: str
    hora_inicio: str


@app.get("/health", tags=["salud"])
def health() -> dict:
    return {"status": "ok", "service": "notificaciones"}


@app.get("/health/live", tags=["salud"])
def liveness() -> dict:
    return {"status": "ok"}


@app.post("/notificaciones", status_code=status.HTTP_202_ACCEPTED, tags=["notificaciones"])
def send_notification(notification: NotificationIn) -> dict:
    with tracer.start_as_current_span(
        "notificacion.enviar", record_exception=False, set_status_on_exception=False
    ) as span:
        span.set_attributes({
            "notificacion.canal": "email",
            "notificacion.plantilla": "confirmacion_reserva",
            "reserva.id": notification.reserva_id,
        })
        # Span hijo que representa la llamada al proveedor de correo (SMTP).
        with tracer.start_as_current_span(
            "smtp.enviar", kind=trace.SpanKind.CLIENT, record_exception=False, set_status_on_exception=False
        ) as smtp:
            smtp.set_attributes({"server.address": "smtp.simulado.local", "server.port": 587})
            try:
                time.sleep(random.uniform(0.005, 0.03))  # envío normal: unos milisegundos
                fault.apply("smtp")
            except FaultInjected as exc:
                error = TimeoutError(
                    f"El proveedor SMTP no respondió (latencia inyectada {fault.latency_ms} ms, ERROR_RATE={fault.error_rate})"
                )
                mark_span_error(error, smtp)
                mark_span_error(error, span)
                NOTIFICACIONES.labels("email", "error").inc()
                logger.error(
                    "No se pudo enviar la confirmación de la reserva %s: %s", notification.reserva_id, error,
                    extra=log_fields(
                        route="/notificaciones", reserva_id=notification.reserva_id,
                        destinatario=mask(notification.usuario), error_type="SMTPTimeout",
                    ),
                )
                raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Proveedor de correo no disponible") from exc

        NOTIFICACIONES.labels("email", "ok").inc()
        logger.info(
            "Confirmación de la reserva %s enviada", notification.reserva_id,
            # El destinatario se enmascara: los logs no llevan datos personales.
            extra=log_fields(reserva_id=notification.reserva_id, destinatario=mask(notification.usuario), canal="email"),
        )
        return {"status": "enviada", "reserva_id": notification.reserva_id}
