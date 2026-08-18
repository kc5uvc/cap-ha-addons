"""Collect lightweight Pi host facts for CAP Admin edge info."""
from __future__ import annotations

import json
import os
import platform
import shutil
import socket
import time
import urllib.request
from pathlib import Path
from typing import Any, Dict, Optional


def _read_os_release() -> Dict[str, str]:
    out: Dict[str, str] = {}
    path = Path("/etc/os-release")
    if not path.is_file():
        return out
    try:
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line or "=" not in line or line.startswith("#"):
                continue
            k, _, v = line.partition("=")
            out[k.strip()] = v.strip().strip('"')
    except Exception:
        pass
    return out


def _meminfo_mb() -> Dict[str, Optional[int]]:
    total = avail = None
    try:
        text = Path("/proc/meminfo").read_text(encoding="utf-8", errors="replace")
        for line in text.splitlines():
            if line.startswith("MemTotal:"):
                total = int(line.split()[1]) // 1024
            elif line.startswith("MemAvailable:"):
                avail = int(line.split()[1]) // 1024
    except Exception:
        pass
    return {"mem_total_mb": total, "mem_available_mb": avail}


def _uptime_sec() -> Optional[int]:
    try:
        raw = Path("/proc/uptime").read_text(encoding="utf-8").split()[0]
        return int(float(raw))
    except Exception:
        return None


def _cpu_count() -> Optional[int]:
    try:
        n = os.cpu_count()
        return int(n) if n else None
    except Exception:
        return None


def _disk_free_gb(path: Path) -> Optional[float]:
    try:
        usage = shutil.disk_usage(str(path))
        return round(usage.free / (1024**3), 1)
    except Exception:
        return None


def _supervisor_api_get(path: str, *, timeout: float = 2.5) -> Optional[Dict[str, Any]]:
    """GET Supervisor API (add-on only). Returns data dict or None."""
    token = (os.environ.get("SUPERVISOR_TOKEN") or "").strip()
    if not token:
        return None
    url = path if path.startswith("http://") else f"http://supervisor{path}"
    try:
        req = urllib.request.Request(
            url,
            headers={"Authorization": f"Bearer {token}"},
            method="GET",
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8", errors="replace"))
        if not isinstance(payload, dict):
            return None
        data = payload.get("data")
        return data if isinstance(data, dict) else payload
    except Exception:
        return None


def collect_ha_environment() -> Dict[str, Any]:
    """
    HA install metadata for Admin Edge Details.

    Prefer Supervisor when SUPERVISOR_TOKEN is present (HAOS / Supervised add-on).
    Never raises.
    """
    out: Dict[str, Any] = {}
    has_supervisor = bool((os.environ.get("SUPERVISOR_TOKEN") or "").strip())
    if not has_supervisor:
        return out

    info = _supervisor_api_get("/info") or {}
    core = _supervisor_api_get("/core/info") or {}
    host = _supervisor_api_get("/host/info") or {}

    # Supervisor version (prefer /info.version; some builds nest under supervisor)
    for key in ("version", "supervisor"):
        raw = info.get(key)
        if isinstance(raw, str) and raw.strip():
            out["supervisor_version"] = raw.strip()[:64]
            break
        if isinstance(raw, dict):
            ver = str(raw.get("version") or "").strip()
            if ver:
                out["supervisor_version"] = ver[:64]
                break

    channel = str(info.get("channel") or "").strip()
    if channel:
        out["supervisor_channel"] = channel[:32]
    if "healthy" in info:
        out["supervisor_healthy"] = bool(info.get("healthy"))
    if "supported" in info:
        out["supervisor_supported"] = bool(info.get("supported"))

    # Core / HA version
    ha_ver = (
        str(core.get("version") or "").strip()
        or str(info.get("homeassistant") or "").strip()
    )
    if isinstance(info.get("homeassistant"), dict):
        ha_ver = ha_ver or str(info["homeassistant"].get("version") or "").strip()
    if ha_ver:
        out["ha_version"] = ha_ver[:64]

    machine = str(core.get("machine") or info.get("arch") or "").strip()
    if machine:
        out["ha_machine"] = machine[:64]

    os_name = str(host.get("operating_system") or "").strip()
    if os_name:
        out["haos_version"] = os_name[:128]

    # Install type from Supervisor presence + host OS naming.
    os_l = os_name.lower()
    if "home assistant os" in os_l or "hassos" in os_l or os_l.startswith("haos"):
        out["ha_installation_type"] = "Home Assistant OS"
    else:
        out["ha_installation_type"] = "Home Assistant Supervised"

    return out


def collect_host_info(data_dir: Optional[Path] = None) -> Dict[str, Any]:
    """Best-effort snapshot — never raises."""
    release = _read_os_release()
    mem = _meminfo_mb()
    disk_path = Path(data_dir) if data_dir else Path.home()
    info: Dict[str, Any] = {
        "hostname": socket.gethostname() or None,
        "os": platform.system() or None,
        "os_pretty": release.get("PRETTY_NAME") or release.get("NAME"),
        "kernel": platform.release() or None,
        "arch": platform.machine() or None,
        "python": platform.python_version() or None,
        "cpu_count": _cpu_count(),
        "mem_total_mb": mem.get("mem_total_mb"),
        "mem_available_mb": mem.get("mem_available_mb"),
        "disk_free_gb": _disk_free_gb(disk_path),
        "uptime_sec": _uptime_sec(),
        "collected_at": time.time(),
    }
    try:
        info.update(collect_ha_environment())
    except Exception:
        pass
    # Drop empty values to keep payload small
    return {k: v for k, v in info.items() if v is not None and v != ""}
