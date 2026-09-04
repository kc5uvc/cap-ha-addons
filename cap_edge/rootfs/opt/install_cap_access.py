#!/usr/bin/env python3
"""Install / upgrade CAP Access into Home Assistant custom_components.

Runs from CAP Edge add-on start (HAOS). Source tree is baked at /opt/cap_access.
HA config is mounted at /homeassistant (Supervisor homeassistant_config map).
"""
from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path


SRC = Path("/opt/cap_access")
STATUS_NAME = "cap_access_install.json"


def _read_version(manifest: Path) -> str:
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
    except Exception:
        return ""
    return str(data.get("version") or "").strip()


def _ha_config_roots() -> list[Path]:
    """Prefer Supervisor homeassistant_config mount; fall back to legacy /config."""
    roots: list[Path] = []
    for p in (Path("/homeassistant"), Path("/config")):
        if p.is_dir() and p not in roots:
            roots.append(p)
    return roots


def _write_status(data_dir: Path, payload: dict) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    path = data_dir / STATUS_NAME
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def main() -> int:
    data_dir = Path(os.environ.get("EDGE_DATA_DIR") or "/data")
    if not SRC.is_dir() or not (SRC / "manifest.json").is_file():
        _write_status(
            data_dir,
            {
                "ok": False,
                "installed": False,
                "error": "bundled_cap_access_missing",
                "message": "CAP Access bundle not found in add-on image.",
            },
        )
        print("CAP Access: bundle missing at /opt/cap_access", file=sys.stderr)
        return 0

    wanted = _read_version(SRC / "manifest.json") or "unknown"
    roots = _ha_config_roots()
    if not roots:
        _write_status(
            data_dir,
            {
                "ok": False,
                "installed": False,
                "wanted_version": wanted,
                "error": "ha_config_not_mounted",
                "message": (
                    "Home Assistant config is not mounted into the add-on. "
                    "Update CAP Edge and approve the homeassistant_config map, "
                    "or copy custom_components/cap_access manually."
                ),
            },
        )
        print("CAP Access: HA config not mounted (/homeassistant or /config)", file=sys.stderr)
        return 0

    ha_root = roots[0]
    dest = ha_root / "custom_components" / "cap_access"
    dest_manifest = dest / "manifest.json"
    current = _read_version(dest_manifest) if dest_manifest.is_file() else ""

    if current == wanted and dest.is_dir():
        _write_status(
            data_dir,
            {
                "ok": True,
                "installed": True,
                "updated": False,
                "version": wanted,
                "path": str(dest),
                "ha_config_root": str(ha_root),
                "restart_required": False,
                "message": f"CAP Access {wanted} already installed.",
            },
        )
        print(f"CAP Access: already installed v{wanted} at {dest}")
        return 0

    dest.parent.mkdir(parents=True, exist_ok=True)
    staging = dest.parent / f".cap_access_staging_{os.getpid()}"
    if staging.exists():
        shutil.rmtree(staging)
    shutil.copytree(SRC, staging)
    if dest.exists():
        shutil.rmtree(dest)
    staging.rename(dest)

    _write_status(
        data_dir,
        {
            "ok": True,
            "installed": True,
            "updated": True,
            "version": wanted,
            "previous_version": current or None,
            "path": str(dest),
            "ha_config_root": str(ha_root),
            "restart_required": True,
            "message": (
                f"CAP Access {wanted} installed to custom_components. "
                "Restart Home Assistant (Settings → System → Restart), "
                "then Settings → Devices & Services → Add Integration → CAP Access."
            ),
        },
    )
    print(
        f"CAP Access: installed v{wanted}"
        + (f" (was {current})" if current else "")
        + f" → {dest}"
    )
    print("CAP Access: restart Home Assistant Core to load the integration.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
