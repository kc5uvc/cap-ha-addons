"""Z-Wave JS usercode reconcile: desired in-window PINs ↔ lock slots.

Fresh codes only (pin_wrapped from cloud). Never logs plaintext PINs.
Skips slot 1 (master) unless CAP later adds an explicit opt-in.
"""
from __future__ import annotations

import hashlib
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

ROOT = Path(__file__).resolve().parent.parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from access_evaluate import (  # noqa: E402
    SqliteParamCursor,
    evaluate_door_access,
    normalize_site_timezone,
)
from credential_crypto import pin_code_fingerprint, unwrap_pin  # noqa: E402

from edge.ha.client import HaClient
from edge.ha.config import load_ha_config
from edge.ha.locks import lock_entity_for_door

# Slot 1 reserved for lock master / installer codes on most Z-Wave locks.
_FIRST_USER_SLOT = 2
_MAX_SLOT = 50


def _code_fp_from_pin(pin: str) -> str:
    return pin_code_fingerprint(pin)


def _list_lock_doors(conn) -> List[Dict[str, Any]]:
    try:
        rows = conn.execute(
            """
            SELECT door_id, name, door_type, ha_lock_entity_id, is_active, status_flag, site_id
            FROM doors
            WHERE (status_flag IS NULL OR status_flag != 'deleted')
              AND COALESCE(is_active, 1) = 1
            """
        ).fetchall()
    except Exception:
        return []
    out = []
    for r in rows:
        dtype = str(r["door_type"] or "").upper()
        lock = ""
        try:
            lock = str(r["ha_lock_entity_id"] or "").strip()
        except (KeyError, IndexError, TypeError):
            lock = ""
        if not lock:
            lock = lock_entity_for_door(conn, r["door_id"])
        if dtype in ("ZWAVE", "ZIGBEE") or lock.lower().startswith("lock."):
            out.append(
                {
                    "door_id": str(r["door_id"]),
                    "name": r["name"],
                    "door_type": dtype,
                    "ha_lock_entity_id": lock,
                    "site_id": r["site_id"],
                }
            )
    return out


def _site_tz(conn, site_id) -> str:
    try:
        row = conn.execute(
            "SELECT timezone FROM sites WHERE site_id = ?",
            (site_id,),
        ).fetchone()
        if row:
            return normalize_site_timezone(row["timezone"])
    except Exception:
        pass
    return normalize_site_timezone(None)


def _desired_pin_users(
    conn, door_id: str, site_tz: str, pepper: bytes
) -> Dict[int, Dict[str, Any]]:
    """user_id -> {cred_hash, pin, code_fp} for in-window PIN holders."""
    cur = SqliteParamCursor(conn)
    try:
        rows = conn.execute(
            """
            SELECT c.cred_hash, c.user_id, c.pin_wrapped, c.is_enabled, u.is_active, u.status_flag
            FROM credentials c
            JOIN users u ON u.user_id = c.user_id
            WHERE LOWER(COALESCE(c.cred_type, '')) = 'pin'
              AND COALESCE(c.is_enabled, 1) = 1
              AND COALESCE(u.is_active, 1) = 1
              AND (u.status_flag IS NULL OR u.status_flag != 'deleted')
              AND c.pin_wrapped IS NOT NULL
              AND TRIM(c.pin_wrapped) != ''
            """
        ).fetchall()
    except Exception:
        return {}

    desired: Dict[int, Dict[str, Any]] = {}
    for row in rows:
        uid = int(row["user_id"])
        granted, _reason, _trace = evaluate_door_access(
            cur, uid, door_id, site_timezone=site_tz
        )
        if not granted:
            continue
        wrapped = str(row["pin_wrapped"] or "")
        try:
            pin = unwrap_pin(wrapped, pepper=pepper)
        except Exception:
            continue
        desired[uid] = {
            "cred_hash": row["cred_hash"],
            "pin": pin,
            "code_fp": _code_fp_from_pin(pin),
        }
    return desired


def _load_slots(conn, door_id: str) -> Dict[int, Dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT user_id, slot, cred_hash, code_fp, last_sync_ok, last_error
        FROM door_lock_slots
        WHERE door_id = ?
        """,
        (door_id,),
    ).fetchall()
    out: Dict[int, Dict[str, Any]] = {}
    for r in rows:
        out[int(r["user_id"])] = {
            "slot": int(r["slot"]),
            "cred_hash": r["cred_hash"],
            "code_fp": r["code_fp"],
            "last_sync_ok": r["last_sync_ok"],
            "last_error": r["last_error"],
        }
    return out


def _used_slots(slots: Dict[int, Dict[str, Any]]) -> Set[int]:
    return {int(v["slot"]) for v in slots.values() if v.get("slot") is not None}


def _next_slot(used: Set[int]) -> Optional[int]:
    for s in range(_FIRST_USER_SLOT, _MAX_SLOT + 1):
        if s not in used:
            return s
    return None


def _upsert_slot(
    conn,
    *,
    door_id: str,
    user_id: int,
    slot: int,
    cred_hash: Optional[str],
    code_fp: Optional[str],
    ok: bool,
    error: Optional[str],
) -> None:
    conn.execute(
        """
        INSERT INTO door_lock_slots(
            door_id, user_id, slot, cred_hash, code_fp,
            last_sync_at, last_sync_ok, last_error
        ) VALUES (?,?,?,?,?,?,?,?)
        ON CONFLICT(door_id, user_id) DO UPDATE SET
            slot=excluded.slot,
            cred_hash=excluded.cred_hash,
            code_fp=excluded.code_fp,
            last_sync_at=excluded.last_sync_at,
            last_sync_ok=excluded.last_sync_ok,
            last_error=excluded.last_error
        """,
        (
            door_id,
            user_id,
            slot,
            cred_hash,
            code_fp,
            time.time(),
            1 if ok else 0,
            (error or "")[:200] or None,
        ),
    )
    conn.commit()


def _delete_slot(conn, door_id: str, user_id: int) -> None:
    conn.execute(
        "DELETE FROM door_lock_slots WHERE door_id = ? AND user_id = ?",
        (door_id, user_id),
    )
    conn.commit()


def door_usercode_sync_stale(conn, door_id: str) -> bool:
    try:
        row = conn.execute(
            """
            SELECT 1 AS bad FROM door_lock_slots
            WHERE door_id = ? AND COALESCE(last_sync_ok, 0) = 0
            LIMIT 1
            """,
            (str(door_id),),
        ).fetchone()
        return bool(row)
    except Exception:
        return False


def reconcile_door_usercodes(
    conn,
    data_dir,
    door: Dict[str, Any],
    pepper: bytes,
    *,
    client: Optional[HaClient] = None,
) -> Dict[str, Any]:
    """Reconcile one lock door. Returns summary counts (no secrets)."""
    door_id = str(door["door_id"])
    entity = (door.get("ha_lock_entity_id") or "").strip()
    summary = {
        "door_id": door_id,
        "set": 0,
        "cleared": 0,
        "unchanged": 0,
        "errors": 0,
        "skipped_no_slot": 0,
    }
    if not entity.lower().startswith("lock."):
        return summary

    cfg = load_ha_config(data_dir)
    if not cfg.ready_for_api():
        summary["errors"] += 1
        return summary
    ha = client or HaClient(cfg)
    site_tz = _site_tz(conn, door.get("site_id"))
    desired = _desired_pin_users(conn, door_id, site_tz, pepper)
    current = _load_slots(conn, door_id)
    used = _used_slots(current)

    # Clear users no longer desired
    for uid, row in list(current.items()):
        if uid in desired:
            continue
        slot = int(row["slot"])
        _body, status = ha.clear_lock_usercode(entity, slot)
        ok = 200 <= int(status or 0) < 300
        if ok:
            _delete_slot(conn, door_id, uid)
            used.discard(slot)
            summary["cleared"] += 1
        else:
            _upsert_slot(
                conn,
                door_id=door_id,
                user_id=uid,
                slot=slot,
                cred_hash=row.get("cred_hash"),
                code_fp=row.get("code_fp"),
                ok=False,
                error=f"clear HTTP {status}",
            )
            summary["errors"] += 1

    # Set / update desired
    for uid, want in desired.items():
        pin = want["pin"]
        fp = want["code_fp"]
        prev = current.get(uid)
        if prev and prev.get("code_fp") == fp and prev.get("last_sync_ok"):
            summary["unchanged"] += 1
            continue
        if prev and prev.get("slot") is not None:
            slot = int(prev["slot"])
        else:
            slot = _next_slot(used)
            if slot is None:
                summary["skipped_no_slot"] += 1
                summary["errors"] += 1
                continue
            used.add(slot)
        _body, status = ha.set_lock_usercode(entity, slot, pin)
        ok = 200 <= int(status or 0) < 300
        _upsert_slot(
            conn,
            door_id=door_id,
            user_id=uid,
            slot=slot,
            cred_hash=want.get("cred_hash"),
            code_fp=fp if ok else (prev or {}).get("code_fp"),
            ok=ok,
            error=None if ok else f"set HTTP {status}",
        )
        if ok:
            summary["set"] += 1
        else:
            summary["errors"] += 1
    return summary


def reconcile_all_lock_usercodes(
    conn, data_dir, pepper: Optional[bytes]
) -> List[Dict[str, Any]]:
    if not pepper:
        return []
    doors = _list_lock_doors(conn)
    if not doors:
        return []
    cfg = load_ha_config(data_dir)
    if not cfg.ready_for_api():
        return []
    client = HaClient(cfg)
    results = []
    for door in doors:
        try:
            results.append(
                reconcile_door_usercodes(
                    conn, data_dir, door, pepper, client=client
                )
            )
        except Exception as exc:
            results.append(
                {
                    "door_id": door.get("door_id"),
                    "errors": 1,
                    "error": str(exc)[:120],
                }
            )
    return results
