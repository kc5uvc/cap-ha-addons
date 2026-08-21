"""JPEG burn-in stamps for archived grant / entry stills (Fraud Assist).

Off the unlock critical path — callers stamp after grab, before archive/upload.
Pillow is optional: if missing, returns the original bytes unchanged.

Overlay includes:
  - CAP shield logo (top-right watermark)
  - Bottom bar: door, user/actor, date-time (UTC)
"""
from __future__ import annotations

import io
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional, Sequence, Union

_HERE = Path(__file__).resolve().parent
_LOGO_CANDIDATES = (
    _HERE / "command" / "brand" / "cap-shield-mark.png",
    _HERE / "command" / "brand" / "favicon-32.png",
    _HERE.parent / "static" / "brand" / "cap-shield-mark.png",
    _HERE.parent / "static" / "brand" / "favicon-32.png",
)


def _logo_path() -> Optional[Path]:
    for p in _LOGO_CANDIDATES:
        try:
            if p.is_file():
                return p
        except OSError:
            continue
    return None


def stamp_jpeg(
    jpeg: bytes,
    *,
    lines: Optional[Sequence[str]] = None,
    door_label: str = "",
    user_hint: str = "",
    at: Optional[float] = None,
    logo: Union[bool, Path, str, None] = True,
) -> bytes:
    """
    Overlay CAP logo watermark + bottom text bar (door / actor / UTC time).
    Soft-fail — never raises to the unlock/capture path.
    """
    if not jpeg or len(jpeg) < 32:
        return jpeg
    text_lines = [ln for ln in (lines or []) if (ln or "").strip()]
    if not text_lines:
        text_lines = grant_stamp_lines(
            door_name=door_label,
            user_hint=user_hint,
            at=at,
        )
    if not text_lines and not logo:
        return jpeg
    try:
        from PIL import Image, ImageDraw, ImageFont
    except Exception:
        return jpeg
    try:
        img = Image.open(io.BytesIO(jpeg))
        if img.mode not in ("RGB", "L"):
            img = img.convert("RGB")
        elif img.mode == "L":
            img = img.convert("RGB")
        draw = ImageDraw.Draw(img)
        try:
            font = ImageFont.load_default()
        except Exception:
            font = None
        w, h = img.size
        if h < 48 or w < 80:
            return jpeg

        # --- Logo watermark (top-right) ---
        logo_path: Optional[Path] = None
        if logo is True:
            logo_path = _logo_path()
        elif isinstance(logo, (str, Path)):
            cand = Path(logo)
            if cand.is_file():
                logo_path = cand
        if logo_path is not None:
            try:
                mark = Image.open(logo_path).convert("RGBA")
                # ~12% of frame width, clamp for small/large stills.
                target_w = max(28, min(96, int(w * 0.12)))
                ratio = target_w / max(1, mark.size[0])
                target_h = max(28, int(mark.size[1] * ratio))
                try:
                    resample = Image.Resampling.LANCZOS
                except AttributeError:
                    resample = Image.LANCZOS  # type: ignore[attr-defined]
                mark = mark.resize((target_w, target_h), resample)
                # Soften so it doesn't crush the scene.
                alpha = mark.split()[-1].point(lambda a: int(a * 0.55))
                mark.putalpha(alpha)
                margin = max(8, int(w * 0.02))
                img_rgba = img.convert("RGBA")
                img_rgba.paste(
                    mark,
                    (w - target_w - margin, margin),
                    mark,
                )
                img = img_rgba.convert("RGB")
                draw = ImageDraw.Draw(img)
            except Exception:
                draw = ImageDraw.Draw(img)

        # --- Bottom info bar ---
        if text_lines:
            pad = 8
            line_h = 15
            bar_h = pad * 2 + line_h * len(text_lines)
            if h >= bar_h + 16 and w >= 40:
                y0 = h - bar_h
                # Semi-opaque bar via dark rectangle (JPEG has no alpha).
                draw.rectangle([(0, y0), (w, h)], fill=(12, 16, 22))
                # Accent line
                draw.rectangle([(0, y0), (w, y0 + 2)], fill=(61, 184, 201))
                y = y0 + pad
                for ln in text_lines:
                    draw.text((pad, y), str(ln)[:140], fill=(232, 237, 244), font=font)
                    y += line_h

        out = io.BytesIO()
        img.save(out, format="JPEG", quality=88, optimize=True)
        stamped = out.getvalue()
        return stamped if stamped and len(stamped) > 32 else jpeg
    except Exception:
        return jpeg


def grant_stamp_lines(
    *,
    door_id: str = "",
    door_name: str = "",
    user_id=None,
    user_hint: str = "",
    kind: str = "grant",
    at: Optional[float] = None,
) -> List[str]:
    """Structured burn-in lines: door, user, datetime."""
    when = datetime.fromtimestamp(
        at or datetime.now(tz=timezone.utc).timestamp(), tz=timezone.utc
    )
    door = (door_name or door_id or "door").strip() or "door"
    actor = (user_hint or "").strip()
    if not actor and user_id is not None and str(user_id).strip():
        actor = f"user:{user_id}"
    if not actor:
        actor = "unknown"
    kind_l = (kind or "grant").strip().lower() or "grant"
    kind_label = {
        "grant": "Entry",
        "local_access": "Local unlock",
        "remote_open": "Remote open",
        "open": "Open",
        "command": "Command open",
    }.get(kind_l, kind_l.replace("_", " ").title())
    return [
        f"Door: {door[:72]}",
        f"User: {actor[:72]}",
        f"{when.strftime('%Y-%m-%d %H:%M:%S')} UTC · CAP {kind_label}",
    ]


def should_stamp_kind(kind: str) -> bool:
    """True for entry/archive captures (not bare Admin thumb refresh)."""
    k = (kind or "").strip().lower()
    if not k or k == "snapshot":
        return False
    return k in (
        "grant",
        "local_access",
        "remote_open",
        "open",
        "command",
        "lock_activity",
    ) or k.endswith("_grant")
