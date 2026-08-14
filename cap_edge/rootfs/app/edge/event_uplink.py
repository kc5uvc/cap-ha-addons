"""Local JSONL queue + best-effort uplink of edge access events to CAP."""
from __future__ import annotations

import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional


class EventQueue:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._lock = threading.Lock()
        if not self.path.is_file():
            self.path.write_text("", encoding="utf-8")
            try:
                os.chmod(self.path, 0o600)
            except OSError:
                pass

    def enqueue(self, event: Dict[str, Any]) -> str:
        eid = event.get("id") or str(uuid.uuid4())
        event = dict(event)
        event["id"] = eid
        if "at" not in event:
            event["at"] = time.time()
        line = json.dumps(event, separators=(",", ":"), default=str)
        with self._lock:
            with self.path.open("a", encoding="utf-8") as f:
                f.write(line + "\n")
        return eid

    def pending(self, limit: int = 50) -> List[Dict[str, Any]]:
        with self._lock:
            if not self.path.is_file():
                return []
            lines = self.path.read_text(encoding="utf-8").splitlines()
        out = []
        for line in lines[:limit]:
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except Exception:
                continue
        return out

    def ack(self, ids: List[str]) -> None:
        if not ids:
            return
        drop = set(str(i) for i in ids)
        with self._lock:
            if not self.path.is_file():
                return
            keep = []
            for line in self.path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except Exception:
                    continue
                if str(obj.get("id")) in drop:
                    continue
                keep.append(json.dumps(obj, separators=(",", ":"), default=str))
            self.path.write_text(
                ("\n".join(keep) + ("\n" if keep else "")), encoding="utf-8"
            )


def flush_events(
    queue: EventQueue,
    api_base: str,
    token: str,
    *,
    ssl_context=None,
    timeout: int = 15,
) -> int:
    """POST pending events; return number acked. Never raises to caller path."""
    # Drop poison rows that CAP will never accept (blocks the whole queue otherwise).
    batch_all = queue.pending(50)
    if not batch_all or not token:
        return 0
    poison = [
        str(e.get("id"))
        for e in batch_all
        if e.get("id") and not (e.get("door_id") or "")
    ]
    if poison:
        queue.ack(poison)
        print(
            f"[events] dropped {len(poison)} queued event(s) with no door_id",
            file=sys.stderr,
        )
    batch = [e for e in batch_all if e.get("door_id")]
    if not batch:
        return len(poison)
    url = api_base.rstrip("/") + "/api/edge/access_events"
    body = json.dumps({"events": batch}).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Authorization": f"Bearer {token}",
            "User-Agent": "CloudAccessPro-Edge-Events",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ssl_context) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        err = e.read().decode("utf-8", errors="replace")[:300]
        print(f"[events] uplink HTTP {e.code}: {err}", file=sys.stderr)
        return 0
    except Exception as e:
        print(f"[events] uplink failed: {e}", file=sys.stderr)
        return 0
    accepted = data.get("accepted_ids") or []
    if accepted:
        queue.ack(accepted)
    return len(accepted) + len(poison)
