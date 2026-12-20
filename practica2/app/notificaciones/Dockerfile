# Se construye con el contexto ./app (ver docker-compose.yml) para poder copiar
# el módulo común de observabilidad.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app

WORKDIR /app

COPY notificaciones/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY common/observabilidad.py ./observabilidad.py
COPY notificaciones/app ./app

RUN useradd --uid 1000 --no-create-home appuser
USER appuser

EXPOSE 8001

# opentelemetry-instrument activa la instrumentación automática (FastAPI,
# psycopg, httpx) y configura el SDK con las variables OTEL_* del entorno.
CMD ["opentelemetry-instrument", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8001", "--no-access-log"]
