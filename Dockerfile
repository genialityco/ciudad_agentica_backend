# Servidor de Ciudad Agéntica (FastAPI). Lo usa DigitalOcean App Platform (o cualquier host con Docker).
FROM python:3.14-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PORT=8080

WORKDIR /srv
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY app ./app

# Sin privilegios de root.
RUN useradd --create-home ciudad && mkdir -p datos && chown ciudad datos
USER ciudad

EXPOSE 8080
# --proxy-headers: detrás del balanceador, la IP real del celular llega en X-Forwarded-For
# (la usa el límite de solicitudes). Un solo proceso: la cola de eventos para Unity vive en memoria.
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT} --proxy-headers --forwarded-allow-ips='*'"]
