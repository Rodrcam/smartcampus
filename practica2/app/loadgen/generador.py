"""Generador de carga de SmartCampus.

Simula usuarios que consultan aulas y reservas y crean (y borran) reservas a
través del frontend, para que los dashboards tengan tráfico desde el primer
momento. Solo usa la biblioteca estándar de Python.

Variables: TARGET_URL (http://frontend), LOAD_RPS (peticiones por segundo
aproximadas) y LOAD_WORKERS (hilos en paralelo).
"""

import json
import os
import random
import threading
import time
import urllib.error
import urllib.request
from datetime import date, timedelta

TARGET = os.getenv("TARGET_URL", "http://frontend").rstrip("/")
RPS = float(os.getenv("LOAD_RPS", "5"))
WORKERS = int(os.getenv("LOAD_WORKERS", "6"))

stats = {"ok": 0, "4xx": 0, "5xx": 0, "red": 0}
lock = threading.Lock()


def call(method: str, path: str, body: dict | None = None):
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(
        TARGET + path, data=data, method=method, headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            payload = response.read()
            key = "ok"
            result = json.loads(payload) if payload else None
    except urllib.error.HTTPError as exc:
        key, result = ("5xx" if exc.code >= 500 else "4xx"), None
    except (urllib.error.URLError, TimeoutError, ConnectionError):
        key, result = "red", None
    with lock:
        stats[key] += 1
    return result


def reservar():
    """Crea una reserva en una franja aleatoria y, si sale bien, la borra."""
    dia = date.today() + timedelta(days=random.randint(30, 400))
    hora = random.randint(8, 19)
    booking = call("POST", "/api/bookings", {
        "aula_id": random.randint(1, 5),
        "usuario": f"usuario.{random.randint(1, 500)}",
        "fecha": dia.isoformat(),
        "hora_inicio": f"{hora:02d}:00",
        "hora_fin": f"{hora + 1:02d}:00",
    })
    if booking and random.random() < 0.9:
        call("DELETE", f"/api/bookings/{booking['id']}")


ACCIONES = [
    (30, lambda: call("GET", "/api/rooms")),
    (20, lambda: call("GET", f"/api/rooms/{random.randint(1, 6)}")),  # el 6 no existe: 404
    (20, lambda: call("GET", f"/api/bookings?aula_id={random.randint(1, 5)}")),
    (25, reservar),
    (5, lambda: call("GET", f"/api/bookings/{random.randint(1, 50)}")),
]
PESOS = [peso for peso, _ in ACCIONES]


def worker():
    pausa = WORKERS / RPS
    while True:
        inicio = time.monotonic()
        random.choices(ACCIONES, weights=PESOS)[0][1]()
        time.sleep(max(0.0, pausa - (time.monotonic() - inicio)) * random.uniform(0.5, 1.5))


def informe():
    while True:
        time.sleep(60)
        with lock:
            print(json.dumps({"msg": "resumen del último minuto", **stats}), flush=True)
            for key in stats:
                stats[key] = 0


if __name__ == "__main__":
    print(json.dumps({"msg": f"Generando ~{RPS} peticiones/s contra {TARGET} con {WORKERS} hilos"}), flush=True)
    for _ in range(WORKERS):
        threading.Thread(target=worker, daemon=True).start()
    informe()
