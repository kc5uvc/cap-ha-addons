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

# If unset, ask Supervisor for the HAOS host LAN IP (not the add-on 172.30.x address).
if [[ -z "${EDGE_REPORTED_HOST:-}" && -n "${SUPERVISOR_TOKEN:-}" ]]; then
  HOST_IP="$(
    python3 - <<'PY'
import json, os, urllib.request
token = (os.environ.get("SUPERVISOR_TOKEN") or "").strip()
if not token:
    raise SystemExit(0)

def host_from(raw):
    if raw is None:
        return None
    if isinstance(raw, (list, tuple)):
        for item in raw:
            got = host_from(item)
            if got:
                return got
        return None
    text = str(raw).strip().split("/", 1)[0].strip()
    parts = text.split(".")
    if len(parts) != 4:
        return None
    try:
        nums = [int(p) for p in parts]
    except ValueError:
        return None
    if nums[0] == 127 or (nums[0] == 169 and nums[1] == 254):
        return None
    if nums[0] == 172 and nums[1] in (17, 30):
        return None
    if not all(0 <= n <= 255 for n in nums):
        return None
    return text

def pick_iface(iface):
    if not isinstance(iface, dict):
        return None
    ipv4 = iface.get("ipv4")
    if not isinstance(ipv4, dict):
        return None
    for key in ("address", "ip_address", "addresses"):
        got = host_from(ipv4.get(key))
        if got:
            return got
    return None

headers = {"Authorization": f"Bearer {token}"}
for url in (
    "http://supervisor/network/info",
    "http://supervisor/network/interface/default/info",
):
    try:
        req = urllib.request.Request(url, headers=headers, method="GET")
        with urllib.request.urlopen(req, timeout=2.5) as resp:
            payload = json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception:
        continue
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict):
        data = payload if isinstance(payload, dict) else {}
    if "ipv4" in data and "interfaces" not in data:
        ip = pick_iface(data)
        if ip:
            print(ip)
            raise SystemExit(0)
    for iface in data.get("interfaces") or []:
        if isinstance(iface, dict) and iface.get("primary"):
            ip = pick_iface(iface)
            if ip:
                print(ip)
                raise SystemExit(0)
    for iface in data.get("interfaces") or []:
        ip = pick_iface(iface)
        if ip:
            print(ip)
            raise SystemExit(0)
PY
  )" || true
  if [[ -n "${HOST_IP}" ]]; then
    export EDGE_REPORTED_HOST="${HOST_IP}"
    bashio::log.info "Resolved HAOS LAN IP via Supervisor: ${HOST_IP}"
  else
    bashio::log.warning "Could not resolve HAOS LAN IP via Supervisor — set reported_host in add-on options if Open Edge Command fails."
  fi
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

# Ship CAP Access into HA custom_components (HAOS map: homeassistant_config).
if [[ -f /opt/install_cap_access.py ]]; then
  python3 /opt/install_cap_access.py || bashio::log.warning "CAP Access install helper exited non-zero"
else
  bashio::log.warning "CAP Access installer missing (/opt/install_cap_access.py)"
fi

cd /app
exec python3 -m edge.agent \
  --api-base "${CAP_API_BASE}" \
  --host "${EDGE_LISTEN_HOST}" \
  --port "${EDGE_LISTEN_PORT}" \
  --hardware-id "${HARDWARE_ID}" \
  "${EXTRA_ARGS[@]}"
