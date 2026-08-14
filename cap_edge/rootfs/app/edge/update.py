"""Apply CAP Edge agent package updates (downloaded from CAP)."""
from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from pathlib import Path
from typing import Optional


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def download_package(
    url: str,
    dest: Path,
    *,
    token: Optional[str] = None,
    ssl_context=None,
    timeout: int = 120,
) -> None:
    headers = {
        "Accept": "application/octet-stream",
        "User-Agent": "CloudAccessPro-Edge-Updater",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers, method="GET")
    with urllib.request.urlopen(req, timeout=timeout, context=ssl_context) as resp:
        dest.write_bytes(resp.read())


def apply_package_tarball(tarball: Path, install_root: Path) -> None:
    """
    Extract package into install_root.
    Preserves edge/data, edge/.env, edge/.venv.
    """
    install_root = install_root.resolve()
    with tempfile.TemporaryDirectory(prefix="cap-edge-upd-") as tmp:
        tmp_path = Path(tmp)
        with tarfile.open(tarball, "r:gz") as tf:
            try:
                tf.extractall(tmp_path, filter="data")
            except TypeError:
                tf.extractall(tmp_path)

        payload = tmp_path
        children = list(payload.iterdir())
        if len(children) == 1 and children[0].is_dir():
            payload = children[0]

        for src in payload.rglob("*"):
            if not src.is_file():
                continue
            rel = src.relative_to(payload)
            posix = rel.as_posix()
            if posix == "edge/.env" or posix.startswith("edge/data/") or posix.startswith("edge/.venv/"):
                continue
            if posix.startswith("edge/.venv"):
                continue
            dest = install_root / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dest)


def _install_requirements(install_root: Path) -> None:
    """Install edge/requirements.txt into the preserved venv (e.g. werkzeug for scrypt)."""
    req = install_root / "edge" / "requirements.txt"
    pip = install_root / "edge" / ".venv" / "bin" / "pip"
    if not req.is_file():
        return
    if not pip.is_file():
        # Windows / alternate layouts — try venv python -m pip
        py = install_root / "edge" / ".venv" / "bin" / "python"
        if not py.is_file():
            print("[update] skip requirements: no edge/.venv", file=sys.stderr)
            return
        cmd = [str(py), "-m", "pip", "install", "-q", "-r", str(req)]
    else:
        cmd = [str(pip), "install", "-q", "-r", str(req)]
    try:
        subprocess.run(cmd, check=True, timeout=180)
        print("[update] edge requirements installed")
    except Exception as exc:
        print(f"[update] requirements install failed: {exc}", file=sys.stderr)


def restart_via_systemd(unit: str = "cap-edge.service") -> bool:
    """Best-effort restart; returns True if systemctl was invoked."""
    try:
        subprocess.run(
            ["sudo", "-n", "systemctl", "restart", unit],
            check=True,
            timeout=60,
        )
        return True
    except Exception:
        return False


def run_update(
    *,
    url: str,
    expected_sha256: str,
    token: str,
    install_root: Path,
    ssl_context=None,
    systemd_unit: str = "cap-edge.service",
) -> None:
    expected = (expected_sha256 or "").strip().lower()
    if len(expected) != 64:
        raise ValueError("agent_update.sha256 missing or invalid")

    with tempfile.TemporaryDirectory(prefix="cap-edge-dl-") as tmp:
        tarball = Path(tmp) / "package.tar.gz"
        download_package(url, tarball, token=token, ssl_context=ssl_context)
        digest = sha256_file(tarball)
        if digest != expected:
            raise ValueError(
                f"sha256 mismatch (got {digest[:12]}… expected {expected[:12]}…)"
            )
        apply_package_tarball(tarball, install_root)
        _install_requirements(install_root)

    restarted = restart_via_systemd(systemd_unit)
    if restarted:
        print("[update] package applied; systemctl restart requested")
        # Give systemd a moment; then exit so the old process does not linger.
        sys.exit(0)
    print(
        "[update] package applied; restart the agent manually "
        "(or install systemd via edge/install_service.sh)",
        file=sys.stderr,
    )
    sys.exit(0)
