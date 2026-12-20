# SmartCampus · Práctica 2: observabilidad integral

Grupo: Rodrigo Caminero y Juan Romero.

Partimos de la aplicación de la Práctica 1 (reserva de aulas: frontend nginx, API FastAPI y PostgreSQL) y le añadimos un segundo servicio de aplicación, **notificaciones**, al que el backend llama por HTTP cada vez que se crea una reserva. Sobre ella montamos las tres señales enlazadas entre sí, con alertas que avisan antes de que el usuario lo note:

- **Métricas:** Prometheus, Grafana y Alertmanager. Las alertas llegan a un receptor webhook local.
- **Logs:** JSON por stdout, recogidos por Fluent Bit y guardados en Loki.
- **Trazas:** OpenTelemetry, enviadas por OTLP al Collector y de ahí a Jaeger v2.

```
                       ┌────────────── trazas OTLP ───────────────┐
                       │                                          ▼
loadgen ──► frontend (nginx :8080) ──► backend (:8000) ──► notificaciones (:8001)   OTel Collector ──► Jaeger v2 (:16686)
                       │                   │    └──► database (PostgreSQL)          (muestreo + batch)
                       │ stdout JSON       │ /metrics                    /metrics
                       ▼                   ▼
          driver fluentd ─► Fluent Bit ─► Loki (:3100)    Prometheus (:9090) ─► Alertmanager (:9093) ─► alert-receiver (:5001)
                                              │              ▲  node-exporter, cAdvisor
                                              └──────► Grafana (:3000) ◄──── Prometheus, Loki y Jaeger
```

## Cómo lanzarlo

Hace falta Docker con Compose v2 (Docker Desktop en Windows o macOS, o Docker Engine en Linux).

```bash
cd practica2
docker compose up -d --build        # todo el sistema con un único comando
docker compose ps                   # todos running; los que tienen healthcheck, healthy
```

No hace falta ningún paso más. Sin fichero `.env` se usan valores de desarrollo. Para cambiarlos se copia `.env.example` a `.env` y se edita (el `.env` está en `.gitignore`). El generador de carga (`loadgen`) arranca solo, así que el dashboard tiene datos al cabo de un minuto.

Para volver a un entorno limpio: `docker compose down -v` y de nuevo `docker compose up -d --build`.

| Servicio | URL | Uso |
|---|---|---|
| Aplicación (entrada) | http://localhost:8080 | Interfaz web y `/api/...` (nginx) |
| Backend | http://localhost:8000/docs | API, `/metrics`, `/admin/fault` |
| Notificaciones | http://localhost:8001/metrics | `/metrics`, `/admin/fault` |
| Prometheus | http://localhost:9090 | Targets, reglas y alertas |
| Alertmanager | http://localhost:9093 | Alertas agrupadas |
| Receptor de alertas | http://localhost:5001 | Lo que Alertmanager ha entregado |
| Grafana | http://localhost:3000 | Usuario `admin`, contraseña `smartcampus-dev` (o la de `.env`) |
| Loki | http://localhost:3100 | API de logs |
| Jaeger | http://localhost:16686 | Búsqueda de trazas |
| OTLP gRPC / HTTP | localhost:4317 / 4318 | Entrada de trazas (Collector) |

Los puertos son los del enunciado. Añadimos el 8000 y el 8001 (API directa y simulador de fallos) y el 5001 (receptor de alertas).

### Lista de verificación

| Qué se comprueba | Comando | Resultado obtenido |
|---|---|---|
| Contenedores | `docker compose ps` | 15 servicios running; los 9 con healthcheck, healthy |
| Métricas de la app | `curl -s localhost:8080/metrics \| grep http_requests_total` | Series con `method`, `route` y `status` (nginx reenvía `/metrics` al backend; también en `localhost:8000/metrics`) |
| Targets | `curl -s localhost:9090/api/v1/targets` | 11 targets con `"health":"up"` |
| Reglas | `curl -s localhost:9090/api/v1/rules` | 6 alertas y 8 reglas de grabación cargadas |
| Alertas | `curl -s localhost:9093/api/v2/alerts` | Durante el incidente: HighErrorRate, HighLatency, LatencySLOBudgetBurn y ErrorLogsBurst |
| Logs | `curl -s localhost:3100/loki/api/v1/labels` | `["app","env","service"]` |
| Trazas | `curl -s localhost:16686/api/services` | `frontend`, `backend`, `notificaciones` |
| Fuentes de Grafana | `curl -s -u admin:smartcampus-dev localhost:3000/api/datasources` | Prometheus, Loki y Jaeger, creadas por provisioning |
| Correlación | Grafana › Explore › Loki › log de error › **Ver traza en Jaeger** | Se abre la cascada de esa petición (captura `docs/capturas/08b-log-a-traza.png`) |

En PowerShell hay que escribir `curl.exe` en lugar de `curl`, porque `curl` es un alias de `Invoke-WebRequest`.

## Qué se monitoriza

### Métricas (Prometheus)

`backend` y `notificaciones` exponen `/metrics` con `prometheus_client`. Un middleware común (`app/common/observabilidad.py`) mide cada petición:

| Métrica | Tipo | Labels | Qué mide |
|---|---|---|---|
| `http_requests_total` | counter | `method`, `route`, `status` | Peticiones atendidas |
| `http_request_duration_seconds` | histogram | `method`, `route` | Duración. El bucket `le="0.5"` es exacto para la alerta y el SLO |
| `smartcampus_reservas_creadas_total` | counter | (ninguna) | **Negocio:** reservas confirmadas |
| `smartcampus_reservas_rechazadas_total` | counter | `motivo` (solape, aula_inexistente, notificacion_fallida) | **Negocio:** reservas rechazadas |
| `smartcampus_notificaciones_enviadas_total` | counter | `canal`, `resultado` | **Negocio:** confirmaciones enviadas |
| `smartcampus_fault_injection_error_ratio` / `_latency_seconds` | gauge | (ninguna) | Estado del simulador de fallos |
| `process_cpu_seconds_total`, `process_resident_memory_bytes` | (de serie) | | Saturación de cada proceso |

`route` es siempre la **ruta plantilla** de FastAPI (`/bookings/{booking_id}`), nunca la URL real. Una ruta que no existe cuenta como `unmatched`. Los healthchecks y `/metrics` no se cuentan como tráfico.

Prometheus recoge 11 targets cada 15 s:

- Aplicación: backend y notificaciones (con `tier="app"`).
- Infraestructura: el propio Prometheus, node-exporter (máquina) y cAdvisor (contenedores).
- La propia pila de observabilidad: Alertmanager, Loki, Grafana, Collector, Jaeger y Fluent Bit.

Las reglas de grabación (`prometheus/recording.rules.yml`) precalculan las Golden Signals y el SLI por servicio.

**Grafana como código.** En `grafana/provisioning/` están las fuentes de datos (con uid fijos) y en `grafana/dashboards/golden-signals.json` el dashboard **SmartCampus · Golden Signals**, que además es la página de inicio. Contiene:

- **Variable `Servicio`** (`label_values(http_requests_total, job)`, multiselección) que filtra todos los paneles de la aplicación.
- **Resumen:** tráfico, errores 5xx, p95, SLO de la última hora, reservas creadas y alertas activas, con umbrales de color: verde, naranja al acercarse y rojo al pasar el umbral de la alerta.
- **Latencia** p50, p95 y p99 con la línea de 500 ms, y **tráfico** por ruta y código.
- **Errores** 5xx por servicio, con la zona roja a partir del 5 %.
- **Saturación:** CPU por servicio, CPU del host, y memoria y CPU por contenedor.
- **Negocio y SLO:** indicador del SLO a 30 días, presupuesto de error restante, reservas creadas y rechazadas, notificaciones y simulador de fallos.
- **Logs (Loki):** volumen de logs por nivel, errores en logs por servicio y los últimos logs de error, con enlace a la traza.
- **Anotaciones** automáticas cuando una alerta pasa a firing y mientras el simulador de fallos está activo.

### Logs (Fluent Bit → Loki)

Cada servicio escribe **una línea JSON por evento** en stdout:

```json
{"ts":"2026-12-20T16:47:43.698+00:00","level":"ERROR","service":"backend",
 "msg":"Reserva cancelada: no se pudo enviar la confirmación (notificaciones respondió 503: Proveedor de correo no disponible)",
 "trace_id":"8583b7d7896065be23b0a99ceec5e6aa","span_id":"6fe7fa9cab9476b2","route":"/bookings","aula_id":1,"dependency":"notificaciones"}
```

- Los logs por petición llevan además `method`, `route`, `status` y `duration_ms`. nginx escribe el mismo formato con `$otel_trace_id`, y como su `$request_time` va en segundos, en su caso el campo se llama `duration_s`.
- **Sin datos personales:** el usuario de la reserva no se escribe nunca. En el servicio de notificaciones el destinatario sale enmascarado (`"destinatario":"u***3"`). Tampoco va en los atributos de las trazas. nginx usa la ruta plantilla sin *query string*.
- **Recogida:** los servicios usan el driver de logging `fluentd` de Docker, que envía su stdout al `forward` de Fluent Bit (`localhost:24224`). Fluent Bit hace tres cosas: convierte la línea JSON en campos, completa con un script Lua `service`, `level` y `msg` de las líneas que no son JSON (PostgreSQL y los errores de nginx), y envía a Loki.
- **Labels en Loki:** solo `app` (siempre `smartcampus`), `env` y `service` (5 valores). `trace_id`, rutas, usuarios, códigos de estado, etc. van dentro de la línea y se consultan con `| json`. Desactivamos además la label automática `service_name` de Loki 3 para no duplicar `service`.

Consultas LogQL de los paneles:

```logql
sum by (level) (count_over_time({app="smartcampus"} | json | __error__="" [$__interval]))
sum by (service) (rate({app="smartcampus"} | json | __error__="" | level="ERROR" [1m]))
```

### Trazas (OpenTelemetry → Collector → Jaeger v2)

| Servicio (`service.name`) | Instrumentación automática | Spans manuales |
|---|---|---|
| `frontend` | `ngx_otel_module` de nginx (imagen oficial `nginx:*-otel`): span raíz y propagación de `traceparent` | |
| `backend` | `opentelemetry-instrument` con FastAPI, psycopg (consultas SQL) y httpx (llamada a notificaciones) | `reserva.crear` con `reserva.aula_id`, `reserva.edificio`, `reserva.fecha`, `reserva.dia_semana`, `reserva.duracion_minutos`, `reserva.id` y `reserva.resultado` |
| `notificaciones` | `opentelemetry-instrument` con FastAPI | `notificacion.enviar` (`notificacion.canal`, `notificacion.plantilla`, `reserva.id`) y su hijo `smtp.enviar` |

Al crear una reserva, la traza recorre **los tres servicios de aplicación y la base de datos**: `frontend POST /api/bookings` › `backend POST /bookings` › `reserva.crear` (SELECT, INSERT) › `POST` › `notificaciones POST /notificaciones` › `notificacion.enviar` › `smtp.enviar`.

Los errores se marcan con estado `ERROR` y `record_exception` (helper `mark_span_error`). Los spans manuales se crean con `record_exception=False, set_status_on_exception=False` para que un 404 o un 409, que son respuestas correctas del negocio, no salgan en rojo.

### Correlación entre señales

- **Log → traza:** el `trace_id` de cada log lo lee el formateador JSON del span activo (en nginx, `$otel_trace_id`), así que coincide con el de la traza. La fuente Loki tiene un *derived field* provisionado (`grafana/provisioning/datasources/datasources.yml`):
  - **Expresión:** `"trace_id":"([0-9a-f]{32})"`.
  - **Destino:** la fuente Jaeger.
  - **Botón:** "Ver traza en Jaeger".
  - Un clic abre la cascada de la petición en un panel dividido.
- **Traza → logs (ampliación):** la fuente Jaeger tiene `tracesToLogsV2`. Desde un span, "Logs for this span" abre en Loki los logs de ese `service` filtrados por el `trace_id`.

## Alertas

Reglas en `prometheus/alert.rules.yml`. Todas tienen `for`, la etiqueta `severity` y las anotaciones `summary` y `runbook`. El `runbook` dice qué mirar primero y en qué panel. La evaluación es cada 15 s.

| Alerta | Condición | for | severity | Por qué |
|---|---|---|---|---|
| **AppDown** | `up{tier="app"} == 0` | 1m | critical | El servicio no responde. Un minuto evita avisar por un reinicio normal |
| **HighErrorRate** | más del 5 % de 5xx en 5 min, con tráfico > 0,1 req/s | 2m | critical | Usuarios afectados. El mínimo de tráfico evita falsos positivos con 1 petición |
| **HighLatency** | p95 > 500 ms (5 min) | 2m | warning | Degradación: el servicio funciona, pero lento |
| **HostHighCpuUsage** (saturación) | CPU del host > 85 % | 5m | warning | Saturación de la máquina. 5 min para ignorar picos de compilación o arranque |
| **ContainerMemoryNearLimit** (saturación) | memoria del contenedor > 90 % de su `mem_limit` | 5m | warning | Avisa antes de que Docker lo mate por falta de memoria |
| **LatencySLOBudgetBurn** | presupuesto del SLO de latencia gastado 14,4 veces más rápido de lo permitido (1 h y 5 min) | 2m | critical | Alerta sobre el objetivo y no sobre un síntoma: a ese ritmo el presupuesto de 30 días se acaba en 2 días |
| **ErrorLogsBurst** (ruler de Loki, ampliación) | más de 20 logs ERROR de un servicio en 5 min | 1m | warning | Detecta errores que no llegan a ser respuestas 5xx |

**Alertmanager** (`alertmanager/alertmanager.yml`):

- Agrupa por `alertname`, `job` y `severity`.
- Espera 30 s (10 s en las críticas) para juntar avisos.
- Reenvía novedades cada 2 min y repite cada 4 h.
- Entrega a un **receptor real**: el servicio `alert-receiver`, un webhook local que guarda y muestra cada aviso en http://localhost:5001 y lo escribe en su log, así que también está en Loki.
- Una regla de inhibición: si `AppDown` está activa para un servicio, no se avisa además de sus errores o su latencia.

## Simulación de incidentes

Los dos servicios Python leen `ERROR_RATE` (0-1) y `LATENCY_MS` al arrancar (`NOTIFICACIONES_ERROR_RATE`, `BACKEND_LATENCY_MS`, etc. en `.env`). También se pueden cambiar en caliente con `POST /admin/fault`, protegido con la cabecera `X-Admin-Token` (`ADMIN_TOKEN`):

```bash
scripts/incidente.sh iniciar notificaciones 0.6 1200   # 60 % de errores y +1,2 s en el envío SMTP
scripts/incidente.sh estado
scripts/incidente.sh parar
```

```powershell
.\scripts\incidente.ps1 iniciar -Servicio notificaciones -ErrorRate 0.6 -LatencyMs 1200
.\scripts\incidente.ps1 parar
```

En `notificaciones` el fallo se aplica dentro del span `smtp.enviar` y se registra como `TimeoutError` del proveedor de correo. En `backend` se aplica en un span `backend.fallo_simulado`. El informe del incidente que reprodujimos está en [docs/incidente.md](docs/incidente.md).

## Decisiones

### Nombres y cardinalidad

- **Nombres:** las métricas propias siguen `<namespace>_<nombre>_<unidad>` con el namespace `smartcampus`: `smartcampus_reservas_creadas_total`, `smartcampus_fault_injection_latency_seconds`. Usamos unidades base (segundos, bytes, ratio 0-1) y `_total` en los contadores. `http_requests_total` y `http_request_duration_seconds` llevan el nombre que fija el enunciado.
- **Ninguna label ilimitada.** `route` es la plantilla (`/bookings/{booking_id}`), y las rutas desconocidas van a `unmatched`, para que un escaneo de URLs no cree series. `motivo`, `canal` y `resultado` son conjuntos cerrados. No hay label con usuario, aula, edificio ni `trace_id`. El edificio va solo como atributo del span, que no crea series.
- **Tamaño:** con 2 servicios, unas 8 rutas, 3 o 4 códigos por ruta y 11 buckets, el histograma ronda las 200 series por servicio.
- **Loki:** solo 3 labels (`app`, `env`, `service`), es decir, unos 5 streams. Todo lo demás se filtra con `| json`.
- **Mismos nombres en las tres señales:** el `job` de Prometheus, el `service.name` de las trazas y la label `service` de Loki son iguales (`backend`, `notificaciones`, `frontend`). Así se salta de una señal a otra sin traducir nombres. Lo usa, por ejemplo, el *trace to logs*.

### Retención

| Componente | Valor | Justificación |
|---|---|---|
| Prometheus | `15d` y `2GB`, lo que se alcance antes (`PROMETHEUS_RETENTION_TIME/SIZE`) | 15 días cubren dos semanas de comparación ("¿el lunes pasado también?") y la revisión de incidentes. Con unas 3 000 series cada 15 s son unos pocos cientos de MB, y el límite de tamaño protege el disco. La ventana de 30 días del SLO no cabe entera: en producción la guardaríamos en un almacenamiento a largo plazo (Thanos o Mimir) o con reglas de grabación de baja resolución |
| Loki | `retention_period: 168h` (7 días), con el compactor borrando | Los logs ocupan mucho más que las métricas y se usan para investigar incidentes recientes. 7 días cubren un fin de semana largo más el análisis posterior. Lo que deba guardarse más tiempo (auditoría) iría a un almacenamiento de objetos más barato |
| Jaeger | en memoria, como máximo 50 000 trazas | Basta para desarrollo y se pierde al reiniciar. En producción: Elasticsearch, OpenSearch o Cassandra con 2-3 días, porque las trazas se consultan casi siempre sobre incidentes en curso |

### Objetivo de servicio (SLO)

- **SLI de latencia:** proporción de peticiones servidas en menos de 500 ms.
- **SLO:** el **99 %** de las peticiones en una ventana de **30 días**. El presupuesto de error es el 1 % (unas 26 000 peticiones lentas al mes a 1 req/s).

```promql
sum(increase(http_request_duration_seconds_bucket{le="0.5"}[30d]))
/
sum(increase(http_request_duration_seconds_count[30d]))
```

Las reglas `job:sli_latency_under_500ms:ratio_rate5m|1h|30d` calculan ese mismo SLI para cada servicio. El dashboard muestra el SLI y el presupuesto restante. La alerta `LatencySLOBudgetBurn` sigue el método de *multi-window burn rate* del libro de SRE de Google: consumo 14,4 veces más rápido de lo permitido tanto en 1 h como en 5 min.

### Muestreo de trazas

- **Desarrollo:** el **100 %** (`TRACE_SAMPLING_PERCENTAGE=100`). Así cualquier petición de prueba se puede encontrar.
- **Dónde se decide:** el SDK guarda todo (`parentbased_always_on`) y el muestreo se hace en el **Collector** con `probabilistic_sampler`. Decide por el hash del `trace_id`, así que los spans de una misma traza se quedan o se descartan juntos aunque vengan de servicios distintos. Cambiar el porcentaje no obliga a tocar ni reiniciar la aplicación.
- **Propuesta para producción:**
  - **Cabeza** al **10 %** en el Collector (`TRACE_SAMPLING_PERCENTAGE=10`), suficiente para ver latencias típicas con unas decenas de req/s y reducir el coste 10 veces.
  - **Cola** con el `tail_sampling` del Collector para quedarse siempre con el 100 % de las trazas con error y con las lentas (más de 500 ms), que son las que se necesitan en un incidente.
  - La cola exige que todos los spans de una traza lleguen al mismo Collector (con varios, *load balancing exporter* por `trace_id`) y más memoria, por eso la reservamos para producción.

### Golden Signals

El dashboard las tiene en la parte superior con títulos claros y unidades: **latencia** (p50, p95 y p99 en segundos), **tráfico** (req/s), **errores** (% de 5xx) y **saturación** (CPU del proceso y del host, y memoria por contenedor).

### Seguridad

- La contraseña de Grafana viene de `GRAFANA_ADMIN_PASSWORD` y nunca es la de fábrica (`admin`/`admin`). El registro de usuarios y el acceso anónimo están desactivados.
- Ningún secreto en el repositorio. El `.env` está en `.gitignore` y `.env.example` solo lleva marcadores. Los valores por defecto de `docker-compose.yml` son de desarrollo local, para que el entorno arranque sin pasos manuales. En cualquier entorno compartido se definen en `.env`.
- `/admin/fault` exige `ADMIN_TOKEN`. Si está vacío, el endpoint queda desactivado.
- Los contenedores de la aplicación se ejecutan con un usuario sin privilegios y tienen `mem_limit`.
- El puerto 24224 de Fluent Bit solo escucha en `127.0.0.1`.

### Otras decisiones

- **OpenTelemetry Collector** entre la aplicación y Jaeger (ampliación), con `memory_limiter`, `probabilistic_sampler` y `batch`. La versión 0.167 avisa de que `batch` está obsoleto en favor del *batching* del exportador. Lo mantenemos porque es lo que pide la práctica y sigue funcionando.
- **Jaeger 2.20.0 y no la última.** Desde la 2.21, Jaeger quita la API HTTP `/api/services` que usan la lista de verificación de la práctica y la fuente de datos de Grafana.
- **nginx con OpenTelemetry nativo** (`nginx:1.31-alpine-otel`) en lugar de un frontend en Python. Mantenemos el frontend de la Práctica 1 y nginx aparece como primer servicio de la traza.
- **Driver `fluentd` de Docker con `fluentd-async`.** No depende de rutas internas de Docker (en Docker Desktop no son accesibles) y no impide arrancar si Fluent Bit tarda. `docker compose logs` sigue funcionando gracias al *dual logging* de Docker.

## Ampliaciones opcionales incluidas

1. **OpenTelemetry Collector** con muestreo probabilístico y procesador batch (`otel-collector/config.yaml`).
2. **Alertas sobre logs** con el ruler de Loki (`loki/rules/fake/alertas-logs.yaml`), entregadas al mismo Alertmanager. También **Trace to logs** desde Jaeger en Grafana.

## Problemas conocidos

- **cAdvisor sin nombres de contenedor.** Con Docker 29 y el almacén de imágenes de containerd, cAdvisor lee los contenedores a través del socket de containerd (por defecto `/run/containerd/containerd.sock`). Si los paneles "Memoria/CPU por contenedor" salen vacíos o solo con `id="/"`, hay que poner la ruta correcta en `.env` (`CADVISOR_CONTAINERD_SOCKET=...`; en nuestro entorno de pruebas Linux era `/var/run/docker/containerd/containerd.sock`). El resto del dashboard y la alerta de CPU del host no dependen de cAdvisor.
- La primera vez, `docker compose up -d --build` descarga unos 2 GB de imágenes.

## Estructura

```
practica2/
  docker-compose.yml        todo el sistema (15 servicios)
  .env.example              variables, sin secretos reales
  app/
    common/observabilidad.py  logs JSON, métricas, helpers de trazas y simulador de fallos
    backend/                  API FastAPI (Práctica 1 + observabilidad + llamada a notificaciones)
    notificaciones/           segundo servicio de aplicación (FastAPI)
    frontend/                 nginx con ngx_otel_module y la web de la Práctica 1
    loadgen/                  generador de carga
    alert-receiver/           webhook local que recibe las alertas
  database/init.sql         esquema y datos de ejemplo
  prometheus/               prometheus.yml, recording.rules.yml, alert.rules.yml
  alertmanager/             alertmanager.yml
  fluent-bit/               fluent-bit.conf, parsers.conf, enriquecer.lua
  loki/                     loki-config.yaml y reglas del ruler
  otel-collector/           config.yaml
  jaeger/                   config.yaml
  grafana/provisioning/     datasources/ y dashboards/
  grafana/dashboards/       golden-signals.json
  scripts/                  incidente.sh e incidente.ps1
  docs/                     incidente.md y capturas/
```
