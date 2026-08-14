"""HA binary_sensor / door contact entities mapped to CAP doors (open vs closed)."""
from __future__ import annotations

from typing import Any, Dict, Optional, Tuple

from edge.ha.client import HaClient
from edge.ha.config import load_ha_config

# Prefer these device_class values when listing sensors for the door picker.
_DOORISH_CLASSES = frozenset(
    {"door", "opening", "window", "garage_door", "safety"}
)


def contact_entity_for_door(replica_conn, door_id: str) -> str:
    try:
        row = replica_conn.execute(
            "SELECT ha_contact_entity_id FROM doors WHERE door_id = ?",
            (str(door_id),),
        ).fetchone()
    except Exception:
        return ""
    if not row:
        return ""
    try:
        raw = row["ha_contact_entity_id"]
    except (KeyError, IndexError, TypeError):
        raw = None
    return str(raw or "").strip()


def _normalize_entity(entity: str) -> str:
    entity = (entity or "").strip()
    if not entity or "." not in entity:
        return ""
    domain, _name = entity.split(".", 1)
    if domain not in ("binary_sensor", "sensor"):
        return ""
    return entity


def fetch_contact_states(data_dir) -> Tuple[Dict[str, str], bool]:
    """Map entity_id -> HA state. Second value True when HA API succeeded."""
    if data_dir is None:
        return {}, False

    def _fetch() -> Tuple[Dict[str, str], bool]:
        cfg = load_ha_config(data_dir)
        if not cfg.ready_for_api():
            return {}, False
        client = HaClient(cfg)
        sensors, status = client.list_contact_entities()
        if status < 200 or status >= 300:
            return {}, False
        out: Dict[str, str] = {}
        for row in sensors:
            eid = str((row or {}).get("entity_id") or "").strip()
            st = str((row or {}).get("state") or "").strip().lower()
            if eid:
                out[eid] = st or "unknown"
        return out, True

    from edge.ha.state_cache import get_or_fetch

    return get_or_fetch(("contacts", str(data_dir)), _fetch)


def contact_snapshot_for_door(
    data_dir,
    replica_conn,
    door_id: str,
    *,
    states_cache: Optional[Dict[str, str]] = None,
    ha_reachable: Optional[bool] = None,
) -> Dict[str, Any]:
    entity = _normalize_entity(contact_entity_for_door(replica_conn, door_id))
    if not entity:
        return {
            "ha_contact_entity_id": None,
            "ha_contact_state": None,
            "ha_online": False,
            "ha_reachable": False,
        }

    reachable = ha_reachable
    state = None
    if states_cache is not None:
        state = states_cache.get(entity)
        if reachable is None:
            reachable = True
    elif data_dir is not None:
        cfg = load_ha_config(data_dir)
        if cfg.ready_for_api():
            client = HaClient(cfg)
            body, status = client.get_state(entity)
            reachable = 200 <= status < 300
            if reachable and isinstance(body, dict):
                state = str(body.get("state") or "").strip().lower() or "unknown"
        else:
            reachable = False

    state = (state or "").strip().lower() or None
    unavailable = state in (None, "unavailable", "unknown", "")
    return {
        "ha_contact_entity_id": entity,
        "ha_contact_state": state,
        "ha_online": bool(reachable) and not unavailable,
        "ha_reachable": bool(reachable),
    }


def contact_state_is_open(state: Optional[str]) -> Optional[bool]:
    """Return True/False/None for open/closed/unknown."""
    s = (state or "").strip().lower()
    if s in ("on", "open", "opened", "true", "1"):
        return True
    if s in ("off", "closed", "false", "0"):
        return False
    return None


def apply_contact_status_overlay(
    st: Optional[Dict[str, Any]], snap: Dict[str, Any]
) -> Dict[str, Any]:
    """Merge HA contact into runtime status (sets contact_open when known)."""
    out = dict(st or {})
    if not snap.get("ha_contact_entity_id"):
        return out
    state = snap.get("ha_contact_state")
    out["ha_contact_entity_id"] = snap.get("ha_contact_entity_id")
    out["ha_contact_state"] = state
    opened = contact_state_is_open(state)
    if opened is not None:
        out["contact_open"] = opened
    # Contact reachability does not alone define door online for ESP32,
    # but for HA-only doors it can reinforce online when lock/cover already set it.
    if snap.get("ha_online") and out.get("online") is False and (
        out.get("is_lock") or out.get("is_cover")
    ):
        out["online"] = True
    return out
