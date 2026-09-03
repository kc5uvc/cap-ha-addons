"""Z-Wave lock auxiliary telemetry: battery, jammed, keypad / unlock notifications."""
from __future__ import annotations

import re
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from edge.ha.client import HaClient
from edge.ha.config import HaConfig, load_ha_config
from edge.ha.locks import lock_entity_for_door
from edge.ha.ws_events import fetch_entity_registry

# Z-Wave Notification CC — Access Control (type 6) event ids.
# https://zwave-js.github.io/node-zwave-js/#/api/node?id=quotnotificationquot
_AC_TYPE = 6
_AC_MANUAL_LOCK = 1
_AC_MANUAL_UNLOCK = 2
_AC_RF_LOCK = 3
_AC_RF_UNLOCK = 4
_AC_KEYPAD_LOCK = 5
_AC_KEYPAD_UNLOCK = 6
_AC_AUTO_LOCK = 9
_AC_JAMMED = 11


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


def _parse_node_id(unique_id: str) -> Optional[int]:
    """Best-effort node id from zwave_js entity unique_id."""
    raw = (unique_id or "").strip()
    if not raw:
        return None
    # Common: "{home_id}-{node_id}" or "{home_id}.{node_id}.…"
    m = re.match(r"^\d+[.\-](\d+)\b", raw)
    if m:
        try:
            return int(m.group(1))
        except ValueError:
            return None
    m = re.search(r"(?:^|[.\-_])node[_-]?(\d+)\b", raw, re.I)
    if m:
        try:
            return int(m.group(1))
        except ValueError:
            return None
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
        if eid.startswith("sensor.") and (
            "battery" in el
            or ent.get("original_device_class") == "battery"
            or ent.get("device_class") == "battery"
        ):
            if not battery:
                battery = eid
        if eid.startswith("binary_sensor.") and ("jam" in el or "jammed" in el):
            jammed = eid
    return battery, jammed


def user_for_lock_slot(conn, door_id: str, slot: int) -> Optional[Dict[str, Any]]:
    try:
        row = conn.execute(
            """
            SELECT s.user_id, u.name, u.first_name, u.last_name, u.username
            FROM doors d
            JOIN site_user_lock_slots s ON s.site_id = d.site_id AND s.slot = ?
            LEFT JOIN users u ON u.user_id = s.user_id
            WHERE d.door_id = ?
            """,
            (int(slot), str(door_id)),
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


def _notification_slot(params: Dict[str, Any]) -> Optional[int]:
    if not isinstance(params, dict):
        return None
    for key in ("userId", "userID", "user_id", "userid"):
        if key in params and params.get(key) is not None:
            try:
                return int(params.get(key))
            except (TypeError, ValueError):
                continue
    return None


def classify_access_control(
    *, event_type: Optional[int], event_label: str
) -> Optional[str]:
    """
    Return kind: keypad_unlock | keypad_lock | keypad_deny | lock_activity | lock_jammed
    Prefer numeric Access Control event ids; fall back to English labels.
    """
    label_l = (event_label or "").strip().lower()
    try:
        ev = int(event_type) if event_type is not None else None
    except (TypeError, ValueError):
        ev = None

    if ev == _AC_JAMMED or "jam" in label_l:
        return "lock_jammed"
    if ev == _AC_KEYPAD_UNLOCK or "keypad unlock" in label_l:
        return "keypad_unlock"
    if ev == _AC_KEYPAD_LOCK or "keypad lock" in label_l:
        return "keypad_lock"
    if ev == _AC_MANUAL_UNLOCK or (
        "manual" in label_l and "unlock" in label_l
    ):
        return "lock_activity"
    if ev == _AC_MANUAL_LOCK or (
        "manual" in label_l and "lock" in label_l and "unlock" not in label_l
    ):
        return "keypad_lock"
    if ev == _AC_RF_UNLOCK or (
        ("rf " in label_l or "rf unlock" in label_l or "zwave" in label_l)
        and "unlock" in label_l
    ):
        return "lock_activity"
    if ev == _AC_RF_LOCK or (
        ("rf " in label_l or "rf lock" in label_l) and "unlock" not in label_l
    ):
        return "keypad_lock"
    if ev == _AC_AUTO_LOCK:
        return "keypad_lock"
    if "invalid" in label_l or "access denied" in label_l:
        return "keypad_deny"
    # Broad unlock/lock labels some firmwares use without "keypad".
    if "unlock" in label_l and ("keypad" in label_l or "code" in label_l or "pin" in label_l):
        return "keypad_unlock"
    if "lock" in label_l and "unlock" not in label_l and (
        "keypad" in label_l or "code" in label_l
    ):
        return "keypad_lock"
    return None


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
        urgent_flush: Optional[Callable[[], None]] = None,
        get_meta: Optional[Callable[[str, Any], Any]] = None,
        log: Optional[Callable[[str], None]] = None,
        on_lock_online: Optional[Callable[[str], None]] = None,
    ):
        self.data_dir = data_dir
        self.conn = replica_conn
        self.runtime = runtime
        self.hub = hub
        self.event_enqueue = event_enqueue
        self.record_access = record_access
        self.urgent_flush = urgent_flush
        self.get_meta = get_meta or (lambda k, d=None: d)
        self._log = log or (lambda m: print(m))
        self.on_lock_online = on_lock_online
        self._online_retry_at: Dict[str, float] = {}
        self._aux: Dict[str, Tuple[Optional[str], Optional[str]]] = {}
        self._aux_at = 0.0
        self._lock_device: Dict[str, str] = {}  # lock_entity -> device_id
        self._device_locks: Dict[str, str] = {}  # device_id -> lock_entity (CAP mapped)
        self._node_locks: Dict[int, str] = {}  # node_id -> lock_entity (CAP mapped)
        self._recent_emit: Dict[str, float] = {}  # door_id -> monotonic
        self._drop_log_at = 0.0

    def _cfg(self) -> HaConfig:
        return load_ha_config(self.data_dir)

    def refresh_aux_map(self, force: bool = False) -> None:
        now = time.time()
        # Do not cache an empty device map for 5 minutes — notifications would be dropped.
        have_device_map = bool(self._device_locks or self._node_locks)
        if (
            not force
            and (now - self._aux_at) < 300
            and self._aux
            and have_device_map
        ):
            return
        cfg = self._cfg()
        if not cfg.ready_for_api():
            return
        doors = _list_lock_doors(self.conn)
        mapped_locks = {
            str(d["ha_lock_entity_id"]).strip(): d["door_id"] for d in doors
        }
        registry = fetch_entity_registry(cfg)
        lock_to_device: Dict[str, str] = {}
        node_to_lock: Dict[int, str] = {}
        for ent in registry or []:
            if not isinstance(ent, dict):
                continue
            eid = str(ent.get("entity_id") or "").strip()
            if not eid.startswith("lock."):
                continue
            if eid not in mapped_locks and eid.lower() not in {
                k.lower() for k in mapped_locks
            }:
                # Only index CAP-mapped locks (case-insensitive match).
                matched = None
                for mk in mapped_locks:
                    if mk.lower() == eid.lower():
                        matched = mk
                        break
                if not matched:
                    continue
                eid = matched
            if ent.get("device_id"):
                lock_to_device[eid] = str(ent["device_id"])
            node = _parse_node_id(str(ent.get("unique_id") or ""))
            if node is not None:
                node_to_lock[node] = eid
        # Also index any mapped lock whose registry row used different casing.
        for mk in mapped_locks:
            if mk in lock_to_device:
                continue
            for ent in registry or []:
                if not isinstance(ent, dict):
                    continue
                eid = str(ent.get("entity_id") or "").strip()
                if eid.lower() == mk.lower() and ent.get("device_id"):
                    lock_to_device[mk] = str(ent["device_id"])
                    node = _parse_node_id(str(ent.get("unique_id") or ""))
                    if node is not None:
                        node_to_lock[node] = mk
                    break

        self._lock_device = lock_to_device
        self._device_locks = {v: k for k, v in lock_to_device.items()}
        self._node_locks = node_to_lock
        new_aux: Dict[str, Tuple[Optional[str], Optional[str]]] = {}
        for d in doors:
            lock = d["ha_lock_entity_id"]
            bat, jam = resolve_aux_entities(cfg, lock)
            new_aux[d["door_id"]] = (bat, jam)
        self._aux = new_aux
        self._aux_at = now
        if doors and not (self._device_locks or self._node_locks):
            self._log(
                "[lock-telemetry] mapped locks present but no HA device/node map yet "
                f"(doors={len(doors)} registry={len(registry or [])})"
            )

    def poll_once(self) -> None:
        """Refresh battery % and jammed from HA states."""
        self.refresh_aux_map(force=True)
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

        node_raw = data.get("node_id")
        try:
            node_id = int(node_raw) if node_raw is not None else None
        except (TypeError, ValueError):
            node_id = None
        if node_id is not None and node_id in self._node_locks:
            return door_id_for_lock_entity(self.conn, self._node_locks[node_id])

        # Some payloads include entity_id directly.
        eid = str(data.get("entity_id") or data.get("lock_entity_id") or "").strip()
        if eid.startswith("lock."):
            return door_id_for_lock_entity(self.conn, eid)
        return None

    def _log_drop(self, data: Dict[str, Any], why: str) -> None:
        now = time.time()
        if now - self._drop_log_at < 15:
            return
        self._drop_log_at = now
        self._log(
            "[lock-telemetry] drop notification "
            f"why={why} device_id={data.get('device_id')!r} "
            f"node_id={data.get('node_id')!r} "
            f"label={data.get('event_label') or data.get('label')!r} "
            f"type={data.get('type')!r} event={data.get('event')!r}"
        )

    def handle_ha_event(self, event_type: str, data: Dict[str, Any]) -> None:
        if event_type == "state_changed":
            self._on_state_changed(data)
            return
        if event_type != "zwave_js_notification":
            return
        self.refresh_aux_map()
        door_id = self._door_for_notification(data)
        if not door_id:
            self._log_drop(data, "no_mapped_door")
            return

        label = str(data.get("event_label") or data.get("label") or "").strip()
        # Prefer Access Control event_label; `label` is often just "Access Control".
        event_label = str(data.get("event_label") or "").strip() or label
        try:
            ntype = int(data.get("type")) if data.get("type") is not None else None
        except (TypeError, ValueError):
            ntype = None
        try:
            nev = int(data.get("event")) if data.get("event") is not None else None
        except (TypeError, ValueError):
            nev = None

        # Only classify Access Control (type 6) by event id; other CCs use labels.
        kind = None
        if ntype == _AC_TYPE or ntype is None:
            kind = classify_access_control(event_type=nev, event_label=event_label)
        else:
            kind = classify_access_control(event_type=None, event_label=event_label)
        if not kind:
            self._log_drop(data, "unclassified")
            return

        params = data.get("parameters") or {}
        if not isinstance(params, dict):
            params = {}
        slot_i = _notification_slot(params)
        user = None
        if slot_i is not None and slot_i > 0:
            user = user_for_lock_slot(self.conn, door_id, slot_i)

        if kind == "lock_jammed":
            st = self.runtime.set_lock_telemetry(door_id, lock_jammed=True)
            if st and self.hub:
                self.hub.publish("door.status", {"door_id": door_id, "status": st})
            self._emit_access(
                door_id,
                granted=False,
                reason=f"Lock jammed ({event_label or 'jam'})",
                kind="lock_jammed",
                user_id=None,
                user_hint=None,
            )
            return

        if kind == "keypad_unlock":
            self._emit_access(
                door_id,
                granted=True,
                reason="Keypad unlock"
                + (f" slot {slot_i}" if slot_i else ""),
                kind="keypad_unlock",
                user_id=(user or {}).get("user_id"),
                user_hint=(user or {}).get("name")
                or (f"Slot {slot_i}" if slot_i else "Keypad"),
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

        if kind == "keypad_lock":
            self._emit_access(
                door_id,
                granted=True,
                reason=event_label or "Keypad lock",
                kind="keypad_lock",
                user_id=(user or {}).get("user_id"),
                user_hint=(user or {}).get("name")
                or (f"Slot {slot_i}" if slot_i else "Keypad"),
            )
            return

        if kind == "keypad_deny":
            self._emit_access(
                door_id,
                granted=False,
                reason=event_label or "Invalid lock code",
                kind="keypad_deny",
                user_id=None,
                user_hint="Unknown code",
            )
            return

        # lock_activity (manual / RF unlock etc.)
        self._emit_access(
            door_id,
            granted=True,
            reason=event_label or "Lock activity",
            kind="lock_activity",
            user_id=None,
            user_hint="Z-Wave",
        )

    def _on_state_changed(self, data: Dict[str, Any]) -> None:
        eid = str(data.get("entity_id") or "")
        new = data.get("new_state") or {}
        old = data.get("old_state") or {}
        if not isinstance(new, dict):
            return

        # Fallback: lock entity unlocked/locked when Notification CC is missing.
        if eid.lower().startswith("lock."):
            door_id = door_id_for_lock_entity(self.conn, eid)
            if door_id:
                new_st = str(new.get("state") or "").lower()
                old_st = (
                    str(old.get("state") or "").lower()
                    if isinstance(old, dict)
                    else ""
                )
                deadish = ("unavailable", "unknown", "")
                was_dead = old_st in deadish
                now_dead = new_st in deadish
                if now_dead and not was_dead:
                    self._emit_access(
                        door_id,
                        granted=False,
                        reason=f"HA lock offline ({eid})",
                        kind="ha_lock_offline",
                        user_id=None,
                        user_hint="Z-Wave node unavailable",
                    )
                elif was_dead and not now_dead and new_st:
                    self._emit_access(
                        door_id,
                        granted=True,
                        reason=f"HA lock back online ({eid})",
                        kind="ha_lock_online",
                        user_id=None,
                        user_hint="Z-Wave",
                    )
                    # Retry queued PIN sync (pending_settle / ha_lock_unavailable).
                    cb = getattr(self, "on_lock_online", None)
                    if callable(cb):
                        now_m = time.monotonic()
                        last = float(self._online_retry_at.get(door_id) or 0)
                        if now_m - last >= 30.0:
                            self._online_retry_at[door_id] = now_m
                            try:
                                cb(str(door_id))
                            except Exception as exc:
                                self._log(f"[lock-telemetry] on_lock_online: {exc}")
                elif new_st == "unlocked" and old_st == "locked":
                    if not self._recently_emitted(door_id):
                        self._emit_access(
                            door_id,
                            granted=True,
                            reason="Lock unlocked (HA state)",
                            kind="lock_activity",
                            user_id=None,
                            user_hint="Z-Wave",
                        )
                elif new_st == "locked" and old_st == "unlocked":
                    if not self._recently_emitted(door_id):
                        self._emit_access(
                            door_id,
                            granted=True,
                            reason="Lock locked (HA state)",
                            kind="keypad_lock",
                            user_id=None,
                            user_hint="Z-Wave",
                        )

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

    def _recently_emitted(self, door_id: str, window_sec: float = 4.0) -> bool:
        t = self._recent_emit.get(str(door_id))
        if t is None:
            return False
        return (time.monotonic() - t) < window_sec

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
            "source": (
                "Z-Wave HA"
                if kind in ("ha_lock_offline", "ha_lock_online")
                else "Z-Wave keypad"
            ),
            "duration_ms": 0,
            "customer_id": customer_id,
            "site_id": site_id,
            "kind": kind,
            "cred_type": (
                "PIN"
                if kind in ("keypad_unlock", "keypad_deny", "keypad_lock")
                else "Remote"
                if kind
                in (
                    "lock_activity",
                    "ha_lock_offline",
                    "ha_lock_online",
                )
                else "Tag"
            ),
            "badge": (
                "denied"
                if not granted and kind in ("keypad_deny", "ha_lock_offline")
                else None
            ),
        }
        self._recent_emit[str(door_id)] = time.monotonic()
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
        try:
            if self.urgent_flush:
                self.urgent_flush()
        except Exception:
            pass
        self._log(
            f"[lock-telemetry] logged {kind} door={door_id} "
            f"granted={granted} reason={reason[:80]!r}"
        )
