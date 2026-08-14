"""Open/close HA cover entities mapped from CAP doors (bay / garage)."""
from __future__ import annotations

from typing import Any, Dict, Optional, Tuple

from edge.ha.client import HaClient
from edge.ha.config import load_ha_config


def cover_entity_for_door(replica_conn, door_id: str) -> str:
    try:
        row = replica_conn.execute(
            "SELECT ha_cover_entity_id FROM doors WHERE door_id = ?",
            (str(door_id),),
        ).fetchone()
    except Exception:
        return ""
    if not row:
        return ""
    try:
        raw = row["ha_cover_entity_id"]
    except (KeyError, IndexError, TypeError):
        raw = None
    return str(raw or "").strip()


def _normalize_entity(entity: str) -> str:
    entity = (entity or "").strip()
    if not entity or "." not in entity:
        return ""
    domain, _name = entity.split(".", 1)
    if domain != "cover":
        return ""
    return entity


def _call_cover_service(
    data_dir,
    replica_conn,
    door_id: str,
    service: str,
    *,
    log=print,
) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
    entity = _normalize_entity(cover_entity_for_door(replica_conn, door_id))
    if not entity:
        return False, "no_cover", None

    cfg = load_ha_config(data_dir)
    if not cfg.ready_for_api():
        try:
            log(f"[ha] cover {service} skipped door={door_id} — HA bridge not ready")
        except Exception:
            pass
        return False, "ha_not_ready", None

    client = HaClient(cfg)
    body, status = client.call_service(
        "cover",
        service,
        {"entity_id": entity},
    )
    if status < 200 or status >= 300:
        try:
            log(
                f"[ha] cover.{service} failed door={door_id} entity={entity} "
                f"status={status} err={body.get('error') or body}"
            )
        except Exception:
            pass
        return False, f"http_{status}", body if isinstance(body, dict) else None

    try:
        from edge.ha.state_cache import invalidate

        invalidate("covers")
    except Exception:
        pass
    try:
        log(f"[ha] cover.{service} ok door={door_id} entity={entity}")
    except Exception:
        pass
    return True, entity, body if isinstance(body, dict) else {}


def open_ha_cover(
    data_dir,
    replica_conn,
    door_id: str,
    *,
    log=print,
) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
    """
    If this door maps to an HA cover, call cover.open_cover.
    Returns (acted, detail, ha_response_or_none).
    acted=False with detail 'no_cover' means caller should use ESP32 pulse path.
    """
    return _call_cover_service(
        data_dir, replica_conn, door_id, "open_cover", log=log
    )


def close_ha_cover(
    data_dir,
    replica_conn,
    door_id: str,
    *,
    log=print,
) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
    """If this door maps to an HA cover, call cover.close_cover."""
    return _call_cover_service(
        data_dir, replica_conn, door_id, "close_cover", log=log
    )


def fetch_cover_states(data_dir) -> Tuple[Dict[str, str], bool]:
    """
    Map entity_id -> HA state (open/closed/opening/closing/...).
    Second value is True when HA API responded successfully.
    """
    if data_dir is None:
        return {}, False

    def _fetch() -> Tuple[Dict[str, str], bool]:
        cfg = load_ha_config(data_dir)
        if not cfg.ready_for_api():
            return {}, False
        client = HaClient(cfg)
        covers, status = client.list_cover_entities()
        if status < 200 or status >= 300:
            return {}, False
        out: Dict[str, str] = {}
        for c in covers:
            eid = str((c or {}).get("entity_id") or "").strip()
            st = str((c or {}).get("state") or "").strip().lower()
            if eid:
                out[eid] = st or "unknown"
        return out, True

    from edge.ha.state_cache import get_or_fetch

    return get_or_fetch(("covers", str(data_dir)), _fetch)


def cover_snapshot_for_door(
    data_dir,
    replica_conn,
    door_id: str,
    *,
    states_cache: Optional[Dict[str, str]] = None,
    ha_reachable: Optional[bool] = None,
) -> Dict[str, Any]:
    """HA cover presentation fields for Command / status APIs."""
    entity = _normalize_entity(cover_entity_for_door(replica_conn, door_id))
    if not entity:
        return {
            "ha_cover_entity_id": None,
            "ha_cover_state": None,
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
        "ha_cover_entity_id": entity,
        "ha_cover_state": state,
        "ha_online": bool(reachable) and not unavailable,
        "ha_reachable": bool(reachable),
    }


def apply_cover_status_overlay(st: Optional[Dict[str, Any]], snap: Dict[str, Any]) -> Dict[str, Any]:
    """Merge HA cover snapshot into a runtime status dict for Command UI."""
    out = dict(st or {})
    state = (snap.get("ha_cover_state") or "").lower()
    out["is_cover"] = True
    out["virtual"] = False
    out["door_forced"] = False
    out["door_stuck"] = False
    out["ha_cover_entity_id"] = snap.get("ha_cover_entity_id")
    out["ha_cover_state"] = snap.get("ha_cover_state")
    out["online"] = bool(snap.get("ha_online"))
    if state in ("open", "opening"):
        out["contact_open"] = True
    elif state in ("closed", "closing"):
        out["contact_open"] = False
    # Momentary strike unlock semantics do not apply to bay covers.
    out["held_unlocked"] = False
    out["momentary_unlock"] = False
    out["unlocked"] = state in ("open", "opening")
    out["unlock_until"] = None
    return out
