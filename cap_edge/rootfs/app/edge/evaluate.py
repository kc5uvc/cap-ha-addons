"""Local check_access evaluation against SQLite replica."""
from __future__ import annotations

import sys
import time
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from access_evaluate import (  # noqa: E402
    SqliteParamCursor,
    evaluate_door_access,
    normalize_site_timezone,
)
from credential_crypto import (  # noqa: E402
    hash_credential,
    hash_door_api_key,
    normalize_credential_value,
)
from master_access import should_grant_master_bypass  # noqa: E402


def _person_name(user: Dict[str, Any]) -> str:
    parts = [user.get("first_name") or "", user.get("last_name") or ""]
    name = " ".join(p for p in parts if p).strip()
    return name or user.get("name") or user.get("username") or f"user:{user.get('user_id')}"


def _user_has_site(cur: SqliteParamCursor, user_id, site_id) -> bool:
    cur.execute(
        """
        SELECT 1 AS ok FROM users u
        WHERE u.user_id = %s
          AND (
                u.primary_site_id = %s
             OR EXISTS (
                    SELECT 1 FROM user_site_access usa
                    WHERE usa.user_id = u.user_id AND usa.site_id = %s
                )
          )
        LIMIT 1
        """,
        (user_id, site_id, site_id),
    )
    return bool(cur.fetchone())


def _user_is_master_for_site(cur: SqliteParamCursor, user_row: Dict[str, Any], site_id) -> bool:
    if not int(user_row.get("is_master_code") or 0):
        return False
    scope = str(user_row.get("master_scope") or "none").strip().lower()
    if scope == "customer":
        return True
    if scope != "sites":
        return False
    try:
        cur.execute(
            """
            SELECT 1 AS ok FROM user_master_sites
            WHERE user_id = %s AND site_id = %s LIMIT 1
            """,
            (int(user_row["user_id"]), int(site_id)),
        )
        return bool(cur.fetchone())
    except Exception:
        return False


def _master_policy(conn) -> str:
    try:
        row = conn.execute(
            "SELECT value FROM meta WHERE key = ?", ("master_code_policy",)
        ).fetchone()
        if row:
            val = row["value"] if hasattr(row, "keys") else row[0]
            p = str(val or "always").strip().lower()
            if p in ("always", "degraded_only"):
                return p
    except Exception:
        pass
    return "always"


def check_access_local(
    conn,
    api_key: str,
    tag_id: str,
    cred_type: str = "tag",
    pepper: Optional[bytes] = None,
) -> Tuple[Dict[str, Any], int]:
    """
    Returns (json_body, http_status).
    Mirrors CAP Cloud request shape for firmware compatibility.
    """
    t0 = time.perf_counter()

    def done(body: Dict[str, Any], status: int):
        body.setdefault("source", "CAP Edge")
        body["duration_ms"] = int((time.perf_counter() - t0) * 1000)
        body["decision_ms"] = body["duration_ms"]
        return body, status

    api_key = normalize_credential_value(api_key)
    tag_id = normalize_credential_value(tag_id)
    if not api_key or not tag_id:
        return done({"access": False, "granted": False, "reason": "Missing api_key or tag_id"}, 400)

    cur = SqliteParamCursor(conn)
    try:
        key_hash = hash_door_api_key(api_key, pepper=pepper)
    except Exception:
        return done({"access": False, "granted": False, "reason": "Invalid api_key"}, 401)

    cur.execute(
        """
        SELECT d.*, s.timezone AS site_timezone, s.customer_id AS site_customer_id
        FROM doors d
        JOIN sites s ON s.site_id = d.site_id
        WHERE d.door_api_key_hash = %s
        LIMIT 1
        """,
        (key_hash,),
    )
    door = cur.fetchone()
    if not door:
        return done({"access": False, "granted": False, "reason": "Invalid door API key"}, 401)
    if (door.get("status_flag") or "active") == "deleted":
        return done(
            {
                "access": False,
                "granted": False,
                "reason": "Door deleted",
                "door_id": door.get("door_id"),
            },
            403,
        )
    if not door.get("is_active"):
        return done(
            {
                "access": False,
                "granted": False,
                "reason": "Door inactive",
                "door_id": door.get("door_id"),
            },
            403,
        )

    customer_id = door.get("site_customer_id") or door.get("customer_id")
    site_id = door.get("site_id")
    site_tz = normalize_site_timezone(door.get("site_timezone"))
    door_id = door.get("door_id")

    def deny(reason: str, status: int = 403, user: Optional[str] = None):
        body: Dict[str, Any] = {
            "access": False,
            "granted": False,
            "reason": reason,
            "door_id": door_id,
        }
        if user:
            body["user"] = user
        return done(body, status)

    try:
        cred_hash = hash_credential(customer_id, tag_id, pepper=pepper)
    except Exception:
        return deny("Invalid credential", 400)

    cur.execute(
        """
        SELECT c.*, u.user_id, u.is_active AS user_active, u.status_flag AS user_status,
               u.first_name, u.last_name, u.name, u.username, u.customer_id,
               u.effective_date, u.expiration_date,
               COALESCE(u.is_master_code, 0) AS is_master_code,
               COALESCE(u.master_scope, 'none') AS master_scope
        FROM credentials c
        JOIN users u ON u.user_id = c.user_id
        WHERE c.cred_hash = %s AND u.customer_id = %s
        LIMIT 1
        """,
        (cred_hash, customer_id),
    )
    row = cur.fetchone()
    if not row:
        try:
            cur.execute("SELECT COUNT(*) AS c FROM users")
            n_users = cur.fetchone() or {}
            cur.execute("SELECT COUNT(*) AS c FROM credentials")
            n_creds = cur.fetchone() or {}
            print(
                f"[access] unknown credential door={door_id} "
                f"customer_id={customer_id} site_id={site_id} "
                f"replica_users={n_users.get('c')} "
                f"replica_creds={n_creds.get('c')} "
                f"cred_len={len(tag_id)} type={cred_type}",
                file=sys.stderr,
            )
        except Exception:
            pass
        return deny("Unknown credential")
    if not row.get("is_enabled"):
        return deny("Credential disabled", user=_person_name(row))
    if (row.get("user_status") or "active") == "deleted" or not row.get("user_active"):
        return deny("User inactive", user=_person_name(row))

    is_master_here = _user_is_master_for_site(cur, row, site_id)
    if not _user_has_site(cur, row["user_id"], site_id) and not is_master_here:
        return deny("User not assigned to this site", user=_person_name(row))

    if is_master_here:
        policy = _master_policy(conn)
        # Local Edge evaluation is the online path for Edge sites; treat as
        # non-degraded unless a future uplink flag says otherwise.
        if should_grant_master_bypass(policy=policy, degraded=False):
            body = {
                "access": True,
                "granted": True,
                "reason": "Master code",
                "user": _person_name(row),
                "user_id": row.get("user_id"),
                "door_id": door_id,
            }
            return done(body, 200)

    granted, reason, _trace = evaluate_door_access(
        cur, row["user_id"], door["door_id"], site_timezone=site_tz
    )
    body = {
        "access": bool(granted),
        "granted": bool(granted),
        "reason": reason,
        "user": _person_name(row),
        "user_id": row.get("user_id"),
        "door_id": door_id,
    }
    return done(body, 200)


def claim_open_local(
    conn,
    runtime,
    api_key: str,
    pepper: Optional[bytes] = None,
) -> Tuple[Dict[str, Any], int]:
    """
    Door board claims a pending remote-open pulse (Command / HA).
    Auth: door api_key in body (same as check_access). No Bearer.
    """
    api_key = normalize_credential_value(api_key)
    if not api_key:
        return {"pulse": False, "error": "Missing api_key"}, 400
    try:
        key_hash = hash_door_api_key(api_key, pepper=pepper)
    except Exception:
        return {"pulse": False, "error": "Invalid api_key"}, 401

    cur = SqliteParamCursor(conn)
    cur.execute(
        """
        SELECT d.door_id, d.is_active, d.status_flag
        FROM doors d
        WHERE d.door_api_key_hash = %s
        LIMIT 1
        """,
        (key_hash,),
    )
    door = cur.fetchone()
    if not door:
        return {"pulse": False, "error": "Invalid door API key"}, 401
    if (door.get("status_flag") or "active") == "deleted" or not door.get("is_active"):
        return {"pulse": False, "error": "Door inactive"}, 403

    claimed = runtime.claim_pending_pulse(str(door["door_id"]))
    st = runtime.get_status(str(door["door_id"])) or {}
    held = bool(st.get("held_unlocked"))
    body: Dict[str, Any] = {
        "pulse": False,
        "held": held,
        "door_id": door["door_id"],
    }
    if not claimed:
        return body, 200
    body["pulse"] = True
    body["seconds"] = claimed["seconds"]
    return body, 200


def door_telemetry_local(
    conn,
    runtime,
    api_key: str,
    *,
    pepper: Optional[bytes] = None,
    contact_open: Optional[bool] = None,
    online: Optional[bool] = True,
) -> Tuple[Dict[str, Any], int]:
    """
    Door board reports contact / online telemetry (Command + HA sensors).
    Auth: door api_key in body (same as claim_open). No Bearer.
    """
    api_key = normalize_credential_value(api_key)
    if not api_key:
        return {"ok": False, "error": "Missing api_key"}, 400
    try:
        key_hash = hash_door_api_key(api_key, pepper=pepper)
    except Exception:
        return {"ok": False, "error": "Invalid api_key"}, 401

    cur = SqliteParamCursor(conn)
    cur.execute(
        """
        SELECT d.door_id, d.is_active, d.status_flag
        FROM doors d
        WHERE d.door_api_key_hash = %s
        LIMIT 1
        """,
        (key_hash,),
    )
    door = cur.fetchone()
    if not door:
        return {"ok": False, "error": "Invalid door API key"}, 401
    if (door.get("status_flag") or "active") == "deleted" or not door.get("is_active"):
        return {"ok": False, "error": "Door inactive"}, 403

    door_id = str(door["door_id"])
    before = runtime.get_status(door_id) or {}
    prev_contact = before.get("contact_open")
    st = runtime.apply_telemetry(
        door_id,
        online=None if online is None else bool(online),
        contact_open=None if contact_open is None else bool(contact_open),
    )
    if not st:
        return {"ok": False, "error": "Door runtime missing", "door_id": door_id}, 404
    contact_changed = False
    if contact_open is not None:
        contact_changed = bool(prev_contact) != bool(st.get("contact_open"))
    return {
        "ok": True,
        "door_id": door_id,
        "status": st,
        "contact_changed": contact_changed,
    }, 200


def local_access_local(
    conn,
    api_key: str,
    event_raw: str,
    *,
    pepper: Optional[bytes] = None,
    outcome: str = "approved",
    reason: Optional[str] = None,
) -> Tuple[Dict[str, Any], int]:
    """
    Door board reports REX / Motion after it already unlocked (audit + Command UI).
    Auth: door api_key (same as check_access). Never on the unlock critical path.
    """
    api_key = normalize_credential_value(api_key)
    if not api_key:
        return {"ok": False, "error": "Missing api_key"}, 400
    kind_in = (event_raw or "").strip().lower()
    if kind_in in ("rex", "request to exit", "request_to_exit", "rte"):
        kind = "REX"
        cred_type = "rex"
    elif kind_in in ("motion", "pir", "auto"):
        kind = "Motion"
        cred_type = "motion"
    elif kind_in in ("master", "master_code", "local_master", "local master"):
        kind = "Master"
        cred_type = "master"
    else:
        return {"ok": False, "error": "event must be rex, motion, or master"}, 400

    outcome_n = (outcome or "approved").strip().lower()
    if outcome_n in ("ignored", "skip", "skipped", "outside_window"):
        granted = False
        default_reason = (
            "Motion ignored — outside authorize window"
            if kind == "Motion"
            else f"{kind} event ignored"
        )
    elif outcome_n in ("denied", "deny", "false", "0"):
        granted = False
        default_reason = f"{kind} denied"
    else:
        granted = True
        if kind == "REX":
            default_reason = "Request to exit — local unlock (life safety)"
        elif kind == "Motion":
            default_reason = "Motion — local unlock (authorize window)"
        else:
            default_reason = "Master code — door-local unlock (offline / upline down)"

    try:
        key_hash = hash_door_api_key(api_key, pepper=pepper)
    except Exception:
        return {"ok": False, "error": "Invalid api_key"}, 401

    cur = SqliteParamCursor(conn)
    cur.execute(
        """
        SELECT d.door_id, d.name, d.site_id, d.customer_id, d.is_active, d.status_flag,
               d.open_seconds
        FROM doors d
        WHERE d.door_api_key_hash = %s
        LIMIT 1
        """,
        (key_hash,),
    )
    door = cur.fetchone()
    if not door:
        return {"ok": False, "error": "Invalid door API key"}, 401

    msg = (reason or "").strip() or default_reason
    return {
        "ok": True,
        "granted": granted,
        "access": granted,
        "reason": msg,
        "user": kind,
        "user_id": None,
        "door_id": door["door_id"],
        "door_name": door.get("name"),
        "site_id": door.get("site_id"),
        "customer_id": door.get("customer_id"),
        "source": "Door Local",
        "kind": "local_access",
        "cred_type": cred_type,
        "open_seconds": door.get("open_seconds"),
        "status_flag": door.get("status_flag"),
        "is_active": door.get("is_active"),
    }, 200
