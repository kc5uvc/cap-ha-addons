ARG BUILD_FROM=ghcr.io/home-assistant/amd64-base-python:3.12-alpine3.20
FROM ${BUILD_FROM}

ENV LANG=C.UTF-8 \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    CAP_EDGE_NO_AUTO_UPDATE=1 \
    EDGE_LISTEN_HOST=0.0.0.0 \
    EDGE_LISTEN_PORT=8080 \
    EDGE_DATA_DIR=/data

WORKDIR /app

# Synced from repo by scripts/sync_ha_addon_edge.py (do not edit by hand).
COPY rootfs/ /

RUN pip3 install --no-cache-dir -r /app/edge/requirements.txt pytz \
    && chmod a+x /run.sh

CMD ["/run.sh"]
