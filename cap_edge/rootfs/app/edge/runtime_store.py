"""Per-door runtime state for CAP Edge (virtual simulator + future ESP32 telemetry)."""
from __future__ import annotations

import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional


RUNTIME_SCHEMA = """
CREATE TABLE IF NOT EXISTS door_runtime (
    door_id TEXT PRIMARY KEY,
    online INTEGER NOT NULL DEFAULT 1,
    contact_open INTEGER NOT NULL DEFAULT 0,
    unlock_until REAL,
    last_telemetry_at REAL,
    last_open_at REAL,
    last_open_source TEXT,
    virtual INTEGER NOT NULL DEFAULT 1,
    held_unlocked INTEGER NOT NULL DEFAULT 0,
    deny_all INTEGER NOT NULL DEFAULT 0,
    pending_pulse_until REAL,
    pending_pulse_seconds REAL
);
"""


class RuntimeStore:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(str(path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(RUNTIME_SCHEMA)
        self._migrate()
        self.conn.commit()

    def _migrate(self) -> None:
        cols = {
            r["name"]
            for r in self.conn.execute("PRAGMA table_info(door_runtime)").fetchall()
        }
        if "held_unlocked" not in cols:
            self.conn.execute(
                "ALTER TABLE door_runtime ADD COLUMN held_unlocked INTEGER NOT NULL DEFAULT 0"
            )
        if "deny_all" not in cols:
            self.conn.execute(
                "ALTER TABLE door_runtime ADD COLUMN deny_all INTEGER NOT NULL DEFAULT 0"
            )
        if "pending_pulse_until" not in cols:
            self.conn.execute(
                "ALTER TABLE door_runtime ADD COLUMN pending_pulse_until REAL"
            )
        if "pending_pulse_seconds" not in cols:
            self.conn.execute(
                "ALTER TABLE door_runtime ADD COLUMN pending_pulse_seconds REAL"
            )
        if "expect_open_until" not in cols:
            self.conn.execute(
                "ALTER TABLE door_runtime ADD COLUMN expect_open_until REAL"
            )
        if "contact_open_since" not in cols:
            self.conn.execute(
                "ALTER TABLE door_runtime ADD COLUMN contact_open_since REAL"
            )
        if "stuck_deadline" not in cols:
            self.conn.execute(
                "ALTER TABLE door_runtime ADD COLUMN stuck_deadline REAL"
            )
        if "forced_pending_at" not in cols:
            self.conn.execute(
                "ALTER TABLE door_runtime ADD COLUMN forced_pending_at REAL"
            )
        if "forced_fired" not in cols:
            self.conn.execute(
                "ALTER TABLE door_runtime ADD COLUMN forced_fired INTEGER NOT NULL DEFAULT 0"
            )
        if "stuck_fired" not in cols:
            self.conn.execute(
                "ALTER TABLE door_runtime ADD COLUMN stuck_fired INTEGER NOT NULL DEFAULT 0"
            )
        if "battery_pct" not in cols:
            self.conn.execute(
                "ALTER TABLE door_runtime ADD COLUMN battery_pct REAL"
            )
        if "lock_jammed" not in cols:
            self.conn.execute(
                "ALTER TABLE door_runtime ADD COLUMN lock_jammed INTEGER NOT NULL DEFAULT 0"
            )
        if "unlock_sched_armed" not in cols:
            self.conn.execute(
                "ALTER TABLE door_runtime ADD COLUMN unlock_sched_armed INTEGER NOT NULL DEFAULT 0"
            )
        if "held_by_unlock_schedule" not in cols:
            self.conn.execute(
                "ALTER TABLE door_runtime ADD COLUMN held_by_unlock_schedule INTEGER NOT NULL DEFAULT 0"
            )
        if "ha_battery_entity_id" not in cols:
            self.conn.execute(
                "ALTER TABLE door_runtime ADD COLUMN ha_battery_entity_id TEXT"
            )
        if "ha_jam_entity_id" not in cols:
            self.conn.execute(
                "ALTER TABLE door_runtime ADD COLUMN ha_jam_entity_id TEXT"
            )
        if "ha_lock_miss_streak" not in cols:
            self.conn.execute(
                "ALTER TABLE door_runtime ADD COLUMN ha_lock_miss_streak "
                "INTEGER NOT NULL DEFAULT 0"
            )
        if "ha_lock_state_hold" not in cols:
            self.conn.execute(
                "ALTER TABLE door_runtime ADD COLUMN ha_lock_state_hold TEXT"
            )
        if "ha_lock_last_ok_at" not in cols:
            self.conn.execute(
                "ALTER TABLE door_runtime ADD COLUMN ha_lock_last_ok_at REAL"
            )

    def seed_from_replica(self, replica_conn: sqlite3.Connection) -> int:
        """Ensure a runtime row exists for every replica door. Returns count seeded/kept."""
        rows = replica_conn.execute(
            "SELECT door_id FROM doors WHERE status_flag IS NULL OR status_flag != 'deleted'"
        ).fetchall()
        with self._lock:
            for r in rows:
                door_id = str(r["door_id"] if isinstance(r, sqlite3.Row) else r[0])
                self.conn.execute(
                    """
                    INSERT OR IGNORE INTO door_runtime(door_id, online, contact_open, virtual)
                    VALUES(?, 1, 0, 1)
                    """,
                    (door_id,),
                )
            ids = [str(r["door_id"] if isinstance(r, sqlite3.Row) else r[0]) for r in rows]
            if ids:
                placeholders = ",".join("?" * len(ids))
                self.conn.execute(
                    f"DELETE FROM door_runtime WHERE door_id NOT IN ({placeholders})",
                    ids,
                )
            else:
                self.conn.execute("DELETE FROM door_runtime")
            self.conn.commit()
        return len(ids)

    def list_statuses(self) -> List[Dict[str, Any]]:
        now = time.time()
        with self._lock:
            rows = self.conn.execute("SELECT * FROM door_runtime ORDER BY door_id").fetchall()
        return [self._row_to_status(r, now) for r in rows]

    def get_status(self, door_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM door_runtime WHERE door_id = ?", (str(door_id),)
            ).fetchone()
        if not row:
            return None
        return self._row_to_status(row, time.time())

    def apply_telemetry(
        self,
        door_id: str,
        *,
        online: Optional[bool] = None,
        contact_open: Optional[bool] = None,
        rex: Optional[bool] = None,
    ) -> Optional[Dict[str, Any]]:
        door_id = str(door_id)
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM door_runtime WHERE door_id = ?", (door_id,)
            ).fetchone()
            if not row:
                return None
            online_v = int(row["online"]) if online is None else (1 if online else 0)
            contact_v = (
                int(row["contact_open"])
                if contact_open is None
                else (1 if contact_open else 0)
            )
            self.conn.execute(
                """
                UPDATE door_runtime
                SET online = ?, contact_open = ?, last_telemetry_at = ?, virtual = 0
                WHERE door_id = ?
                """,
                (online_v, contact_v, time.time(), door_id),
            )
            self.conn.commit()
        status = self.get_status(door_id)
        if status is not None and rex:
            status = dict(status)
            status["rex_pressed"] = True
        return status

    def mark_physical(self, door_id: str) -> Optional[Dict[str, Any]]:
        """Board talked to Edge — clear Virtual. Returns status only if it changed."""
        door_id = str(door_id)
        with self._lock:
            row = self.conn.execute(
                "SELECT door_id, online, virtual FROM door_runtime WHERE door_id = ?",
                (door_id,),
            ).fetchone()
            if not row:
                return None
            already = bool(row["online"]) and not bool(row["virtual"])
            if already:
                return None
            self.conn.execute(
                """
                UPDATE door_runtime
                SET online = 1, virtual = 0, last_telemetry_at = ?
                WHERE door_id = ?
                """,
                (time.time(), door_id),
            )
            self.conn.commit()
        return self.get_status(door_id)

    def remote_open(
        self,
        door_id: str,
        seconds: float = 5.0,
        source: str = "CAP Command",
        *,
        queue_board_pulse: bool = True,
    ) -> Optional[Dict[str, Any]]:
        """Momentary unlock for N seconds (does not clear held_unlocked).

        queue_board_pulse: when True, ESP32 may claim a pending pulse via
        /api/doors/claim_open (Command/HA remote open). When False, only
        update Command tile state (e.g. after a badge grant the board already pulsed).
        """
        door_id = str(door_id)
        seconds = max(1.0, min(float(seconds), 300.0))
        until = time.time() + seconds
        # Board has a short window to claim the pulse (poll ~200ms).
        pulse_until = time.time() + min(30.0, max(5.0, seconds + 2.0))
        with self._lock:
            row = self.conn.execute(
                "SELECT door_id FROM door_runtime WHERE door_id = ?", (door_id,)
            ).fetchone()
            if not row:
                return None
            if queue_board_pulse:
                self.conn.execute(
                    """
                    UPDATE door_runtime
                    SET unlock_until = ?, last_open_at = ?, last_open_source = ?,
                        online = 1, virtual = 0,
                        pending_pulse_until = ?, pending_pulse_seconds = ?
                    WHERE door_id = ?
                    """,
                    (until, time.time(), source, pulse_until, seconds, door_id),
                )
            else:
                self.conn.execute(
                    """
                    UPDATE door_runtime
                    SET unlock_until = ?, last_open_at = ?, last_open_source = ?,
                        online = 1, virtual = 0
                    WHERE door_id = ?
                    """,
                    (until, time.time(), source, door_id),
                )
            self.conn.commit()
        st = self.get_status(door_id)
        try:
            self.extend_expect_open(door_id, seconds)
        except Exception:
            pass
        return st

    def claim_pending_pulse(self, door_id: str) -> Optional[Dict[str, Any]]:
        """Atomically claim a queued board pulse. Returns {seconds} or None."""
        door_id = str(door_id)
        now = time.time()
        with self._lock:
            row = self.conn.execute(
                """
                SELECT pending_pulse_until, pending_pulse_seconds
                FROM door_runtime WHERE door_id = ?
                """,
                (door_id,),
            ).fetchone()
            if not row:
                return None
            until = row["pending_pulse_until"]
            if until is None or float(until) < now:
                return None
            try:
                seconds = float(row["pending_pulse_seconds"] or 5.0)
            except (TypeError, ValueError):
                seconds = 5.0
            seconds = max(1.0, min(seconds, 300.0))
            self.conn.execute(
                """
                UPDATE door_runtime
                SET pending_pulse_until = NULL, pending_pulse_seconds = NULL,
                    online = 1, virtual = 0
                WHERE door_id = ?
                """,
                (door_id,),
            )
            self.conn.commit()
        return {"seconds": seconds, "door_id": door_id}

    def set_held_unlocked(
        self, door_id: str, held: bool, source: str = "CAP Command",
        *, by_schedule: bool = False,
    ) -> Optional[Dict[str, Any]]:
        door_id = str(door_id)
        with self._lock:
            row = self.conn.execute(
                "SELECT door_id, held_unlocked, held_by_unlock_schedule FROM door_runtime WHERE door_id = ?",
                (door_id,),
            ).fetchone()
            if not row:
                return None
            if held:
                self.conn.execute(
                    """
                    UPDATE door_runtime
                    SET held_unlocked = 1, unlock_until = NULL,
                        last_open_at = ?, last_open_source = ?, online = 1,
                        stuck_deadline = NULL, forced_pending_at = NULL,
                        held_by_unlock_schedule = ?
                    WHERE door_id = ?
                    """,
                    (time.time(), source, 1 if by_schedule else 0, door_id),
                )
            else:
                # Schedule release only clears holds it owns.
                if by_schedule and not (
                    row["held_by_unlock_schedule"]
                    if "held_by_unlock_schedule" in row.keys()
                    else 0
                ):
                    return self.get_status(door_id)
                self.conn.execute(
                    """
                    UPDATE door_runtime
                    SET held_unlocked = 0, unlock_until = NULL,
                        last_open_source = ?,
                        held_by_unlock_schedule = 0
                    WHERE door_id = ?
                    """,
                    (source, door_id),
                )
            self.conn.commit()
        return self.get_status(door_id)

    def set_unlock_schedule_arm(self, door_id: str, armed: bool) -> None:
        door_id = str(door_id)
        with self._lock:
            row = self.conn.execute(
                "SELECT door_id FROM door_runtime WHERE door_id = ?", (door_id,)
            ).fetchone()
            if not row:
                return
            self.conn.execute(
                "UPDATE door_runtime SET unlock_sched_armed = ? WHERE door_id = ?",
                (1 if armed else 0, door_id),
            )
            self.conn.commit()

    def clear_unlock_schedule_arm(self, door_id: str) -> None:
        self.set_unlock_schedule_arm(door_id, False)

    def set_deny_all(self, door_id: str, deny: bool) -> Optional[Dict[str, Any]]:
        door_id = str(door_id)
        with self._lock:
            row = self.conn.execute(
                "SELECT door_id FROM door_runtime WHERE door_id = ?", (door_id,)
            ).fetchone()
            if not row:
                return None
            self.conn.execute(
                "UPDATE door_runtime SET deny_all = ? WHERE door_id = ?",
                (1 if deny else 0, door_id),
            )
            self.conn.commit()
        return self.get_status(door_id)

    def extend_expect_open(self, door_id: str, seconds: float = 5.0) -> None:
        """Mark an authorized unlock so a following contact open is not forced."""
        from edge.contact_security import EXPECT_OPEN_EXTRA_S

        door_id = str(door_id)
        seconds = max(1.0, min(float(seconds), 300.0))
        until = time.time() + seconds + EXPECT_OPEN_EXTRA_S
        with self._lock:
            row = self.conn.execute(
                "SELECT expect_open_until, forced_fired FROM door_runtime WHERE door_id = ?",
                (door_id,),
            ).fetchone()
            if not row:
                return
            prev = row["expect_open_until"]
            try:
                prev_f = float(prev) if prev is not None else 0.0
            except (TypeError, ValueError):
                prev_f = 0.0
            new_until = max(prev_f, until)
            # Late REX/grant clears a pending forced before it fires.
            if not row["forced_fired"]:
                self.conn.execute(
                    """
                    UPDATE door_runtime
                    SET expect_open_until = ?, forced_pending_at = NULL
                    WHERE door_id = ?
                    """,
                    (new_until, door_id),
                )
            else:
                self.conn.execute(
                    "UPDATE door_runtime SET expect_open_until = ? WHERE door_id = ?",
                    (new_until, door_id),
                )
            self.conn.commit()

    def evaluate_contact_alerts(
        self,
        door_id: str,
        *,
        stuck_open_seconds: int,
        contact_changed: bool = False,
    ) -> List[Dict[str, Any]]:
        """Forced / stuck evaluation after telemetry or on poll. Returns alert dicts."""
        from edge.contact_security import FORCED_GRACE_S, clamp_stuck_open_seconds

        door_id = str(door_id)
        stuck_s = clamp_stuck_open_seconds(stuck_open_seconds)
        now = time.time()
        events: List[Dict[str, Any]] = []
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM door_runtime WHERE door_id = ?", (door_id,)
            ).fetchone()
            if not row:
                return []

            contact_open = bool(row["contact_open"])
            held = bool(row["held_unlocked"]) if "held_unlocked" in row.keys() else False
            unlock_until = row["unlock_until"]
            try:
                unlock_f = float(unlock_until) if unlock_until is not None else 0.0
            except (TypeError, ValueError):
                unlock_f = 0.0
            try:
                expect_f = (
                    float(row["expect_open_until"])
                    if row["expect_open_until"] is not None
                    else 0.0
                )
            except (TypeError, ValueError, KeyError):
                expect_f = 0.0

            authorized = held or (unlock_f > now) or (expect_f > now)

            if contact_changed and contact_open:
                # Fresh open cycle
                stuck_deadline = None if held else (now + float(stuck_s))
                forced_pending = None
                if held or authorized:
                    forced_pending = None
                else:
                    forced_pending = now + FORCED_GRACE_S
                self.conn.execute(
                    """
                    UPDATE door_runtime
                    SET contact_open_since = ?, stuck_deadline = ?,
                        forced_pending_at = ?, forced_fired = 0, stuck_fired = 0
                    WHERE door_id = ?
                    """,
                    (now, stuck_deadline, forced_pending, door_id),
                )
                self.conn.commit()
                row = self.conn.execute(
                    "SELECT * FROM door_runtime WHERE door_id = ?", (door_id,)
                ).fetchone()

            elif contact_changed and not contact_open:
                self.conn.execute(
                    """
                    UPDATE door_runtime
                    SET contact_open_since = NULL, stuck_deadline = NULL,
                        forced_pending_at = NULL, forced_fired = 0, stuck_fired = 0
                    WHERE door_id = ?
                    """,
                    (door_id,),
                )
                self.conn.commit()
                return []

            if not contact_open:
                return []

            # Refresh stuck deadline if held ends while still open
            if held:
                if row["stuck_deadline"] is not None or row["forced_pending_at"] is not None:
                    self.conn.execute(
                        """
                        UPDATE door_runtime
                        SET stuck_deadline = NULL, forced_pending_at = NULL
                        WHERE door_id = ?
                        """,
                        (door_id,),
                    )
                    self.conn.commit()
                return []

            # Authorized while open cancels pending forced
            if authorized and row["forced_pending_at"] is not None and not row["forced_fired"]:
                self.conn.execute(
                    "UPDATE door_runtime SET forced_pending_at = NULL WHERE door_id = ?",
                    (door_id,),
                )
                self.conn.commit()
                row = self.conn.execute(
                    "SELECT * FROM door_runtime WHERE door_id = ?", (door_id,)
                ).fetchone()

            # Ensure stuck timer exists when open (e.g. reboot mid-open)
            if row["stuck_deadline"] is None and not row["stuck_fired"]:
                since = row["contact_open_since"] or now
                self.conn.execute(
                    """
                    UPDATE door_runtime
                    SET contact_open_since = ?, stuck_deadline = ?
                    WHERE door_id = ?
                    """,
                    (since, float(since) + float(stuck_s), door_id),
                )
                self.conn.commit()
                row = self.conn.execute(
                    "SELECT * FROM door_runtime WHERE door_id = ?", (door_id,)
                ).fetchone()

            pending = row["forced_pending_at"]
            if (
                pending is not None
                and not row["forced_fired"]
                and float(pending) <= now
                and not authorized
            ):
                self.conn.execute(
                    """
                    UPDATE door_runtime
                    SET forced_fired = 1, forced_pending_at = NULL
                    WHERE door_id = ?
                    """,
                    (door_id,),
                )
                self.conn.commit()
                events.append({"kind": "door_forced", "door_id": door_id})

            deadline = row["stuck_deadline"]
            if (
                deadline is not None
                and not row["stuck_fired"]
                and float(deadline) <= now
            ):
                self.conn.execute(
                    """
                    UPDATE door_runtime
                    SET stuck_fired = 1, stuck_deadline = NULL
                    WHERE door_id = ?
                    """,
                    (door_id,),
                )
                self.conn.commit()
                events.append({"kind": "door_stuck", "door_id": door_id})

        return events

    def poll_contact_alerts(
        self, stuck_seconds_by_door: Dict[str, int]
    ) -> List[Dict[str, Any]]:
        """Sweep open doors for deferred forced / stuck timers."""
        with self._lock:
            rows = self.conn.execute(
                """
                SELECT door_id FROM door_runtime
                WHERE contact_open = 1
                   OR forced_pending_at IS NOT NULL
                   OR stuck_deadline IS NOT NULL
                """
            ).fetchall()
        out: List[Dict[str, Any]] = []
        for r in rows:
            door_id = str(r["door_id"])
            stuck = stuck_seconds_by_door.get(door_id, 60)
            out.extend(
                self.evaluate_contact_alerts(
                    door_id, stuck_open_seconds=stuck, contact_changed=False
                )
            )
        return out

    def is_deny_all(self, door_id: str) -> bool:
        with self._lock:
            row = self.conn.execute(
                "SELECT deny_all FROM door_runtime WHERE door_id = ?",
                (str(door_id),),
            ).fetchone()
        return bool(row and row["deny_all"])

    def set_lock_telemetry(
        self,
        door_id: str,
        *,
        battery_pct=None,
        lock_jammed=None,
        battery_entity_id=None,
        jam_entity_id=None,
    ) -> Optional[Dict[str, Any]]:
        """Persist Z-Wave aux telemetry (battery / jammed). None args leave prior value."""
        door_id = str(door_id)
        with self._lock:
            self.conn.execute(
                """
                INSERT OR IGNORE INTO door_runtime(door_id, online, contact_open, virtual)
                VALUES(?, 1, 0, 0)
                """,
                (door_id,),
            )
            row = self.conn.execute(
                "SELECT * FROM door_runtime WHERE door_id = ?", (door_id,)
            ).fetchone()
            if not row:
                return None
            sets = []
            vals = []
            if battery_pct is not None:
                try:
                    sets.append("battery_pct = ?")
                    vals.append(float(battery_pct))
                except (TypeError, ValueError):
                    pass
            if lock_jammed is not None:
                sets.append("lock_jammed = ?")
                vals.append(1 if lock_jammed else 0)
            if battery_entity_id is not None:
                sets.append("ha_battery_entity_id = ?")
                vals.append(str(battery_entity_id)[:128] or None)
            if jam_entity_id is not None:
                sets.append("ha_jam_entity_id = ?")
                vals.append(str(jam_entity_id)[:128] or None)
            if sets:
                vals.append(door_id)
                self.conn.execute(
                    f"UPDATE door_runtime SET {', '.join(sets)} WHERE door_id = ?",
                    vals,
                )
                self.conn.commit()
            row = self.conn.execute(
                "SELECT * FROM door_runtime WHERE door_id = ?", (door_id,)
            ).fetchone()
        return self._row_to_status(row, time.time()) if row else None

    def _row_to_status(self, row: sqlite3.Row, now: float) -> Dict[str, Any]:
        unlock_until = row["unlock_until"]
        held = bool(row["held_unlocked"]) if "held_unlocked" in row.keys() else False
        deny = bool(row["deny_all"]) if "deny_all" in row.keys() else False
        momentary = bool(unlock_until and float(unlock_until) > now)
        unlocked = held or momentary
        keys = row.keys()
        forced = bool(row["forced_fired"]) if "forced_fired" in keys else False
        stuck = bool(row["stuck_fired"]) if "stuck_fired" in keys else False
        pending_forced = False
        if "forced_pending_at" in keys and row["forced_pending_at"] is not None:
            pending_forced = True
        battery_pct = None
        if "battery_pct" in keys and row["battery_pct"] is not None:
            try:
                battery_pct = float(row["battery_pct"])
            except (TypeError, ValueError):
                battery_pct = None
        jammed = bool(row["lock_jammed"]) if "lock_jammed" in keys else False
        bat_eid = None
        if "ha_battery_entity_id" in keys and row["ha_battery_entity_id"]:
            bat_eid = str(row["ha_battery_entity_id"])
        jam_eid = None
        if "ha_jam_entity_id" in keys and row["ha_jam_entity_id"]:
            jam_eid = str(row["ha_jam_entity_id"])
        return {
            "door_id": row["door_id"],
            "online": bool(row["online"]),
            "contact_open": bool(row["contact_open"]),
            "unlocked": unlocked,
            "held_unlocked": held,
            "held_by_unlock_schedule": bool(
                row["held_by_unlock_schedule"]
            )
            if "held_by_unlock_schedule" in keys
            else False,
            "unlock_sched_armed": bool(row["unlock_sched_armed"])
            if "unlock_sched_armed" in keys
            else False,
            "momentary_unlock": momentary,
            "deny_all": deny,
            "unlock_until": unlock_until if momentary else None,
            "last_telemetry_at": row["last_telemetry_at"],
            "last_open_at": row["last_open_at"],
            "last_open_source": row["last_open_source"],
            "virtual": bool(row["virtual"]),
            "door_forced": forced or pending_forced,
            "door_stuck": stuck,
            "battery_pct": battery_pct,
            "lock_jammed": jammed,
            "ha_battery_entity_id": bat_eid,
            "ha_jam_entity_id": jam_eid,
            "ha_lock_miss_streak": (
                int(row["ha_lock_miss_streak"])
                if "ha_lock_miss_streak" in keys and row["ha_lock_miss_streak"] is not None
                else 0
            ),
            "ha_lock_last_ok_at": (
                float(row["ha_lock_last_ok_at"])
                if "ha_lock_last_ok_at" in keys and row["ha_lock_last_ok_at"] is not None
                else None
            ),
        }

    def note_ha_lock_poll(
        self,
        door_id: str,
        *,
        online: bool,
        state: Optional[str] = None,
        offline_after_misses: int = 3,
    ) -> Dict[str, Any]:
        """
        Debounce HA lock offline: require consecutive bad polls before Command
        shows HA offline. Holds last good lock/unlock state during the grace.
        """
        door_id = str(door_id)
        state_n = (state or "").strip().lower() or None
        good = bool(online) and state_n not in (None, "unavailable", "unknown", "")
        threshold = max(1, int(offline_after_misses or 3))
        now = time.time()
        with self._lock:
            self.conn.execute(
                """
                INSERT OR IGNORE INTO door_runtime(door_id, online, contact_open, virtual)
                VALUES(?, 1, 0, 0)
                """,
                (door_id,),
            )
            row = self.conn.execute(
                "SELECT * FROM door_runtime WHERE door_id = ?", (door_id,)
            ).fetchone()
            if not row:
                return {
                    "online": bool(online),
                    "state": state_n,
                    "miss_streak": 0,
                    "held": False,
                    "last_ok_at": None,
                }
            keys = row.keys()
            hold = None
            if "ha_lock_state_hold" in keys and row["ha_lock_state_hold"]:
                hold = str(row["ha_lock_state_hold"]).strip().lower() or None
            prev_streak = 0
            if "ha_lock_miss_streak" in keys and row["ha_lock_miss_streak"] is not None:
                try:
                    prev_streak = int(row["ha_lock_miss_streak"])
                except (TypeError, ValueError):
                    prev_streak = 0
            last_ok = None
            if "ha_lock_last_ok_at" in keys and row["ha_lock_last_ok_at"] is not None:
                try:
                    last_ok = float(row["ha_lock_last_ok_at"])
                except (TypeError, ValueError):
                    last_ok = None

            if good:
                self.conn.execute(
                    """
                    UPDATE door_runtime
                    SET ha_lock_miss_streak = 0,
                        ha_lock_state_hold = ?,
                        ha_lock_last_ok_at = ?
                    WHERE door_id = ?
                    """,
                    (state_n, now, door_id),
                )
                self.conn.commit()
                return {
                    "online": True,
                    "state": state_n,
                    "miss_streak": 0,
                    "held": False,
                    "last_ok_at": now,
                }

            streak = prev_streak + 1
            self.conn.execute(
                """
                UPDATE door_runtime
                SET ha_lock_miss_streak = ?
                WHERE door_id = ?
                """,
                (streak, door_id),
            )
            self.conn.commit()
            # Hold last good presentation until threshold crossed.
            if streak < threshold and hold:
                return {
                    "online": True,
                    "state": hold,
                    "miss_streak": streak,
                    "held": True,
                    "last_ok_at": last_ok,
                }
            return {
                "online": False,
                "state": state_n or hold,
                "miss_streak": streak,
                "held": False,
                "last_ok_at": last_ok,
            }
