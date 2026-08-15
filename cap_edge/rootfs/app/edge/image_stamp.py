"""JPEG burn-in stamps for archived grant stills (Fraud Assist).

Off the unlock critical path — callers stamp after grant, before archive/upload.
Pillow is optional: if missing, returns the original bytes unchanged.
"""
from __future__ import annotations

import io
from datetime import datetime, timezone
from typing import List, Optional, Sequence


def stamp_jpeg(
    jpeg: bytes,
    *,
    lines: Optional[Sequence[str]] = None,
    door_label: str = "",
    user_hint: str = "",
    at: Optional[float] = None,
) -> bytes:
    """Overlay a small bottom bar with door / actor / UTC time. Soft-fail."""
    if not jpeg or len(jpeg) < 32:
        return jpeg
    text_lines = [ln for ln in (lines or []) if (ln or "").strip()]
    if not text_lines:
        when = datetime.fromtimestamp(at or datetime.now(tz=timezone.utc).timestamp(), tz=timezone.utc)
        stamp_time = when.strftime("%Y-%m-%d %H:%M:%S UTC")
        if door_label:
            text_lines.append(str(door_label)[:64])
        if user_hint:
            text_lines.append(str(user_hint)[:64])
        text_lines.append(stamp_time)
    if not text_lines:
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
        pad = 6
        line_h = 14
        bar_h = pad * 2 + line_h * len(text_lines)
        w, h = img.size
        if h < bar_h + 8 or w < 40:
            return jpeg
        y0 = h - bar_h
        draw.rectangle([(0, y0), (w, h)], fill=(0, 0, 0))
        y = y0 + pad
        for ln in text_lines:
            draw.text((pad, y), ln[:120], fill=(255, 255, 255), font=font)
            y += line_h
        out = io.BytesIO()
        img.save(out, format="JPEG", quality=85, optimize=True)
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
    when = datetime.fromtimestamp(
        at or datetime.now(tz=timezone.utc).timestamp(), tz=timezone.utc
    )
    label = (door_name or door_id or "door").strip()
    actor = (user_hint or "").strip()
    if not actor and user_id is not None:
        actor = f"user:{user_id}"
    lines = [f"CAP {kind} · {label}"]
    if actor:
        lines.append(actor)
    lines.append(when.strftime("%Y-%m-%d %H:%M:%S UTC"))
    return lines
