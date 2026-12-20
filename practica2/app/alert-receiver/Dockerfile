FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1
WORKDIR /app
COPY receptor.py .
RUN useradd --uid 1000 --no-create-home appuser
USER appuser
EXPOSE 5001
CMD ["python", "receptor.py"]
