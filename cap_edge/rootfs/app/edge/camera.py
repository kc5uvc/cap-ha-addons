"""Door camera snapshot / live helpers for CAP Edge (LAN cameras)."""
from __future__ import annotations

import base64
import hashlib
import json
import ssl
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

# Process-local Synology session cache — login/logout every still is the usual
# multi-second tax on GetSnapshot. Prefer hot SID reuse on the LAN.
_SS_LOCK = threading.Lock()
_SS_SID_CACHE: Dict[str, Dict[str, Any]] = {}
_SS_HOST_PREF: Dict[str, str] = {}
_SS_AUTH_VER: Dict[str, int] = {}
_SS_SID_TTL_S = 280.0  # SS sessions often last ~5–10 min; refresh early
# Cap concurrent ffmpeg still/live jobs (Doors thumbs + Live can stampede).
_FFMPEG_SEM = threading.Semaphore(2)

# Per-NVR serialization + cool-down. Parallel Auth/GetSnapshot storms (Admin
# multi-thumb refresh, dual-site Edges) can wedge Surveillance Station.
_SS_GATE_META = threading.Lock()
_SS_OP_LOCKS: Dict[str, threading.Lock] = {}
_SS_HOST_HEALTH: Dict[str, Dict[str, Any]] = {}
_SS_PENDING_ALERTS: List[Dict[str, Any]] = []
_SS_COOLDOWN_S = 45.0
_SS_SLOW_WARN_MS = 5000
_SS_SLOW_ALERT_MS = 10000
_SS_ALERT_MIN_INTERVAL_S = 120.0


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


def looks_like_jpeg(data: Optional[bytes]) -> bool:
    """True when buffer starts with SOI and is large enough to be a real frame."""
    if not data or len(data) < 32:
        return False
    return data[:2] == b"\xff\xd8"


def grab_snapshot(
    provider: Optional[str],
    cfg: Dict[str, Any],
    *,
    data_dir: Optional[Path] = None,
    timeout: float = 8.0,
) -> Tuple[Optional[bytes], str]:
    """
    Returns (jpeg_bytes, detail). Fail soft — never raise to unlock path.

    Canonical still order (provider-agnostic when URLs exist):
      1) provider-native still (SS GetSnapshot / HA proxy / http_snapshot URL)
      2) stored snapshot_url (any provider that persisted one)
      3) one-frame RTSP from stored rtsp_url (soft fallback only)
    """
    provider = (provider or "").strip().lower()
    if not provider:
        return None, "no_camera"
    t0 = time.perf_counter()

    def _done(jpeg: Optional[bytes], detail: str) -> Tuple[Optional[bytes], str]:
        ms = int((time.perf_counter() - t0) * 1000)
        if jpeg and not looks_like_jpeg(jpeg):
            return None, f"not_jpeg;ms={ms}"
        if jpeg:
            # Keep detail short for UI; ms helps Edge/CAP logs and headers.
            base = detail if detail and detail != "ok" else "ok"
            return jpeg, f"{base};ms={ms}"
        return None, f"{detail};ms={ms}" if detail else f"failed;ms={ms}"

    try:
        # 1) Provider-native still
        if provider == "http_snapshot":
            jpeg, detail = _http_jpeg(cfg.get("snapshot_url"), cfg, timeout=timeout)
            if jpeg:
                return _done(jpeg, detail)
            return _done(None, detail)
        elif provider == "rtsp":
            jpeg, detail = _rtsp_jpeg(cfg.get("rtsp_url"), timeout=timeout)
            if jpeg:
                return _done(jpeg, detail)
            return _done(None, detail)
        elif provider == "synology_ss":
            jpeg, detail = _synology_snapshot(cfg, timeout=timeout)
            if jpeg:
                return _done(jpeg, detail)
            # Cool-down / busy: do not pile onto the same NVR via RTSP/HTTP.
            d0 = (detail or "").split(";", 1)[0].strip().lower()
            if d0 in ("synology_cooldown", "synology_busy") or d0.startswith(
                "synology_cooldown"
            ):
                return _done(None, detail)
            # Soft SS failure → try snapshot_url then RTSP (don't stack after host timeouts).
            soft = detail in (
                "ss_snapshot_failed",
                "ss_login_failed",
                "ss_no_sid",
            )
            if not soft:
                # Still allow snapshot_url / rtsp if present — GetSnapshot may be blocked
                # while RTSP path works (or vice versa).
                soft = bool(
                    (cfg.get("snapshot_url") or "").strip()
                    or (cfg.get("rtsp_url") or "").strip()
                )
            if soft:
                snap_url = (cfg.get("snapshot_url") or "").strip()
                if snap_url:
                    jpeg2, d2 = _http_jpeg(snap_url, cfg, timeout=min(float(timeout), 4.0))
                    if jpeg2:
                        return _done(jpeg2, "ok_snapshot_url")
                rtsp = (cfg.get("rtsp_url") or "").strip()
                if rtsp:
                    jpeg3, d3 = _rtsp_jpeg(rtsp, timeout=min(float(timeout), 4.0))
                    if jpeg3:
                        return _done(jpeg3, "ok_rtsp_fallback")
            return _done(None, detail)
        elif provider == "ha":
            jpeg, detail = _ha_snapshot(cfg, data_dir=data_dir, timeout=timeout)
            if jpeg:
                return _done(jpeg, detail)
            # HA miss → optional direct URLs if operator stored them
            snap_url = (cfg.get("snapshot_url") or "").strip()
            if snap_url:
                jpeg2, d2 = _http_jpeg(snap_url, cfg, timeout=min(float(timeout), 4.0))
                if jpeg2:
                    return _done(jpeg2, "ok_snapshot_url")
            rtsp = (cfg.get("rtsp_url") or "").strip()
            if rtsp:
                jpeg3, d3 = _rtsp_jpeg(rtsp, timeout=min(float(timeout), 4.0))
                if jpeg3:
                    return _done(jpeg3, "ok_rtsp_fallback")
            return _done(None, detail)
        else:
            return _done(None, f"unknown_provider:{provider}")
    except Exception as e:
        return _done(None, str(e)[:200])


def refresh_synology_rtsp(
    cfg: Dict[str, Any], *, timeout: float = 4.0
) -> Tuple[Optional[str], str]:
    """
    Re-resolve NAS-mediated RTSP via GetLiveViewPath (rtspPathTimeout recovery).
    Returns (rtsp_url_or_none, detail). Does not mutate cfg.
    """
    cam = cfg.get("camera_id")
    if cam is None or str(cam).strip() == "":
        return None, "missing_ss_camera"
    paths, detail = resolve_synology_liveview(cfg, [cam], timeout=timeout)
    if not paths:
        return None, detail or "ss_liveview_empty"
    rtsp = paths.get(str(cam)) or paths.get(cam) or ""
    if not rtsp and str(cam).isdigit():
        try:
            rtsp = paths.get(int(cam)) or ""
        except Exception:
            rtsp = ""
    rtsp = (rtsp or "").strip()
    if not rtsp:
        return None, "ss_liveview_empty"
    return rtsp, "ok"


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
    if not looks_like_jpeg(data):
        return None, "not_jpeg"
    return data, "ok"


def _rtsp_jpeg(rtsp_url: Optional[str], *, timeout: float) -> Tuple[Optional[bytes], str]:
    rtsp_url = (rtsp_url or "").strip()
    if not rtsp_url:
        return None, "missing_rtsp_url"
    acquired = _FFMPEG_SEM.acquire(timeout=max(1.0, float(timeout)))
    if not acquired:
        return None, "ffmpeg_busy"
    try:
        with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as tmp:
            out = tmp.name
        cmd = [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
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
            err = (proc.stderr or b"").decode("utf-8", errors="replace").lower()
            try:
                path.unlink(missing_ok=True)
            except Exception:
                pass
            if "401" in err or "unauthorized" in err or "auth" in err:
                return None, "ffmpeg_auth_failed"
            return None, "ffmpeg_failed"
        data = path.read_bytes()
        try:
            path.unlink(missing_ok=True)
        except Exception:
            pass
        if not looks_like_jpeg(data):
            return None, "not_jpeg"
        return data, "ok"
    except FileNotFoundError:
        return None, "ffmpeg_missing"
    except Exception as e:
        return None, str(e)[:120]
    finally:
        _FFMPEG_SEM.release()


def _synology_normalize_host(cfg: Dict[str, Any]) -> Tuple[str, str]:
    host = (cfg.get("host") or "").strip().rstrip("/")
    if not host:
        return "", "missing_ss_host"
    if not host.startswith("http"):
        host = "https://" + host
    return host, "ok"


def _is_loopback_host(host: str) -> bool:
    h = (host or "").lower()
    return "127.0.0.1" in h or "localhost" in h


def _is_private_lan_host(host: str) -> bool:
    """True for RFC1918 / link-local literals (typical DSM self-signed LAN)."""
    try:
        from urllib.parse import urlparse
        import ipaddress

        raw = (host or "").strip()
        if not raw:
            return False
        parsed = urlparse(raw if "://" in raw else f"https://{raw}")
        hostname = (parsed.hostname or "").strip()
        if not hostname:
            return False
        return ipaddress.ip_address(hostname).is_private
    except Exception:
        return False


def _ss_password_fp(password: Any) -> str:
    return hashlib.sha256(str(password or "").encode("utf-8")).hexdigest()[:16]


def _ss_cfg_identity(cfg: Dict[str, Any]) -> str:
    return "|".join(
        [
            (cfg.get("username") or "").strip(),
            (cfg.get("host") or "").strip().rstrip("/"),
            str(cfg.get("camera_id") or ""),
        ]
    )


def _ss_sid_key(host: str, cfg: Dict[str, Any]) -> str:
    return "|".join(
        [
            (host or "").strip().rstrip("/"),
            (cfg.get("username") or "").strip(),
            _ss_password_fp(cfg.get("password")),
        ]
    )


def clear_synology_session_cache() -> None:
    """Test helper — drop SID / preferred-host / gate health memory."""
    with _SS_LOCK:
        _SS_SID_CACHE.clear()
        _SS_HOST_PREF.clear()
        _SS_AUTH_VER.clear()
    with _SS_GATE_META:
        _SS_HOST_HEALTH.clear()
        _SS_PENDING_ALERTS.clear()


def _ss_nvr_gate_key(cfg: Dict[str, Any]) -> str:
    """
    One lock/cooldown per NVR account+hostname (not per camera).
    Groups https://host:5001 and http://host:5000 onto the same gate.
    """
    host, _ = _synology_normalize_host(cfg)
    hostname = ""
    try:
        from urllib.parse import urlparse

        parsed = urlparse(host if "://" in host else f"https://{host}")
        hostname = (parsed.hostname or "").strip().lower()
    except Exception:
        hostname = ""
    if not hostname:
        hostname = (host or "").strip().lower()
    user = (cfg.get("username") or "").strip().lower()
    if not hostname and not user:
        return ""
    return f"{user}@{hostname}"


def _ss_op_lock_for(gate_key: str) -> threading.Lock:
    with _SS_GATE_META:
        lock = _SS_OP_LOCKS.get(gate_key)
        if lock is None:
            lock = threading.Lock()
            _SS_OP_LOCKS[gate_key] = lock
        return lock


def _ss_cooldown_remaining(gate_key: str) -> float:
    if not gate_key:
        return 0.0
    with _SS_GATE_META:
        row = _SS_HOST_HEALTH.get(gate_key) or {}
        until = float(row.get("cooldown_until") or 0)
    rem = until - time.time()
    return rem if rem > 0 else 0.0


def drain_synology_alerts(*, limit: int = 20) -> List[Dict[str, Any]]:
    """Pop pending NVR slow/timeout alerts for Edge uplink / job results."""
    with _SS_GATE_META:
        out = list(_SS_PENDING_ALERTS[: max(0, int(limit))])
        del _SS_PENDING_ALERTS[: len(out)]
    return out


def _ss_queue_alert(alert: Dict[str, Any]) -> None:
    """Rate-limited pending alert (also printed to stderr)."""
    gate_key = str(alert.get("gate_key") or "")
    level = str(alert.get("level") or "warn")
    now = time.time()
    with _SS_GATE_META:
        row = _SS_HOST_HEALTH.setdefault(gate_key, {})
        last_at = float(row.get("last_alert_at") or 0)
        last_level = str(row.get("last_alert_level") or "")
        # Always allow alert-level after warn, or after interval.
        if (
            last_at
            and (now - last_at) < _SS_ALERT_MIN_INTERVAL_S
            and not (level == "alert" and last_level != "alert")
        ):
            return
        row["last_alert_at"] = now
        row["last_alert_level"] = level
        _SS_PENDING_ALERTS.append(dict(alert))
        if len(_SS_PENDING_ALERTS) > 50:
            del _SS_PENDING_ALERTS[:-40]
    try:
        print(
            f"[synology] {level.upper()} op={alert.get('op')} "
            f"host={gate_key} ms={alert.get('ms')} detail={alert.get('detail')}",
            file=__import__("sys").stderr,
        )
    except Exception:
        pass


def _ss_gate_acquire(
    cfg: Dict[str, Any], *, op: str, wait_s: float
) -> Tuple[Optional[str], Optional[Dict[str, Any]]]:
    """
    Acquire per-NVR op lock (or fail fast on cool-down / busy).
    Returns (fail_detail, token). token must be passed to _ss_gate_release.
    """
    gate_key = _ss_nvr_gate_key(cfg)
    if not gate_key:
        return None, {"gate_key": "", "op": op, "t0": time.perf_counter(), "lock": None}

    rem = _ss_cooldown_remaining(gate_key)
    if rem > 0:
        detail = f"synology_cooldown;remain_s={int(rem + 0.999)}"
        _ss_queue_alert(
            {
                "gate_key": gate_key,
                "op": op,
                "ms": 0,
                "detail": detail,
                "level": "alert",
                "at": time.time(),
            }
        )
        return detail, None

    lock = _ss_op_lock_for(gate_key)
    wait = max(0.5, float(wait_s))
    got = lock.acquire(timeout=wait)
    if not got:
        detail = "synology_busy"
        _ss_queue_alert(
            {
                "gate_key": gate_key,
                "op": op,
                "ms": int(wait * 1000),
                "detail": detail,
                "level": "warn",
                "at": time.time(),
            }
        )
        return detail, None
    return None, {
        "gate_key": gate_key,
        "op": op,
        "t0": time.perf_counter(),
        "lock": lock,
    }


def _ss_gate_release(token: Optional[Dict[str, Any]], *, detail: str) -> None:
    if not token:
        return
    lock = token.get("lock")
    gate_key = str(token.get("gate_key") or "")
    op = str(token.get("op") or "ss")
    t0 = float(token.get("t0") or time.perf_counter())
    ms = int((time.perf_counter() - t0) * 1000)
    try:
        if lock is not None:
            lock.release()
    except RuntimeError:
        pass
    if not gate_key:
        return

    timed_out = _is_timeout_detail(detail)
    level = None
    if timed_out or (detail or "").startswith("synology_cooldown"):
        level = "alert"
    elif ms >= _SS_SLOW_ALERT_MS:
        level = "alert"
    elif ms >= _SS_SLOW_WARN_MS:
        level = "warn"

    with _SS_GATE_META:
        row = _SS_HOST_HEALTH.setdefault(gate_key, {})
        row["last_ms"] = ms
        row["last_detail"] = (detail or "")[:160]
        row["last_op"] = op
        row["last_at"] = time.time()
        if timed_out:
            row["cooldown_until"] = time.time() + _SS_COOLDOWN_S
            row["cooldown_reason"] = (detail or "timed out")[:120]

    if level:
        _ss_queue_alert(
            {
                "gate_key": gate_key,
                "op": op,
                "ms": ms,
                "detail": (detail or "")[:160],
                "level": level,
                "at": time.time(),
            }
        )


def _ss_cache_get_sid(host: str, cfg: Dict[str, Any]) -> Optional[str]:
    key = _ss_sid_key(host, cfg)
    now = time.time()
    with _SS_LOCK:
        row = _SS_SID_CACHE.get(key)
        if not row:
            return None
        if float(row.get("expires") or 0) <= now:
            _SS_SID_CACHE.pop(key, None)
            return None
        sid = row.get("sid")
        return str(sid) if sid else None


def _ss_cache_put_sid(host: str, cfg: Dict[str, Any], sid: str, *, auth_ver: int) -> None:
    key = _ss_sid_key(host, cfg)
    with _SS_LOCK:
        _SS_SID_CACHE[key] = {
            "sid": str(sid),
            "expires": time.time() + _SS_SID_TTL_S,
            "auth_ver": int(auth_ver),
        }
        _SS_AUTH_VER[key] = int(auth_ver)


def _ss_cache_invalidate(host: str, cfg: Dict[str, Any]) -> None:
    key = _ss_sid_key(host, cfg)
    with _SS_LOCK:
        _SS_SID_CACHE.pop(key, None)


def _ss_remember_host(cfg: Dict[str, Any], host: str) -> None:
    ident = _ss_cfg_identity(cfg)
    if not ident or not host:
        return
    with _SS_LOCK:
        _SS_HOST_PREF[ident] = host


def _ss_preferred_host(cfg: Dict[str, Any]) -> Optional[str]:
    ident = _ss_cfg_identity(cfg)
    with _SS_LOCK:
        return _SS_HOST_PREF.get(ident)


def _synology_login(
    host: str, cfg: Dict[str, Any], *, timeout: float, use_cache: bool = True
) -> Tuple[Optional[str], str]:
    """Returns (sid, detail). Reuses cached SID when possible; Auth v6 then v3.

    On urllib timeout, falls back to curl (same URL) when curl exists on the box —
    CAP-on-NAS Python SSL/urllib has been observed to hang while desktop curl works.
    """
    user = (cfg.get("username") or "").strip()
    password = cfg.get("password") or ""
    if not user:
        return None, "missing_ss_username"
    if use_cache:
        cached = _ss_cache_get_sid(host, cfg)
        if cached:
            return cached, "ok_cached"
    ctx = _synology_ssl_ctx(host, cfg)
    insecure = ctx is not None
    last_err = "ss_login_failed"
    sid_key = _ss_sid_key(host, cfg)
    with _SS_LOCK:
        preferred_ver = _SS_AUTH_VER.get(sid_key)
    versions: List[int] = []
    if preferred_ver in (6, 3):
        versions.append(int(preferred_ver))
    for ver in (6, 3):
        if ver not in versions:
            versions.append(ver)
    for ver in versions:
        login_url = (
            f"{host}/webapi/auth.cgi?api=SYNO.API.Auth&version={ver}&method=login"
            f"&account={quote(user)}&passwd={quote(str(password))}"
            f"&session=SurveillanceStation&format=sid"
        )
        login, transport = _synology_get_json(
            login_url,
            timeout=timeout,
            context=ctx,
            insecure=insecure,
            allow_curl=True,
        )
        if login is None:
            last_err = transport or "ss_login_failed"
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
        if use_cache:
            _ss_cache_put_sid(host, cfg, str(sid), auth_ver=ver)
        return str(sid), ("ok_curl" if transport == "ok_curl" else "ok")
    return None, last_err


def _synology_logout(host: str, sid: str, cfg: Dict[str, Any]) -> None:
    """Best-effort logout. Still path skips this when SID is cached."""
    try:
        ctx = _synology_ssl_ctx(host, cfg)
        logout = (
            f"{host}/webapi/auth.cgi?api=SYNO.API.Auth&version=1&method=logout"
            f"&session=SurveillanceStation&_sid={quote(str(sid))}"
        )
        urllib.request.urlopen(logout, timeout=1.5, context=ctx).read()
    except Exception:
        pass


def _synology_host_candidates(cfg: Dict[str, Any]) -> List[str]:
    """
    Hosts to try. Keep this short — long candidate lists made List cameras ~20s.

    When try_loopback=True (CAP-local on the NAS):
      Synology hairpin to the box's own LAN IP often hangs until timeout.
      Prefer http://127.0.0.1:5000 first (typically ~ms), then
      https://127.0.0.1:5001 (~1s on healthy DSM), then the configured LAN URL,
      with LAN HTTP :5000 stall URL last.

    When try_loopback=False (Edge on a Pi / remote LAN client):
      Prefer the configured LAN host (HTTPS twin before HTTP :5000). No loopback.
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

    try_lb = bool(cfg.get("try_loopback"))
    pref = _ss_preferred_host(cfg)

    primary: List[str] = []
    http_stall: Optional[str] = None

    if raw.startswith("http://") and ":5000" in raw:
        # Prefer HTTPS twin before the stall-prone HTTP URL itself (LAN path).
        primary.append(
            raw.replace("http://", "https://", 1).replace(":5000", ":5001", 1)
        )
        http_stall = raw
    elif raw.startswith("http://") and ":5001" in raw:
        primary.append(raw.replace("http://", "https://", 1))
        primary.append(raw)
    elif raw.startswith("https://") and ":5001" in raw:
        primary.append(raw)
        http_stall = raw.replace("https://", "http://", 1).replace(":5001", ":5000", 1)
    else:
        primary.append(raw)

    if try_lb:
        # CAP-on-NAS: HTTP loopback is the fast path; HTTPS loopback needs ~1s+.
        # Do not let a warm HTTPS preferred leapfrog HTTP :5000.
        if pref and pref.rstrip("/").lower() == "http://127.0.0.1:5000":
            add(pref)
        add("http://127.0.0.1:5000")
        add("https://127.0.0.1:5001")
        if pref and _is_loopback_host(pref):
            add(pref)
        if pref and not _is_loopback_host(pref):
            add(pref)
        for h in primary:
            add(h)
        if http_stall:
            add(http_stall)
    else:
        if pref:
            add(pref)
        for h in primary:
            add(h)
        if http_stall:
            add(http_stall)

    return out


def _synology_attempt_timeout(
    cfg: Dict[str, Any], timeout: float, *, host: Optional[str] = None
) -> float:
    """Per-host timeout: fail fast on loopback / multi-candidate / stall-prone HTTP."""
    h = (host or "").lower()
    if host and _is_loopback_host(host):
        # HTTP loopback is typically ~ms; keep a modest ceiling if it stalls.
        if h.startswith("http://"):
            return max(0.6, min(float(timeout), 1.1))
        # HTTPS DSM login on loopback is often ~1.0–1.1s; 0.75s falsely timed out.
        return max(1.5, min(float(timeout), 2.25))
    # HTTP :5000 on DSM often accepts then stalls — never burn the full budget.
    if h.startswith("http://") and (":5000" in h or h.count(":") == 1):
        return max(0.6, min(float(timeout), 1.1))
    n = max(1, len(_synology_host_candidates(cfg)))
    if n <= 1:
        return max(1.5, float(timeout))
    # LAN HTTPS is the real path; HTTP :5000 is only a stall fallback.
    # Cap used to be 2.5s — fine when DSM is warm, but cold login after a
    # Synology reboot (Auth v6 then v3, urllib then curl) timed out from both
    # Shop Pi and HAOSPi while the NVR web UI was already up.
    return max(4.0, min(float(timeout), 12.0))

def _is_timeout_detail(detail: str) -> bool:
    d = (detail or "").lower()
    return "timed out" in d or "timeout" in d or "time out" in d


def _synology_ssl_ctx(host: str, cfg: Dict[str, Any]):
    # DSM LAN certs are almost always self-signed; treat private IPs like loopback.
    use_insecure = (
        cfg.get("verify_tls") is False
        or _is_loopback_host(host)
        or _is_private_lan_host(host)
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


def _curl_bin() -> Optional[str]:
    """Return path to curl if present (Synology NAS often has it; urllib may hang)."""
    try:
        import shutil

        return shutil.which("curl")
    except Exception:
        return None


def _synology_curl_get_json(
    url: str, *, timeout: float, insecure: bool
) -> Tuple[Optional[Dict[str, Any]], str]:
    """
    GET JSON via curl subprocess. Used when urllib times out talking to DSM.
    Never logs the URL (may contain passwd=).
    """
    curl = _curl_bin()
    if not curl:
        return None, "curl_missing"
    to = max(0.5, float(timeout))
    cmd = [
        curl,
        "-sS",
        "-g",
        "-m",
        f"{to:.2f}",
        "--connect-timeout",
        f"{min(to, 2.0):.2f}",
        "-H",
        "Accept: application/json",
    ]
    if insecure:
        cmd.append("-k")
    cmd.append(url)
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            timeout=max(1.0, to + 1.0),
            check=False,
        )
    except FileNotFoundError:
        return None, "curl_missing"
    except subprocess.TimeoutExpired:
        return None, "curl_timeout"
    except Exception as e:
        return None, str(e)[:120]
    if proc.returncode != 0:
        err = (proc.stderr or b"").decode("utf-8", errors="replace").strip()[:100]
        low = err.lower()
        if "timed out" in low or "timeout" in low:
            return None, "curl_timeout"
        return None, (err or f"curl_exit_{proc.returncode}")[:120]
    raw = (proc.stdout or b"").decode("utf-8", errors="replace")
    try:
        payload = json.loads(raw)
    except Exception:
        return None, "curl_bad_json"
    if not isinstance(payload, dict):
        return None, "curl_bad_shape"
    return payload, "ok_curl"


def _synology_get_json(
    url: str,
    *,
    timeout: float,
    context=None,
    insecure: bool = False,
    allow_curl: bool = True,
) -> Tuple[Optional[Dict[str, Any]], str]:
    """
    GET JSON via urllib; on timeout, fall back to curl when available.
    Returns (payload_or_None, detail). detail is ok / ok_curl / error string.
    """
    try:
        with urllib.request.urlopen(url, timeout=timeout, context=context) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            return None, "bad_json_shape"
        return payload, "ok"
    except Exception as e:
        err = str(e)[:120]
        is_to = _is_timeout_detail(err) or type(e).__name__ in (
            "TimeoutError",
            "timeout",
        )
        if not allow_curl or not is_to:
            return None, err
        # #region agent log
        _ss_debug_attempt(
            {
                "host": url.split("/webapi", 1)[0] if "/webapi" in url else "(curl)",
                "phase": "curl_fallback",
                "ms": 0,
                "ok": False,
                "detail": "urllib_timeout_trying_curl",
                "transport": "curl",
                "hypothesisId": "B",
                "runId": "post-fix",
            }
        )
        # #endregion
        return _synology_curl_get_json(url, timeout=timeout, insecure=insecure)


def _ss_debug_attempt(entry: Dict[str, Any]) -> None:
    """Best-effort NDJSON for cloud-agent unit runs; never raises."""
    # #region agent log
    try:
        import os

        path = os.path.expanduser("/opt/cursor/logs/debug.log")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        hyp = entry.get("hypothesisId") or (
            "B" if entry.get("transport") == "curl" else "A"
        )
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(
                json.dumps(
                    {
                        "location": "edge/camera.py:list_synology_cameras",
                        "message": "ss_host_attempt",
                        "data": entry,
                        "timestamp": int(time.time() * 1000),
                        "hypothesisId": hyp,
                    },
                    separators=(",", ":"),
                )
                + "\n"
            )
    except Exception:
        pass
    # #endregion
    try:
        print(
            f"[ss-list] host={entry.get('host')} phase={entry.get('phase')} "
            f"ms={entry.get('ms')} ok={entry.get('ok')} detail={entry.get('detail')}",
            flush=True,
        )
    except Exception:
        pass


def list_synology_cameras(
    cfg: Dict[str, Any],
    *,
    timeout: float = 4.0,
    resolve_liveview: bool = False,
) -> Tuple[List[Dict[str, Any]], str, List[Dict[str, Any]]]:
    """
    List Surveillance Station cameras.
    Returns ([{camera_id, name, has_liveview?}, ...], detail, attempts).
    Serialized per NVR; cool-down after timeouts to protect Surveillance Station.
    """
    fail, token = _ss_gate_acquire(
        cfg, op="list", wait_s=max(2.0, float(timeout) + 2.0)
    )
    if fail:
        return (
            [],
            fail,
            [
                {
                    "host": "(gate)",
                    "phase": "gate",
                    "ms": 0,
                    "ok": False,
                    "detail": fail,
                }
            ],
        )
    detail = "list_exception"
    try:
        cams, detail, attempts = _list_synology_cameras_unlocked(
            cfg, timeout=timeout, resolve_liveview=resolve_liveview
        )
        return cams, detail, attempts
    finally:
        _ss_gate_release(token, detail=detail)


def _list_synology_cameras_unlocked(
    cfg: Dict[str, Any],
    *,
    timeout: float = 4.0,
    resolve_liveview: bool = False,
) -> Tuple[List[Dict[str, Any]], str, List[Dict[str, Any]]]:
    last_err = "missing_ss_host"
    attempts: List[Dict[str, Any]] = []
    deadline = time.time() + max(2.5, min(float(timeout) + 1.5, 10.0))
    candidates = _synology_host_candidates(cfg)
    # #region agent log
    _ss_debug_attempt(
        {
            "host": "(order)",
            "phase": "candidates",
            "ms": 0,
            "ok": True,
            "detail": ",".join(candidates),
            "try_loopback": bool(cfg.get("try_loopback")),
            "runId": "post-fix",
        }
    )
    # #endregion
    def _ensure_timeout_attempt(reason: str, host: str = "(none)") -> None:
        """UI must always get attempts[] on timeout — even if deadline hit pre-login."""
        if attempts:
            return
        row = {
            "host": host,
            "phase": "deadline",
            "ms": 0,
            "ok": False,
            "detail": reason,
        }
        attempts.append(row)
        _ss_debug_attempt(row)

    for host in candidates:
        if time.time() >= deadline:
            last_err = "timed out"
            _ensure_timeout_attempt(
                f"timed out before attempt; candidates={','.join(candidates)}",
                host=host,
            )
            break
        trial = dict(cfg)
        trial["host"] = host
        attempt_to = _synology_attempt_timeout(cfg, timeout, host=host)
        # Don't let a single attempt blow past the remaining budget.
        remain = max(0.4, deadline - time.time())
        attempt_to = min(attempt_to, remain)
        try:
            t_login = time.time()
            sid, login_err = _synology_login(host, trial, timeout=attempt_to)
            login_ms = int((time.time() - t_login) * 1000)
            login_row = {
                "host": host,
                "phase": "login",
                "ms": login_ms,
                "ok": bool(sid),
                "detail": login_err,
                "attempt_to": round(float(attempt_to), 3),
                "transport": (
                    "curl"
                    if login_err == "ok_curl"
                    else ("urllib" if sid else "urllib_or_curl")
                ),
                "hypothesisId": "B" if login_err == "ok_curl" else "A",
                "runId": "post-fix",
            }
            attempts.append(login_row)
            _ss_debug_attempt(login_row)
            if login_err == "ss_login_failed":
                return [], "ss_login_failed", attempts
            if not sid:
                last_err = login_err
                continue
            ctx = _synology_ssl_ctx(host, trial)
            cameras: List[Dict[str, Any]] = []
            list_ok = False
            for ver in (9, 1):
                if time.time() >= deadline:
                    last_err = "timed out"
                    _ensure_timeout_attempt(
                        f"timed out before list_v{ver}",
                        host=host,
                    )
                    break
                list_url = (
                    f"{host}/webapi/entry.cgi?api=SYNO.SurveillanceStation.Camera"
                    f"&version={ver}&method=List&_sid={quote(str(sid))}"
                )
                t_list = time.time()
                payload, list_transport = _synology_get_json(
                    list_url,
                    timeout=attempt_to,
                    context=ctx,
                    insecure=ctx is not None,
                    allow_curl=True,
                )
                list_ms = int((time.time() - t_list) * 1000)
                if payload is None:
                    last_err = list_transport or "ss_list_failed"
                    list_row = {
                        "host": host,
                        "phase": f"list_v{ver}",
                        "ms": list_ms,
                        "ok": False,
                        "detail": last_err,
                        "transport": (
                            "curl" if "curl" in (list_transport or "") else "urllib"
                        ),
                        "hypothesisId": "B",
                    }
                    attempts.append(list_row)
                    _ss_debug_attempt(list_row)
                    continue
                if not payload.get("success"):
                    last_err = f"ss_list_failed_v{ver}"
                    list_row = {
                        "host": host,
                        "phase": f"list_v{ver}",
                        "ms": list_ms,
                        "ok": False,
                        "detail": last_err,
                    }
                    attempts.append(list_row)
                    _ss_debug_attempt(list_row)
                    continue
                data = (
                    payload.get("data") if isinstance(payload.get("data"), dict) else {}
                )
                raw_cams = data.get("cameras") if isinstance(data, dict) else None
                if not isinstance(raw_cams, list):
                    last_err = "ss_list_bad_shape"
                    list_row = {
                        "host": host,
                        "phase": f"list_v{ver}",
                        "ms": list_ms,
                        "ok": False,
                        "detail": last_err,
                    }
                    attempts.append(list_row)
                    _ss_debug_attempt(list_row)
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
                list_row = {
                    "host": host,
                    "phase": f"list_v{ver}",
                    "ms": list_ms,
                    "ok": True,
                    "detail": "ok" if list_transport == "ok" else list_transport,
                    "count": len(cameras),
                    "transport": "curl" if list_transport == "ok_curl" else "urllib",
                    "hypothesisId": "B" if list_transport == "ok_curl" else "A",
                }
                attempts.append(list_row)
                _ss_debug_attempt(list_row)
                break
            if list_ok and resolve_liveview and cameras:
                paths = _synology_fetch_liveview_map(
                    host,
                    sid,
                    trial,
                    [c["camera_id"] for c in cameras],
                    timeout=min(attempt_to, max(0.4, deadline - time.time())),
                )
                for c in cameras:
                    c["has_liveview"] = str(c["camera_id"]) in paths
            if list_ok:
                _ss_remember_host(cfg, host)
                return cameras, "ok", attempts
            # Stale SID → drop and try next host / fresh login
            _ss_cache_invalidate(host, trial)
        except Exception as e:
            last_err = str(e)[:160]
            fail_row = {
                "host": host,
                "phase": "exception",
                "ms": 0,
                "ok": False,
                "detail": last_err,
            }
            attempts.append(fail_row)
            _ss_debug_attempt(fail_row)
            continue
    if _is_timeout_detail(last_err):
        _ensure_timeout_attempt(
            f"timed out; candidates={','.join(candidates)}",
            host=candidates[0] if candidates else "(none)",
        )
        return [], "timed out", attempts
    return [], last_err, attempts


def resolve_synology_liveview(
    cfg: Dict[str, Any],
    camera_ids: Optional[List[Any]] = None,
    *,
    timeout: float = 4.0,
) -> Tuple[Dict[str, str], str]:
    """
    Resolve NAS-mediated RTSP paths via GetLiveViewPath.
    Returns ({str(camera_id): rtsp_url}, detail).
    Serialized per NVR with cool-down after timeouts.
    """
    fail, token = _ss_gate_acquire(
        cfg, op="liveview", wait_s=max(2.0, float(timeout) + 2.0)
    )
    if fail:
        return {}, fail
    detail = "liveview_exception"
    try:
        paths, detail = _resolve_synology_liveview_unlocked(
            cfg, camera_ids, timeout=timeout
        )
        return paths, detail
    finally:
        _ss_gate_release(token, detail=detail)


def _resolve_synology_liveview_unlocked(
    cfg: Dict[str, Any],
    camera_ids: Optional[List[Any]] = None,
    *,
    timeout: float = 4.0,
) -> Tuple[Dict[str, str], str]:
    ids = camera_ids
    if ids is None:
        cam = cfg.get("camera_id")
        ids = [cam] if cam is not None and str(cam).strip() != "" else []
    if not ids:
        return {}, "missing_ss_camera"
    last_err = "missing_ss_host"
    deadline = time.time() + max(2.0, min(float(timeout) + 1.0, 5.5))
    for host in _synology_host_candidates(cfg):
        if time.time() >= deadline:
            last_err = "timed out"
            break
        trial = dict(cfg)
        trial["host"] = host
        attempt_to = _synology_attempt_timeout(cfg, timeout, host=host)
        attempt_to = min(attempt_to, max(0.4, deadline - time.time()))
        try:
            sid, login_err = _synology_login(host, trial, timeout=attempt_to)
            if login_err == "ss_login_failed":
                return {}, "ss_login_failed"
            if not sid:
                last_err = login_err
                continue
            paths = _synology_fetch_liveview_map(
                host,
                sid,
                trial,
                list(ids),
                timeout=min(attempt_to, max(0.4, deadline - time.time())),
            )
            if paths:
                _ss_remember_host(cfg, host)
                return paths, "ok"
            last_err = "ss_liveview_empty"
            _ss_cache_invalidate(host, trial)
        except Exception as e:
            last_err = str(e)[:160]
            continue
    if _is_timeout_detail(last_err):
        return {}, "timed out"
    return {}, last_err


def resolve_synology_snapshot_url(
    cfg: Dict[str, Any],
    *,
    timeout: float = 3.5,
) -> Tuple[Optional[str], str]:
    """
    Best-effort durable HTTP snapshot_url from SS Camera.GetInfo.

    Older SS versions expose ``snapshot_path`` (often SID-bound). We only persist
    a URL that returns JPEG *without* ``_sid`` — otherwise leave unset and keep
    using GetSnapshot via the hot SID cache.

    Returns (url_or_None, detail). Serialized per NVR with cool-down.
    """
    fail, token = _ss_gate_acquire(
        cfg, op="snapshot_url", wait_s=max(2.0, float(timeout) + 2.0)
    )
    if fail:
        return None, fail
    detail = "snapshot_url_exception"
    try:
        url, detail = _resolve_synology_snapshot_url_unlocked(cfg, timeout=timeout)
        return url, detail
    finally:
        _ss_gate_release(token, detail=detail)


def _resolve_synology_snapshot_url_unlocked(
    cfg: Dict[str, Any],
    *,
    timeout: float = 3.5,
) -> Tuple[Optional[str], str]:
    camera_id = cfg.get("camera_id")
    if camera_id is None or str(camera_id).strip() == "":
        return None, "missing_ss_camera"
    last_err = "missing_ss_host"
    deadline = time.time() + max(2.0, min(float(timeout) + 1.0, 5.5))
    for host in _synology_host_candidates(cfg):
        if time.time() >= deadline:
            last_err = "timed out"
            break
        trial = dict(cfg)
        trial["host"] = host
        attempt_to = _synology_attempt_timeout(cfg, timeout, host=host)
        attempt_to = min(attempt_to, max(0.4, deadline - time.time()))
        try:
            sid, login_err = _synology_login(host, trial, timeout=attempt_to)
            if login_err == "ss_login_failed":
                return None, "ss_login_failed"
            if not sid:
                last_err = login_err
                continue
            ctx = _synology_ssl_ctx(host, trial)
            path = None
            for ver in (8, 9, 1):
                if time.time() >= deadline:
                    last_err = "timed out"
                    break
                info_url = (
                    f"{host}/webapi/entry.cgi?api=SYNO.SurveillanceStation.Camera"
                    f"&version={ver}&method=GetInfo"
                    f"&cameraIds={quote(str(camera_id))}"
                    f"&_sid={quote(str(sid))}"
                )
                try:
                    with urllib.request.urlopen(
                        info_url,
                        timeout=min(attempt_to, max(0.4, deadline - time.time())),
                        context=ctx,
                    ) as resp:
                        payload = json.loads(
                            resp.read().decode("utf-8", errors="replace")
                        )
                except Exception as e:
                    last_err = str(e)[:120]
                    continue
                if not payload.get("success"):
                    last_err = f"ss_getinfo_failed_v{ver}"
                    continue
                data = (
                    payload.get("data") if isinstance(payload.get("data"), dict) else {}
                )
                cams = data.get("cameras") if isinstance(data, dict) else None
                if not isinstance(cams, list) or not cams:
                    # Some SS builds return a single camera object.
                    cam = data if isinstance(data, dict) and data.get("id") else None
                    cams = [cam] if cam else []
                for cam in cams:
                    if not isinstance(cam, dict):
                        continue
                    cand = (
                        cam.get("snapshot_path")
                        or cam.get("snapshotPath")
                        or cam.get("snapshot_url")
                        or ""
                    )
                    cand = str(cand).strip()
                    if cand:
                        path = cand
                        break
                if path:
                    break
            if not path:
                last_err = "no_snapshot_path"
                _ss_cache_invalidate(host, trial)
                continue
            if path.startswith("http://") or path.startswith("https://"):
                abs_url = path
            else:
                if not path.startswith("/"):
                    path = "/" + path
                abs_url = f"{host.rstrip('/')}{path}"
            # Strip any embedded sid — we only keep durable URLs.
            if "_sid=" in abs_url.lower():
                from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

                parts = urlsplit(abs_url)
                q = [
                    (k, v)
                    for k, v in parse_qsl(parts.query, keep_blank_values=True)
                    if k.lower() != "_sid"
                ]
                abs_url = urlunsplit(
                    (parts.scheme, parts.netloc, parts.path, urlencode(q), parts.fragment)
                )
            # Probe without SID.
            remain = max(0.4, deadline - time.time())
            bare_cfg = dict(trial)
            jpeg, detail = _http_jpeg(
                abs_url, bare_cfg, timeout=min(1.5, attempt_to, remain)
            )
            if jpeg:
                _ss_remember_host(cfg, host)
                return abs_url, "ok_snapshot_url"
            # Confirm SID-bound GetSnapshot still works — soft note only.
            with_sid = abs_url
            join = "&" if "?" in with_sid else "?"
            with_sid = f"{with_sid}{join}_sid={quote(str(sid))}"
            remain = max(0.4, deadline - time.time())
            jpeg2, _ = _http_jpeg(
                with_sid, bare_cfg, timeout=min(1.5, attempt_to, remain)
            )
            if jpeg2:
                _ss_remember_host(cfg, host)
                return None, "sid_bound_only"
            last_err = detail or "snapshot_url_probe_failed"
            _ss_cache_invalidate(host, trial)
        except Exception as e:
            last_err = str(e)[:160]
            continue
    if _is_timeout_detail(last_err):
        return None, "timed out"
    return None, last_err


def _synology_get_snapshot_once(
    host: str, sid: str, cfg: Dict[str, Any], camera_id: Any, *, timeout: float
) -> Tuple[Optional[bytes], str]:
    ctx = _synology_ssl_ctx(host, cfg)
    snap_url = (
        f"{host}/webapi/entry.cgi?api=SYNO.SurveillanceStation.Camera"
        f"&version=1&method=GetSnapshot&cameraId={quote(str(camera_id))}"
        f"&preview=true&_sid={quote(str(sid))}"
    )
    with urllib.request.urlopen(snap_url, timeout=timeout, context=ctx) as resp:
        data = resp.read()
    if not data or data[:1] == b"{":
        return None, "ss_snapshot_failed"
    return data, "ok"


def _synology_snapshot(
    cfg: Dict[str, Any], *, timeout: float
) -> Tuple[Optional[bytes], str]:
    fail, token = _ss_gate_acquire(
        cfg, op="snapshot", wait_s=max(2.0, float(timeout) + 2.0)
    )
    if fail:
        return None, fail
    detail = "snapshot_exception"
    try:
        data, detail = _synology_snapshot_unlocked(cfg, timeout=timeout)
        return data, detail
    finally:
        _ss_gate_release(token, detail=detail)


def _synology_snapshot_unlocked(
    cfg: Dict[str, Any], *, timeout: float
) -> Tuple[Optional[bytes], str]:
    camera_id = cfg.get("camera_id")
    if camera_id is None or str(camera_id).strip() == "":
        return None, "missing_ss_host_or_camera"
    last_err = "missing_ss_host"
    for host in _synology_host_candidates(cfg):
        trial = dict(cfg)
        trial["host"] = host
        attempt_to = _synology_attempt_timeout(cfg, timeout, host=host)
        try:
            # Two attempts max: cached SID, then fresh login after invalidate.
            for attempt in (1, 2):
                sid, login_err = _synology_login(
                    host, trial, timeout=attempt_to, use_cache=(attempt == 1)
                )
                if not sid:
                    last_err = login_err
                    break
                try:
                    data, detail = _synology_get_snapshot_once(
                        host, sid, trial, camera_id, timeout=attempt_to
                    )
                except Exception as e:
                    last_err = str(e)[:160]
                    _ss_cache_invalidate(host, trial)
                    continue
                if data:
                    _ss_remember_host(cfg, host)
                    # Keep SID hot — no logout on the still path.
                    return data, detail
                last_err = detail
                _ss_cache_invalidate(host, trial)
            if last_err == "ss_login_failed":
                # Bad credentials — don't burn other hosts with the same account.
                # Still try next host (loopback vs LAN may differ).
                continue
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
        data = bytes(raw)
        if not looks_like_jpeg(data):
            return None, "not_jpeg"
        return data, "ok"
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
