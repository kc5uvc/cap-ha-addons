"""Map CAP Edge access → Home Assistant events (+ optional notify).

Primary product path: POST /api/events/cap_access so users write automations.
Optional: site-default notify.* when notify_service is configured.
Never include secrets (PIN/tag/api keys).
"""
from __future__ import annotations

import threading
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from edge.ha.client import HaClient
from edge.ha.config import HA_EVENT_TYPE, HA_STATUS_EVENT_TYPE, HaConfig, load_ha_config


class HaNotifier:
    def __init__(self, data_dir, *, log=print):
        self.data_dir = data_dir
        self.log = log
        self._lock = threading.Lock()
        self._last_key = ""
        self._last_at = 0.0
        self._min_interval_s = 2.0

    def reload_config(self) -> HaConfig:
        return load_ha_config(self.data_dir)

    def emit(self, evt: Dict[str, Any]) -> None:
        """Non-blocking; safe to call from unlock path."""
        if not evt:
            return
        threading.Thread(
            target=self._emit_sync, args=(dict(evt),), daemon=True
        ).start()

    def _event_kind(self, evt: Dict[str, Any]) -> str:
        kind = str(evt.get("kind") or "").strip().lower()
        if kind in ("door_forced", "door_stuck"):
            return kind
        if kind in ("remote_open", "held_unlock", "lock", "deny_all"):
            if kind == "remote_open":
                return "remote_open"
            return kind
        granted = bool(evt.get("granted") or evt.get("access"))
        return "granted" if granted else "denied"

    def _bucket_allowed(self, allowed: List[str], bucket: str) -> bool:
        allowed_set = {str(x).lower() for x in (allowed or [])}
        if bucket in ("door_forced", "door_stuck"):
            return bucket in allowed_set or "denied" in allowed_set
        if bucket == "remote_open":
            return "remote_open" in allowed_set or "granted" in allowed_set
        if bucket in ("held_unlock",):
            return "remote_open" in allowed_set or "granted" in allowed_set
        if bucket in ("lock", "deny_all"):
            return "denied" in allowed_set or "remote_open" in allowed_set
        return bucket in allowed_set

    def _should_emit_event(self, cfg: HaConfig, evt: Dict[str, Any]) -> bool:
        if not cfg.ready_for_events():
            return False
        return self._bucket_allowed(cfg.event_on, self._event_kind(evt))

    def _should_notify(self, cfg: HaConfig, evt: Dict[str, Any]) -> bool:
        if not cfg.ready_for_notify():
            return False
        return self._bucket_allowed(cfg.notify_on, self._event_kind(evt))

    def _rate_limit(self, key: str) -> bool:
        now = time.time()
        with self._lock:
            if key == self._last_key and (now - self._last_at) < self._min_interval_s:
                return False
            self._last_key = key
            self._last_at = now
            return True

    def _build_payload(self, evt: Dict[str, Any]) -> Dict[str, Any]:
        door_name = evt.get("door_name") or evt.get("door_id") or "Door"
        door_id = str(evt.get("door_id") or "")
        granted = bool(evt.get("granted") or evt.get("access"))
        bucket = self._event_kind(evt)
        person = (evt.get("user_hint") or evt.get("user") or "").strip()
        reason = (evt.get("reason") or "").strip()
        source = (evt.get("source") or "CAP Edge").strip()

        if bucket == "door_forced":
            outcome = "denied"
            message = "Door forced open"
        elif bucket == "door_stuck":
            outcome = "denied"
            message = "Door stuck open"
        elif bucket == "remote_open" or (
            granted and str(evt.get("kind") or "") == "remote_open"
        ):
            outcome = "granted"
            message = f"Opened — {person or 'remote'}"
        elif granted:
            outcome = "granted"
            message = f"Granted — {person or 'user'}"
        else:
            outcome = "denied"
            message = f"Denied — {reason or 'access denied'}"

        return {
            "door_id": door_id,
            "door_name": str(door_name),
            "user_id": evt.get("user_id"),
            "user_name": person or None,
            "outcome": outcome,
            "kind": bucket,
            "reason": reason or None,
            "source": source,
            "message": message,
            "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }

    def _emit_sync(self, evt: Dict[str, Any]) -> None:
        try:
            cfg = self.reload_config()
            want_event = self._should_emit_event(cfg, evt)
            want_notify = self._should_notify(cfg, evt)
            if not want_event and not want_notify:
                return

            payload = self._build_payload(evt)
            door_id = payload.get("door_id") or ""
            outcome = payload.get("outcome") or ""
            person = payload.get("user_name") or ""
            reason = (payload.get("reason") or "")[:40]
            rl_key = f"{door_id}:{outcome}:{person}:{reason}"
            if not self._rate_limit(rl_key):
                return

            client = HaClient(cfg)

            if want_event:
                event_type = (cfg.event_type or HA_EVENT_TYPE).strip() or HA_EVENT_TYPE
                body, status = client.fire_event(event_type, payload)
                if status < 200 or status >= 300:
                    self.log(
                        f"[ha] event failed type={event_type} status={status} "
                        f"err={body.get('error') or body}"
                    )

            if want_notify:
                nbody, nstatus = client.notify(
                    cfg.notify_service,
                    title=str(payload.get("door_name") or "Door")[:120],
                    message=str(payload.get("message") or "")[:240],
                    data={
                        "door_id": payload.get("door_id"),
                        "user_id": payload.get("user_id"),
                        "outcome": payload.get("outcome"),
                        "source": payload.get("source"),
                        "tag": "cap_access",
                    },
                )
                if nstatus < 200 or nstatus >= 300:
                    self.log(
                        f"[ha] notify failed status={nstatus} "
                        f"err={nbody.get('error') or nbody}"
                    )
        except Exception as e:
            try:
                self.log(f"[ha] emit error: {e}")
            except Exception:
                pass

    def emit_door_status(
        self,
        door_id: str,
        status: Optional[Dict[str, Any]] = None,
        *,
        door_name: Optional[str] = None,
    ) -> None:
        """Push contact/lock fields to HA so entities update without waiting on poll."""
        if not door_id:
            return
        threading.Thread(
            target=self._emit_door_status_sync,
            args=(str(door_id), dict(status or {}), door_name),
            daemon=True,
        ).start()

    def _emit_door_status_sync(
        self,
        door_id: str,
        status: Dict[str, Any],
        door_name: Optional[str],
    ) -> None:
        try:
            cfg = self.reload_config()
            if not cfg.ready_for_events():
                return
            payload = {
                "door_id": door_id,
                "door_name": (door_name or status.get("name") or door_id),
                "contact_open": bool(status.get("contact_open")),
                "online": bool(status.get("online", True)),
                "held_unlocked": bool(status.get("held_unlocked")),
                "deny_all": bool(status.get("deny_all")),
                "unlocked": bool(status.get("unlocked")),
                "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            }
            client = HaClient(cfg)
            body, http_status = client.fire_event(HA_STATUS_EVENT_TYPE, payload)
            if http_status < 200 or http_status >= 300:
                self.log(
                    f"[ha] status event failed type={HA_STATUS_EVENT_TYPE} "
                    f"status={http_status} err={body.get('error') or body}"
                )
        except Exception as e:
            try:
                self.log(f"[ha] status emit error: {e}")
            except Exception:
                pass

    def test_connection(self) -> Dict[str, Any]:
        cfg = self.reload_config()
        if not (cfg.base_url and cfg.token):
            return {"ok": False, "error": "base_url and token required"}
        client = HaClient(cfg)
        body, status = client.ping()
        if status == 200:
            return {
                "ok": True,
                "ha_message": body.get("message"),
                "status": status,
                "ready_for_events": cfg.ready_for_events(),
                "ready_for_notify": cfg.ready_for_notify(),
            }
        return {
            "ok": False,
            "error": body.get("error") or body.get("message") or f"HTTP {status}",
            "status": status,
        }

    def test_event(self) -> Dict[str, Any]:
        """Fire a one-shot cap_access test event (for dogfood / setup)."""
        cfg = self.reload_config()
        if not cfg.ready_for_events():
            return {
                "ok": False,
                "error": "HA events not ready (enabled + base_url + token + emit_events)",
            }
        client = HaClient(cfg)
        event_type = (cfg.event_type or HA_EVENT_TYPE).strip() or HA_EVENT_TYPE
        payload = {
            "door_id": "test",
            "door_name": "CAP test",
            "user_id": None,
            "user_name": "setup",
            "outcome": "granted",
            "kind": "remote_open",
            "reason": None,
            "source": "CAP Edge test",
            "message": "Test event from CAP Edge",
            "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        body, status = client.fire_event(event_type, payload)
        if status < 200 or status >= 300:
            return {
                "ok": False,
                "error": body.get("error") or body.get("message") or f"HTTP {status}",
                "status": status,
            }
        return {"ok": True, "event_type": event_type, "status": status}
