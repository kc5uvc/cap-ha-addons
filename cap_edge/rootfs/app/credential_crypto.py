"""
Peppered HMAC verifiers for door credentials and door API keys.

CREDENTIAL_PEPPER must live outside the DB (env). Do not reuse SECRET_KEY so
JWT rotation does not invalidate badges or door keys.

PIN wrap (optional): Fernet ciphertext for Z-Wave usercode sync only.
ACL lookup still uses irreversible HMAC; never log unwrap results.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
from typing import Optional


def credential_pepper() -> bytes:
    raw = (os.getenv("CREDENTIAL_PEPPER") or "").strip()
    if not raw:
        raise RuntimeError(
            "CREDENTIAL_PEPPER must be set in .env "
            '(generate with: python -c "import secrets; print(secrets.token_hex(32))")'
        )
    return raw.encode("utf-8")


def _hmac_hex(pepper: bytes, message: str) -> str:
    return hmac.new(
        pepper, message.encode("utf-8"), hashlib.sha256
    ).hexdigest()


def normalize_credential_value(raw) -> str:
    return str(raw or "").strip()


def hash_door_api_key(raw, *, pepper: bytes | None = None) -> str:
    key = normalize_credential_value(raw)
    if not key:
        raise ValueError("door API key is empty")
    return _hmac_hex(pepper or credential_pepper(), f"door_api_key|{key}")


def hash_credential(customer_id, raw, *, pepper: bytes | None = None) -> str:
    value = normalize_credential_value(raw)
    if not value:
        raise ValueError("credential value is empty")
    try:
        cid = int(customer_id)
    except (TypeError, ValueError) as exc:
        raise ValueError("customer_id is required for credential hashing") from exc
    return _hmac_hex(pepper or credential_pepper(), f"{cid}|{value}")


def credential_display_hint(raw, cred_type: str = "tag") -> str:
    value = normalize_credential_value(raw)
    kind = (cred_type or "tag").strip().lower()
    if kind == "pin":
        return "••••"
    if not value:
        return "••••"
    if len(value) <= 4:
        return "••••"
    return f"…{value[-4:]}"


def door_api_key_hint(raw) -> str:
    key = normalize_credential_value(raw)
    if not key:
        return ""
    if len(key) <= 8:
        return "••••••••"
    return f"{key[:4]}…{key[-4:]}"


_HEX64 = re.compile(r"^[0-9a-f]{64}$")


def looks_like_cred_hash(value) -> bool:
    return bool(_HEX64.match(str(value or "").strip().lower()))


def _pin_wrap_key(*, pepper: Optional[bytes] = None) -> bytes:
    return hashlib.sha256(
        b"cap_pin_wrap_v1|" + (pepper if pepper is not None else credential_pepper())
    ).digest()


def _xor_keystream(key: bytes, nonce: bytes, length: int) -> bytes:
    out = bytearray()
    counter = 0
    while len(out) < length:
        block = hashlib.sha256(key + nonce + counter.to_bytes(4, "big")).digest()
        out.extend(block)
        counter += 1
    return bytes(out[:length])


def wrap_pin(raw, *, pepper: Optional[bytes] = None) -> str:
    """Encrypt PIN for Edge usercode sync. Prefix v1: for future rotation.

    Stdlib-only stream cipher + HMAC (pepper-derived). Never log unwrap results.
    """
    value = normalize_credential_value(raw)
    if not value:
        raise ValueError("PIN is empty")
    key = _pin_wrap_key(pepper=pepper)
    nonce = os.urandom(16)
    plain = value.encode("utf-8")
    ct = bytes(a ^ b for a, b in zip(plain, _xor_keystream(key, nonce, len(plain))))
    mac = hmac.new(key, nonce + ct, hashlib.sha256).digest()
    token = base64.urlsafe_b64encode(nonce + ct + mac).decode("ascii").rstrip("=")
    return f"v1:{token}"


def unwrap_pin(wrapped, *, pepper: Optional[bytes] = None) -> str:
    """Recover PIN from wrap_pin output. Raises ValueError on bad input."""
    raw = str(wrapped or "").strip()
    if not raw:
        raise ValueError("wrapped PIN is empty")
    if raw.startswith("v1:"):
        raw = raw[3:]
    pad = "=" * (-len(raw) % 4)
    try:
        blob = base64.urlsafe_b64decode(raw + pad)
    except Exception as exc:
        raise ValueError("wrapped PIN is not valid base64") from exc
    if len(blob) < 16 + 32:
        raise ValueError("wrapped PIN is too short")
    nonce, rest = blob[:16], blob[16:]
    ct, mac = rest[:-32], rest[-32:]
    key = _pin_wrap_key(pepper=pepper)
    expect = hmac.new(key, nonce + ct, hashlib.sha256).digest()
    if not hmac.compare_digest(mac, expect):
        raise ValueError("wrapped PIN MAC mismatch")
    plain = bytes(a ^ b for a, b in zip(ct, _xor_keystream(key, nonce, len(ct))))
    out = plain.decode("utf-8").strip()
    if not out:
        raise ValueError("wrapped PIN decoded empty")
    return out


def pin_code_fingerprint(raw) -> str:
    """Non-secret fingerprint to detect PIN changes without storing plaintext."""
    value = normalize_credential_value(raw)
    return hashlib.sha256(f"pin_fp|{value}".encode("utf-8")).hexdigest()[:32]


def hash_local_master_credential(local_auth_key: str, raw_value) -> str:
    """Door-local master verifier: HMAC-SHA256(local_auth_key, raw).hex.

    Used for PIN and tag (and later other short credentials). Same keyed hash
    family — do not put bcrypt/argon2 on the unlock path.
    """
    key = normalize_credential_value(local_auth_key)
    value = normalize_credential_value(raw_value)
    if not key or not value:
        raise ValueError("local_auth_key and credential value required")
    return hmac.new(
        key.encode("utf-8"), value.encode("utf-8"), hashlib.sha256
    ).hexdigest()


def hash_local_master_pin(local_auth_key: str, raw_pin) -> str:
    """Alias for door-local master PIN hash (HMAC-SHA256)."""
    return hash_local_master_credential(local_auth_key, raw_pin)


def hash_local_master_tag(local_auth_key: str, raw_tag) -> str:
    """Door-local master tag verifier (same HMAC as PIN, separate pack slot)."""
    return hash_local_master_credential(local_auth_key, raw_tag)

