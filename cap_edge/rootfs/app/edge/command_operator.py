"""Persist the Command operator avatar identity on the Pi."""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any, Dict, Optional

_lock = threading.Lock()
_FILE = "command_operator.json"


def _path(data_dir: Path) -> Path:
    return Path(data_dir) / _FILE


def load_operator(data_dir: Optional[Path]) -> Dict[str, Any]:
    if data_dir is None:
        return {}
    path = _path(data_dir)
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except Exception:
        return {}


def save_operator(data_dir: Optional[Path], *, user_id=None, name=None, photo_url=None) -> None:
    if data_dir is None:
        return
    try:
        uid = int(user_id) if user_id is not None else None
    except (TypeError, ValueError):
        uid = None
    if uid is None and not (name or photo_url):
        return
    path = _path(data_dir)
    with _lock:
        cur = load_operator(data_dir)
        if uid is not None:
            cur["user_id"] = uid
            cur["photo_url"] = photo_url or f"/api/command/user_photos/{uid}"
        if name:
            cur["name"] = str(name).strip()
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(cur, separators=(",", ":")), encoding="utf-8")
        tmp.replace(path)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass


def operator_user_id(data_dir: Optional[Path]) -> Optional[int]:
    raw = load_operator(data_dir).get("user_id")
    try:
        return int(raw) if raw is not None else None
    except (TypeError, ValueError):
        return None
