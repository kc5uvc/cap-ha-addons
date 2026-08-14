"""Unlock/lock HA lock entities mapped from CAP doors (Z-Wave / Zigbee)."""
from __future__ import annotations

import threading
from typing import Any, Callable, Dict, Optional, Tuple

from edge.ha.client import HaClient
from edge.ha.config import load_ha_config

# HA REST awaits Z-Wave ACK; keep Command snappy and finish in the background.
_LOCK_SERVICE_TIMEOUT_S = 45.0
_LOCK_PROBE_TIMEOUT_S = 2.5


def lock_entity_for_door(replica_conn, door_id: str) -> str:
    try:
        row = replica_conn.execute(
            "SELECT ha_lock_entity_id FROM doors WHERE door_id = ?",
            (str(door_id),),
        ).fetchone()
    except Exception:
        return ""
    if not row:
        return ""
    try:
        raw = row["ha_lock_entity_id"]
    except (KeyError, IndexError, TypeError):
        raw = None
    return str(raw or "").strip()


def _normalize_entity(entity: str) -> str:
    entity = (entity or "").strip()
    if not entity or "." not in entity:
        return ""
    domain, _name = entity.split(".", 1)
    if domain != "lock":
        return ""
    return entity


def _looks_like_cap_access_proxy(attrs: Any) -> bool:
    """
    CAP Access CapDoorLock exposes door_id (and preferably cap_access=True).
    HA omits attributes whose value is None, so do not require held_unlocked.
    """
    if not isinstance(attrs, dict):
        return False
    if attrs.get("cap_access") is True:
        return True
    return bool(attrs.get("door_id"))


def _call_lock_service(
    data_dir,
    replica_conn,
    door_id: str,
    service: str,
    *,
    log=print,
    timeout: float = _LOCK_SERVICE_TIMEOUT_S,
) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
    entity = _normalize_entity(lock_entity_for_door(replica_conn, door_id))
    if not entity:
        return False, "no_lock", None
    # CapDoorLock naming — refuse without waiting on HA.
    if entity.startswith("lock.cap_"):
        return False, "cap_access_proxy_lock", None

    cfg = load_ha_config(data_dir)
    if not cfg.ready_for_api():
        try:
            log(f"[ha] lock {service} skipped door={door_id} — HA bridge not ready")
        except Exception:
            pass
        return False, "ha_not_ready", None

    probe = HaClient(cfg, timeout=_LOCK_PROBE_TIMEOUT_S)
    try:
        st_body, st_status = probe.get_state(entity)
        if 200 <= st_status < 300 and isinstance(st_body, dict):
            if _looks_like_cap_access_proxy(st_body.get("attributes")):
                try:
                    log(
                        f"[ha] lock.{service} refused door={door_id} entity={entity} — "
                        "mapped to CAP Access proxy lock (remap to Z-Wave/Zigbee entity)"
                    )
                except Exception:
                    pass
                return False, "cap_access_proxy_lock", None
    except Exception:
        pass

    client = HaClient(cfg, timeout=float(timeout))
    body, status = client.call_service(
        "lock",
        service,
        {"entity_id": entity},
    )
    if status < 200 or status >= 300:
        try:
            log(
                f"[ha] lock.{service} failed door={door_id} entity={entity} "
                f"status={status} err={body.get('error') or body}"
            )
        except Exception:
            pass
        return False, f"http_{status}", body if isinstance(body, dict) else None

    try:
        from edge.ha.state_cache import invalidate

        invalidate("locks")
    except Exception:
        pass
    try:
        log(f"[ha] lock.{service} ok door={door_id} entity={entity}")
    except Exception:
        pass
    return True, entity, body if isinstance(body, dict) else {}


def queue_lock_service(
    data_dir,
    replica_conn,
    door_id: str,
    service: str,
    *,
    log=print,
    on_done: Optional[Callable[[bool, str, Optional[Dict[str, Any]]], None]] = None,
) -> Tuple[bool, str]:
    """
    Start HA lock.lock / lock.unlock in a daemon thread.

    Returns (accepted, detail). accepted=True means the call was queued (not that
    Z-Wave finished). Callers should paint optimistic locking/unlocking UI.
    """
    entity = _normalize_entity(lock_entity_for_door(replica_conn, door_id))
    if not entity:
        return False, "no_lock"
    if entity.startswith("lock.cap_"):
        return False, "cap_access_proxy_lock"

    cfg = load_ha_config(data_dir)
    if not cfg.ready_for_api():
        return False, "ha_not_ready"

    def _run() -> None:
        acted, detail, body = _call_lock_service(
            data_dir,
            replica_conn,
            door_id,
            service,
            log=log,
            timeout=_LOCK_SERVICE_TIMEOUT_S,
        )
        if on_done is not None:
            try:
                on_done(acted, detail, body)
            except Exception as e:
                try:
                    log(f"[ha] lock.{service} on_done error door={door_id}: {e}")
                except Exception:
                    pass

    threading.Thread(
        target=_run,
        name=f"ha-lock-{service}-{door_id}",
        daemon=True,
    ).start()
    return True, entity


def unlock_ha_lock(
    data_dir,
    replica_conn,
    door_id: str,
    *,
    log=print,
) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
    """
    If this door maps to an HA lock, call lock.unlock.
    Returns (acted, detail, ha_response_or_none).
    acted=False with detail 'no_lock' means caller may use another path.
    """
    return _call_lock_service(
        data_dir, replica_conn, door_id, "unlock", log=log
    )


def lock_ha_lock(
    data_dir,
    replica_conn,
    door_id: str,
    *,
    log=print,
) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
    """If this door maps to an HA lock, call lock.lock."""
    return _call_lock_service(
        data_dir, replica_conn, door_id, "lock", log=log
    )


def fetch_lock_states(data_dir) -> Tuple[Dict[str, str], bool]:
    """Map entity_id -> HA state. Second value True when HA API succeeded."""
    if data_dir is None:
        return {}, False

    def _fetch() -> Tuple[Dict[str, str], bool]:
        cfg = load_ha_config(data_dir)
        if not cfg.ready_for_api():
            return {}, False
        # Status only — never open entity-registry WebSocket here.
        client = HaClient(cfg, timeout=5.0)
        out, status = client.list_domain_state_map("lock")
        if status < 200 or status >= 300:
            return {}, False
        return out, True

    from edge.ha.state_cache import get_or_fetch

    return get_or_fetch(("locks", str(data_dir)), _fetch)


def lock_snapshot_for_door(
    data_dir,
    replica_conn,
    door_id: str,
    *,
    states_cache: Optional[Dict[str, str]] = None,
    ha_reachable: Optional[bool] = None,
    battery_entity_id: Optional[str] = None,
    battery_pct: Optional[float] = None,
) -> Dict[str, Any]:
    """HA lock presentation fields for Command / status APIs."""
    entity = _normalize_entity(lock_entity_for_door(replica_conn, door_id))
    if not entity:
        return {
            "ha_lock_entity_id": None,
            "ha_lock_state": None,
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
    online = bool(reachable) and not unavailable
    battery_pct_ok = False
    try:
        if battery_pct is not None and float(battery_pct) == float(battery_pct):
            battery_pct_ok = True
    except (TypeError, ValueError):
        battery_pct_ok = False

    # Native lock still disabled / missing from state after CAP 0.5.0: fall back
    # to sibling battery (entity state or already-polled %) so Command is not offline.
    if (not online) and reachable:
        if battery_pct_ok:
            online = True
        elif data_dir is not None:
            bat = (battery_entity_id or "").strip()
            if bat:
                try:
                    cfg = load_ha_config(data_dir)
                    if cfg.ready_for_api():
                        client = HaClient(cfg, timeout=_LOCK_PROBE_TIMEOUT_S)
                        body, status = client.get_state(bat)
                        if 200 <= status < 300 and isinstance(body, dict):
                            bat_state = (
                                str(body.get("state") or "").strip().lower()
                            )
                            if bat_state not in ("", "unavailable", "unknown"):
                                online = True
                except Exception:
                    pass

    return {
        "ha_lock_entity_id": entity,
        "ha_lock_state": state,
        "ha_online": online,
        "ha_reachable": bool(reachable),
    }


# Consecutive bad HA polls before Command shows HA offline (avoids 1–2s flicker).
HA_LOCK_OFFLINE_AFTER_MISSES = 3


def stabilize_lock_snapshot(
    runtime,
    door_id: str,
    snap: Dict[str, Any],
    *,
    offline_after_misses: int = HA_LOCK_OFFLINE_AFTER_MISSES,
) -> Dict[str, Any]:
    """Apply miss-streak debounce; keep last good lock state during grace."""
    out = dict(snap or {})
    if runtime is None:
        return out
    try:
        adj = runtime.note_ha_lock_poll(
            door_id,
            online=bool(out.get("ha_online")),
            state=out.get("ha_lock_state"),
            offline_after_misses=offline_after_misses,
        )
    except Exception:
        return out
    out["ha_online"] = bool(adj.get("online"))
    if adj.get("state") is not None:
        out["ha_lock_state"] = adj.get("state")
    out["ha_lock_miss_streak"] = int(adj.get("miss_streak") or 0)
    out["ha_lock_online_held"] = bool(adj.get("held"))
    if adj.get("last_ok_at") is not None:
        out["ha_lock_last_ok_at"] = adj.get("last_ok_at")
    return out


def apply_lock_status_overlay(st: Optional[Dict[str, Any]], snap: Dict[str, Any]) -> Dict[str, Any]:
    """Merge HA lock snapshot into a runtime status dict for Command UI."""
    out = dict(st or {})
    state = (snap.get("ha_lock_state") or "").lower()
    out["is_lock"] = True
    out["virtual"] = False
    out["door_forced"] = False
    out["door_stuck"] = False
    out["ha_lock_entity_id"] = snap.get("ha_lock_entity_id")
    out["ha_lock_state"] = snap.get("ha_lock_state")
    out["online"] = bool(snap.get("ha_online"))
    if snap.get("ha_lock_miss_streak") is not None:
        out["ha_lock_miss_streak"] = snap.get("ha_lock_miss_streak")
    if snap.get("ha_lock_online_held") is not None:
        out["ha_lock_online_held"] = snap.get("ha_lock_online_held")
    if snap.get("ha_lock_last_ok_at") is not None:
        out["ha_lock_last_ok_at"] = snap.get("ha_lock_last_ok_at")
    # Treat unlocked as "open" for glyph/contact-style UI.
    if state in ("unlocked", "unlocking", "open"):
        out["contact_open"] = True
        out["unlocked"] = True
    elif state in ("locked", "locking"):
        out["contact_open"] = False
        out["unlocked"] = False
    out["held_unlocked"] = False
    out["momentary_unlock"] = False
    out["unlock_until"] = None
    return out
