"""Receptor de alertas: el webhook local al que Alertmanager entrega los avisos.

- POST /alertas  recibe el JSON de Alertmanager (webhook_config) y escribe una
  línea de log JSON por alerta (llega a Loki como cualquier otro servicio).
- GET  /         página con las últimas alertas recibidas (se refresca sola).
- GET  /api/alertas  las mismas alertas en JSON.

Solo usa la biblioteca estándar de Python.
"""

import html
import json
import os
from collections import deque
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(os.getenv("PORT", "5001"))
recibidas: deque = deque(maxlen=200)


def log(level: str, msg: str, **fields) -> None:
    entry = {
        "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
        "level": level, "service": "alert-receiver",
        "msg": msg, "trace_id": "", "span_id": "", **fields,
    }
    print(json.dumps(entry, ensure_ascii=False), flush=True)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # sin el log de acceso en texto plano
        pass

    def _send(self, code: int, body: str, content_type: str) -> None:
        data = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        if self.path != "/alertas":
            return self._send(404, "no encontrado\n", "text/plain")
        payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        ahora = datetime.now(timezone.utc).isoformat(timespec="seconds")
        for alert in payload.get("alerts", []):
            labels, notes = alert.get("labels", {}), alert.get("annotations", {})
            item = {
                "recibida": ahora,
                "estado": alert.get("status"),
                "alerta": labels.get("alertname"),
                "severity": labels.get("severity"),
                "servicio": labels.get("job") or labels.get("service") or "",
                "desde": alert.get("startsAt"),
                "hasta": alert.get("endsAt") if alert.get("status") == "resolved" else "",
                "summary": notes.get("summary", ""),
                "runbook": notes.get("runbook", ""),
                "grupo": payload.get("groupKey", ""),
            }
            recibidas.appendleft(item)
            log("WARN" if item["estado"] == "firing" else "INFO",
                f"Alerta {item['alerta']} {item['estado']}: {item['summary']}",
                alertname=item["alerta"], alert_status=item["estado"], severity=item["severity"],
                alert_service=item["servicio"], receiver=payload.get("receiver"))
        self._send(200, '{"status":"ok"}', "application/json")

    def do_GET(self):
        if self.path == "/health":
            return self._send(200, "ok\n", "text/plain")
        if self.path == "/api/alertas":
            return self._send(200, json.dumps(list(recibidas), ensure_ascii=False), "application/json")
        if self.path != "/":
            return self._send(404, "no encontrado\n", "text/plain")
        filas = "".join(
            f"<tr class='{html.escape(a['estado'] or '')}'><td>{html.escape(a['recibida'])}</td>"
            f"<td>{html.escape(a['estado'] or '')}</td><td><b>{html.escape(a['alerta'] or '')}</b></td>"
            f"<td>{html.escape(a['severity'] or '')}</td><td>{html.escape(a['servicio'])}</td>"
            f"<td>{html.escape(a['summary'])}</td><td>{html.escape(a['runbook'])}</td></tr>"
            for a in recibidas
        ) or "<tr><td colspan='7'>Todavía no ha llegado ninguna alerta.</td></tr>"
        page = f"""<!DOCTYPE html><html lang="es"><head><meta charset="utf-8">
<meta http-equiv="refresh" content="10"><title>Alertas recibidas · SmartCampus</title>
<style>body{{font-family:system-ui,sans-serif;margin:2rem;color:#1f2937}}table{{border-collapse:collapse;width:100%}}
td,th{{border:1px solid #d1d5db;padding:.4rem .6rem;text-align:left;font-size:.9rem;vertical-align:top}}
th{{background:#f3f4f6}}tr.firing td:nth-child(2){{color:#b91c1c;font-weight:600}}
tr.resolved td:nth-child(2){{color:#15803d;font-weight:600}}</style></head><body>
<h1>Alertas recibidas de Alertmanager</h1>
<p>Webhook local <code>POST /alertas</code>. Últimas {len(recibidas)} notificaciones, la más reciente arriba. La página se refresca cada 10 s.</p>
<table><tr><th>Recibida (UTC)</th><th>Estado</th><th>Alerta</th><th>Severidad</th><th>Servicio</th><th>Resumen</th><th>Runbook</th></tr>{filas}</table>
</body></html>"""
        self._send(200, page, "text/html; charset=utf-8")


if __name__ == "__main__":
    log("INFO", f"Receptor de alertas escuchando en el puerto {PORT}")
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
