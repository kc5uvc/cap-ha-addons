"""Z-Wave JS usercode reconcile: desired in-window PINs ↔ lock slots.

Fresh codes only (pin_wrapped from cloud). Never logs plaintext PINs.
Skips slot 1 (master) unless CAP later adds an explicit opt-in.

HA REST awaits Z-Wave ACK — use a long client timeout so 3–10s sets succeed.
"""
from __future__ import annotations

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
_MAX_SLOT = 30  # Typical consumer Z-Wave locks; overflow surfaces as skipped_no_slot
_HA_USERCODE_TIMEOUT_S = 45.0


def load_edge_pepper(data_dir) -> Optional[bytes]:
    if data_dir is None:
        return None
    path = Path(data_dir) / "credential_pepper"
    try:
        raw = path.read_text(encoding="utf-8").strip()
    except Exception:
        return None
    return raw.encode("utf-8") if raw else None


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
    """user_id -> {cred_hash, pin, code_fp} for in-window PIN holders with wrap."""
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


def _count_missing_wrap(conn, door_id: str, site_tz: str) -> int:
    """In-window PIN users whose credential has no pin_wrapped (legacy / re-enter)."""
    cur = SqliteParamCursor(conn)
    try:
        rows = conn.execute(
            """
            SELECT c.user_id, c.pin_wrapped
            FROM credentials c
            JOIN users u ON u.user_id = c.user_id
            WHERE LOWER(COALESCE(c.cred_type, '')) = 'pin'
              AND COALESCE(c.is_enabled, 1) = 1
              AND COALESCE(u.is_active, 1) = 1
              AND (u.status_flag IS NULL OR u.status_flag != 'deleted')
            """
        ).fetchall()
    except Exception:
        return 0
    n = 0
    seen: Set[int] = set()
    for row in rows:
        uid = int(row["user_id"])
        if uid in seen:
            continue
        wrapped = str(row["pin_wrapped"] or "").strip()
        if wrapped:
            continue
        granted, _reason, _trace = evaluate_door_access(
            cur, uid, door_id, site_timezone=site_tz
        )
        if not granted:
            continue
        seen.add(uid)
        n += 1
    return n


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


def _ha_err_hint(body: Any, status: int, action: str) -> str:
    """Compact HA failure for last_error / Command (never includes PIN)."""
    msg = ""
    if isinstance(body, dict):
        msg = str(
            body.get("message")
            or body.get("error")
            or body.get("raw")
            or ""
        ).strip()
    hint = f"{action} HTTP {status}"
    if msg:
        hint = f"{hint}: {msg[:120]}"
    return hint[:200]


def door_usercode_sync_stale(conn, door_id: str, *, data_dir=None) -> bool:
    pepper = load_edge_pepper(data_dir) if data_dir is not None else None
    info = door_usercode_sync_info(
        conn, door_id, pepper=pepper, data_dir=data_dir
    )
    return bool(info.get("stale"))


def door_usercode_sync_info(
    conn,
    door_id: str,
    *,
    pepper: Optional[bytes] = None,
    data_dir=None,
    deny_all: bool = False,
) -> Dict[str, Any]:
    """
    Status for Command / force-sync UI. Never includes PIN plaintext.
    When pepper is provided, desired/synced counts reflect live ACL window.
    When deny_all is True, desired PINs are empty (codes should be cleared from lock).
    """
    door_id = str(door_id)
    info: Dict[str, Any] = {
        "stale": False,
        "desired": 0,
        "synced": 0,
        "failed": 0,
        "missing_wrap": 0,
        "slots_used": 0,
        "ha_ready": False,
        "supported": False,
        "deny_all": bool(deny_all),
    }
    entity = lock_entity_for_door(conn, door_id)
    if not entity.lower().startswith("lock."):
        return info
    info["supported"] = True
    info["ha_lock_entity_id"] = entity

    try:
        rows = conn.execute(
            """
            SELECT last_sync_ok, last_error FROM door_lock_slots
            WHERE door_id = ?
            """,
            (door_id,),
        ).fetchall()
    except Exception:
        rows = []
    failed = 0
    synced = 0
    for r in rows or []:
        if int(r["last_sync_ok"] or 0) == 1:
            synced += 1
        else:
            failed += 1
    info["failed"] = failed
    info["synced"] = synced
    info["slots_used"] = synced + failed

    if data_dir is not None:
        try:
            cfg = load_ha_config(data_dir)
            info["ha_ready"] = bool(cfg.ready_for_api())
        except Exception:
            info["ha_ready"] = False

    site_id = None
    try:
        row = conn.execute(
            "SELECT site_id, door_type FROM doors WHERE door_id = ?",
            (door_id,),
        ).fetchone()
        if row:
            site_id = row["site_id"]
            dtype = str(row["door_type"] or "").upper()
            # Zigbee keypad codes are not driven by zwave_js services.
            if dtype == "ZIGBEE":
                info["supported"] = False
                info["note"] = "zigbee_usercode_not_supported"
    except Exception:
        pass

    if pepper and info.get("supported"):
        site_tz = _site_tz(conn, site_id)
        if deny_all:
            # Deny all: no CAP codes should remain on the lock (slot 1 / master untouched).
            desired = {}
            info["desired"] = 0
            info["missing_wrap"] = 0
            info["pending"] = synced + failed
            if info["pending"] or failed:
                info["stale"] = True
        else:
            desired = _desired_pin_users(conn, door_id, site_tz, pepper)
            info["desired"] = len(desired)
            info["missing_wrap"] = _count_missing_wrap(conn, door_id, site_tz)
            current = _load_slots(conn, door_id)
            pending = 0
            for uid, want in desired.items():
                prev = current.get(uid)
                if (
                    not prev
                    or not prev.get("last_sync_ok")
                    or prev.get("code_fp") != want["code_fp"]
                ):
                    pending += 1
            info["pending"] = pending
            if pending or failed or info["missing_wrap"]:
                info["stale"] = True
    else:
        if failed:
            info["stale"] = True

    return info


def _parse_ha_lock_usercodes(
    body: Any, entity_id: str
) -> Dict[int, Dict[str, Any]]:
    """Parse zwave_js.get_lock_usercode response into slot -> {in_use, code_fp?}.

    Fingerprints codes immediately; plaintext is discarded. Never logs codes.
    """
    entity = (entity_id or "").strip()
    root: Any = body
    if isinstance(body, dict):
        if "service_response" in body:
            root = body.get("service_response")
        elif "response" in body and "service_response" not in body:
            root = body.get("response")

    slot_map: Any = root
    if isinstance(root, dict) and entity and entity in root:
        slot_map = root[entity]
    elif isinstance(root, dict) and len(root) == 1:
        # Single-entity response keyed by entity_id.
        only = next(iter(root.values()))
        if isinstance(only, dict):
            slot_map = only

    out: Dict[int, Dict[str, Any]] = {}
    if not isinstance(slot_map, dict):
        return out

    for key, val in slot_map.items():
        try:
            slot = int(key)
        except (TypeError, ValueError):
            if isinstance(val, dict) and val.get("code_slot") is not None:
                try:
                    slot = int(val.get("code_slot"))
                except (TypeError, ValueError):
                    continue
            else:
                continue
        if not isinstance(val, dict):
            continue
        in_use = bool(val.get("in_use"))
        raw = val.get("usercode")
        if raw is None:
            raw = val.get("code")
        code = str(raw or "").strip()
        if code:
            in_use = True
        entry: Dict[str, Any] = {"in_use": in_use, "slot": slot}
        if code:
            entry["code_fp"] = _code_fp_from_pin(code)
        out[slot] = entry
    return out


def read_lock_usercode_slots(
    ha: HaClient, entity_id: str
) -> Tuple[Dict[int, Dict[str, Any]], Optional[str], int]:
    """Fetch lock slots from HA. Returns (slots, error_hint, http_status)."""
    body, status = ha.get_lock_usercode(entity_id)
    if not (200 <= int(status or 0) < 300):
        return {}, _ha_err_hint(body, status, "get"), int(status or 0)
    try:
        slots = _parse_ha_lock_usercodes(body, entity_id)
    except Exception as exc:
        return {}, f"get parse: {str(exc)[:100]}", int(status or 0)
    return slots, None, int(status or 0)


def audit_door_usercodes(
    conn,
    data_dir,
    door: Dict[str, Any],
    pepper: bytes,
    *,
    client: Optional[HaClient] = None,
    deny_all: bool = False,
) -> Dict[str, Any]:
    """Compare CAP desired PIN fingerprints to live lock slots (no PIN display).

    Returns match_pct / ok plus per-slot status codes only — never plaintext.
    """
    door_id = str(door["door_id"])
    entity = (door.get("ha_lock_entity_id") or "").strip()
    dtype = str(door.get("door_type") or "").upper()
    audited_at = int(time.time())
    result: Dict[str, Any] = {
        "door_id": door_id,
        "ok": False,
        "match_pct": 0,
        "desired": 0,
        "matched": 0,
        "mismatched": 0,
        "missing_on_lock": 0,
        "extra_on_lock": 0,
        "unverifiable": 0,
        "unassigned": 0,
        "deny_all": bool(deny_all),
        "supported": False,
        "ha_ready": False,
        "audited_at": audited_at,
        "slots": [],
    }
    if not entity.lower().startswith("lock."):
        result["error"] = "no_ha_lock"
        return result
    if dtype == "ZIGBEE":
        result["error"] = "zigbee_usercode_not_supported"
        return result
    result["supported"] = True
    result["ha_lock_entity_id"] = entity

    cfg = load_ha_config(data_dir)
    result["ha_ready"] = bool(cfg.ready_for_api())
    if not result["ha_ready"]:
        result["error"] = "ha_not_ready"
        return result

    ha = client or HaClient(cfg, timeout=_HA_USERCODE_TIMEOUT_S)
    lock_slots, ha_err, ha_status = read_lock_usercode_slots(ha, entity)
    if ha_err:
        result["error"] = ha_err
        result["ha_status"] = ha_status
        return result
    if not lock_slots and ha_status == 200:
        # Empty parse — service may be missing/unsupported on this HA build.
        result["error"] = "get_lock_usercode_empty"
        result["note"] = (
            "HA returned no slots — update Home Assistant / Z-Wave JS "
            "or confirm zwave_js.get_lock_usercode is available."
        )
        return result

    site_tz = _site_tz(conn, door.get("site_id"))
    if deny_all:
        desired: Dict[int, Dict[str, Any]] = {}
    else:
        desired = _desired_pin_users(conn, door_id, site_tz, pepper)
    result["desired"] = len(desired)
    current = _load_slots(conn, door_id)

    desired_fps = {str(v["code_fp"]) for v in desired.values() if v.get("code_fp")}
    expected_slots: Dict[int, Dict[str, Any]] = {}
    for uid, want in desired.items():
        prev = current.get(uid)
        if not prev or prev.get("slot") is None:
            result["unassigned"] += 1
            result["slots"].append(
                {
                    "slot": None,
                    "user_id": uid,
                    "status": "unassigned",
                }
            )
            continue
        slot = int(prev["slot"])
        expected_slots[slot] = {"user_id": uid, "code_fp": want["code_fp"]}

    matched = mismatched = missing = unverifiable = 0
    for slot, expect in sorted(expected_slots.items()):
        actual = lock_slots.get(slot) or {}
        row = {
            "slot": slot,
            "user_id": expect["user_id"],
            "status": "missing_on_lock",
        }
        if not actual.get("in_use"):
            missing += 1
            row["status"] = "missing_on_lock"
        elif not actual.get("code_fp"):
            unverifiable += 1
            row["status"] = "unverifiable"
        elif actual.get("code_fp") == expect["code_fp"]:
            matched += 1
            row["status"] = "match"
        else:
            mismatched += 1
            row["status"] = "mismatch"
        result["slots"].append(row)

    extra = 0
    for slot, actual in sorted(lock_slots.items()):
        if slot < _FIRST_USER_SLOT or slot > _MAX_SLOT:
            continue
        if not actual.get("in_use"):
            continue
        if slot in expected_slots:
            continue
        fp = actual.get("code_fp")
        if fp and fp in desired_fps:
            # Code present under a different slot than CAP's map — still drift.
            extra += 1
            result["slots"].append(
                {
                    "slot": slot,
                    "status": "extra_wrong_slot",
                }
            )
            continue
        if not fp:
            unverifiable += 1
            result["slots"].append({"slot": slot, "status": "extra_unverifiable"})
            continue
        extra += 1
        result["slots"].append({"slot": slot, "status": "extra_on_lock"})

    result["matched"] = matched
    result["mismatched"] = mismatched
    result["missing_on_lock"] = missing + int(result["unassigned"])
    result["extra_on_lock"] = extra
    result["unverifiable"] = unverifiable

    denom = max(int(result["desired"]), 1)
    # Perfect only when every desired PIN matches and nothing else is wrong.
    problems = (
        mismatched
        + missing
        + int(result["unassigned"])
        + extra
        + unverifiable
    )
    if int(result["desired"]) == 0 and deny_all:
        result["ok"] = problems == 0
        result["match_pct"] = 100 if result["ok"] else 0
    elif int(result["desired"]) == 0:
        result["ok"] = problems == 0
        result["match_pct"] = 100 if result["ok"] else 0
    else:
        result["match_pct"] = int(round(100.0 * matched / denom))
        result["ok"] = problems == 0 and matched == int(result["desired"])
    return result


def reconcile_door_usercodes(
    conn,
    data_dir,
    door: Dict[str, Any],
    pepper: bytes,
    *,
    client: Optional[HaClient] = None,
    deny_all: bool = False,
    force: bool = False,
) -> Dict[str, Any]:
    """Reconcile one lock door. Returns summary counts (no secrets).

    When deny_all is True, desired set is empty so all CAP-managed slots are cleared
    (slot 1 / master is never written by CAP). Turning deny_all off restores via a
    normal reconcile with ACL+schedule desired set.

    When force is True, re-set every desired PIN even if CAP believes it already matches
    (used after a failed lock audit / drift repair).
    """
    door_id = str(door["door_id"])
    entity = (door.get("ha_lock_entity_id") or "").strip()
    dtype = str(door.get("door_type") or "").upper()
    summary = {
        "door_id": door_id,
        "set": 0,
        "cleared": 0,
        "unchanged": 0,
        "errors": 0,
        "skipped_no_slot": 0,
        "missing_wrap": 0,
        "deny_all": bool(deny_all),
        "force": bool(force),
    }
    if not entity.lower().startswith("lock."):
        return summary
    if dtype == "ZIGBEE":
        summary["skipped"] = "zigbee_usercode_not_supported"
        return summary

    cfg = load_ha_config(data_dir)
    if not cfg.ready_for_api():
        summary["errors"] += 1
        summary["error"] = "ha_not_ready"
        return summary
    ha = client or HaClient(cfg, timeout=_HA_USERCODE_TIMEOUT_S)
    site_tz = _site_tz(conn, door.get("site_id"))
    if deny_all:
        desired = {}
        summary["missing_wrap"] = 0
    else:
        summary["missing_wrap"] = _count_missing_wrap(conn, door_id, site_tz)
        desired = _desired_pin_users(conn, door_id, site_tz, pepper)
    current = _load_slots(conn, door_id)
    used = _used_slots(current)

    # Clear users no longer desired
    for uid, row in list(current.items()):
        if uid in desired:
            continue
        slot = int(row["slot"])
        body, status = ha.clear_lock_usercode(entity, slot)
        ok = 200 <= int(status or 0) < 300
        if ok:
            _delete_slot(conn, door_id, uid)
            used.discard(slot)
            summary["cleared"] += 1
        else:
            err = _ha_err_hint(body, status, "clear")
            _upsert_slot(
                conn,
                door_id=door_id,
                user_id=uid,
                slot=slot,
                cred_hash=row.get("cred_hash"),
                code_fp=row.get("code_fp"),
                ok=False,
                error=err,
            )
            summary["errors"] += 1
            summary["last_error"] = err

    # Set / update desired
    for uid, want in desired.items():
        pin = want["pin"]
        fp = want["code_fp"]
        prev = current.get(uid)
        if (
            not force
            and prev
            and prev.get("code_fp") == fp
            and prev.get("last_sync_ok")
        ):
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
        body, status = ha.set_lock_usercode(entity, slot, pin)
        ok = 200 <= int(status or 0) < 300
        err = None if ok else _ha_err_hint(body, status, "set")
        _upsert_slot(
            conn,
            door_id=door_id,
            user_id=uid,
            slot=slot,
            cred_hash=want.get("cred_hash"),
            code_fp=fp if ok else (prev or {}).get("code_fp"),
            ok=ok,
            error=err,
        )
        if ok:
            summary["set"] += 1
        else:
            summary["errors"] += 1
            summary["last_error"] = err
    return summary


def reconcile_all_lock_usercodes(
    conn,
    data_dir,
    pepper: Optional[bytes],
    *,
    deny_all_fn=None,
) -> List[Dict[str, Any]]:
    if not pepper:
        return []
    doors = _list_lock_doors(conn)
    if not doors:
        return []
    cfg = load_ha_config(data_dir)
    if not cfg.ready_for_api():
        return []
    client = HaClient(cfg, timeout=_HA_USERCODE_TIMEOUT_S)
    results = []
    for door in doors:
        try:
            deny = False
            if callable(deny_all_fn):
                try:
                    deny = bool(deny_all_fn(str(door.get("door_id"))))
                except Exception:
                    deny = False
            results.append(
                reconcile_door_usercodes(
                    conn,
                    data_dir,
                    door,
                    pepper,
                    client=client,
                    deny_all=deny,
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
