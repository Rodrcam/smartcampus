#!/usr/bin/env bash
# Simulador de incidentes de SmartCampus (Linux, macOS o Git Bash en Windows).
#
#   scripts/incidente.sh iniciar [servicio] [error_rate] [latency_ms]
#   scripts/incidente.sh estado  [servicio]
#   scripts/incidente.sh parar   [servicio]
#
# Por defecto: servicio notificaciones, error_rate 0.6 y latency_ms 1200.
# Usa el token ADMIN_TOKEN del .env (o el de desarrollo si no hay .env).
set -euo pipefail
cd "$(dirname "$0")/.."

accion=${1:-estado}
servicio=${2:-notificaciones}
case "$servicio" in
  notificaciones) puerto=8001 ;;
  backend)        puerto=8000 ;;
  *) echo "Servicio desconocido: $servicio (backend o notificaciones)" >&2; exit 1 ;;
esac
token=$(grep -s '^ADMIN_TOKEN=' .env | cut -d= -f2- || true)
token=${token:-dev-admin-token}
url="http://localhost:$puerto/admin/fault"

case "$accion" in
  iniciar)
    body="{\"error_rate\": ${3:-0.6}, \"latency_ms\": ${4:-1200}}"
    curl -sS -X POST "$url" -H "X-Admin-Token: $token" -H "Content-Type: application/json" -d "$body"
    echo; echo "Incidente iniciado en $servicio a las $(date '+%H:%M:%S')" ;;
  parar)
    curl -sS -X POST "$url" -H "X-Admin-Token: $token" -H "Content-Type: application/json" -d '{"error_rate": 0, "latency_ms": 0}'
    echo; echo "Incidente parado en $servicio a las $(date '+%H:%M:%S')" ;;
  estado)
    curl -sS "$url" -H "X-Admin-Token: $token"; echo ;;
  *) echo "Uso: $0 iniciar|parar|estado [servicio] [error_rate] [latency_ms]" >&2; exit 1 ;;
esac
