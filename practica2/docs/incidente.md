# Informe de incidente: fallo del envío de confirmaciones (20/12/2026)

**Resumen.** Entre las 18:04:58 y las 18:11:08 (hora peninsular) el proveedor de correo del servicio **notificaciones** respondió lento (+1,2 s) y falló en el 60 % de los envíos. Como el backend deshace la reserva si no puede confirmarla, el 23 % de todas las peticiones de SmartCampus acabaron en 5xx y el p95 subió a 2,3 s. Lo provocamos a propósito con el simulador de fallos, en un entorno recién creado (`docker compose down -v` y `up -d --build`) y con el generador de carga a unas 8 req/s.

| Hora | Minutos desde el inicio | Evento |
|---|---|---|
| 18:04:58 | 0:00 | **Inyección:** `scripts/incidente.sh iniciar notificaciones 0.6 1200` |
| 18:07:06 | 2:08 | Alerta de logs `ErrorLogsBurst` (ruler de Loki) para notificaciones, backend y frontend |
| 18:07:57 | **2:59** | **`HighErrorRate` notificaciones (critical)** llega al receptor (http://localhost:5001) |
| 18:08:17 · 18:08:57 | 3:19 · 3:59 | `HighLatency` notificaciones y `LatencySLOBudgetBurn` notificaciones |
| 18:09:12 · 18:09:17 | 4:14 · 4:19 | `HighErrorRate` y `HighLatency` del **backend**: el fallo se propaga |
| 18:11:08 | 6:10 | **Recuperación:** `scripts/incidente.sh parar` |
| 18:15:12 → 18:17:57 | +4:04 → +6:49 | Alertmanager entrega los `resolved`. En Prometheus no queda ninguna alerta activa desde las 18:16:09 |

## Detección

La primera alerta de métricas fue **HighErrorRate de notificaciones**, 2 min 59 s después del inicio. Ese tiempo es la ventana de `rate(...[5m])` hasta superar el 5 %, más el `for: 2m` y el `group_wait` de 10 s de las críticas. Antes, a los 2:08, ya había saltado la alerta sobre logs de Loki.

En el dashboard **SmartCampus · Golden Signals** (`docs/capturas/09-dashboard-incidente.png`) cambiaron, con la anotación naranja "Fallo inyectado en notificaciones" encima:

- Los indicadores "Errores 5xx" (23 %), "Latencia p95" (2,3 s), "SLO latencia (1 h)" y "Alertas activas" pasaron a rojo.
- "Latencia p50 / p95 / p99" subió por encima de la línea de 500 ms.
- "Errores 5xx por servicio": notificaciones rondó el 60 % y backend el 15-18 %.
- En "Reservas: creadas y rechazadas" apareció el motivo `notificacion_fallida`.

## Localización

El panel de errores ya apuntaba a notificaciones, pero también fallaba el backend. Para saber quién era el culpable abrimos una traza afectada, `c8ae030de95a3bd0d555b83d76b48924` (`docs/capturas/07-jaeger-traza.png`):

```
frontend        POST /api/bookings      1240 ms  ERROR (502)
└ backend       POST /bookings          1239 ms  ERROR (502)
  └ reserva.crear                       1236 ms  ERROR  RuntimeError: notificaciones respondió 503
    ├ SELECT / INSERT (PostgreSQL)      < 1 ms
    └ POST → notificaciones POST /notificaciones  1228 ms  ERROR (503)
             └ notificacion.enviar      1225 ms  ERROR
               └ smtp.enviar            1225 ms  ERROR  TimeoutError: El proveedor SMTP no respondió
```

El span culpable es **`smtp.enviar` del servicio notificaciones**, con el 98,9 % de la duración de la traza. Grafana lo marca así en la cabecera de la traza. La base de datos responde en menos de 1 ms. El backend y el frontend solo heredan el error.

## Causa

En Grafana › Explore › Loki, con `{app="smartcampus", service="backend"} | json | level="ERROR"`, abrimos el log "Reserva cancelada" y el botón **Ver traza en Jaeger** llevó a su cascada (capturas `08a-log-con-enlace.png` y `08b-log-a-traza.png`). Los logs de esa misma traza explican la causa:

```json
{"ts":"2026-12-20T17:10:41.411+00:00","level":"ERROR","service":"notificaciones","trace_id":"c8ae030de95a3bd0d555b83d76b48924","span_id":"7c687c2c62f7a637",
 "msg":"No se pudo enviar la confirmación de la reserva 1026: El proveedor SMTP no respondió (latencia inyectada 1200 ms, ERROR_RATE=0.6)","error_type":"SMTPTimeout","destinatario":"u***3"}
{"ts":"2026-12-20T17:10:41.415+00:00","level":"ERROR","service":"backend","trace_id":"c8ae030de95a3bd0d555b83d76b48924","span_id":"7544bae4f025e604",
 "msg":"Reserva cancelada: no se pudo enviar la confirmación (notificaciones respondió 503: Proveedor de correo no disponible)"}
```

El `span_id` del primer log es el del span `smtp.enviar`. El del segundo es el de `reserva.crear`. La causa raíz es que el proveedor de correo no responde. Como el backend envía la confirmación dentro de la transacción de la reserva, un fallo en un servicio secundario se convierte en un error para el usuario.

## Recuperación y mejoras

Desactivamos el fallo (`scripts/incidente.sh parar`) a las 18:11:08. Las peticiones nuevas se recuperaron al momento: la latencia volvió a unos 40 ms y los errores a 0. Prometheus dejó de tener alertas activas 5 min después, que es lo que tarda en vaciarse la ventana de 5 min. Alertmanager entregó los `resolved` entre 4 y 7 min después, según el `group_interval` de cada grupo.

Qué mejoraríamos:

1. **Detectarlo antes en la dependencia.** Una métrica del cliente HTTP en el backend (`smartcampus_dependency_requests_total{dependency="notificaciones",status}`) y una alerta crítica con `rate[1m]` y `for: 1m` lo habrían detectado en unos 1,5 min, sin esperar a que el error llegue al usuario.
2. **Recuperación más rápida.** Una alerta de *burn rate* con ventana corta (5 min) también para la disponibilidad, no solo para la latencia, y un `group_interval` de 1 min para que los `resolved` lleguen antes.
3. **Mejorar la aplicación:** que la reserva no dependa del correo. Guardarla y enviar la confirmación de forma asíncrona (cola o patrón *outbox*) con reintentos, y bajar el timeout de 3 s a 1 s.
4. Una prueba sintética periódica de "crear reserva" contra el frontend, para avisar aunque no haya tráfico real.

---
**Capturas** (`docs/capturas/`): `01` targets de Prometheus UP · `02` dashboard con tráfico sano · `03` alerta HighErrorRate activa en Prometheus (de una segunda inyección igual, a las 18:20) · `04` alertas agrupadas en Alertmanager · `05` y `10` alertas recibidas y resueltas en el webhook · `06` Explore de Loki con la consulta de errores · `07` cascada de la traza en Jaeger · `08a`/`08b` del log a su traza en Grafana · `09` dashboard durante el incidente · `11` dashboard tras la recuperación.
