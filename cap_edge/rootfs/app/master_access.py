"""Door master codes: caps, scope checks, REX-class grant helpers."""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple  # Tuple used by _master_cred_rows

CUSTOMER_MASTER_CAP = 4
SITE_MASTER_CAP = 4
VALID_POLICIES = ("always", "degraded_only")
VALID_SCOPES = ("none", "customer", "sites")


def normalize_policy(raw: Optional[str]) -> str:
    p = (raw or "always").strip().lower()
    return p if p in VALID_POLICIES else "always"


def normalize_scope(raw: Optional[str], *, is_master: bool) -> str:
    if not is_master:
        return "none"
    s = (raw or "customer").strip().lower()
    if s in ("customer", "sites"):
        return s
    return "customer"


def customer_master_policy(cursor, customer_id: int) -> str:
    try:
        cursor.execute(
            """
            SELECT master_code_policy FROM customers
            WHERE customer_id = %s LIMIT 1
            """,
            (int(customer_id),),
        )
        row = cursor.fetchone() or {}
        return normalize_policy(row.get("master_code_policy"))
    except Exception:
        return "always"


def count_customer_masters(cursor, customer_id: int, *, exclude_user_id=None) -> int:
    sql = """
        SELECT COUNT(*) AS n FROM users
        WHERE customer_id = %s
          AND COALESCE(is_master_code, 0) = 1
          AND master_scope = 'customer'
          AND COALESCE(is_active, 1) = 1
          AND (status_flag IS NULL OR status_flag != 'deleted')
    """
    args: List[Any] = [int(customer_id)]
    if exclude_user_id is not None:
        sql += " AND user_id != %s"
        args.append(int(exclude_user_id))
    cursor.execute(sql, tuple(args))
    return int((cursor.fetchone() or {}).get("n") or 0)


def count_site_masters(cursor, site_id: int, *, exclude_user_id=None) -> int:
    """Users with master_scope=sites that include this site."""
    sql = """
        SELECT COUNT(DISTINCT u.user_id) AS n
        FROM users u
        INNER JOIN user_master_sites ums ON ums.user_id = u.user_id
        WHERE ums.site_id = %s
          AND COALESCE(u.is_master_code, 0) = 1
          AND u.master_scope = 'sites'
          AND COALESCE(u.is_active, 1) = 1
          AND (u.status_flag IS NULL OR u.status_flag != 'deleted')
    """
    args: List[Any] = [int(site_id)]
    if exclude_user_id is not None:
        sql += " AND u.user_id != %s"
        args.append(int(exclude_user_id))
    try:
        cursor.execute(sql, tuple(args))
    except Exception:
        return 0
    return int((cursor.fetchone() or {}).get("n") or 0)


def list_master_site_ids(cursor, user_id: int) -> List[int]:
    try:
        cursor.execute(
            """
            SELECT site_id FROM user_master_sites
            WHERE user_id = %s ORDER BY site_id
            """,
            (int(user_id),),
        )
        return [int(r["site_id"]) for r in (cursor.fetchall() or [])]
    except Exception:
        return []


def replace_master_sites(cursor, user_id: int, site_ids: List[int], *, actor_user_id=None) -> None:
    cursor.execute("DELETE FROM user_master_sites WHERE user_id = %s", (int(user_id),))
    for sid in site_ids:
        try:
            sid_i = int(sid)
        except (TypeError, ValueError):
            continue
        cursor.execute(
            """
            INSERT INTO user_master_sites (user_id, site_id, updated_by)
            VALUES (%s, %s, %s)
            """,
            (int(user_id), sid_i, actor_user_id),
        )


def validate_master_assignment(
    cursor,
    *,
    customer_id: int,
    user_id: Optional[int],
    is_master: bool,
    master_scope: str,
    master_site_ids: List[int],
) -> Optional[str]:
    """Return error string or None if OK."""
    if not is_master:
        return None
    scope = normalize_scope(master_scope, is_master=True)
    if scope == "customer":
        n = count_customer_masters(cursor, customer_id, exclude_user_id=user_id)
        if n >= CUSTOMER_MASTER_CAP:
            return f"Customer master limit reached ({CUSTOMER_MASTER_CAP})."
        return None
    if scope == "sites":
        ids = []
        for s in master_site_ids or []:
            try:
                ids.append(int(s))
            except (TypeError, ValueError):
                continue
        ids = sorted(set(ids))
        if not ids:
            return "Select at least one site for a multi-site master."
        # Sites must belong to customer
        ph = ",".join(["%s"] * len(ids))
        cursor.execute(
            f"""
            SELECT site_id FROM sites
            WHERE customer_id = %s AND site_id IN ({ph})
              AND (status_flag IS NULL OR status_flag != 'deleted')
            """,
            tuple([int(customer_id)] + ids),
        )
        ok = {int(r["site_id"]) for r in (cursor.fetchall() or [])}
        missing = [i for i in ids if i not in ok]
        if missing:
            return "One or more master sites are invalid for this customer."
        for sid in ids:
            n = count_site_masters(cursor, sid, exclude_user_id=user_id)
            if n >= SITE_MASTER_CAP:
                cursor.execute(
                    "SELECT name FROM sites WHERE site_id = %s LIMIT 1", (sid,)
                )
                nm = (cursor.fetchone() or {}).get("name") or f"site {sid}"
                return f"Site master limit reached for {nm} ({SITE_MASTER_CAP})."
        return None
    return "Invalid master_scope."


def user_is_master_for_site(cursor, user_row: Dict[str, Any], site_id: int) -> bool:
    if not user_row:
        return False
    if not int(user_row.get("is_master_code") or 0):
        return False
    scope = (user_row.get("master_scope") or "none").strip().lower()
    if scope == "customer":
        return True
    if scope != "sites":
        return False
    try:
        cursor.execute(
            """
            SELECT 1 AS ok FROM user_master_sites
            WHERE user_id = %s AND site_id = %s LIMIT 1
            """,
            (int(user_row["user_id"]), int(site_id)),
        )
        return bool(cursor.fetchone())
    except Exception:
        return False


def should_grant_master_bypass(*, policy: str, degraded: bool = False) -> bool:
    """
    always → REX-class bypass.
    degraded_only → bypass only when the path is degraded (Edge offline / emergency).
    Cloud check_access is never degraded; Edge may pass degraded=True later.
    """
    p = normalize_policy(policy)
    if p == "always":
        return True
    return bool(degraded)


def master_usage_summary(cursor, customer_id: int) -> Dict[str, Any]:
    cust_used = count_customer_masters(cursor, customer_id)
    cursor.execute(
        """
        SELECT site_id, name FROM sites
        WHERE customer_id = %s
          AND (status_flag IS NULL OR status_flag != 'deleted')
        ORDER BY name
        """,
        (int(customer_id),),
    )
    sites = []
    for s in cursor.fetchall() or []:
        sid = int(s["site_id"])
        sites.append(
            {
                "site_id": sid,
                "name": s.get("name") or f"Site {sid}",
                "used": count_site_masters(cursor, sid),
                "cap": SITE_MASTER_CAP,
            }
        )
    return {
        "customer_id": int(customer_id),
        "policy": customer_master_policy(cursor, customer_id),
        "customer_masters": {"used": cust_used, "cap": CUSTOMER_MASTER_CAP},
        "sites": sites,
    }


def list_customer_masters(cursor, customer_id: int) -> List[Dict[str, Any]]:
    cursor.execute(
        """
        SELECT user_id, first_name, last_name, name, username, master_scope, is_active, status_flag
        FROM users
        WHERE customer_id = %s
          AND COALESCE(is_master_code, 0) = 1
          AND master_scope = 'customer'
          AND (status_flag IS NULL OR status_flag != 'deleted')
        ORDER BY last_name, first_name
        """,
        (int(customer_id),),
    )
    return [dict(r) for r in (cursor.fetchall() or [])]


def list_site_masters(cursor, site_id: int) -> List[Dict[str, Any]]:
    """Customer-wide masters for the site's customer + site-scoped masters on this site."""
    cursor.execute(
        "SELECT customer_id FROM sites WHERE site_id = %s LIMIT 1",
        (int(site_id),),
    )
    crow = cursor.fetchone() or {}
    cid = crow.get("customer_id")
    out: List[Dict[str, Any]] = []
    if cid is not None:
        for u in list_customer_masters(cursor, int(cid)):
            u = dict(u)
            u["master_scope"] = "customer"
            u["applies"] = "customer"
            out.append(u)
    try:
        cursor.execute(
            """
            SELECT u.user_id, u.first_name, u.last_name, u.name, u.username,
                   u.master_scope, u.is_active, u.status_flag
            FROM users u
            INNER JOIN user_master_sites ums ON ums.user_id = u.user_id
            WHERE ums.site_id = %s
              AND COALESCE(u.is_master_code, 0) = 1
              AND u.master_scope = 'sites'
              AND (u.status_flag IS NULL OR u.status_flag != 'deleted')
            ORDER BY u.last_name, u.first_name
            """,
            (int(site_id),),
        )
        for r in cursor.fetchall() or []:
            u = dict(r)
            u["applies"] = "site"
            out.append(u)
    except Exception:
        pass
    return out


def person_label(user: Dict[str, Any]) -> str:
    parts = [user.get("first_name") or "", user.get("last_name") or ""]
    name = " ".join(p for p in parts if p).strip()
    return name or user.get("name") or user.get("username") or f"user:{user.get('user_id')}"


def ensure_door_local_auth_key(cursor, door_id) -> Optional[str]:
    """Return doors.local_auth_key, minting a random hex key if missing."""
    import secrets

    try:
        cursor.execute(
            "SELECT local_auth_key FROM doors WHERE door_id = %s LIMIT 1",
            (door_id,),
        )
    except Exception:
        return None
    row = cursor.fetchone() or {}
    key = (row.get("local_auth_key") or "").strip()
    if key:
        return key
    key = secrets.token_hex(32)
    try:
        cursor.execute(
            "UPDATE doors SET local_auth_key = %s WHERE door_id = %s",
            (key, door_id),
        )
    except Exception:
        return None
    return key


def _master_cred_rows(cursor, user_id: int, *, kinds: Tuple[str, ...]):
    """Enabled credentials for a master user; prefers pin_wrapped when present."""
    kind_list = [k.lower() for k in kinds]
    ph = ",".join(["%s"] * len(kind_list))
    try:
        cursor.execute(
            f"""
            SELECT cred_hash, pin_wrapped, display_hint, is_enabled, cred_type
            FROM credentials
            WHERE user_id = %s
              AND LOWER(COALESCE(cred_type, '')) IN ({ph})
              AND COALESCE(is_enabled, 1) = 1
            LIMIT 8
            """,
            tuple([int(user_id)] + kind_list),
        )
        return list(cursor.fetchall() or [])
    except Exception:
        try:
            cursor.execute(
                f"""
                SELECT cred_hash, display_hint, is_enabled, cred_type
                FROM credentials
                WHERE user_id = %s
                  AND LOWER(COALESCE(cred_type, '')) IN ({ph})
                  AND COALESCE(is_enabled, 1) = 1
                LIMIT 8
                """,
                tuple([int(user_id)] + kind_list),
            )
            return list(cursor.fetchall() or [])
        except Exception:
            return []


def build_door_master_pack(cursor, door_id) -> Dict[str, Any]:
    """
    Runtime-config fragment for ESP32 offline masters.
    Hashes only — raw PIN/tag come from pin_wrapped unwrap on the server.
    Schema 2 adds tags[] alongside pins[].
    """
    from credential_crypto import (
        credential_display_hint,
        hash_local_master_pin,
        hash_local_master_tag,
        unwrap_pin,
    )

    empty = {
        "schema": 2,
        "policy": "always",
        "local_auth_key": "",
        "pins": [],
        "tags": [],
        "count": 0,
        "pin_count": 0,
        "tag_count": 0,
    }
    cursor.execute(
        """
        SELECT d.door_id, d.site_id, s.customer_id,
               COALESCE(c.master_code_policy, 'always') AS master_code_policy
        FROM doors d
        LEFT JOIN sites s ON s.site_id = d.site_id
        LEFT JOIN customers c ON c.customer_id = s.customer_id
        WHERE d.door_id = %s
        LIMIT 1
        """,
        (door_id,),
    )
    door = cursor.fetchone()
    if not door or not door.get("site_id") or not door.get("customer_id"):
        return empty
    site_id = int(door["site_id"])
    customer_id = int(door["customer_id"])
    policy = normalize_policy(door.get("master_code_policy"))
    local_key = ensure_door_local_auth_key(cursor, door_id)
    if not local_key:
        return {**empty, "policy": policy}

    masters = list_site_masters(cursor, site_id)
    pins = []
    tags = []
    seen_pin_hashes = set()
    seen_tag_hashes = set()
    pin_cap = CUSTOMER_MASTER_CAP + SITE_MASTER_CAP
    tag_cap = CUSTOMER_MASTER_CAP + SITE_MASTER_CAP

    for mrow in masters:
        uid = mrow.get("user_id")
        if uid is None:
            continue
        if not int(mrow.get("is_active", 1) or 1):
            continue

        if len(pins) < pin_cap:
            for crow in _master_cred_rows(
                cursor, int(uid), kinds=("pin", "pincode", "code")
            ):
                wrapped = crow.get("pin_wrapped")
                if not wrapped:
                    continue
                try:
                    pin = unwrap_pin(wrapped)
                except Exception:
                    continue
                try:
                    h = hash_local_master_pin(local_key, pin)
                except Exception:
                    continue
                if h in seen_pin_hashes:
                    continue
                seen_pin_hashes.add(h)
                pins.append(
                    {
                        "h": h,
                        "hint": crow.get("display_hint")
                        or credential_display_hint(pin, "pin"),
                        "user_id": int(uid),
                    }
                )
                if len(pins) >= pin_cap:
                    break

        if len(tags) < tag_cap:
            for crow in _master_cred_rows(
                cursor, int(uid), kinds=("tag", "badge", "card", "rfid")
            ):
                wrapped = crow.get("pin_wrapped")
                if not wrapped:
                    # Existing tags minted before wrap-on-insert need re-add.
                    continue
                try:
                    raw_tag = unwrap_pin(wrapped)
                except Exception:
                    continue
                try:
                    h = hash_local_master_tag(local_key, raw_tag)
                except Exception:
                    continue
                if h in seen_tag_hashes:
                    continue
                seen_tag_hashes.add(h)
                tags.append(
                    {
                        "h": h,
                        "hint": crow.get("display_hint")
                        or credential_display_hint(raw_tag, "tag"),
                        "user_id": int(uid),
                    }
                )
                if len(tags) >= tag_cap:
                    break

    return {
        "schema": 2,
        "policy": policy,
        "local_auth_key": local_key,
        "pins": pins,
        "tags": tags,
        "count": len(pins) + len(tags),
        "pin_count": len(pins),
        "tag_count": len(tags),
        "customer_id": customer_id,
        "site_id": site_id,
    }


def door_ids_for_customer_esp32(cursor, customer_id: int) -> List:
    """Doors under this customer that have a bound ESP32-class device."""
    try:
        cursor.execute(
            """
            SELECT DISTINCT d.door_id
            FROM doors d
            INNER JOIN sites s ON s.site_id = d.site_id
            INNER JOIN device_door_bindings b ON b.door_id = d.door_id
            INNER JOIN door_devices dev ON dev.device_id = b.device_id
            WHERE s.customer_id = %s
              AND (d.status_flag IS NULL OR d.status_flag != 'deleted')
              AND COALESCE(d.is_active, 1) = 1
              AND dev.status_flag = 'bound'
              AND UPPER(COALESCE(d.door_type, 'ESP32')) NOT IN (
                    'ZWAVE', 'Z-WAVE', 'ZIGBEE', 'COVER', 'HA'
              )
            """,
            (int(customer_id),),
        )
        return [r["door_id"] for r in (cursor.fetchall() or [])]
    except Exception:
        return []
