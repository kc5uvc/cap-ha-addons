"""Home Assistant entity registry via WebSocket (platform / integration)."""
from __future__ import annotations

import json
import ssl
import time
from typing import Any, Dict, Optional
from urllib.parse import urlparse

from edge.ha.config import HaConfig

# Integrations whose entities must never appear in Configure Door HA pickers.
BLOCKED_PICKER_PLATFORMS = frozenset({"cap_access"})


def _ws_url(base_url: str) -> str:
    base = (base_url or "").rstrip("/")
    if base.startswith("https://"):
        return "wss://" + base[len("https://") :] + "/api/websocket"
    if base.startswith("http://"):
        return "ws://" + base[len("http://") :] + "/api/websocket"
    parsed = urlparse(base if "://" in base else f"http://{base}")
    scheme = "wss" if parsed.scheme == "https" else "ws"
    netloc = parsed.netloc or parsed.path
    return f"{scheme}://{netloc}/api/websocket"


def fetch_entity_platforms(cfg: HaConfig, *, timeout: float = 8.0) -> Dict[str, str]:
    """
    Return entity_id → platform (integration domain) via
    config/entity_registry/list. Empty dict on failure / missing dependency.
    """
    token = (cfg.token or "").strip()
    if not token or not (cfg.base_url or "").strip():
        return {}
    try:
        from websocket import WebSocketTimeoutException, create_connection
    except ImportError:
        return {}

    url = _ws_url(cfg.base_url)
    sslopt: Optional[Dict[str, Any]] = None
    if url.startswith("wss://") and not cfg.verify_tls:
        sslopt = {"cert_reqs": ssl.CERT_NONE, "check_hostname": False}

    ws = None
    try:
        ws = create_connection(url, timeout=timeout, sslopt=sslopt)
        hello = json.loads(ws.recv())
        if hello.get("type") != "auth_required":
            return {}
        ws.send(json.dumps({"type": "auth", "access_token": token}))
        auth = json.loads(ws.recv())
        if auth.get("type") != "auth_ok":
            return {}
        ws.send(json.dumps({"id": 1, "type": "config/entity_registry/list"}))
        deadline = time.monotonic() + float(timeout)
        while time.monotonic() < deadline:
            try:
                raw = ws.recv()
            except WebSocketTimeoutException:
                break
            if not raw:
                break
            try:
                msg = json.loads(raw)
            except Exception:
                continue
            if msg.get("id") != 1:
                continue
            if not msg.get("success"):
                return {}
            out: Dict[str, str] = {}
            for row in msg.get("result") or []:
                if not isinstance(row, dict):
                    continue
                eid = str(row.get("entity_id") or "").strip()
                plat = str(row.get("platform") or "").strip()
                if eid and plat:
                    out[eid] = plat
            return out
        return {}
    except Exception:
        return {}
    finally:
        if ws is not None:
            try:
                ws.close()
            except Exception:
                pass


def platform_blocked_for_picker(platform: str) -> bool:
    return (platform or "").strip().lower() in BLOCKED_PICKER_PLATFORMS
