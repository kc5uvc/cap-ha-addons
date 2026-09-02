"""Site-wide Z-Wave keypad slot ownership (slots 2–30 per site).

Each user with access to any Z-Wave lock on a site owns one slot number across
all locks on that site. CAP never writes slot 1 (lock programming / OEM path).
"""
from __future__ import annotations

import json
from typing import Any, Dict, List, Optional, Set

FIRST_USER_SLOT = 2
MAX_USER_SLOT = 30  # Typical consumer lock limit; documented as hardware cap.


def slot_range():
    return range(FIRST_USER_SLOT, MAX_USER_SLOT + 1)


def ha_lock_from_runtime(raw) -> str:
    settings = raw
    if isinstance(raw, str) and raw.strip():
        try:
            settings = json.loads(raw)
        except Exception:
            settings = {}
    if not isinstance(settings, dict):
        settings = {}
    lock = str(settings.get("ha_lock_entity_id") or "").strip()
    if not lock or "." not in lock:
        return ""
    if not lock.lower().startswith("lock.") or len(lock) > 128:
        return ""
    return lock


def is_zwave_lock_door(door_type: Optional[str], ha_lock_entity_id: Optional[str]) -> bool:
    dtype = str(door_type or "").strip().upper()
    lock = str(ha_lock_entity_id or "").strip()
    if dtype == "ZWAVE":
        return True
    return lock.lower().startswith("lock.")


def zwave_door_ids_from_rows(doors: List[Dict[str, Any]]) -> List[str]:
    out: List[str] = []
    for d in doors or []:
        door_id = str(d.get("door_id") or "").strip()
        if not door_id:
            continue
        lock = str(d.get("ha_lock_entity_id") or "").strip()
        if not lock and d.get("runtime_settings") is not None:
            lock = ha_lock_from_runtime(d.get("runtime_settings"))
        if is_zwave_lock_door(d.get("door_type"), lock):
            out.append(door_id)
    return out


def _users_with_zwave_door_access(
    cursor, customer_id: int, site_id: int, zwave_door_ids: List[str]
) -> Set[int]:
    if not zwave_door_ids:
        return set()
    cid = int(customer_id)
    sid = int(site_id)
    ph = ",".join(["%s"] * len(zwave_door_ids))
    cursor.execute(
        f"""
        SELECT DISTINCT u.user_id
        FROM users u
        WHERE u.customer_id = %s
          AND COALESCE(u.is_active, 1) = 1
          AND (u.status_flag IS NULL OR u.status_flag != 'deleted')
          AND (
                EXISTS (
                    SELECT 1 FROM user_door_overrides udo
                    WHERE udo.user_id = u.user_id
                      AND udo.door_id IN ({ph})
                )
             OR EXISTS (
                    SELECT 1
                    FROM user_group_assignments uga
                    JOIN group_door_rules gdr ON gdr.group_id = uga.group_id
                    WHERE uga.user_id = u.user_id
                      AND gdr.door_id IN ({ph})
                      AND (uga.enabled IS NULL OR uga.enabled = 1)
                )
          )
        """,
        [cid] + zwave_door_ids + zwave_door_ids,
    )
    return {int(r["user_id"]) for r in (cursor.fetchall() or [])}


def reconcile_site_user_lock_slots(
    cursor,
    customer_id: int,
    site_id: int,
    *,
    actor_user_id: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Assign stable keypad slots 2–30 for users with any Z-Wave door access on the site.
    Release slots when the user no longer has access to any Z-Wave door on the site.
    """
    cid = int(customer_id)
    sid = int(site_id)
    summary: Dict[str, Any] = {
        "site_id": sid,
        "assigned": 0,
        "released": 0,
        "overflow": 0,
        "zwave_doors": 0,
    }
    cursor.execute(
        """
        SELECT d.door_id, d.door_type, d.runtime_settings
        FROM doors d
        JOIN sites s ON s.site_id = d.site_id
        WHERE d.site_id = %s AND s.customer_id = %s
          AND (d.status_flag IS NULL OR d.status_flag != 'deleted')
          AND COALESCE(d.is_active, 1) = 1
        """,
        (sid, cid),
    )
    doors = [dict(r) for r in (cursor.fetchall() or [])]
    zwave_ids = zwave_door_ids_from_rows(doors)
    summary["zwave_doors"] = len(zwave_ids)
    need = _users_with_zwave_door_access(cursor, cid, sid, zwave_ids)

    cursor.execute(
        """
        SELECT user_id, slot
        FROM site_user_lock_slots
        WHERE site_id = %s
        """,
        (sid,),
    )
    existing = {int(r["user_id"]): int(r["slot"]) for r in (cursor.fetchall() or [])}
    used_slots = {s for uid, s in existing.items() if uid in need}

    for uid in sorted(existing.keys()):
        if uid not in need:
            cursor.execute(
                "DELETE FROM site_user_lock_slots WHERE site_id = %s AND user_id = %s",
                (sid, uid),
            )
            summary["released"] += 1

    for uid in sorted(need):
        if uid in existing:
            continue
        slot = None
        for s in slot_range():
            if s not in used_slots:
                slot = s
                break
        if slot is None:
            summary["overflow"] += 1
            continue
        used_slots.add(slot)
        cursor.execute(
            """
            INSERT INTO site_user_lock_slots (site_id, user_id, slot, updated_by)
            VALUES (%s, %s, %s, %s)
            """,
            (sid, uid, slot, actor_user_id),
        )
        summary["assigned"] += 1

    return summary


def load_site_user_lock_slots(cursor, site_id: int) -> Dict[int, int]:
    cursor.execute(
        """
        SELECT user_id, slot
        FROM site_user_lock_slots
        WHERE site_id = %s
        """,
        (int(site_id),),
    )
    out: Dict[int, int] = {}
    for row in cursor.fetchall() or []:
        try:
            slot = int(row["slot"])
        except (TypeError, ValueError, KeyError):
            continue
        if slot < FIRST_USER_SLOT or slot > MAX_USER_SLOT:
            continue
        out[int(row["user_id"])] = slot
    return out
