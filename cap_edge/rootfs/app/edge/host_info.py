"""Collect lightweight Pi host facts for CAP Admin edge info."""
from __future__ import annotations

import os
import platform
import shutil
import socket
import time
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
    # Drop empty values to keep payload small
    return {k: v for k, v in info.items() if v is not None and v != ""}
