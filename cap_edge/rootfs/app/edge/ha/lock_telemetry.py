"""Z-Wave lock auxiliary telemetry: battery, jammed, keypad notifications."""
from __future__ import annotations

import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from edge.ha.client import HaClient
from edge.ha.config import HaConfig, load_ha_config
from edge.ha.locks import lock_entity_for_door
from edge.ha.ws_events import fetch_entity_registry


def _list_lock_doors(conn) -> List[Dict[str, Any]]:
    try:
        rows = conn.execute(
            """
            SELECT door_id, name, door_type, ha_lock_entity_id, site_id, customer_id
            FROM doors
            WHERE (status_flag IS NULL OR status_flag != 'deleted')
              AND COALESCE(is_active, 1) = 1
            """
        ).fetchall()
    except Exception:
        return []
    out = []
    for r in rows:
        lock = ""
        try:
            lock = str(r["ha_lock_entity_id"] or "").strip()
        except Exception:
            lock = ""
        if not lock:
            lock = lock_entity_for_door(conn, r["door_id"])
        if lock.lower().startswith("lock."):
            out.append(
                {
                    "door_id": str(r["door_id"]),
                    "name": r["name"],
                    "ha_lock_entity_id": lock,
                    "site_id": r["site_id"],
                    "customer_id": r["customer_id"] if "customer_id" in r.keys() else None,
                }
            )
    return out


def door_id_for_lock_entity(conn, entity_id: str) -> Optional[str]:
    eid = (entity_id or "").strip().lower()
    if not eid.startswith("lock."):
        return None
    for d in _list_lock_doors(conn):
        if str(d["ha_lock_entity_id"]).strip().lower() == eid:
            return d["door_id"]
    return None


def resolve_aux_entities(
    cfg: HaConfig, lock_entity_id: str
) -> Tuple[Optional[str], Optional[str]]:
    """
    Find battery sensor + jammed binary_sensor on the same HA device as the lock.
    Returns (battery_entity_id, jam_entity_id).
    """
    lock_eid = (lock_entity_id or "").strip()
    if not lock_eid:
        return None, None
    registry = fetch_entity_registry(cfg)
    if not registry:
        return None, None
    device_id = None
    for ent in registry:
        if not isinstance(ent, dict):
            continue
        if str(ent.get("entity_id") or "") == lock_eid:
            device_id = ent.get("device_id")
            break
    if not device_id:
        return None, None
    battery = None
    jammed = None
    for ent in registry:
        if not isinstance(ent, dict):
            continue
        if ent.get("device_id") != device_id:
            continue
        eid = str(ent.get("entity_id") or "")
        el = eid.lower()
        # Prefer explicit names; fall back to domain.
        if eid.startswith("sensor.") and (
            "battery" in el or ent.get("original_device_class") == "battery"
            or ent.get("device_class") == "battery"
        ):
            if not battery:
                battery = eid
        if eid.startswith("binary_sensor.") and (
            "jam" in el or "jammed" in el
        ):
            jammed = eid
    return battery, jammed


def user_for_lock_slot(conn, door_id: str, slot: int) -> Optional[Dict[str, Any]]:
    try:
        row = conn.execute(
            """
            SELECT s.user_id, u.name, u.first_name, u.last_name, u.username
            FROM door_lock_slots s
            LEFT JOIN users u ON u.user_id = s.user_id
            WHERE s.door_id = ? AND s.slot = ?
            """,
            (str(door_id), int(slot)),
        ).fetchone()
    except Exception:
        return None
    if not row:
        return None
    name = (
        (row["name"] or "").strip()
        or f"{(row['first_name'] or '').strip()} {(row['last_name'] or '').strip()}".strip()
        or (row["username"] or "").strip()
        or f"User {row['user_id']}"
    )
    return {"user_id": int(row["user_id"]), "name": name}


class LockTelemetryService:
    """Polls battery/jam + handles zwave_js_notification for mapped locks."""

    def __init__(
        self,
        *,
        data_dir,
        replica_conn,
        runtime,
        hub=None,
        event_enqueue: Optional[Callable[[Dict[str, Any]], None]] = None,
        record_access: Optional[Callable[[Dict[str, Any]], None]] = None,
        get_meta: Optional[Callable[[str, Any], Any]] = None,
        log: Optional[Callable[[str], None]] = None,
    ):
        self.data_dir = data_dir
        self.conn = replica_conn
        self.runtime = runtime
        self.hub = hub
        self.event_enqueue = event_enqueue
        self.record_access = record_access
        self.get_meta = get_meta or (lambda k, d=None: d)
        self._log = log or (lambda m: print(m))
        self._aux: Dict[str, Tuple[Optional[str], Optional[str]]] = {}
        self._aux_at = 0.0
        self._lock_device: Dict[str, str] = {}  # lock_entity -> device_id
        self._device_locks: Dict[str, str] = {}  # device_id -> lock_entity

    def _cfg(self) -> HaConfig:
        return load_ha_config(self.data_dir)

    def refresh_aux_map(self, force: bool = False) -> None:
        now = time.time()
        if not force and (now - self._aux_at) < 300 and self._aux:
            return
        cfg = self._cfg()
        if not cfg.ready_for_api():
            return
        doors = _list_lock_doors(self.conn)
        registry = fetch_entity_registry(cfg)
        lock_to_device: Dict[str, str] = {}
        for ent in registry or []:
            if not isinstance(ent, dict):
                continue
            eid = str(ent.get("entity_id") or "")
            if eid.startswith("lock.") and ent.get("device_id"):
                lock_to_device[eid] = str(ent["device_id"])
        self._lock_device = lock_to_device
        self._device_locks = {v: k for k, v in lock_to_device.items()}
        new_aux: Dict[str, Tuple[Optional[str], Optional[str]]] = {}
        for d in doors:
            lock = d["ha_lock_entity_id"]
            bat, jam = resolve_aux_entities(cfg, lock)
            new_aux[d["door_id"]] = (bat, jam)
        self._aux = new_aux
        self._aux_at = now

    def poll_once(self) -> None:
        """Refresh battery % and jammed from HA states."""
        self.refresh_aux_map()
        cfg = self._cfg()
        if not cfg.ready_for_api():
            return
        ha = HaClient(cfg, timeout=8.0)
        for door_id, (bat_eid, jam_eid) in list(self._aux.items()):
            battery_pct = None
            jammed = None
            if bat_eid:
                st, code = ha.request("GET", f"/api/states/{bat_eid}")
                if 200 <= int(code or 0) < 300 and isinstance(st, dict):
                    raw = st.get("state")
                    try:
                        battery_pct = float(raw)
                    except (TypeError, ValueError):
                        battery_pct = None
            if jam_eid:
                st, code = ha.request("GET", f"/api/states/{jam_eid}")
                if 200 <= int(code or 0) < 300 and isinstance(st, dict):
                    jammed = str(st.get("state") or "").lower() in (
                        "on",
                        "true",
                        "jammed",
                    )
            try:
                st = self.runtime.set_lock_telemetry(
                    door_id,
                    battery_pct=battery_pct,
                    lock_jammed=jammed,
                    battery_entity_id=bat_eid,
                    jam_entity_id=jam_eid,
                )
                if st and self.hub:
                    self.hub.publish("door.status", {"door_id": door_id, "status": st})
            except Exception as exc:
                self._log(f"[lock-telemetry] poll door={door_id}: {exc}")

    def _door_for_notification(self, data: Dict[str, Any]) -> Optional[str]:
        device_id = str(data.get("device_id") or "").strip()
        if device_id and device_id in self._device_locks:
            lock_eid = self._device_locks[device_id]
            return door_id_for_lock_entity(self.conn, lock_eid)
        # Fallback: match node via entity id hints in event (rare)
        return None

    def handle_ha_event(self, event_type: str, data: Dict[str, Any]) -> None:
        if event_type == "state_changed":
            self._on_state_changed(data)
            return
        if event_type != "zwave_js_notification":
            return
        self.refresh_aux_map()
        door_id = self._door_for_notification(data)
        if not door_id:
            return
        label = str(
            data.get("event_label") or data.get("label") or ""
        ).strip()
        label_l = label.lower()
        params = data.get("parameters") or {}
        if not isinstance(params, dict):
            params = {}
        slot = params.get("userId")
        if slot is None:
            slot = params.get("userID")
        try:
            slot_i = int(slot) if slot is not None else None
        except (TypeError, ValueError):
            slot_i = None

        if "jam" in label_l:
            st = self.runtime.set_lock_telemetry(door_id, lock_jammed=True)
            if st and self.hub:
                self.hub.publish("door.status", {"door_id": door_id, "status": st})
            self._emit_access(
                door_id,
                granted=False,
                reason=f"Lock jammed ({label})",
                kind="lock_jammed",
                user_id=None,
                user_hint=None,
            )
            return

        is_keypad_unlock = "keypad unlock" in label_l
        is_keypad_lock = "keypad lock" in label_l
        is_manual = "manual" in label_l and (
            "lock" in label_l or "unlock" in label_l
        )
        is_rf = "rf " in label_l or "zwave" in label_l
        is_invalid = "invalid" in label_l or "access denied" in label_l

        user = None
        if slot_i is not None and slot_i > 0:
            user = user_for_lock_slot(self.conn, door_id, slot_i)

        if is_keypad_unlock:
            self._emit_access(
                door_id,
                granted=True,
                reason="Keypad unlock"
                + (f" slot {slot_i}" if slot_i else ""),
                kind="keypad_unlock",
                user_id=(user or {}).get("user_id"),
                user_hint=(user or {}).get("name") or (
                    f"Slot {slot_i}" if slot_i else "Keypad"
                ),
            )
            try:
                st = self.runtime.remote_open(
                    door_id,
                    seconds=5.0,
                    source="Z-Wave keypad",
                    queue_board_pulse=False,
                )
                if st and self.hub:
                    self.hub.publish(
                        "door.status", {"door_id": door_id, "status": st}
                    )
            except Exception:
                pass
            return

        if is_keypad_lock or (is_manual and "lock" in label_l and "unlock" not in label_l):
            self._emit_access(
                door_id,
                granted=True,
                reason=label or "Keypad lock",
                kind="keypad_lock",
                user_id=(user or {}).get("user_id"),
                user_hint=(user or {}).get("name") or (
                    f"Slot {slot_i}" if slot_i else "Keypad"
                ),
            )
            return

        if is_invalid:
            self._emit_access(
                door_id,
                granted=False,
                reason=label or "Invalid lock code",
                kind="keypad_deny",
                user_id=None,
                user_hint="Unknown code",
            )
            return

        if is_rf or is_manual:
            self._emit_access(
                door_id,
                granted=True,
                reason=label or "Lock activity",
                kind="lock_activity",
                user_id=None,
                user_hint="Z-Wave",
            )

    def _on_state_changed(self, data: Dict[str, Any]) -> None:
        eid = str(data.get("entity_id") or "")
        new = data.get("new_state") or {}
        if not isinstance(new, dict):
            return
        for door_id, (bat_eid, jam_eid) in list(self._aux.items()):
            if bat_eid and eid == bat_eid:
                try:
                    pct = float(new.get("state"))
                except (TypeError, ValueError):
                    pct = None
                st = self.runtime.set_lock_telemetry(
                    door_id, battery_pct=pct, battery_entity_id=bat_eid
                )
                if st and self.hub:
                    self.hub.publish(
                        "door.status", {"door_id": door_id, "status": st}
                    )
            if jam_eid and eid == jam_eid:
                jammed = str(new.get("state") or "").lower() in (
                    "on",
                    "true",
                    "jammed",
                )
                st = self.runtime.set_lock_telemetry(
                    door_id, lock_jammed=jammed, jam_entity_id=jam_eid
                )
                if st and self.hub:
                    self.hub.publish(
                        "door.status", {"door_id": door_id, "status": st}
                    )

    def _emit_access(
        self,
        door_id: str,
        *,
        granted: bool,
        reason: str,
        kind: str,
        user_id: Optional[int],
        user_hint: Optional[str],
    ) -> None:
        door_name = door_id
        customer_id = self.get_meta("customer_id")
        site_id = self.get_meta("site_id")
        try:
            row = self.conn.execute(
                "SELECT name, customer_id, site_id FROM doors WHERE door_id = ?",
                (door_id,),
            ).fetchone()
            if row:
                door_name = row["name"] or door_id
                if row["customer_id"] is not None:
                    customer_id = row["customer_id"]
                if row["site_id"] is not None:
                    site_id = row["site_id"]
        except Exception:
            pass
        evt = {
            "door_id": door_id,
            "door_name": door_name,
            "granted": bool(granted),
            "reason": reason[:200],
            "user_id": user_id,
            "user_hint": user_hint,
            "source": "Z-Wave keypad",
            "duration_ms": 0,
            "customer_id": customer_id,
            "site_id": site_id,
            "kind": kind,
            "badge": "denied" if not granted and kind == "keypad_deny" else None,
        }
        try:
            if self.event_enqueue:
                self.event_enqueue(evt)
        except Exception:
            pass
        try:
            if self.record_access:
                self.record_access(evt)
        except Exception:
            pass
