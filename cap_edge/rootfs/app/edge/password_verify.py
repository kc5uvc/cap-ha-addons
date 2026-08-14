"""Verify Admin/Command password hashes on the Pi (Werkzeug-compatible)."""
from __future__ import annotations

import base64
import hashlib
import hmac
from typing import Optional

try:
    from werkzeug.security import check_password_hash as _wz_check
except ImportError:  # pragma: no cover
    _wz_check = None


def check_password_hash(pwhash: Optional[str], password: str) -> bool:
    """Accept Werkzeug-style hashes used by CAP Admin login."""
    if not pwhash or not password:
        return False
    if _wz_check is not None:
        try:
            return bool(_wz_check(pwhash, password))
        except Exception:
            pass
    return _check_pbkdf2(pwhash, password)


def _check_pbkdf2(pwhash: str, password: str) -> bool:
    # Werkzeug: pbkdf2:sha256:iterations$salt$hash (hash is urlsafe/base64)
    if not pwhash.startswith("pbkdf2:"):
        return False
    try:
        meta, salt, digest = pwhash.split("$", 2)
        parts = meta.split(":")
        if len(parts) != 3 or parts[1] != "sha256":
            return False
        iterations = int(parts[2])
        dk = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), salt.encode("utf-8"), iterations
        )
        # Compare as hex and as base64 (Werkzeug default)
        if hmac.compare_digest(dk.hex(), digest):
            return True
        b64 = base64.b64encode(dk).decode("ascii").strip()
        if hmac.compare_digest(b64, digest) or hmac.compare_digest(b64.rstrip("="), digest.rstrip("=")):
            return True
        urlsafe = base64.urlsafe_b64encode(dk).decode("ascii").strip()
        return hmac.compare_digest(urlsafe.rstrip("="), digest.rstrip("="))
    except Exception:
        return False
