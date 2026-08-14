"""Persist HA bridge settings under edge/data/ha.json (mode 600)."""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List

DEFAULT_EVENT_ON = ("granted", "denied", "remote_open", "door_forced", "door_stuck")
DEFAULT_NOTIFY_ON = ("granted", "denied", "remote_open", "door_forced", "door_stuck")
HA_EVENT_TYPE = "cap_access"
# Integration listens for this to refresh contact/lock sensors without waiting on poll.
HA_STATUS_EVENT_TYPE = "cap_door_status"


@dataclass
class HaConfig:
    enabled: bool = False
    base_url: str = ""
    token: str = ""
    # Primary: fire HA events for user automations (YAML / YAML Builder later).
    emit_events: bool = True
    event_type: str = HA_EVENT_TYPE
    event_on: List[str] = field(default_factory=lambda: list(DEFAULT_EVENT_ON))
    # Optional secondary: direct notify.* (site-default phone).
    notify_service: str = ""  # e.g. notify.mobile_app_iphone
    notify_on: List[str] = field(default_factory=lambda: list(DEFAULT_NOTIFY_ON))
    verify_tls: bool = True

    def ready_for_events(self) -> bool:
        return bool(
            self.enabled
            and self.emit_events
            and (self.base_url or "").strip()
            and (self.token or "").strip()
        )

    def ready_for_api(self) -> bool:
        """HA REST usable (covers, ping) — needs URL + token; emit_events optional."""
        return bool(
            self.enabled
            and (self.base_url or "").strip()
            and (self.token or "").strip()
        )

    def ready_for_notify(self) -> bool:
        return bool(
            self.enabled
            and (self.base_url or "").strip()
            and (self.token or "").strip()
            and (self.notify_service or "").strip()
        )

    def public_dict(self) -> Dict[str, Any]:
        """Safe for GET /api/ha/config (token masked)."""
        tok = (self.token or "").strip()
        masked = ""
        if tok:
            masked = (tok[:4] + "…" + tok[-4:]) if len(tok) > 10 else "••••"
        return {
            "enabled": bool(self.enabled),
            "base_url": (self.base_url or "").rstrip("/"),
            "token_set": bool(tok),
            "token_hint": masked,
            "emit_events": bool(self.emit_events),
            "event_type": (self.event_type or HA_EVENT_TYPE).strip() or HA_EVENT_TYPE,
            "event_on": list(self.event_on or DEFAULT_EVENT_ON),
            "notify_service": (self.notify_service or "").strip(),
            "notify_on": list(self.notify_on or DEFAULT_NOTIFY_ON),
            "verify_tls": bool(self.verify_tls),
            "ready_for_events": self.ready_for_events(),
            "ready_for_notify": self.ready_for_notify(),
        }


def ha_config_path(data_dir: Path) -> Path:
    return Path(data_dir) / "ha.json"


def _str_list(raw: Any, default: List[str]) -> List[str]:
    if not isinstance(raw, list) or not raw:
        return list(default)
    out = [str(x).strip().lower() for x in raw if str(x).strip()]
    return out or list(default)


def load_ha_config(data_dir: Path) -> HaConfig:
    path = ha_config_path(data_dir)
    if not path.is_file():
        return HaConfig()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return HaConfig()
    if not isinstance(raw, dict):
        return HaConfig()
    event_on = _str_list(raw.get("event_on"), list(DEFAULT_EVENT_ON))
    # Older ha.json only had notify_on — reuse for events when event_on absent.
    if "event_on" not in raw and isinstance(raw.get("notify_on"), list):
        event_on = _str_list(raw.get("notify_on"), list(DEFAULT_EVENT_ON))
    notify_on = _str_list(raw.get("notify_on"), list(DEFAULT_NOTIFY_ON))
    emit_events = raw.get("emit_events")
    if emit_events is None:
        emit_events = True
    return HaConfig(
        enabled=bool(raw.get("enabled")),
        base_url=str(raw.get("base_url") or "").strip().rstrip("/"),
        token=str(raw.get("token") or "").strip(),
        emit_events=bool(emit_events),
        event_type=str(raw.get("event_type") or HA_EVENT_TYPE).strip() or HA_EVENT_TYPE,
        event_on=event_on,
        notify_service=str(raw.get("notify_service") or "").strip(),
        notify_on=notify_on,
        verify_tls=bool(raw.get("verify_tls", True)),
    )


def save_ha_config(data_dir: Path, cfg: HaConfig) -> HaConfig:
    path = ha_config_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = asdict(cfg)
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return cfg


def merge_ha_config(data_dir: Path, patch: Dict[str, Any]) -> HaConfig:
    """Apply a partial update; omit token key to leave existing token unchanged."""
    cfg = load_ha_config(data_dir)
    if "enabled" in patch:
        cfg.enabled = bool(patch.get("enabled"))
    if "base_url" in patch:
        cfg.base_url = str(patch.get("base_url") or "").strip().rstrip("/")
    if "token" in patch:
        tok = patch.get("token")
        if tok is None or tok == "":
            pass  # leave existing unless explicitly clearing via token_clear
        else:
            cfg.token = str(tok).strip()
    if patch.get("token_clear"):
        cfg.token = ""
    if "emit_events" in patch:
        cfg.emit_events = bool(patch.get("emit_events"))
    if "event_type" in patch:
        cfg.event_type = (
            str(patch.get("event_type") or HA_EVENT_TYPE).strip() or HA_EVENT_TYPE
        )
    if "event_on" in patch:
        cfg.event_on = _str_list(patch.get("event_on"), list(DEFAULT_EVENT_ON))
    if "notify_service" in patch:
        cfg.notify_service = str(patch.get("notify_service") or "").strip()
    if "notify_on" in patch:
        cfg.notify_on = _str_list(patch.get("notify_on"), list(DEFAULT_NOTIFY_ON))
    if "verify_tls" in patch:
        cfg.verify_tls = bool(patch.get("verify_tls"))
    return save_ha_config(data_dir, cfg)
