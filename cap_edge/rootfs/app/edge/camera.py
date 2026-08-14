"""Door camera snapshot / live helpers for CAP Edge (LAN cameras)."""
from __future__ import annotations

import base64
import json
import ssl
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, Optional, Tuple
from urllib.parse import quote


def camera_config_from_door_row(row) -> Tuple[Optional[str], Dict[str, Any]]:
    provider = None
    cfg: Dict[str, Any] = {}
    if row is None:
        return None, cfg
    try:
        provider = (row["camera_provider"] or "").strip().lower() or None
    except Exception:
        provider = None
    raw = None
    try:
        raw = row["camera_config_json"]
    except Exception:
        raw = None
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                cfg = parsed
        except Exception:
            cfg = {}
    elif isinstance(raw, dict):
        cfg = raw
    # Fallback: runtime_settings.camera
    if not provider:
        try:
            rs = row["runtime_settings"]
            if isinstance(rs, str):
                rs = json.loads(rs)
            if isinstance(rs, dict) and isinstance(rs.get("camera"), dict):
                cam = rs["camera"]
                provider = (cam.get("provider") or "").strip().lower() or None
                cfg = {**cam}
                cfg.pop("provider", None)
        except Exception:
            pass
    return provider, cfg


def grab_snapshot(
    provider: Optional[str],
    cfg: Dict[str, Any],
    *,
    data_dir: Optional[Path] = None,
    timeout: float = 8.0,
) -> Tuple[Optional[bytes], str]:
    """
    Returns (jpeg_bytes, detail). Fail soft — never raise to unlock path.
    """
    provider = (provider or "").strip().lower()
    if not provider:
        return None, "no_camera"
    try:
        if provider == "http_snapshot":
            return _http_jpeg(cfg.get("snapshot_url"), cfg, timeout=timeout)
        if provider == "rtsp":
            return _rtsp_jpeg(cfg.get("rtsp_url"), timeout=timeout)
        if provider == "synology_ss":
            return _synology_snapshot(cfg, timeout=timeout)
        if provider == "ha":
            return _ha_snapshot(cfg, data_dir=data_dir, timeout=timeout)
        return None, f"unknown_provider:{provider}"
    except Exception as e:
        return None, str(e)[:200]


def _http_jpeg(
    url: Optional[str], cfg: Dict[str, Any], *, timeout: float
) -> Tuple[Optional[bytes], str]:
    url = (url or "").strip()
    if not url:
        return None, "missing_snapshot_url"
    headers = {"User-Agent": "CAP-Edge-Camera/1.0", "Accept": "image/jpeg,image/*,*/*"}
    user = (cfg.get("username") or "").strip()
    password = cfg.get("password") or cfg.get("token") or ""
    if user:
        token = base64.b64encode(f"{user}:{password}".encode("utf-8")).decode("ascii")
        headers["Authorization"] = f"Basic {token}"
    elif cfg.get("token"):
        headers["Authorization"] = f"Bearer {cfg.get('token')}"
    ctx = None
    if url.startswith("https://") and cfg.get("verify_tls") is False:
        ctx = ssl._create_unverified_context()
    req = urllib.request.Request(url, headers=headers, method="GET")
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
        data = resp.read()
    if not data:
        return None, "empty"
    return data, "ok"


def _rtsp_jpeg(rtsp_url: Optional[str], *, timeout: float) -> Tuple[Optional[bytes], str]:
    rtsp_url = (rtsp_url or "").strip()
    if not rtsp_url:
        return None, "missing_rtsp_url"
    # Prefer ffmpeg if present; else fail soft.
    try:
        with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as tmp:
            out = tmp.name
        cmd = [
            "ffmpeg",
            "-y",
            "-rtsp_transport",
            "tcp",
            "-i",
            rtsp_url,
            "-frames:v",
            "1",
            "-q:v",
            "2",
            out,
        ]
        proc = subprocess.run(
            cmd,
            capture_output=True,
            timeout=max(3.0, float(timeout)),
            check=False,
        )
        path = Path(out)
        if proc.returncode != 0 or not path.is_file() or path.stat().st_size < 32:
            try:
                path.unlink(missing_ok=True)
            except Exception:
                pass
            return None, "ffmpeg_failed"
        data = path.read_bytes()
        try:
            path.unlink(missing_ok=True)
        except Exception:
            pass
        return data, "ok"
    except FileNotFoundError:
        return None, "ffmpeg_missing"
    except Exception as e:
        return None, str(e)[:120]


def _synology_snapshot(
    cfg: Dict[str, Any], *, timeout: float
) -> Tuple[Optional[bytes], str]:
    host = (cfg.get("host") or "").strip().rstrip("/")
    camera_id = cfg.get("camera_id")
    if not host or camera_id is None or str(camera_id).strip() == "":
        return None, "missing_ss_host_or_camera"
    if not host.startswith("http"):
        host = "https://" + host
    user = (cfg.get("username") or "").strip()
    password = cfg.get("password") or ""
    # Login + TakeSnapshot (Surveillance Station Web API)
    ctx = None
    if host.startswith("https://") and cfg.get("verify_tls") is False:
        ctx = ssl._create_unverified_context()
    login_url = (
        f"{host}/webapi/auth.cgi?api=SYNO.API.Auth&version=3&method=login"
        f"&account={quote(user)}&passwd={quote(str(password))}"
        f"&session=SurveillanceStation&format=sid"
    )
    with urllib.request.urlopen(login_url, timeout=timeout, context=ctx) as resp:
        login = json.loads(resp.read().decode("utf-8", errors="replace"))
    if not login.get("success"):
        return None, "ss_login_failed"
    sid = ((login.get("data") or {}) if isinstance(login.get("data"), dict) else {}).get(
        "sid"
    )
    if not sid:
        return None, "ss_no_sid"
    snap_url = (
        f"{host}/webapi/entry.cgi?api=SYNO.SurveillanceStation.Camera"
        f"&version=1&method=GetSnapshot&cameraId={quote(str(camera_id))}"
        f"&preview=true&_sid={quote(str(sid))}"
    )
    with urllib.request.urlopen(snap_url, timeout=timeout, context=ctx) as resp:
        data = resp.read()
    # logout best-effort
    try:
        logout = (
            f"{host}/webapi/auth.cgi?api=SYNO.API.Auth&version=1&method=logout"
            f"&session=SurveillanceStation&_sid={quote(str(sid))}"
        )
        urllib.request.urlopen(logout, timeout=3, context=ctx).read()
    except Exception:
        pass
    if not data or data[:1] == b"{":
        return None, "ss_snapshot_failed"
    return data, "ok"


def _ha_snapshot(
    cfg: Dict[str, Any],
    *,
    data_dir: Optional[Path],
    timeout: float,
) -> Tuple[Optional[bytes], str]:
    entity = (cfg.get("ha_entity_id") or "").strip()
    if not entity.startswith("camera."):
        return None, "missing_ha_entity"
    if data_dir is None:
        return None, "no_data_dir"
    try:
        from edge.ha.client import HaClient
        from edge.ha.config import load_ha_config
    except Exception as e:
        return None, str(e)[:80]
    ha_cfg = load_ha_config(data_dir)
    if not ha_cfg.ready_for_api():
        return None, "ha_not_ready"
    client = HaClient(ha_cfg, timeout=timeout)
    # Prefer camera proxy endpoint
    path = f"/api/camera_proxy/{entity}"
    raw, status, _ctype = client.request_bytes("GET", path)
    if 200 <= status < 300 and raw:
        return bytes(raw), "ok"
    return None, f"ha_proxy_{status}"


def mjpeg_single_frame_loop(jpeg: bytes, *, interval_s: float = 1.0):
    """Yield multipart MJPEG from a repeating still (fallback live)."""
    boundary = b"frame"
    while True:
        yield (
            b"--" + boundary + b"\r\nContent-Type: image/jpeg\r\nContent-Length: "
            + str(len(jpeg)).encode("ascii")
            + b"\r\n\r\n"
            + jpeg
            + b"\r\n"
        )
        time.sleep(max(0.3, float(interval_s)))
