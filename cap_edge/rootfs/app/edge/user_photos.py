"""Cache enrolled user photos on the Pi for CAP Command avatars."""
from __future__ import annotations

import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Iterable, Optional, Set


def photos_dir(data_dir: Path) -> Path:
    d = Path(data_dir) / "user_photos"
    d.mkdir(parents=True, exist_ok=True)
    return d


def photo_path(data_dir: Path, user_id) -> Optional[Path]:
    try:
        uid = int(user_id)
    except (TypeError, ValueError):
        return None
    root = photos_dir(data_dir)
    for ext in (".jpg", ".jpeg", ".png"):
        p = root / f"{uid}{ext}"
        if p.is_file():
            return p
    return None


def command_photo_url(data_dir: Path, user_id) -> Optional[str]:
    if photo_path(data_dir, user_id):
        try:
            return f"/api/command/user_photos/{int(user_id)}"
        except (TypeError, ValueError):
            return None
    return None


def _write_photo(data_dir: Path, user_id: int, raw: bytes, content_type: str) -> Path:
    root = photos_dir(data_dir)
    for p in root.glob(f"{user_id}.*"):
        try:
            p.unlink()
        except OSError:
            pass
    ext = (
        ".png"
        if "png" in (content_type or "").lower()
        or raw[:8].startswith(b"\x89PNG\r\n\x1a\n")
        else ".jpg"
    )
    dest = root / f"{user_id}{ext}"
    dest.write_bytes(raw)
    return dest


def fetch_one(
    *,
    data_dir: Path,
    api_base: str,
    token: str,
    user_id: int,
    ssl_context=None,
    timeout: int = 8,
) -> bool:
    if not token or user_id is None:
        return False
    url = api_base.rstrip("/") + f"/api/edge/user_photos/{int(user_id)}"
    req = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "image/*,application/octet-stream",
            "User-Agent": "CloudAccessPro-Edge-Photos",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ssl_context) as resp:
            raw = resp.read()
            ctype = resp.headers.get("Content-Type") or ""
    except urllib.error.HTTPError as e:
        if e.code != 404:
            print(f"[photos] user {user_id} HTTP {e.code}", file=sys.stderr)
        return False
    except Exception as e:
        print(f"[photos] user {user_id} failed: {e}", file=sys.stderr)
        return False
    if not raw:
        return False
    _write_photo(data_dir, int(user_id), raw, ctype)
    return True


def sync_from_replica(
    conn,
    *,
    data_dir: Path,
    api_base: str,
    token: str,
    ssl_context=None,
    extra_user_ids: Optional[Iterable[Any]] = None,
) -> int:
    """Download missing photos for replica users with has_picture + extras."""
    if not token:
        return 0
    want: Set[int] = set()
    try:
        rows = conn.execute(
            "SELECT user_id, has_picture FROM users WHERE has_picture = 1"
        ).fetchall()
        for r in rows or []:
            try:
                want.add(int(r["user_id"]))
            except (TypeError, ValueError, KeyError):
                pass
    except Exception:
        pass
    for raw_id in extra_user_ids or []:
        try:
            want.add(int(raw_id))
        except (TypeError, ValueError):
            pass
    n = 0
    for uid in sorted(want):
        if photo_path(data_dir, uid):
            continue
        if fetch_one(
            data_dir=data_dir,
            api_base=api_base,
            token=token,
            user_id=uid,
            ssl_context=ssl_context,
        ):
            n += 1
    return n
