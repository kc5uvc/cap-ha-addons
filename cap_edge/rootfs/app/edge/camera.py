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
from typing import Any, Dict, List, Optional, Tuple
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
            jpeg, detail = _synology_snapshot(cfg, timeout=timeout)
            if jpeg:
                return jpeg, detail
            # Prefer GetSnapshot; RTSP fallback only on soft SS failures (not after
            # a long multi-host timeout chain — ffmpeg would stack more delay).
            soft = detail in (
                "ss_snapshot_failed",
                "ss_login_failed",
                "ss_no_sid",
            )
            rtsp = (cfg.get("rtsp_url") or "").strip()
            if soft and rtsp:
                jpeg2, d2 = _rtsp_jpeg(rtsp, timeout=min(float(timeout), 4.0))
                if jpeg2:
                    return jpeg2, "ok_rtsp_fallback"
            return None, detail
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


def _synology_normalize_host(cfg: Dict[str, Any]) -> Tuple[str, str]:
    host = (cfg.get("host") or "").strip().rstrip("/")
    if not host:
        return "", "missing_ss_host"
    if not host.startswith("http"):
        host = "https://" + host
    return host, "ok"


def _synology_login(
    host: str, cfg: Dict[str, Any], *, timeout: float
) -> Tuple[Optional[str], str]:
    """Returns (sid, detail). Tries Auth API v6 then v3."""
    user = (cfg.get("username") or "").strip()
    password = cfg.get("password") or ""
    if not user:
        return None, "missing_ss_username"
    # Prefer unverified TLS when asked, and always for loopback HTTPS.
    use_insecure = (
        cfg.get("verify_tls") is False
        or "127.0.0.1" in host
        or "localhost" in host.lower()
    )
    ctx = None
    if host.startswith("https://") and use_insecure:
        ctx = ssl._create_unverified_context()
    last_err = "ss_login_failed"
    for ver in (6, 3):
        login_url = (
            f"{host}/webapi/auth.cgi?api=SYNO.API.Auth&version={ver}&method=login"
            f"&account={quote(user)}&passwd={quote(str(password))}"
            f"&session=SurveillanceStation&format=sid"
        )
        try:
            with urllib.request.urlopen(login_url, timeout=timeout, context=ctx) as resp:
                login = json.loads(resp.read().decode("utf-8", errors="replace"))
        except Exception as e:
            last_err = str(e)[:120]
            continue
        if not login.get("success"):
            last_err = "ss_login_failed"
            continue
        sid = (
            (login.get("data") or {}) if isinstance(login.get("data"), dict) else {}
        ).get("sid")
        if not sid:
            last_err = "ss_no_sid"
            continue
        return str(sid), "ok"
    return None, last_err


def _synology_logout(host: str, sid: str, cfg: Dict[str, Any]) -> None:
    try:
        use_insecure = (
            cfg.get("verify_tls") is False
            or "127.0.0.1" in host
            or "localhost" in host.lower()
        )
        ctx = None
        if host.startswith("https://") and use_insecure:
            ctx = ssl._create_unverified_context()
        logout = (
            f"{host}/webapi/auth.cgi?api=SYNO.API.Auth&version=1&method=logout"
            f"&session=SurveillanceStation&_sid={quote(str(sid))}"
        )
        urllib.request.urlopen(logout, timeout=3, context=ctx).read()
    except Exception:
        pass


def _synology_host_candidates(cfg: Dict[str, Any]) -> List[str]:
    """
    Hosts to try. Keep this short — long candidate lists made List cameras ~20s.
    When try_loopback (CAP on NAS), prefer 127.0.0.1 first so we don't wait on
    DNS/WAN hostnames that hang before the local SS port is tried.
    """
    raw = (cfg.get("host") or "").strip().rstrip("/")
    out: List[str] = []

    def add(h: str) -> None:
        h = (h or "").strip().rstrip("/")
        if not h:
            return
        if not h.startswith("http"):
            h = "https://" + h
        if h not in out:
            out.append(h)

    if cfg.get("try_loopback"):
        add("http://127.0.0.1:5000")
        add("https://127.0.0.1:5001")
    add(raw)
    if raw.startswith("http://") and ":5000" in raw:
        add(raw.replace("http://", "https://", 1).replace(":5000", ":5001", 1))
    elif raw.startswith("http://") and ":5001" in raw:
        # User typed http on 5001 — also try https on 5001
        add(raw.replace("http://", "https://", 1))
    return out


def _synology_attempt_timeout(cfg: Dict[str, Any], timeout: float) -> float:
    """Per-host timeout: fail fast across candidates instead of stacking 8s waits."""
    n = max(1, len(_synology_host_candidates(cfg)))
    if n <= 1:
        return max(1.5, float(timeout))
    return max(1.5, min(float(timeout), 2.5))


def _synology_ssl_ctx(host: str, cfg: Dict[str, Any]):
    use_insecure = (
        cfg.get("verify_tls") is False
        or "127.0.0.1" in host
        or "localhost" in host.lower()
    )
    if host.startswith("https://") and use_insecure:
        return ssl._create_unverified_context()
    return None


def _synology_fetch_liveview_map(
    host: str,
    sid: str,
    cfg: Dict[str, Any],
    camera_ids: List[Any],
    *,
    timeout: float,
) -> Dict[str, str]:
    """
    Call GetLiveViewPath for camera ids. Returns {str(camera_id): rtspPath}.
    Does not log out; caller owns the session.
    """
    ids = [str(c).strip() for c in (camera_ids or []) if c is not None and str(c).strip()]
    if not ids:
        return {}
    id_list = ",".join(ids)
    ctx = _synology_ssl_ctx(host, cfg)
    # Prefer v9 (GetLiveViewPath); fall back to older GetStmUrlPath name if needed.
    for method, ver in (("GetLiveViewPath", 9), ("GetStmUrlPath", 8)):
        url = (
            f"{host}/webapi/entry.cgi?api=SYNO.SurveillanceStation.Camera"
            f"&version={ver}&method={method}&idList={quote(id_list)}"
            f"&_sid={quote(str(sid))}"
        )
        try:
            with urllib.request.urlopen(url, timeout=timeout, context=ctx) as resp:
                payload = json.loads(resp.read().decode("utf-8", errors="replace"))
        except Exception:
            continue
        if not payload.get("success"):
            continue
        raw = payload.get("data")
        rows: List[Any] = []
        if isinstance(raw, list):
            rows = raw
        elif isinstance(raw, dict):
            for key in ("path", "paths", "cameras"):
                if isinstance(raw.get(key), list):
                    rows = raw[key]
                    break
        out: Dict[str, str] = {}
        for row in rows:
            if not isinstance(row, dict):
                continue
            cid = row.get("id")
            if cid is None:
                cid = row.get("cameraId") or row.get("camera_id")
            rtsp = (row.get("rtspPath") or row.get("rtsp_path") or "").strip()
            if cid is None or not rtsp:
                continue
            out[str(cid)] = rtsp
        if out:
            return out
    return {}


def list_synology_cameras(
    cfg: Dict[str, Any],
    *,
    timeout: float = 4.0,
    resolve_liveview: bool = False,
) -> Tuple[List[Dict[str, Any]], str]:
    """
    List Surveillance Station cameras.
    Returns ([{camera_id, name, has_liveview?}, ...], detail).
    resolve_liveview defaults False (list stays snappy); Save resolves RTSP.
    """
    last_err = "missing_ss_host"
    for host in _synology_host_candidates(cfg):
        trial = dict(cfg)
        trial["host"] = host
        attempt_to = _synology_attempt_timeout(cfg, timeout)
        try:
            sid, login_err = _synology_login(host, trial, timeout=attempt_to)
            if login_err == "ss_login_failed":
                return [], "ss_login_failed"
            if not sid:
                last_err = login_err
                continue
            ctx = _synology_ssl_ctx(host, trial)
            cameras: List[Dict[str, Any]] = []
            list_ok = False
            for ver in (9, 1):
                list_url = (
                    f"{host}/webapi/entry.cgi?api=SYNO.SurveillanceStation.Camera"
                    f"&version={ver}&method=List&_sid={quote(str(sid))}"
                )
                try:
                    with urllib.request.urlopen(
                        list_url, timeout=attempt_to, context=ctx
                    ) as resp:
                        payload = json.loads(
                            resp.read().decode("utf-8", errors="replace")
                        )
                except Exception as e:
                    last_err = str(e)[:120]
                    continue
                if not payload.get("success"):
                    last_err = f"ss_list_failed_v{ver}"
                    continue
                data = (
                    payload.get("data") if isinstance(payload.get("data"), dict) else {}
                )
                raw_cams = data.get("cameras") if isinstance(data, dict) else None
                if not isinstance(raw_cams, list):
                    last_err = "ss_list_bad_shape"
                    continue
                for cam in raw_cams:
                    if not isinstance(cam, dict):
                        continue
                    cid = cam.get("id")
                    if cid is None:
                        continue
                    name = (
                        (cam.get("name") or cam.get("newName") or "").strip()
                        or f"Camera {cid}"
                    )
                    cameras.append({"camera_id": cid, "name": name})
                list_ok = True
                break
            if list_ok and resolve_liveview and cameras:
                paths = _synology_fetch_liveview_map(
                    host,
                    sid,
                    trial,
                    [c["camera_id"] for c in cameras],
                    timeout=attempt_to,
                )
                for c in cameras:
                    c["has_liveview"] = str(c["camera_id"]) in paths
            _synology_logout(host, sid, trial)
            if list_ok:
                return cameras, "ok"
        except Exception as e:
            last_err = str(e)[:160]
            continue
    return [], last_err


def resolve_synology_liveview(
    cfg: Dict[str, Any],
    camera_ids: Optional[List[Any]] = None,
    *,
    timeout: float = 4.0,
) -> Tuple[Dict[str, str], str]:
    """
    Resolve NAS-mediated RTSP paths via GetLiveViewPath.
    Returns ({str(camera_id): rtsp_url}, detail).
    """
    ids = camera_ids
    if ids is None:
        cam = cfg.get("camera_id")
        ids = [cam] if cam is not None and str(cam).strip() != "" else []
    if not ids:
        return {}, "missing_ss_camera"
    last_err = "missing_ss_host"
    for host in _synology_host_candidates(cfg):
        trial = dict(cfg)
        trial["host"] = host
        attempt_to = _synology_attempt_timeout(cfg, timeout)
        try:
            sid, login_err = _synology_login(host, trial, timeout=attempt_to)
            if login_err == "ss_login_failed":
                return {}, "ss_login_failed"
            if not sid:
                last_err = login_err
                continue
            paths = _synology_fetch_liveview_map(
                host, sid, trial, list(ids), timeout=attempt_to
            )
            _synology_logout(host, sid, trial)
            if paths:
                return paths, "ok"
            last_err = "ss_liveview_empty"
        except Exception as e:
            last_err = str(e)[:160]
            continue
    return {}, last_err


def _synology_snapshot(
    cfg: Dict[str, Any], *, timeout: float
) -> Tuple[Optional[bytes], str]:
    camera_id = cfg.get("camera_id")
    if camera_id is None or str(camera_id).strip() == "":
        return None, "missing_ss_host_or_camera"
    last_err = "missing_ss_host"
    for host in _synology_host_candidates(cfg):
        trial = dict(cfg)
        trial["host"] = host
        attempt_to = _synology_attempt_timeout(cfg, timeout)
        try:
            sid, login_err = _synology_login(host, trial, timeout=attempt_to)
            if not sid:
                last_err = login_err
                continue
            ctx = _synology_ssl_ctx(host, trial)
            snap_url = (
                f"{host}/webapi/entry.cgi?api=SYNO.SurveillanceStation.Camera"
                f"&version=1&method=GetSnapshot&cameraId={quote(str(camera_id))}"
                f"&preview=true&_sid={quote(str(sid))}"
            )
            with urllib.request.urlopen(
                snap_url, timeout=attempt_to, context=ctx
            ) as resp:
                data = resp.read()
            _synology_logout(host, sid, trial)
            if not data or data[:1] == b"{":
                last_err = "ss_snapshot_failed"
                continue
            return data, "ok"
        except Exception as e:
            last_err = str(e)[:160]
            continue
    return None, last_err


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



def _multipart_jpeg_frame(jpeg: bytes, *, boundary: bytes = b"frame") -> bytes:
    return (
        b"--" + boundary + b"\r\nContent-Type: image/jpeg\r\nContent-Length: "
        + str(len(jpeg)).encode("ascii")
        + b"\r\n\r\n"
        + jpeg
        + b"\r\n"
    )


def iter_jpeg_frames_from_buffer(buf: bytes):
    """Extract complete JPEGs from a growing buffer. Returns (frames, remaining)."""
    frames = []
    data = buf
    while True:
        start = data.find(b"\xff\xd8")
        if start < 0:
            return frames, b""
        if start > 0:
            data = data[start:]
        end = data.find(b"\xff\xd9", 2)
        if end < 0:
            return frames, data
        frames.append(data[: end + 2])
        data = data[end + 2 :]


def mjpeg_from_ffmpeg_cmd(cmd: list, *, max_frames: Optional[int] = None):
    """
    Run ffmpeg writing MJPEG to stdout; yield multipart MJPEG frames.
    Caller must ensure cmd ends with pipe:1 (or equivalent).
    """
    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            stdin=subprocess.DEVNULL,
        )
    except FileNotFoundError:
        return
    except Exception:
        return
    boundary = b"frame"
    buf = b""
    frames = 0
    try:
        assert proc.stdout is not None
        while True:
            chunk = proc.stdout.read(8192)
            if not chunk:
                break
            buf += chunk
            found, buf = iter_jpeg_frames_from_buffer(buf)
            for jpeg in found:
                if len(jpeg) < 32:
                    continue
                yield _multipart_jpeg_frame(jpeg, boundary=boundary)
                frames += 1
                if max_frames is not None and frames >= max_frames:
                    return
            if len(buf) > 2 * 1024 * 1024:
                buf = b""
    finally:
        try:
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=2)
        except Exception:
            pass


def mjpeg_from_rtsp(rtsp_url: Optional[str], *, fps: float = 5.0, qscale: int = 5):
    """
    Live RTSP → multipart MJPEG via ffmpeg (Edge LAN).
    Never log the URL (may contain credentials).
    """
    rtsp_url = (rtsp_url or "").strip()
    if not rtsp_url:
        return
    fps = max(1.0, min(15.0, float(fps)))
    qscale = max(2, min(12, int(qscale)))
    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-rtsp_transport",
        "tcp",
        "-i",
        rtsp_url,
        "-an",
        "-vf",
        f"fps={fps}",
        "-q:v",
        str(qscale),
        "-f",
        "mjpeg",
        "pipe:1",
    ]
    yield from mjpeg_from_ffmpeg_cmd(cmd)


def mjpeg_refreshing_stills(grab_fn, *, interval_s: float = 1.0):
    """
    Soft live: repeatedly call grab_fn() -> (jpeg_bytes|None, detail) and
    emit multipart frames. Used when no RTSP path is available.
    """
    boundary = b"frame"
    last = None
    while True:
        try:
            jpeg, _detail = grab_fn()
        except Exception:
            jpeg = None
        if jpeg and len(jpeg) >= 32:
            last = jpeg
        if last:
            yield _multipart_jpeg_frame(last, boundary=boundary)
        time.sleep(max(0.4, float(interval_s)))
