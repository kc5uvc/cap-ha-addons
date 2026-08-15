#!/usr/bin/with-contenv bashio
# shellcheck shell=bash
set -euo pipefail

API_BASE=$(bashio::config 'api_base')
INSECURE=$(bashio::config 'insecure')
REPORTED_HOST=$(bashio::config 'reported_host')

export CAP_API_BASE="${API_BASE:-https://api.cloudaccesspro.net}"
export EDGE_LISTEN_HOST="${EDGE_LISTEN_HOST:-0.0.0.0}"
export EDGE_LISTEN_PORT="${EDGE_LISTEN_PORT:-8080}"
export EDGE_DATA_DIR="${EDGE_DATA_DIR:-/data}"
export CAP_EDGE_NO_AUTO_UPDATE=1
export PYTHONPATH="/app${PYTHONPATH:+:$PYTHONPATH}"

# Optional: force browser-reachable LAN host (skip Docker 172.30.x autodetection).
if [[ -n "${REPORTED_HOST}" && "${REPORTED_HOST}" != "null" ]]; then
  export EDGE_REPORTED_HOST="${REPORTED_HOST}"
fi

EXTRA_ARGS=(--no-auto-update)
if bashio::var.true "${INSECURE}"; then
  export CAP_INSECURE=1
  EXTRA_ARGS+=(--insecure)
fi

# Stable hardware id across rebuilds (Supervisor /data is persistent).
if [[ ! -f "${EDGE_DATA_DIR}/hardware_id" ]]; then
  if [[ -f /etc/machine-id ]]; then
    echo "machine-$(tr -d '[:space:]' </etc/machine-id)" >"${EDGE_DATA_DIR}/hardware_id"
  else
    echo "haos-$(head -c 16 /dev/urandom | od -An -tx1 | tr -d ' \n')" >"${EDGE_DATA_DIR}/hardware_id"
  fi
fi
export HARDWARE_ID
HARDWARE_ID="$(tr -d '[:space:]' <"${EDGE_DATA_DIR}/hardware_id")"

bashio::log.info "CAP Edge starting (data=${EDGE_DATA_DIR} api=${CAP_API_BASE})"
bashio::log.info "Pairing: open this add-on Ingress (or http://<host>:8080/support/pair)"
if [[ -n "${EDGE_REPORTED_HOST:-}" ]]; then
  bashio::log.info "Reported LAN host override: ${EDGE_REPORTED_HOST}"
fi

cd /app
exec python3 -m edge.agent \
  --api-base "${CAP_API_BASE}" \
  --host "${EDGE_LISTEN_HOST}" \
  --port "${EDGE_LISTEN_PORT}" \
  --hardware-id "${HARDWARE_ID}" \
  "${EXTRA_ARGS[@]}"
