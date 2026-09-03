"""Z-Wave JS usercode reconcile: site-owned slots ↔ lock keypads.

Each user with Z-Wave access on a site owns one slot (2–30) across all locks.
Per-door sync sets or clears that slot based on in-window ACL. CAP never writes
slot 1 (lock programming code). See zwave_site_slots.py and docs/ha_lite.md.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

ROOT = Path(__file__).resolve().parent.parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from access_evaluate import (  # noqa: E402
    SqliteParamCursor,
    evaluate_door_access,
    normalize_site_timezone,
)
from credential_crypto import pin_code_fingerprint, unwrap_pin  # noqa: E402
from zwave_site_slots import FIRST_USER_SLOT, MAX_USER_SLOT  # noqa: E402

from edge.ha.client import HaClient
from edge.ha.config import load_ha_config
from edge.ha.locks import lock_entity_for_door

_FIRST_USER_SLOT = FIRST_USER_SLOT
_MAX_SLOT = MAX_USER_SLOT
_HA_USERCODE_TIMEOUT_S = 120.0
# Yale/Schlage drop back-to-back usercode CC commands; pause between sets.
_USERCODE_CMD_GAP_S = 3.0  # S0 Nonce storms — wider gap between slot ops
# Brief pause between CC gets during bulk live refresh (audit Check).
_USERCODE_REFRESH_GAP_S = 0.5
# After set/clear, Yale S0 often needs several seconds before User Code get
# returns the new value (KeyMaster waits ~60s on sensors). Probe with backoff.
_USERCODE_VERIFY_WAITS_S = (8.0, 15.0, 20.0, 25.0)  # cumulative ~68s
_USERCODE_LATE_VERIFY_WAIT_S = 20.0  # final settle read; no re-set (Yale lag)
# Retries when set HTTP-OKs but live verify still empty / wrong.
_USERCODE_SET_ATTEMPTS = 3
# User Code command class (Z-Wave).
_USER_CODE_CC = 99
# UserIDStatus (Z-Wave User Code CC): Available clears the slot (Z-Wave JS UI path).
_USER_ID_STATUS_AVAILABLE = 0
_USER_ID_STATUS_ENABLED = 1
# Soft RF/Yale lag — HTTP OK but live verify empty/wrong; retry later, not hard fail.
_PENDING_SETTLE_ERRORS = frozenset(
    {
        "pending_settle",
        "slot_empty_after_set",
        "slot_fp_mismatch",
        "slot_still_occupied",
        "clear_unverified",
        "set_unverified",
    }
)
_ERR_PENDING_SETTLE = "pending_settle"
_ERR_LOCK_UNAVAILABLE = "ha_lock_unavailable"


def _is_cap_proxy_lock(entity: str) -> bool:
    """CapDoorLock has no keypad — never run usercode set/clear on it."""
    eid = (entity or "").strip().lower()
    return eid.startswith("lock.cap_")


def _usercode_pause(seconds: Optional[float] = None) -> None:
    time.sleep(_USERCODE_CMD_GAP_S if seconds is None else float(seconds))


def _is_pending_settle_error(err: Optional[str]) -> bool:
    """True when the write likely landed (or is in flight) but verify raced RF lag."""
    e = (err or "").strip()
    if e in _PENDING_SETTLE_ERRORS:
        return True
    low = e.lower()
    if "refresh slot" in low or "timed out" in low:
        return True
    return False


def _lock_entity_alive(ha: HaClient, entity: str) -> Tuple[bool, str]:
    """KeyMaster-style gate: refuse usercode ops when HA lock is unavailable/dead."""
    try:
        body, status = ha.get_state(entity)
    except Exception as exc:
        return False, f"ha_state_error:{str(exc)[:80]}"
    if not (200 <= int(status or 0) < 300):
        return False, f"ha_state_http_{int(status or 0)}"
    if not isinstance(body, dict):
        return False, "ha_state_empty"
    state = str(body.get("state") or "").strip().lower()
    if state in ("unavailable", "unknown", ""):
        return False, f"ha_lock_{state or 'empty'}"
    return True, state


def _refresh_slot_from_node(
    ha: HaClient, entity: str, slot: int
) -> Tuple[Dict[int, Dict[str, Any]], Optional[str]]:
    """Live User Code CC get for one slot, then parse (KeyMaster get_from_node)."""
    try:
        if hasattr(ha, "refresh_lock_usercode_slot"):
            body, status = ha.refresh_lock_usercode_slot(entity, int(slot))
        else:
            if hasattr(ha, "invoke_cc_api"):
                ha.invoke_cc_api(
                    entity,
                    command_class=_USER_CODE_CC,
                    method_name="get",
                    parameters=[int(slot)],
                )
            body, status = ha.get_lock_usercode(entity, int(slot))
    except Exception as exc:
        return {}, f"refresh slot {slot}: {str(exc)[:100]}"
    if not (200 <= int(status or 0) < 300):
        return {}, _ha_err_hint(body, status, f"refresh slot {slot}")
    try:
        slots = _parse_ha_lock_usercodes(body, entity)
    except Exception as exc:
        return {}, f"refresh parse: {str(exc)[:100]}"
    return slots, None


def _slot_matches_expect(
    actual: Dict[str, Any], expect_fp: Optional[str]
) -> Tuple[bool, Optional[str]]:
    """Compare one parsed slot dict to expected fingerprint (None = empty)."""
    if expect_fp is None:
        if actual.get("in_use") and actual.get("code_fp"):
            return False, "slot_still_occupied"
        return True, None
    if not actual.get("in_use"):
        return False, "slot_empty_after_set"
    if actual.get("code_fp") != expect_fp:
        return False, "slot_fp_mismatch"
    return True, None


def _verify_slot_fingerprint(
    ha: HaClient,
    entity: str,
    slot: int,
    expect_fp: Optional[str],
    *,
    waits: Optional[Tuple[float, ...]] = None,
) -> Tuple[bool, Optional[str]]:
    """After set/clear: live-refresh with backoff and compare fingerprint.

    expect_fp None = expect empty. Soft mismatches (empty/wrong/still occupied)
    re-probe across waits; hard refresh errors return immediately.
    """
    schedule = waits if waits is not None else _USERCODE_VERIFY_WAITS_S
    last_err: Optional[str] = None
    for wait in schedule:
        _usercode_pause(float(wait))
        slots, err = _refresh_slot_from_node(ha, entity, slot)
        if err:
            return False, err
        actual = slots.get(int(slot)) or {}
        ok, verr = _slot_matches_expect(actual, expect_fp)
        if ok:
            return True, None
        last_err = verr
    return False, last_err or "slot_unverified"


def _set_usercode_via_cc(ha: HaClient, entity: str, slot: int, pin: str) -> Tuple[Any, int]:
    """Fallback write: User Code CC set(userId, Enabled, userCode) via invoke_cc_api."""
    return ha.invoke_cc_api(
        entity,
        command_class=_USER_CODE_CC,
        method_name="set",
        parameters=[int(slot), int(_USER_ID_STATUS_ENABLED), str(pin)],
    )


def _clear_usercode_via_available(
    ha: HaClient, entity: str, slot: int
) -> Tuple[Any, int]:
    """Clear a slot the way Z-Wave JS UI does: set UserIDStatus to Available (0).

    Shop garage: HA clear_lock_usercode returns 200 but leaves the code; setting
    Status=Available in Z-Wave JS UI pushes to the lock and the code vanishes
    after ~10–15s.
    """
    return ha.invoke_cc_api(
        entity,
        command_class=_USER_CODE_CC,
        method_name="set",
        parameters=[int(slot), int(_USER_ID_STATUS_AVAILABLE)],
    )


def _clear_and_verify_usercode(
    ha: HaClient, entity: str, slot: int
) -> Tuple[bool, Optional[str]]:
    """Clear one slot then live-verify empty.

    Prefer User Code CC set(..., Available). Fall back to CC clear(userId), then
    HA clear_lock_usercode. Yale often no-ops the HA clear service.
    """
    last_err: Optional[str] = None

    if hasattr(ha, "invoke_cc_api"):
        try:
            body, status = _clear_usercode_via_available(ha, entity, slot)
        except Exception as exc:
            last_err = f"cc_available:{str(exc)[:80]}"
            body, status = {}, 0
        if 200 <= int(status or 0) < 300:
            verified, verr = _verify_slot_fingerprint(ha, entity, slot, None)
            if verified:
                return True, None
            last_err = verr or "clear_unverified"
        elif status:
            last_err = _ha_err_hint(body, status, "clear Available")

        # Second try: User Code CC clear(userId)
        try:
            body, status = ha.invoke_cc_api(
                entity,
                command_class=_USER_CODE_CC,
                method_name="clear",
                parameters=[int(slot)],
            )
        except Exception as exc:
            last_err = last_err or f"cc_clear:{str(exc)[:80]}"
            body, status = {}, 0
        if 200 <= int(status or 0) < 300:
            verified, verr = _verify_slot_fingerprint(ha, entity, slot, None)
            if verified:
                return True, None
            last_err = verr or "clear_unverified"

    body, status = ha.clear_lock_usercode(entity, slot)
    if not (200 <= int(status or 0) < 300):
        return False, last_err or _ha_err_hint(body, status, "clear")
    verified, verr = _verify_slot_fingerprint(ha, entity, slot, None)
    if verified:
        return True, None
    return False, verr or last_err or "clear_unverified"


def _set_and_verify_usercode(
    ha: HaClient, entity: str, slot: int, pin: str, fp: str
) -> Tuple[bool, Optional[str], int]:
    """Set PIN then live-verify; retry with CC set if verify stays empty/wrong.

    Returns (ok, error, attempts_used).
    """
    last_err: Optional[str] = None
    attempts = 0
    for attempt in range(int(_USERCODE_SET_ATTEMPTS)):
        attempts = attempt + 1
        if attempt == 0 or not hasattr(ha, "invoke_cc_api"):
            body, status = ha.set_lock_usercode(entity, slot, pin)
        else:
            # Retry path: direct CC set — some Yale/S0 nodes accept this when
            # zwave_js.set_lock_usercode reports success but never sticks.
            try:
                body, status = _set_usercode_via_cc(ha, entity, slot, pin)
            except Exception as exc:
                last_err = f"cc_set:{str(exc)[:80]}"
                body, status = ha.set_lock_usercode(entity, slot, pin)
        if not (200 <= int(status or 0) < 300):
            last_err = _ha_err_hint(body, status, "set")
            continue
        verified, verr = _verify_slot_fingerprint(ha, entity, slot, fp)
        if verified:
            return True, None, attempts
        last_err = verr or "set_unverified"
        if last_err not in ("slot_empty_after_set", "slot_fp_mismatch"):
            break
        _usercode_pause()
    # Yale often finishes after the last probe (garage: table filled after CAP
    # already reported empty). One settle re-read — do not re-set (in-flight write).
    if last_err == "slot_empty_after_set":
        verified, verr = _verify_slot_fingerprint(
            ha,
            entity,
            slot,
            fp,
            waits=(float(_USERCODE_LATE_VERIFY_WAIT_S),),
        )
        if verified:
            return True, None, attempts
        last_err = verr or last_err
    return False, last_err, attempts


def _live_refresh_expected_slots(
    ha: HaClient, entity: str, slots: List[int]
) -> Tuple[Dict[int, Dict[str, Any]], Optional[str], int]:
    """Refresh listed slots from the node, then return a full get_lock_usercode map."""
    for slot in slots:
        if slot < _FIRST_USER_SLOT and slot != 1:
            continue
        if slot > _MAX_SLOT:
            continue
        try:
            if hasattr(ha, "invoke_cc_api"):
                ha.invoke_cc_api(
                    entity,
                    command_class=_USER_CODE_CC,
                    method_name="get",
                    parameters=[int(slot)],
                )
            _usercode_pause(_USERCODE_REFRESH_GAP_S)
        except Exception:
            pass
    return read_lock_usercode_slots(ha, entity)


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


def _load_site_slots(conn, site_id) -> Dict[int, int]:
    """user_id -> site-owned keypad slot (2–30)."""
    if site_id is None:
        return {}
    try:
        rows = conn.execute(
            """
            SELECT user_id, slot
            FROM site_user_lock_slots
            WHERE site_id = ?
            """,
            (int(site_id),),
        ).fetchall()
    except Exception:
        return {}
    out: Dict[int, int] = {}
    for r in rows or []:
        try:
            slot = int(r["slot"])
            uid = int(r["user_id"])
        except (TypeError, ValueError, KeyError):
            continue
        if slot < _FIRST_USER_SLOT or slot > _MAX_SLOT:
            continue
        out[uid] = slot
    return out


def _user_label(conn, user_id: int) -> str:
    try:
        row = conn.execute(
            "SELECT name, username FROM users WHERE user_id = ?",
            (int(user_id),),
        ).fetchone()
        if row:
            name = str(row["name"] or row["username"] or "").strip()
            if name:
                return name
    except Exception:
        pass
    return f"User {user_id}"


def _slot1_fingerprint(lock_slots: Dict[int, Dict[str, Any]]) -> Optional[str]:
    slot1 = lock_slots.get(1) or {}
    if not slot1.get("in_use"):
        return None
    fp = slot1.get("code_fp")
    return str(fp) if fp else None


def _relocate_cap_pin_off_slot_1(
    ha: HaClient,
    entity: str,
    lock_slots: Dict[int, Dict[str, Any]],
    desired: Dict[int, Dict[str, Any]],
    site_slots: Dict[int, int],
) -> Tuple[int, Optional[str]]:
    """Clear slot 1 when it holds a CAP user's PIN blocking their site slot.

    Only clears when slot 1 fingerprint matches an in-window desired user assigned
    to site slot 2+. Never clears unknown slot-1 codes (may be OEM/programming).
    Clear HTTP success is not enough — live-verify the CAP PIN is gone (Yale clear
    often no-ops).
    """
    fp1 = _slot1_fingerprint(lock_slots)
    if not fp1:
        return 0, None
    for uid, want in desired.items():
        if want.get("code_fp") != fp1:
            continue
        site_slot = site_slots.get(uid)
        if site_slot is None or int(site_slot) < _FIRST_USER_SLOT:
            continue
        ok, err = _clear_and_verify_usercode(ha, entity, 1)
        if ok:
            return 1, None
        # Still holds the CAP PIN — Available/clear did not stick.
        slots_after, _ = _refresh_slot_from_node(ha, entity, 1)
        if _slot1_fingerprint(slots_after) == fp1:
            return 0, "slot1_clear_failed_keypad_delete_required"
        return 0, err or "slot1_clear_unverified"
    return 0, None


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


def _count_missing_wrap(conn, door_id: str, site_tz: str, site_slots: Dict[int, int]) -> int:
    """Site-slot users in-window on this door without pin_wrapped."""
    cur = SqliteParamCursor(conn)
    n = 0
    for uid in site_slots:
        try:
            rows = conn.execute(
                """
                SELECT c.pin_wrapped
                FROM credentials c
                WHERE c.user_id = ?
                  AND LOWER(COALESCE(c.cred_type, '')) = 'pin'
                  AND COALESCE(c.is_enabled, 1) = 1
                """,
                (uid,),
            ).fetchall()
        except Exception:
            continue
        wrapped = ""
        for row in rows or []:
            w = str(row["pin_wrapped"] or "").strip()
            if w:
                wrapped = w
                break
        if wrapped:
            continue
        granted, _, _ = evaluate_door_access(cur, uid, door_id, site_timezone=site_tz)
        if granted:
            n += 1
    return n


def _load_door_sync(conn, door_id: str) -> Dict[int, Dict[str, Any]]:
    try:
        rows = conn.execute(
            """
            SELECT user_id, cred_hash, code_fp, last_sync_ok, last_error
            FROM door_lock_sync
            WHERE door_id = ?
            """,
            (door_id,),
        ).fetchall()
    except Exception:
        return {}
    out: Dict[int, Dict[str, Any]] = {}
    for r in rows or []:
        out[int(r["user_id"])] = {
            "cred_hash": r["cred_hash"],
            "code_fp": r["code_fp"],
            "last_sync_ok": r["last_sync_ok"],
            "last_error": r["last_error"],
        }
    return out


def _upsert_door_sync(
    conn,
    *,
    door_id: str,
    user_id: int,
    cred_hash: Optional[str],
    code_fp: Optional[str],
    ok: bool,
    error: Optional[str],
) -> None:
    conn.execute(
        """
        INSERT INTO door_lock_sync(
            door_id, user_id, cred_hash, code_fp,
            last_sync_at, last_sync_ok, last_error
        ) VALUES (?,?,?,?,?,?,?)
        ON CONFLICT(door_id, user_id) DO UPDATE SET
            cred_hash=excluded.cred_hash,
            code_fp=excluded.code_fp,
            last_sync_at=excluded.last_sync_at,
            last_sync_ok=excluded.last_sync_ok,
            last_error=excluded.last_error
        """,
        (
            door_id,
            user_id,
            cred_hash,
            code_fp,
            time.time(),
            1 if ok else 0,
            (error or "")[:200] or None,
        ),
    )
    conn.commit()


def _delete_door_sync(conn, door_id: str, user_id: int) -> None:
    conn.execute(
        "DELETE FROM door_lock_sync WHERE door_id = ? AND user_id = ?",
        (door_id, user_id),
    )
    conn.commit()


def _ha_err_hint(body: Any, status: int, action: str) -> str:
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


def _clear_cap_managed_slots(ha: HaClient, entity: str) -> int:
    """Clear slots 2–30 (never slot 1) via Available status + verify.

    Kept for deny-all / out-of-window paths. Force rewrite does **not** call this
    (set-overwrite is preferred for bulk rewrite).
    """
    cleared = 0
    for slot in range(_FIRST_USER_SLOT, _MAX_SLOT + 1):
        ok, _err = _clear_and_verify_usercode(ha, entity, slot)
        if ok:
            cleared += 1
        _usercode_pause()
    return cleared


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
        "site_slots": 0,
    }
    entity = lock_entity_for_door(conn, door_id)
    if not entity.lower().startswith("lock."):
        return info
    info["supported"] = True
    info["ha_lock_entity_id"] = entity

    sync_rows = _load_door_sync(conn, door_id)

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
            if str(row["door_type"] or "").upper() == "ZIGBEE":
                info["supported"] = False
                info["note"] = "zigbee_usercode_not_supported"
    except Exception:
        pass

    site_slots = _load_site_slots(conn, site_id)
    info["site_slots"] = len(site_slots)

    if pepper and info.get("supported"):
        site_tz = _site_tz(conn, site_id)
        if deny_all:
            info["desired"] = 0
            info["missing_wrap"] = 0
            info["pending"] = len(site_slots)
            info["synced"] = 0
            info["failed"] = sum(
                1 for v in sync_rows.values() if not int(v.get("last_sync_ok") or 0)
            )
            info["slots_used"] = len(sync_rows)
            if info["pending"] or info["failed"]:
                info["stale"] = True
        else:
            desired = _desired_pin_users(conn, door_id, site_tz, pepper)
            info["desired"] = len(desired)
            info["missing_wrap"] = _count_missing_wrap(
                conn, door_id, site_tz, site_slots
            )
            pending = 0
            synced = 0
            failed = 0
            pending_settle = 0
            for uid, want in desired.items():
                slot = site_slots.get(uid)
                if slot is None:
                    pending += 1
                    continue
                prev = sync_rows.get(uid)
                if (
                    prev
                    and prev.get("last_sync_ok")
                    and prev.get("code_fp") == want["code_fp"]
                ):
                    synced += 1
                else:
                    pending += 1
                    if prev and not prev.get("last_sync_ok"):
                        err = str(prev.get("last_error") or "")
                        if err in (_ERR_PENDING_SETTLE, _ERR_LOCK_UNAVAILABLE) or _is_pending_settle_error(err):
                            pending_settle += 1
                        else:
                            failed += 1
            info["synced"] = synced
            info["failed"] = failed
            info["pending_settle"] = pending_settle
            info["slots_used"] = synced + failed + pending_settle
            info["pending"] = pending
            if pending or failed or pending_settle or info["missing_wrap"]:
                info["stale"] = True
    elif sync_rows:
        info["synced"] = sum(
            1 for v in sync_rows.values() if int(v.get("last_sync_ok") or 0)
        )
        info["failed"] = sum(
            1 for v in sync_rows.values() if not int(v.get("last_sync_ok") or 0)
        )
        info["slots_used"] = len(sync_rows)
        if info["failed"]:
            info["stale"] = True
    else:
        info["synced"] = 0
        info["failed"] = 0
        info["slots_used"] = 0

    return info


def _parse_ha_lock_usercodes(
    body: Any, entity_id: str
) -> Dict[int, Dict[str, Any]]:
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
        "blocked_by_slot_1": 0,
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
    if _is_cap_proxy_lock(entity):
        result["error"] = "cap_access_proxy_lock"
        return result
    alive, alive_detail = _lock_entity_alive(ha, entity)
    result["ha_lock_state"] = alive_detail
    if not alive:
        result["error"] = "ha_lock_unavailable"
        result["note"] = (
            f"Lock entity not ready ({alive_detail}) — Z-Wave node may be Dead; "
            "PIN sync is queued and will retry when Alive."
        )
        return result

    site_tz = _site_tz(conn, door.get("site_id"))
    site_slot_map = _load_site_slots(conn, door.get("site_id"))
    if deny_all:
        desired: Dict[int, Dict[str, Any]] = {}
    else:
        desired = _desired_pin_users(conn, door_id, site_tz, pepper)
    result["desired"] = len(desired)

    desired_fps = {str(v["code_fp"]) for v in desired.values() if v.get("code_fp")}
    expected_slots: Dict[int, Dict[str, Any]] = {}
    for uid, want in desired.items():
        slot = site_slot_map.get(uid)
        if slot is None:
            result["unassigned"] += 1
            result["slots"].append(
                {"slot": None, "user_id": uid, "status": "no_site_slot"}
            )
            continue
        expected_slots[int(slot)] = {"user_id": uid, "code_fp": want["code_fp"]}

    # Live-refresh expected slots (+ slot 1 for duplicate detect) before compare.
    refresh_list = sorted(set(expected_slots.keys()) | {1})
    lock_slots, ha_err, ha_status = _live_refresh_expected_slots(
        ha, entity, refresh_list
    )
    result["live_refresh"] = True
    if ha_err:
        result["error"] = ha_err
        result["ha_status"] = ha_status
        return result
    if not lock_slots and ha_status == 200:
        result["error"] = "get_lock_usercode_empty"
        result["note"] = (
            "HA returned no slots after live refresh — update Z-Wave JS / "
            "re-interview the lock, or confirm User Code CC is present."
        )
        return result

    matched = mismatched = missing = unverifiable = blocked_by_slot_1 = 0
    pending_settle_n = 0
    sync_rows = _load_door_sync(conn, door_id)
    fp1 = _slot1_fingerprint(lock_slots)
    user_status: Dict[int, str] = {}
    for uid in desired:
        if site_slot_map.get(uid) is None:
            user_status[int(uid)] = "no_site_slot"
    for slot, expect in sorted(expected_slots.items()):
        uid = int(expect["user_id"])
        actual = lock_slots.get(slot) or {}
        row = {"slot": slot, "user_id": uid, "status": "missing_on_lock"}
        if (
            fp1
            and expect.get("code_fp") == fp1
            and (not actual.get("in_use") or actual.get("code_fp") != fp1)
        ):
            blocked_by_slot_1 += 1
            missing += 1
            row["status"] = "blocked_by_slot_1"
            row["note"] = "same PIN occupies slot 1 — clear slot 1 to write site slot"
            user_status[uid] = "blocked_by_slot_1"
        elif not actual.get("in_use"):
            missing += 1
            user_status[uid] = "missing_on_lock"
        elif not actual.get("code_fp"):
            unverifiable += 1
            row["status"] = "unverifiable"
            user_status[uid] = "unverifiable"
        elif actual.get("code_fp") == expect["code_fp"]:
            matched += 1
            row["status"] = "match"
            user_status[uid] = "match"
        else:
            mismatched += 1
            row["status"] = "mismatch"
            user_status[uid] = "mismatch"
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
            extra += 1
            result["slots"].append({"slot": slot, "status": "extra_wrong_slot"})
            continue
        if not fp:
            unverifiable += 1
            result["slots"].append({"slot": slot, "status": "extra_unverifiable"})
            continue
        extra += 1
        result["slots"].append({"slot": slot, "status": "extra_on_lock"})

    # Soft RF: empty readback after a recent accepted write → pending_settle.
    for uid, st in list(user_status.items()):
        if st != "missing_on_lock":
            continue
        prev = sync_rows.get(int(uid)) or {}
        err = str(prev.get("last_error") or "")
        if err in (_ERR_PENDING_SETTLE, _ERR_LOCK_UNAVAILABLE) or _is_pending_settle_error(err):
            user_status[int(uid)] = "pending_settle"
            pending_settle_n += 1
            if missing > 0:
                missing -= 1
            for row in result["slots"]:
                if row.get("user_id") == int(uid) and row.get("status") == "missing_on_lock":
                    row["status"] = "pending_settle"
                    break

    result["pending_settle"] = pending_settle_n
    result["matched"] = matched
    result["mismatched"] = mismatched
    result["missing_on_lock"] = missing + int(result["unassigned"])
    result["extra_on_lock"] = extra
    result["unverifiable"] = unverifiable
    result["blocked_by_slot_1"] = blocked_by_slot_1

    result["users"] = []
    for uid, want in sorted(desired.items()):
        slot = site_slot_map.get(uid)
        status = user_status.get(int(uid), "unknown")
        entry: Dict[str, Any] = {
            "user_id": int(uid),
            "name": _user_label(conn, int(uid)),
            "site_slot": int(slot) if slot is not None else None,
            "status": status,
        }
        if status == "no_site_slot":
            entry["hint"] = "needs site slot on cloud replica — phone-home after migration 054"
        elif status == "blocked_by_slot_1":
            entry["hint"] = (
                "PIN stuck in slot 1; Z-Wave clear often fails on Yale/Schlage — "
                "delete on keypad (programming code), then overwrite site slot"
            )
        elif status == "pending_settle":
            entry["hint"] = (
                "Write accepted; lock still settling (RF/Yale lag) — Check again "
                "in ~60s; auto-retries when Alive"
            )
        elif status == "missing_on_lock":
            entry["hint"] = (
                "Empty on readback — may still be settling; Check again after ~60s, "
                "or Push stale slots when Alive; keypad-delete slot 1 duplicates first"
            )
        elif status == "mismatch":
            entry["hint"] = (
                "Lock slot has a different code — Force rewrite retries stale slots; "
                "if still wrong after Alive, re-interview node"
            )
        result["users"].append(entry)

    problems = (
        mismatched + missing + int(result["unassigned"]) + extra + unverifiable
    )
    denom = max(int(result["desired"]), 1)
    if int(result["desired"]) == 0:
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
    rewrite_lock: bool = False,
) -> Dict[str, Any]:
    """Sync site-owned slots to one lock. Never writes slot 1.

    rewrite_lock: Force rewrite — set-overwrite mode + slot-1 relocate; with
    force=False only retries stale/pending slots (RF-friendly).
    force: also re-set slots that already look OK (full rewrite).
    """
    door_id = str(door["door_id"])
    entity = (door.get("ha_lock_entity_id") or "").strip()
    dtype = str(door.get("door_type") or "").upper()
    summary: Dict[str, Any] = {
        "door_id": door_id,
        "set": 0,
        "cleared": 0,
        "unchanged": 0,
        "errors": 0,
        "missing_wrap": 0,
        "deny_all": bool(deny_all),
        "force": bool(force),
        "rewrite_lock": bool(rewrite_lock),
    }
    if not entity.lower().startswith("lock."):
        return summary
    if _is_cap_proxy_lock(entity):
        summary["errors"] += 1
        summary["error"] = "cap_access_proxy_lock"
        summary["skipped"] = "cap_access_proxy_lock"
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
    alive, alive_detail = _lock_entity_alive(ha, entity)
    summary["ha_lock_state"] = alive_detail
    site_id = door.get("site_id")
    site_tz = _site_tz(conn, site_id)
    site_slots = _load_site_slots(conn, site_id)
    sync_state = _load_door_sync(conn, door_id)
    for uid in list(sync_state.keys()):
        if uid not in site_slots:
            _delete_door_sync(conn, door_id, uid)
            sync_state.pop(uid, None)
    if not alive:
        # Queue desired slots for retry when ha_lock_online fires / next phone-home.
        if deny_all:
            desired_q: Dict[int, Dict[str, Any]] = {}
        else:
            desired_q = _desired_pin_users(conn, door_id, site_tz, pepper)
        queued = 0
        for uid, want in desired_q.items():
            if uid not in site_slots:
                continue
            slot = int(site_slots[uid])
            if slot < _FIRST_USER_SLOT or slot > _MAX_SLOT:
                continue
            prev = sync_state.get(uid) or {}
            _upsert_door_sync(
                conn,
                door_id=door_id,
                user_id=uid,
                cred_hash=want.get("cred_hash") or prev.get("cred_hash"),
                code_fp=want.get("code_fp") or prev.get("code_fp"),
                ok=False,
                error=_ERR_LOCK_UNAVAILABLE,
            )
            queued += 1
        summary["queued"] = queued
        summary["error"] = "ha_lock_unavailable"
        summary["skipped"] = "ha_lock_unavailable"
        summary["last_error"] = (
            f"Lock not ready ({alive_detail}) — queued {queued} slot(s) for retry when Alive"
        )
        return summary

    if deny_all:
        desired: Dict[int, Dict[str, Any]] = {}
        summary["missing_wrap"] = 0
    else:
        summary["missing_wrap"] = _count_missing_wrap(
            conn, door_id, site_tz, site_slots
        )
        desired = _desired_pin_users(conn, door_id, site_tz, pepper)

    summary["no_site_slot"] = sum(1 for uid in desired if uid not in site_slots)
    summary["ha_lock_entity_id"] = entity

    if rewrite_lock:
        # Do NOT bulk-clear: Yale/Schlage clear often returns 200 while leaving
        # codes; set_lock_usercode overwrites occupied slots.
        # Keep sync_state so Force rewrite only retries stale/pending (RF-friendly).
        # Pass force=True for a full re-set of every in-window PIN.
        summary["rewrite_mode"] = "set_overwrite_stale" if not force else "set_overwrite"
        lock_slots, _, _ = read_lock_usercode_slots(ha, entity)
        cleared1, err1 = _relocate_cap_pin_off_slot_1(
            ha, entity, lock_slots, desired, site_slots
        )
        if cleared1:
            summary["slot1_cleared"] = cleared1
            _usercode_pause()
        elif err1:
            summary["slot1_clear_error"] = err1

    summary["verified"] = 0
    summary["verify_failed"] = 0
    summary["set_attempts"] = 0

    for uid, slot in sorted(site_slots.items()):
        if slot < _FIRST_USER_SLOT or slot > _MAX_SLOT:
            continue
        want = desired.get(uid)
        prev = sync_state.get(uid)
        if deny_all or not want:
            # Yale: HA clear_lock_usercode often no-ops — use Available status.
            ok, err = _clear_and_verify_usercode(ha, entity, slot)
            if ok:
                _delete_door_sync(conn, door_id, uid)
                summary["cleared"] += 1
                summary["verified"] += 1
            elif _is_pending_settle_error(err):
                summary["pending_settle"] = int(summary.get("pending_settle") or 0) + 1
                summary["last_error"] = _ERR_PENDING_SETTLE
                _upsert_door_sync(
                    conn,
                    door_id=door_id,
                    user_id=uid,
                    cred_hash=(prev or {}).get("cred_hash"),
                    code_fp=(prev or {}).get("code_fp"),
                    ok=False,
                    error=_ERR_PENDING_SETTLE,
                )
            else:
                summary["errors"] += 1
                summary["verify_failed"] += 1
                summary["last_error"] = err or "clear_unverified"
                _upsert_door_sync(
                    conn,
                    door_id=door_id,
                    user_id=uid,
                    cred_hash=(prev or {}).get("cred_hash"),
                    code_fp=(prev or {}).get("code_fp"),
                    ok=False,
                    error=summary["last_error"],
                )
            _usercode_pause()
            continue

        pin = want["pin"]
        fp = want["code_fp"]
        # Healthy slot: skip unless force=True (full rewrite). rewrite_lock alone
        # only retries stale / pending / fp-drift (better under flaky RF).
        if (
            not force
            and prev
            and prev.get("code_fp") == fp
            and prev.get("last_sync_ok")
        ):
            summary["unchanged"] += 1
            continue

        ok, err, attempts = _set_and_verify_usercode(ha, entity, slot, pin, fp)
        summary["set_attempts"] += int(attempts or 0)
        if ok:
            summary["verified"] += 1
            summary["set"] += 1
            _upsert_door_sync(
                conn,
                door_id=door_id,
                user_id=uid,
                cred_hash=want.get("cred_hash"),
                code_fp=fp,
                ok=True,
                error=None,
            )
        elif _is_pending_settle_error(err):
            # HTTP OK / in-flight — keep desired fp; Check later or online retry.
            summary["pending_settle"] = int(summary.get("pending_settle") or 0) + 1
            summary["set"] += 1  # write was accepted; settle pending
            summary["last_error"] = _ERR_PENDING_SETTLE
            _upsert_door_sync(
                conn,
                door_id=door_id,
                user_id=uid,
                cred_hash=want.get("cred_hash"),
                code_fp=fp,
                ok=False,
                error=_ERR_PENDING_SETTLE,
            )
        else:
            summary["verify_failed"] += 1
            summary["errors"] += 1
            summary["last_error"] = err
            _upsert_door_sync(
                conn,
                door_id=door_id,
                user_id=uid,
                cred_hash=want.get("cred_hash"),
                code_fp=(prev or {}).get("code_fp"),
                ok=False,
                error=err,
            )
        _usercode_pause()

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
