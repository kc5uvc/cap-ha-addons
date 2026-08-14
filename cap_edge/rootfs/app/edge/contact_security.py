"""Door forced / stuck alerts from contact telemetry (Edge-local).

Forced: contact opens with no recent unlock/REX/remote/held reason (2s grace
for REX audit race). Stuck: contact stays open past per-door stuck_open_seconds
(skipped while held-unlocked — open is intentional).
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

# Wait for late REX/local_access before declaring forced.
FORCED_GRACE_S = 2.0
# Extra walk-through window after strike timer ends.
EXPECT_OPEN_EXTRA_S = 15.0
DEFAULT_STUCK_OPEN_SECONDS = 60
MAX_STUCK_OPEN_SECONDS = 1800


def clamp_stuck_open_seconds(raw) -> int:
    try:
        sec = int(raw)
    except (TypeError, ValueError):
        sec = DEFAULT_STUCK_OPEN_SECONDS
    return max(5, min(sec, MAX_STUCK_OPEN_SECONDS))


def stuck_open_seconds_for_door(replica_conn, door_id: str) -> int:
    try:
        row = replica_conn.execute(
            "SELECT stuck_open_seconds FROM doors WHERE door_id = ?",
            (str(door_id),),
        ).fetchone()
    except Exception:
        return DEFAULT_STUCK_OPEN_SECONDS
    if not row:
        return DEFAULT_STUCK_OPEN_SECONDS
    try:
        val = row["stuck_open_seconds"]
    except (KeyError, IndexError, TypeError):
        val = None
    if val is None:
        return DEFAULT_STUCK_OPEN_SECONDS
    return clamp_stuck_open_seconds(val)


def alert_event(
    door_id: str,
    *,
    kind: str,
    reason: str,
    door_name: Optional[str] = None,
    customer_id=None,
    site_id=None,
) -> Dict[str, Any]:
    return {
        "door_id": str(door_id),
        "door_name": door_name or str(door_id),
        "granted": False,
        "access": False,
        "reason": reason,
        "user_hint": "Contact",
        "user_id": None,
        "source": "CAP Edge",
        "kind": kind,
        "cred_type": "contact",
        "customer_id": customer_id,
        "site_id": site_id,
    }
