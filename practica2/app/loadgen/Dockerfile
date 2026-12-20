FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1
WORKDIR /app
COPY generador.py .
RUN useradd --uid 1000 --no-create-home appuser
USER appuser
CMD ["python", "generador.py"]
