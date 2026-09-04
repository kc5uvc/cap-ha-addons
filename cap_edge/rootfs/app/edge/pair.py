"""Pairing / status helpers for HAOS Ingress and /support/pair."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Optional

from edge.ha.config import load_ha_config


def _token_hint(token: Optional[str]) -> str:
    tok = (token or "").strip()
    if not tok:
        return ""
    if len(tok) <= 10:
        return "••••"
    return f"{tok[:4]}…{tok[-4:]}"


def _cap_access_install_status(data_dir) -> Dict[str, Any]:
    """Status written by add-on /opt/install_cap_access.py (HAOS only)."""
    try:
        path = Path(data_dir) / "cap_access_install.json"
        if not path.is_file():
            return {
                "ok": False,
                "installed": False,
                "available": False,
                "message": "CAP Access install status not available (Pi/Docker Edge does not auto-install).",
            }
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return {"ok": False, "installed": False, "available": False, "error": "bad_status"}
        data.setdefault("available", True)
        return data
    except Exception as exc:
        return {
            "ok": False,
            "installed": False,
            "available": False,
            "error": "status_read_failed",
            "message": str(exc),
        }


def build_pair_status(
    *,
    state,
    agent_version: str,
    hardware_id: str,
    listen_port: int,
    reveal_token: bool,
) -> Dict[str, Any]:
    """Public pairing payload. Full edge_token only when reveal_token is True."""
    status = str(state.get("phone_home_status") or "unknown")
    claim = state.get("claim_code")
    if claim is not None:
        claim = str(claim).strip() or None
    token = (state.get("edge_token") or "").strip() or None
    site_id = state.get("site_id")
    customer_id = state.get("customer_id")
    cfg = load_ha_config(state.data_dir)
    out: Dict[str, Any] = {
        "ok": True,
        "service": "cap-edge",
        "agent_version": agent_version,
        "hardware_id": hardware_id,
        "status": status,
        "claim_code": claim if status == "unclaimed" else None,
        "site_id": site_id,
        "customer_id": customer_id,
        "edge_device_id": state.get("edge_device_id"),
        "edge_token_set": bool(token),
        "edge_token_hint": _token_hint(token),
        "ha_bridge": {
            "enabled": bool(cfg.enabled),
            "ready_for_api": cfg.ready_for_api(),
            "ready_for_events": cfg.ready_for_events(),
            "base_url": (cfg.base_url or "").rstrip("/") or None,
        },
        "cap_access": _cap_access_install_status(state.data_dir),
        "edge_url_hints": [
            "http://cap-edge:8080",
            f"http://127.0.0.1:{int(listen_port)}",
            f"http://homeassistant.local:{int(listen_port)}",
        ],
        "listen_port": int(listen_port),
        "token_revealed": bool(reveal_token and token),
    }
    if reveal_token and token:
        out["edge_token"] = token
    return out


def request_may_reveal_token(
    headers,
    *,
    require_token_fn=None,
) -> bool:
    """
    Reveal edge_token when:
    - Supervisor Ingress (X-Hass-Source), or
    - Valid Edge Bearer token (machine).
    Claim code stays available without this.
    """
    try:
        src = (headers.get("X-Hass-Source") or headers.get("x-hass-source") or "").strip()
    except Exception:
        src = ""
    if src:
        return True
    auth = None
    try:
        auth = headers.get("Authorization") or headers.get("authorization")
    except Exception:
        auth = None
    if require_token_fn and require_token_fn(auth):
        return True
    return False
