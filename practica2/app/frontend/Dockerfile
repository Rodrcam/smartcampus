# Variante oficial de nginx con el módulo de OpenTelemetry (ngx_otel_module).
FROM nginx:1.31-alpine-otel

ENV BACKEND_URL=http://backend:8000 \
    APP_ENV=development \
    OTEL_SERVICE_NAME=frontend \
    OTEL_EXPORTER_OTLP_GRPC_ENDPOINT=otel-collector:4317 \
    NGINX_ENTRYPOINT_LOCAL_RESOLVERS=1 \
    NGINX_ENTRYPOINT_QUIET_LOGS=1

COPY nginx/nginx.conf /etc/nginx/nginx.conf
COPY nginx/default.conf.template /etc/nginx/templates/default.conf.template
COPY public/ /usr/share/nginx/html/

EXPOSE 80
