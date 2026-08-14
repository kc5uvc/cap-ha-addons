"""Persist CAP Command named layouts (grid + map pages) and map image assets."""
from __future__ import annotations

import json
import os
import re
import secrets
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

MAX_BACKGROUND_BYTES = 8 * 1024 * 1024
_SAFE_ID = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")


def _new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(6)}"


def _clamp_pct(v: Any, default: float = 50.0) -> float:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return default
    return max(0.0, min(100.0, x))


def sniff_image(data: bytes) -> Optional[Tuple[str, str]]:
    """Return (mime, ext) or None."""
    if not data or len(data) < 12:
        return None
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg", ".jpg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png", ".png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp", ".webp"
    return None


def normalize_grid_fields(raw: Dict[str, Any]) -> Dict[str, Any]:
    try:
        rows = int(raw.get("rows") or 2)
        cols = int(raw.get("cols") or 2)
    except (TypeError, ValueError):
        rows, cols = 2, 2
    rows = max(1, min(rows, 12))
    cols = max(1, min(cols, 12))
    slots_in = raw.get("slots") or {}
    slots: Dict[str, Optional[str]] = {}
    seen_doors = set()
    if isinstance(slots_in, dict):
        for k, v in slots_in.items():
            try:
                idx = int(k)
            except (TypeError, ValueError):
                continue
            if idx < 0 or idx >= rows * cols:
                continue
            door_id = None if v in (None, "") else str(v)
            if door_id:
                if door_id in seen_doors:
                    continue
                seen_doors.add(door_id)
            slots[str(idx)] = door_id
    user_arranged = bool(raw.get("user_arranged"))
    if not user_arranged and any(slots.values()):
        user_arranged = True
    return {
        "rows": rows,
        "cols": cols,
        "slots": slots,
        "user_arranged": user_arranged,
    }


def normalize_placements(raw: Any) -> Dict[str, Dict[str, float]]:
    out: Dict[str, Dict[str, float]] = {}
    if not isinstance(raw, dict):
        return out
    for door_id, pos in raw.items():
        did = str(door_id or "").strip()
        if not did or not isinstance(pos, dict):
            continue
        out[did] = {
            "x": _clamp_pct(pos.get("x"), 50.0),
            "y": _clamp_pct(pos.get("y"), 50.0),
        }
    return out


def normalize_page(raw: Dict[str, Any]) -> Dict[str, Any]:
    pid = str(raw.get("id") or "").strip() or _new_id("p")
    if not _SAFE_ID.match(pid):
        pid = _new_id("p")
    name = (str(raw.get("name") or "Page").strip() or "Page")[:80]
    ptype = str(raw.get("type") or "grid").strip().lower()
    if ptype not in ("grid", "map"):
        ptype = "grid"
    user_arranged = bool(raw.get("user_arranged"))
    if ptype == "map":
        bg = raw.get("background_id")
        background_id = None
        if bg not in (None, ""):
            bid = str(bg)
            if _SAFE_ID.match(bid):
                background_id = bid
        placements = normalize_placements(raw.get("placements"))
        if not user_arranged and placements:
            user_arranged = True
        return {
            "id": pid,
            "name": name,
            "type": "map",
            "background_id": background_id,
            "placements": placements,
            "user_arranged": user_arranged,
        }
    grid = normalize_grid_fields(raw)
    return {
        "id": pid,
        "name": name,
        "type": "grid",
        "rows": grid["rows"],
        "cols": grid["cols"],
        "slots": grid["slots"],
        "user_arranged": grid["user_arranged"] or user_arranged,
    }


def default_doc() -> Dict[str, Any]:
    pid = "p_default"
    return {
        "version": 1,
        "active_page_id": pid,
        "pages": [
            {
                "id": pid,
                "name": "Main",
                "type": "grid",
                "rows": 2,
                "cols": 2,
                "slots": {},
                "user_arranged": False,
            }
        ],
    }


def normalize_doc(raw: Dict[str, Any]) -> Dict[str, Any]:
    pages_in = raw.get("pages")
    pages: List[Dict[str, Any]] = []
    seen = set()
    if isinstance(pages_in, list):
        for p in pages_in:
            if not isinstance(p, dict):
                continue
            page = normalize_page(p)
            if page["id"] in seen:
                page["id"] = _new_id("p")
            seen.add(page["id"])
            pages.append(page)
    if not pages:
        return default_doc()
    active = str(raw.get("active_page_id") or "").strip()
    ids = {p["id"] for p in pages}
    if active not in ids:
        active = pages[0]["id"]
    return {"version": 1, "active_page_id": active, "pages": pages}


def legacy_to_doc(legacy: Dict[str, Any]) -> Dict[str, Any]:
    grid = normalize_grid_fields(legacy)
    pid = "p_default"
    return {
        "version": 1,
        "active_page_id": pid,
        "pages": [
            {
                "id": pid,
                "name": "Main",
                "type": "grid",
                "rows": grid["rows"],
                "cols": grid["cols"],
                "slots": grid["slots"],
                "user_arranged": grid["user_arranged"],
            }
        ],
    }


class LayoutStore:
    """Named Command pages + map background files under maps_dir."""

    def __init__(
        self,
        path: Path,
        *,
        maps_dir: Optional[Path] = None,
        legacy_path: Optional[Path] = None,
    ):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.legacy_path = legacy_path or (path.parent / "command_layout.json")
        self.maps_dir = maps_dir or (path.parent / "layouts" / "maps")
        self.maps_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._data = default_doc()
        self._load()

    def _load(self) -> None:
        if self.path.is_file():
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(raw, dict) and isinstance(raw.get("pages"), list):
                    self._data = normalize_doc(raw)
                    return
                if isinstance(raw, dict) and ("rows" in raw or "slots" in raw):
                    self._data = legacy_to_doc(raw)
                    self._save()
                    return
            except Exception:
                self._data = default_doc()
                return
        if self.legacy_path.is_file():
            try:
                raw = json.loads(self.legacy_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    self._data = legacy_to_doc(raw)
                    self._save()
                    return
            except Exception:
                pass
        self._data = default_doc()

    def _save(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._data, indent=2), encoding="utf-8")
        tmp.replace(self.path)
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    def get_doc(self) -> Dict[str, Any]:
        with self._lock:
            return json.loads(json.dumps(self._data))

    def put_doc(self, body: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            self._data = normalize_doc(body or {})
            self._save()
            return self.get_doc()

    def _page_index(self, page_id: str) -> int:
        for i, p in enumerate(self._data["pages"]):
            if p["id"] == page_id:
                return i
        return -1

    def get_page(self, page_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            i = self._page_index(page_id)
            if i < 0:
                return None
            return json.loads(json.dumps(self._data["pages"][i]))

    def active_page(self) -> Dict[str, Any]:
        with self._lock:
            aid = self._data["active_page_id"]
            for p in self._data["pages"]:
                if p["id"] == aid:
                    return json.loads(json.dumps(p))
            return json.loads(json.dumps(self._data["pages"][0]))

    def set_active(self, page_id: str) -> Dict[str, Any]:
        with self._lock:
            if self._page_index(page_id) < 0:
                raise KeyError("page not found")
            self._data["active_page_id"] = page_id
            self._save()
            return self.get_doc()

    def create_page(self, *, name: str = "Page", page_type: str = "grid") -> Dict[str, Any]:
        with self._lock:
            raw: Dict[str, Any] = {
                "id": _new_id("p"),
                "name": name,
                "type": page_type,
                "user_arranged": True,
            }
            if page_type == "map":
                raw["placements"] = {}
                raw["background_id"] = None
            else:
                raw.update({"rows": 2, "cols": 2, "slots": {}})
            page = normalize_page(raw)
            self._data["pages"].append(page)
            self._data["active_page_id"] = page["id"]
            self._save()
            return json.loads(json.dumps(page))

    def patch_page(self, page_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            i = self._page_index(page_id)
            if i < 0:
                raise KeyError("page not found")
            cur = dict(self._data["pages"][i])
            if "name" in body and body["name"] is not None:
                cur["name"] = body["name"]
            if "type" in body and body["type"] in ("grid", "map"):
                cur["type"] = body["type"]
            if cur.get("type") == "map":
                if "placements" in body:
                    cur["placements"] = body["placements"]
                if "background_id" in body:
                    cur["background_id"] = body["background_id"]
                cur.pop("rows", None)
                cur.pop("cols", None)
                cur.pop("slots", None)
            else:
                for k in ("rows", "cols", "slots"):
                    if k in body:
                        cur[k] = body[k]
                cur.pop("placements", None)
                cur.pop("background_id", None)
            cur["user_arranged"] = True
            page = normalize_page(cur)
            page["id"] = page_id
            self._data["pages"][i] = page
            self._save()
            return json.loads(json.dumps(page))

    def delete_page(self, page_id: str) -> Dict[str, Any]:
        with self._lock:
            if len(self._data["pages"]) <= 1:
                raise ValueError("cannot delete the last page")
            i = self._page_index(page_id)
            if i < 0:
                raise KeyError("page not found")
            removed = self._data["pages"].pop(i)
            bg = removed.get("background_id")
            if self._data["active_page_id"] == page_id:
                self._data["active_page_id"] = self._data["pages"][0]["id"]
            self._save()
            if bg:
                self._delete_background_file(str(bg))
            return self.get_doc()

    def _map_path(self, background_id: str) -> Path:
        if not _SAFE_ID.match(background_id):
            raise ValueError("invalid background id")
        return self.maps_dir / f"{background_id}.bin"

    def _meta_path(self, background_id: str) -> Path:
        return self.maps_dir / f"{background_id}.meta.json"

    def _delete_background_file(self, background_id: str) -> None:
        try:
            p = self._map_path(background_id)
            if p.is_file():
                p.unlink()
        except Exception:
            pass
        try:
            m = self._meta_path(background_id)
            if m.is_file():
                m.unlink()
        except Exception:
            pass

    def save_background(self, page_id: str, data: bytes) -> Dict[str, Any]:
        if not data:
            raise ValueError("empty image")
        if len(data) > MAX_BACKGROUND_BYTES:
            raise ValueError("image too large (max 8 MB)")
        sniffed = sniff_image(data)
        if not sniffed:
            raise ValueError("unsupported image (use JPEG, PNG, or WebP)")
        mime, _ext = sniffed
        with self._lock:
            i = self._page_index(page_id)
            if i < 0:
                raise KeyError("page not found")
            page = self._data["pages"][i]
            if page.get("type") != "map":
                raise ValueError("page is not a map")
            old_bg = page.get("background_id")
            bg_id = _new_id("bg")
            path = self._map_path(bg_id)
            path.write_bytes(data)
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass
            meta = {"mime": mime, "size": len(data)}
            self._meta_path(bg_id).write_text(json.dumps(meta), encoding="utf-8")
            page["background_id"] = bg_id
            page["user_arranged"] = True
            normalized = normalize_page(page)
            normalized["id"] = page_id
            self._data["pages"][i] = normalized
            self._save()
            if old_bg and old_bg != bg_id:
                self._delete_background_file(str(old_bg))
            return json.loads(json.dumps(self._data["pages"][i]))

    def clear_background(self, page_id: str) -> Dict[str, Any]:
        with self._lock:
            i = self._page_index(page_id)
            if i < 0:
                raise KeyError("page not found")
            page = self._data["pages"][i]
            if page.get("type") != "map":
                raise ValueError("page is not a map")
            old_bg = page.get("background_id")
            page["background_id"] = None
            page["user_arranged"] = True
            normalized = normalize_page(page)
            normalized["id"] = page_id
            self._data["pages"][i] = normalized
            self._save()
            if old_bg:
                self._delete_background_file(str(old_bg))
            return json.loads(json.dumps(self._data["pages"][i]))

    def read_background(self, background_id: str) -> Tuple[bytes, str]:
        with self._lock:
            path = self._map_path(background_id)
            if not path.is_file():
                raise KeyError("background not found")
            data = path.read_bytes()
            mime = "application/octet-stream"
            meta_path = self._meta_path(background_id)
            if meta_path.is_file():
                try:
                    meta = json.loads(meta_path.read_text(encoding="utf-8"))
                    mime = meta.get("mime") or mime
                except Exception:
                    pass
            else:
                sniffed = sniff_image(data)
                if sniffed:
                    mime = sniffed[0]
            return data, mime

    def get(self) -> Dict[str, Any]:
        """Deprecated: grid fields of the active page."""
        page = self.active_page()
        if page.get("type") != "grid":
            return {
                "rows": 2,
                "cols": 2,
                "slots": {},
                "user_arranged": True,
                "page_id": page["id"],
                "page_type": "map",
            }
        return {
            "rows": page["rows"],
            "cols": page["cols"],
            "slots": dict(page.get("slots") or {}),
            "user_arranged": bool(page.get("user_arranged")),
            "page_id": page["id"],
            "page_type": "grid",
        }

    def put(self, body: Dict[str, Any]) -> Dict[str, Any]:
        """Deprecated: PUT updates active grid page only."""
        with self._lock:
            page = None
            for p in self._data["pages"]:
                if p["id"] == self._data["active_page_id"]:
                    page = p
                    break
            if not page:
                page = self._data["pages"][0]
            if page.get("type") != "grid":
                raise ValueError("active page is a map; use /api/command/layouts")
            grid = normalize_grid_fields(body or {})
            grid["user_arranged"] = True
            page.update(grid)
            page["type"] = "grid"
            self._save()
            return self.get()
