"""CAP Command local login + session tokens (Pi-side, offline-capable)."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from edge.password_verify import check_password_hash

SESSION_TTL_SEC = 12 * 3600
MAX_ATTEMPTS = 8
LOCKOUT_SEC = 300


def _truthy(v) -> bool:
    return v in (1, True, "1", "true", "True")


def expand_command_rights(perms: Dict[str, Any], *, is_super_admin: bool = False) -> Dict[str, bool]:
    """edit ⇒ interact ⇒ view. Super Admin gets full rights."""
    if is_super_admin:
        return {"command_view": True, "command_interact": True, "command_edit": True}
    edit = _truthy(perms.get("command_edit"))
    interact = edit or _truthy(perms.get("command_interact"))
    view = interact or _truthy(perms.get("command_view"))
    return {
        "command_view": view,
        "command_interact": interact,
        "command_edit": edit,
    }


class CommandAuth:
    def __init__(
        self,
        replica_conn,
        data_dir: Path,
        get_site_id,
        redeem_cloud_grant=None,
        fetch_photo_fn=None,
        get_meta=None,
    ):
        self.replica = replica_conn
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.get_site_id = get_site_id
        self._redeem_cloud_grant = redeem_cloud_grant
        self._fetch_photo_fn = fetch_photo_fn
        self.get_meta = get_meta
        self._secret_path = self.data_dir / "command_session_secret"
        self._secret = self._load_or_create_secret()
        self._failures: Dict[str, list] = {}  # key -> [timestamps]

    def _load_or_create_secret(self) -> bytes:
        if self._secret_path.is_file():
            raw = self._secret_path.read_text(encoding="utf-8").strip()
            if raw:
                return raw.encode("utf-8")
        token = secrets.token_urlsafe(32)
        self._secret_path.write_text(token, encoding="utf-8")
        try:
            os.chmod(self._secret_path, 0o600)
        except OSError:
            pass
        return token.encode("utf-8")

    def _rate_key(self, username: str, client_ip: Optional[str]) -> str:
        return f"{(username or '').strip().lower()}|{(client_ip or '').strip()}"

    def site_deployment_tier(self) -> str:
        row = self.replica.execute(
            "SELECT deployment_tier FROM sites LIMIT 1"
        ).fetchone()
        if not row:
            return "cloud"
        try:
            tier = (row["deployment_tier"] or "cloud").strip().lower()
        except (KeyError, IndexError, TypeError):
            tier = "cloud"
        if tier not in ("cloud", "edge", "command"):
            return "cloud"
        return tier

    def site_row_present(self) -> bool:
        row = self.replica.execute("SELECT site_id FROM sites LIMIT 1").fetchone()
        return bool(row)

    def command_licensed(self) -> bool:
        if self.site_deployment_tier() == "command":
            return True
        # Stale replica after OTA: phone-home may already know Command.
        if callable(self.get_meta):
            try:
                meta = (self.get_meta("cloud_deployment_tier") or "").strip().lower()
                if meta == "command":
                    return True
            except Exception:
                pass
        return False

    def _command_not_licensed(self) -> Tuple[Dict[str, Any], int]:
        if not self.site_row_present():
            return {
                "error": (
                    "CAP Command cannot verify licensing — site replica is empty. "
                    "Wait for Edge replica sync or restart cap-edge."
                ),
                "deployment_tier": None,
                "command": False,
                "replica_sites": 0,
            }, 403
        return {
            "error": (
                "CAP Command is not licensed for this site — "
                "set deployment tier to Command in Admin, then wait for "
                "Edge replica sync (or restart cap-edge)."
            ),
            "deployment_tier": self.site_deployment_tier(),
            "command": False,
        }, 403

    def _locked(self, key: str) -> bool:
        now = time.time()
        stamps = [t for t in self._failures.get(key, []) if now - t < LOCKOUT_SEC]
        self._failures[key] = stamps
        return len(stamps) >= MAX_ATTEMPTS

    def _record_failure(self, key: str) -> None:
        now = time.time()
        stamps = [t for t in self._failures.get(key, []) if now - t < LOCKOUT_SEC]
        stamps.append(now)
        self._failures[key] = stamps

    def _clear_failures(self, key: str) -> None:
        self._failures.pop(key, None)

    def _rights_for_user(self, user_row) -> Dict[str, bool]:
        is_sa = _truthy(user_row["is_super_admin"] if "is_super_admin" in user_row.keys() else 0)
        if is_sa:
            return expand_command_rights({}, is_super_admin=True)
        site_id = self.get_site_id()
        perms = {}
        if site_id is not None:
            row = self.replica.execute(
                """
                SELECT site_permissions FROM user_site_access
                WHERE user_id = ? AND site_id = ?
                """,
                (user_row["user_id"], int(site_id)),
            ).fetchone()
            if row and row["site_permissions"]:
                try:
                    raw = json.loads(row["site_permissions"])
                    if isinstance(raw, dict):
                        perms = raw
                except Exception:
                    perms = {}
        return expand_command_rights(perms, is_super_admin=False)

    def login(
        self, username: str, password: str, *, client_ip: Optional[str] = None
    ) -> Tuple[Dict[str, Any], int]:
        if not self.command_licensed():
            return self._command_not_licensed()
        user = (username or "").strip()
        pwd = password or ""
        key = self._rate_key(user, client_ip)
        if not user or not pwd:
            return {"error": "Username and password required"}, 400
        if self._locked(key):
            return {"error": "Too many attempts — try again in a few minutes"}, 429

        row = self.replica.execute(
            """
            SELECT user_id, username, password_hash, is_active, status_flag, is_super_admin,
                   first_name, last_name, name
            FROM users
            WHERE LOWER(username) = LOWER(?)
            LIMIT 1
            """,
            (user,),
        ).fetchone()
        if not row:
            self._record_failure(key)
            return {"error": "Invalid username or password"}, 401
        if not row["password_hash"]:
            self._record_failure(key)
            # Hash is omitted for platform SA and for users without Command site rights.
            return {
                "error": (
                    "No local Command password for this account on the Pi. "
                    "Super Admins use an Assist code; site operators need Command "
                    "rights on this site in Admin (then wait one phone-home)."
                )
            }, 401
        if row["status_flag"] == "deleted" or not row["is_active"]:
            self._record_failure(key)
            return {"error": "Invalid username or password"}, 401
        # Platform SA must not authenticate from a local replica hash (removed from sync).
        if _truthy(row["is_super_admin"] if "is_super_admin" in row.keys() else 0):
            self._record_failure(key)
            return {
                "error": "Super Admin uses CAP Assist code (online) — not local password"
            }, 403
        if not check_password_hash(row["password_hash"], pwd):
            self._record_failure(key)
            return {"error": "Invalid username or password"}, 401

        rights = self._rights_for_user(row)
        if not rights.get("command_view"):
            self._record_failure(key)
            return {"error": "No Command access for this site"}, 403

        self._clear_failures(key)
        token = self._mint_session(row, rights)
        self._maybe_fetch_photo(row.get("user_id"))
        display = row["name"] or " ".join(
            p for p in [row["first_name"], row["last_name"]] if p
        ).strip() or row["username"]
        photo_url = None
        if row.get("user_id") is not None:
            photo_url = f"/api/command/user_photos/{int(row['user_id'])}"
        # Also persist avatar identity for password logins.
        try:
            from edge.command_operator import save_operator

            save_operator(
                self.data_dir,
                user_id=row.get("user_id"),
                name=display,
                photo_url=photo_url,
            )
        except Exception:
            pass
        return {
            "ok": True,
            "token": token,
            "user": {
                "user_id": row["user_id"],
                "username": row["username"],
                "name": display,
                "photo_url": photo_url,
            },
            "rights": rights,
            "expires_in": SESSION_TTL_SEC,
        }, 200

    def login_with_cloud_grant(
        self, grant: str, *, client_ip: Optional[str] = None
    ) -> Tuple[Dict[str, Any], int]:
        """Redeem a CAP-minted assist grant (Super Admin / online assist)."""
        # Do not gate on local replica tier — CAP already required Command when
        # minting the grant. Stale local tier was blocking Open Edge Command.
        raw = (grant or "").strip()
        key = self._rate_key("cloud-grant", client_ip)
        if not raw:
            return {"error": "Assist code required"}, 400
        if self._locked(key):
            return {"error": "Too many attempts — try again in a few minutes"}, 429
        if not self._redeem_cloud_grant:
            return {"error": "Cloud assist unavailable on this edge"}, 503
        try:
            claims = self._redeem_cloud_grant(raw)
        except Exception as e:
            self._record_failure(key)
            return {"error": str(e) or "Assist code rejected"}, 401
        if not isinstance(claims, dict):
            self._record_failure(key)
            return {"error": "Assist code rejected"}, 401
        rights = expand_command_rights(
            claims.get("rights") or {},
            is_super_admin=bool(claims.get("is_super_admin")),
        )
        if not rights.get("command_view"):
            self._record_failure(key)
            return {"error": "Assist code has no Command access"}, 403
        # Heal sticky wrong tier so /health and Command APIs unlock immediately.
        try:
            self.replica.execute(
                """
                UPDATE sites
                SET deployment_tier = 'command'
                WHERE deployment_tier IS NULL
                   OR LOWER(TRIM(deployment_tier)) != 'command'
                """
            )
            self.replica.commit()
        except Exception:
            pass
        uid = claims.get("user_id")
        if uid is None:
            uid = claims.get("uid")
        photo_claim = claims.get("photo_user_id")
        if photo_claim is None:
            photo_claim = claims.get("puid")
        display = (
            claims.get("name") or claims.get("username") or "Assist"
        )
        site_uid = self._lookup_user_id_by_name(display) if display else None
        uname = (claims.get("username") or "").strip()
        if site_uid is None and uname:
            site_uid = self._lookup_user_id_by_username(uname)
        # Also match pictured site users (Assist SA often ≠ badge identity).
        pictured = self._lookup_pictured_user_id(display, uname)
        try:
            grant_uid = int(uid) if uid is not None else None
        except (TypeError, ValueError):
            grant_uid = None
        try:
            grant_photo = int(photo_claim) if photo_claim is not None else None
        except (TypeError, ValueError):
            grant_photo = None
        # Prefer site / pictured identity for avatars; keep grant uid as fallback.
        session_uid = (
            site_uid
            if site_uid is not None
            else pictured
            if pictured is not None
            else grant_photo
            if grant_photo is not None
            else grant_uid
        )
        photo_uid = self._prefer_photo_user_id(
            [grant_photo, pictured, site_uid, grant_uid, session_uid]
        )
        row = {
            "user_id": session_uid,
            "photo_user_id": photo_uid or session_uid,
            "username": claims.get("username") or "assist",
            "first_name": None,
            "last_name": None,
            "name": display,
        }
        self._clear_failures(key)
        token = self._mint_session(row, rights)
        # Block briefly so the first Command open already has a local file.
        self._ensure_photo(photo_uid or session_uid, wait_sec=2.5)
        photo_url = None
        effective_photo = photo_uid or session_uid
        if effective_photo is not None:
            photo_url = f"/api/command/user_photos/{int(effective_photo)}"
        try:
            from edge.command_operator import save_operator

            save_operator(
                self.data_dir,
                user_id=effective_photo or session_uid,
                name=display,
                photo_url=photo_url,
            )
        except Exception:
            pass
        print(
            f"[command_auth] assist login session_uid={session_uid} "
            f"photo_uid={effective_photo} grant_uid={grant_uid} "
            f"site_uid={site_uid} pictured={pictured} name={display!r}",
            flush=True,
        )
        return {
            "ok": True,
            "token": token,
            "user": {
                "user_id": effective_photo or session_uid,
                "username": row["username"],
                "name": row["name"],
                "photo_url": photo_url,
            },
            "rights": rights,
            "expires_in": SESSION_TTL_SEC,
            "source": "cloud_grant",
        }, 200

    def _lookup_user_id_by_username(self, username: str) -> Optional[int]:
        uname = (username or "").strip()
        if not uname or uname.lower() in ("assist", "command", "edge", "sa"):
            return None
        try:
            row = self.replica.execute(
                """
                SELECT user_id FROM users
                WHERE lower(username) = lower(?)
                LIMIT 1
                """,
                (uname,),
            ).fetchone()
            if row and row["user_id"] is not None:
                return int(row["user_id"])
        except Exception:
            pass
        return None

    def _lookup_pictured_user_id(
        self, display_name: Optional[str], username: Optional[str]
    ) -> Optional[int]:
        """Find a replica user with has_picture whose name/username matches."""
        try:
            rows = self.replica.execute(
                """
                SELECT user_id, first_name, last_name, name, username, has_picture
                FROM users
                WHERE has_picture = 1
                """
            ).fetchall()
        except Exception:
            return None
        tokens = set()
        for raw in (display_name, username):
            if not raw:
                continue
            cleaned = str(raw).replace(",", " ").replace("·", " ")
            for part in cleaned.lower().split():
                if part and part not in ("command", "assist", "operator", "sa"):
                    tokens.add(part)
        if not tokens:
            return None
        best = None
        best_score = 0
        for r in rows or []:
            try:
                uid = int(r["user_id"])
            except (TypeError, ValueError, KeyError):
                continue
            first = (r["first_name"] or "").strip().lower()
            last = (r["last_name"] or "").strip().lower()
            name = (r["name"] or "").strip().lower()
            un = (r["username"] or "").strip().lower()
            hay = set()
            for part in f"{first} {last} {name} {un}".replace(",", " ").split():
                if part:
                    hay.add(part)
            score = len(tokens & hay)
            if score > best_score:
                best_score = score
                best = uid
        # Require at least one overlapping name token (e.g. "charles").
        return best if best_score >= 1 else None

    def _prefer_photo_user_id(self, candidates) -> Optional[int]:
        try:
            from edge.user_photos import photo_path
        except Exception:
            photo_path = None  # type: ignore
        seen = set()
        ordered = []
        for raw in candidates or []:
            if raw is None:
                continue
            try:
                uid = int(raw)
            except (TypeError, ValueError):
                continue
            if uid in seen:
                continue
            seen.add(uid)
            ordered.append(uid)
        if photo_path is not None:
            for uid in ordered:
                try:
                    if photo_path(self.data_dir, uid):
                        return uid
                except Exception:
                    pass
            # Fall back to replica has_picture flag when file not cached yet.
            try:
                for uid in ordered:
                    row = self.replica.execute(
                        "SELECT has_picture FROM users WHERE user_id = ?",
                        (uid,),
                    ).fetchone()
                    if row and int(row["has_picture"] or 0) == 1:
                        return uid
            except Exception:
                pass
        return ordered[0] if ordered else None

    def _lookup_user_id_by_name(self, display_name) -> Optional[int]:
        person = (display_name or "").strip()
        if "·" in person:
            person = person.split("·", 1)[1].strip()
        if not person:
            return None
        want = " ".join(person.lower().split())
        try:
            rows = self.replica.execute(
                "SELECT user_id, first_name, last_name, name FROM users"
            ).fetchall()
        except Exception:
            return None
        for r in rows or []:
            first = (r["first_name"] or "").strip()
            last = (r["last_name"] or "").strip()
            full = " ".join(p for p in (first, last) if p).strip()
            name = (r["name"] or "").strip()
            candidates = {
                " ".join(full.lower().split()) if full else "",
                " ".join(name.lower().split()) if name else "",
            }
            if want in candidates and r["user_id"] is not None:
                try:
                    return int(r["user_id"])
                except (TypeError, ValueError):
                    return None
        return None

    def _ensure_photo(self, user_id, wait_sec: float = 0.0) -> None:
        if not self._fetch_photo_fn or user_id is None:
            return
        try:
            from edge.user_photos import photo_path

            if photo_path(self.data_dir, user_id):
                return
        except Exception:
            pass
        done = threading.Event()

        def _run():
            try:
                self._fetch_photo_fn(int(user_id))
            except Exception:
                pass
            finally:
                done.set()

        threading.Thread(target=_run, daemon=True).start()
        if wait_sec and wait_sec > 0:
            done.wait(timeout=float(wait_sec))

    def _maybe_fetch_photo(self, user_id) -> None:
        self._ensure_photo(user_id, wait_sec=0.0)

    def _mint_session(self, row, rights: Dict[str, bool]) -> str:
        now = int(time.time())
        display = (
            (row.get("name") or "").strip()
            or " ".join(
                p
                for p in [row.get("first_name") or "", row.get("last_name") or ""]
                if p
            ).strip()
            or (row.get("username") or "").strip()
            or "command"
        )
        try:
            uid = int(row["user_id"]) if row.get("user_id") is not None else None
        except (TypeError, ValueError):
            uid = None
        try:
            pid = (
                int(row["photo_user_id"])
                if row.get("photo_user_id") is not None
                else uid
            )
        except (TypeError, ValueError):
            pid = uid
        payload = {
            "uid": uid,
            "pid": pid,
            "u": row.get("username"),
            "n": display,
            "rights": rights,
            "iat": now,
            "exp": now + SESSION_TTL_SEC,
            "nonce": secrets.token_hex(8),
        }
        body = json.dumps(payload, separators=(",", ":"), sort_keys=True)
        sig = hmac.new(self._secret, body.encode("utf-8"), hashlib.sha256).hexdigest()
        # token = base64url(body).sig — use hex body for simplicity (no padding issues)
        import base64

        packed = base64.urlsafe_b64encode(body.encode("utf-8")).decode("ascii").rstrip("=")
        return f"{packed}.{sig}"

    def verify_session(self, token: str) -> Optional[Dict[str, Any]]:
        if not token or "." not in token:
            return None
        packed, sig = token.rsplit(".", 1)
        if not packed or not sig:
            return None
        import base64

        pad = "=" * (-len(packed) % 4)
        try:
            body = base64.urlsafe_b64decode(packed + pad).decode("utf-8")
        except Exception:
            return None
        expect = hmac.new(self._secret, body.encode("utf-8"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expect, sig):
            return None
        try:
            payload = json.loads(body)
        except Exception:
            return None
        if int(payload.get("exp") or 0) < int(time.time()):
            return None
        rights = payload.get("rights") or {}
        if not isinstance(rights, dict):
            rights = {}
        rights = expand_command_rights(rights)
        if not rights.get("command_view"):
            return None
        uid = payload.get("uid")
        pid = payload.get("pid")
        if pid is None:
            pid = uid
        return {
            "user_id": uid,
            "photo_user_id": pid,
            "username": payload.get("u"),
            "name": payload.get("n") or payload.get("u"),
            "rights": rights,
        }
