"""Per-door recent access events for CAP Command (ring buffer on disk)."""
from __future__ import annotations

import json
import os
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional


def _coerce_user_id(raw) -> Optional[int]:
    if raw is None or raw is False:
        return None
    if isinstance(raw, str) and not raw.strip():
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def classify_badge(granted: bool, reason: str) -> Optional[str]:
    """Return 'unknown' | 'denied' | None for Command tile badges."""
    if granted:
        return None
    r = (reason or "").lower()
    if "unknown" in r:
        return "unknown"
    if any(
        x in r
        for x in (
            "disabled",
            "expired",
            "inactive",
            "deleted",
            "not assigned",
            "not enabled",
        )
    ):
        return "denied"
    return "denied"


class RecentEventsStore:
    def __init__(
        self,
        path: Path,
        *,
        per_door: int = 20,
        event_stills_dir: Optional[Path] = None,
    ):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.per_door = per_door
        self.event_stills_dir = Path(event_stills_dir) if event_stills_dir else None
        self._lock = threading.RLock()
        self._data: Dict[str, List[Dict[str, Any]]] = {}
        self._load()

    def _load(self) -> None:
        if not self.path.is_file():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                self._data = {
                    str(k): list(v)[-self.per_door :]
                    for k, v in raw.items()
                    if isinstance(v, list)
                }
        except Exception:
            self._data = {}

    def _save(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(
            json.dumps(self._data, separators=(",", ":"), default=str),
            encoding="utf-8",
        )
        tmp.replace(self.path)
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    def record(self, door_id: str, event: Dict[str, Any]) -> Dict[str, Any]:
        door_id = str(door_id)
        granted = bool(event.get("granted"))
        reason = event.get("reason") or ""
        entry = {
            "id": event.get("id") or str(uuid.uuid4()),
            "at": event.get("at") or time.time(),
            "granted": granted,
            "reason": reason,
            "user_hint": event.get("user_hint") or event.get("user"),
            "user_id": _coerce_user_id(event.get("user_id")),
            "photo_url": event.get("photo_url"),
            "source": event.get("source") or "CAP Edge",
            "kind": event.get("kind") or "check_access",
            "cred_type": event.get("cred_type"),
            "badge": event.get("badge")
            if "badge" in event
            else classify_badge(granted, reason),
        }
        if event.get("still_url"):
            entry["still_url"] = event.get("still_url")
        with self._lock:
            buf = self._data.setdefault(door_id, [])
            dropped = []
            if len(buf) >= self.per_door:
                dropped = buf[: len(buf) - self.per_door + 1]
            buf.append(entry)
            self._data[door_id] = buf[-self.per_door :]
            self._save()
        for old in dropped:
            self._unlink_event_still(door_id, old.get("id"))
        return entry

    def attach_still(
        self, door_id: str, event_id: str, still_url: str
    ) -> Optional[Dict[str, Any]]:
        """Attach a camera still URL to an existing recent event (async after capture)."""
        door_id = str(door_id)
        event_id = str(event_id or "").strip()
        still_url = str(still_url or "").strip()
        if not door_id or not event_id or not still_url:
            return None
        with self._lock:
            buf = self._data.get(door_id) or []
            for entry in reversed(buf):
                if str(entry.get("id") or "") == event_id:
                    entry["still_url"] = still_url
                    self._save()
                    return dict(entry)
        return None

    def _event_still_path(self, door_id: str, event_id: str) -> Optional[Path]:
        if not self.event_stills_dir or not event_id:
            return None
        safe_door = "".join(
            ch if ch.isalnum() or ch in "-_" else "_" for ch in str(door_id)
        )[:128]
        safe_eid = "".join(
            ch if ch.isalnum() or ch in "-_" else "_" for ch in str(event_id)
        )[:128]
        return self.event_stills_dir / safe_door / f"{safe_eid}.jpg"

    def _unlink_event_still(self, door_id: str, event_id: Optional[str]) -> None:
        path = self._event_still_path(door_id, str(event_id or ""))
        if path is None:
            return
        try:
            if path.is_file():
                path.unlink()
        except OSError:
            pass

    def recent(self, door_id: str, limit: int = 5) -> List[Dict[str, Any]]:
        with self._lock:
            buf = list(self._data.get(str(door_id), []))
        out = list(reversed(buf[-limit:]))
        # Ensure still_url is present when the JPEG still exists on disk.
        for entry in out:
            if entry.get("still_url"):
                continue
            eid = entry.get("id")
            path = self._event_still_path(door_id, str(eid or ""))
            if path is not None and path.is_file():
                entry["still_url"] = (
                    f"/api/doors/{door_id}/camera/event_still/{eid}"
                )
        return out

    def summary(self, door_id: str) -> Dict[str, Any]:
        """Latest actor + active badge for tile chrome."""
        with self._lock:
            buf = self._data.get(str(door_id), [])
        if not buf:
            return {"last_actor": None, "badge": None, "last_at": None}
        last = buf[-1]
        # Badge: show most recent unknown/denied within ~2 minutes, else clear
        badge = None
        now = time.time()
        for e in reversed(buf):
            if e.get("badge") and (now - float(e.get("at") or 0)) < 120:
                badge = e["badge"]
                break
            if e.get("granted"):
                break
        last_actor = None
        last_user_id = None
        last_actor_short = None
        last_photo_url = None
        for e in reversed(buf):
            if e.get("granted"):
                kind = (e.get("kind") or "").lower()
                hint = (e.get("user_hint") or "").strip()
                if kind == "remote_open":
                    # Events already store "Command · Name" when known.
                    if hint.lower().startswith("command"):
                        last_actor = hint
                    else:
                        last_actor = f"Command · {hint}" if hint else "Command"
                    if "·" in last_actor:
                        last_actor_short = last_actor.split("·", 1)[1].strip()
                    else:
                        last_actor_short = hint or "Command"
                else:
                    last_actor = hint or _actor_from_kind(e)
                    last_actor_short = last_actor
                last_user_id = e.get("user_id")
                last_photo_url = e.get("photo_url")
                break
        out = {
            "last_actor": last_actor,
            "last_actor_short": last_actor_short or last_actor,
            "last_user_id": last_user_id,
            "badge": badge,
            "last_at": last.get("at"),
            "last_granted": bool(last.get("granted")),
        }
        for e in reversed(buf):
            if e.get("granted"):
                out["kind"] = e.get("kind")
                out["source"] = e.get("source")
                break
        if last_photo_url:
            out["photo_url"] = last_photo_url
        return out


def _actor_from_kind(e: Dict[str, Any]) -> str:
    kind = (e.get("kind") or "").lower()
    cred = (e.get("cred_type") or "").lower()
    if kind == "remote_open":
        return "Command"
    if cred in ("rex",) or "rex" in (e.get("reason") or "").lower():
        return "REX"
    if cred in ("motion",) or "motion" in (e.get("reason") or "").lower():
        return "Motion"
    return e.get("user_hint") or "User"
