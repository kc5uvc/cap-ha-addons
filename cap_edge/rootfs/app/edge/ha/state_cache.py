"""Short TTL cache for HA entity-state list fetches.

CAP Access polls /api/ha/doors every ~2s while Command also hits /api/doors.
Without a cache each list call re-lists all HA locks/covers/contacts, which can
make responses slow enough that the client disconnects (BrokenPipeError).
"""
from __future__ import annotations

import threading
import time
from typing import Any, Callable, Dict, Hashable, Optional, Tuple

_lock = threading.Lock()
_store: Dict[Hashable, Tuple[float, Any]] = {}

# Slightly under CAP Access DEFAULT_SCAN_INTERVAL so UI stays fresh enough.
DEFAULT_TTL_S = 1.5


def get_or_fetch(
    key: Hashable,
    fetcher: Callable[[], Any],
    *,
    ttl_s: float = DEFAULT_TTL_S,
) -> Any:
    now = time.monotonic()
    with _lock:
        hit = _store.get(key)
        if hit is not None:
            expires_at, value = hit
            if now < expires_at:
                return value
    value = fetcher()
    with _lock:
        _store[key] = (now + max(0.1, float(ttl_s)), value)
    return value


def invalidate(prefix: Optional[str] = None) -> None:
    with _lock:
        if prefix is None:
            _store.clear()
            return
        dead = [k for k in _store if str(k).startswith(str(prefix))]
        for k in dead:
            _store.pop(k, None)
