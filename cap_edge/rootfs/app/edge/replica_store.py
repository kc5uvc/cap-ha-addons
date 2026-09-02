"""SQLite replica store for CAP Edge Phase 1."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, Dict, Optional

SCHEMA_VERSION = 17

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS sites (
    site_id INTEGER PRIMARY KEY,
    customer_id INTEGER,
    name TEXT,
    timezone TEXT,
    status_flag TEXT,
    deployment_tier TEXT
);
CREATE TABLE IF NOT EXISTS doors (
    door_id TEXT PRIMARY KEY,
    name TEXT,
    door_type TEXT,
    is_active INTEGER,
    status_flag TEXT,
    door_api_key_hash TEXT,
    edge_mode TEXT,
    site_id INTEGER,
    customer_id INTEGER,
    open_seconds INTEGER,
    stuck_open_seconds INTEGER,
    ha_cover_entity_id TEXT,
    ha_lock_entity_id TEXT,
    ha_contact_entity_id TEXT,
    camera_provider TEXT,
    camera_config_json TEXT,
    unlock_schedule_id INTEGER,
    unlock_schedule_mode TEXT,
    attested INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS users (
    user_id INTEGER PRIMARY KEY,
    customer_id INTEGER,
    first_name TEXT,
    last_name TEXT,
    name TEXT,
    username TEXT,
    password_hash TEXT,
    is_active INTEGER,
    status_flag TEXT,
    primary_site_id INTEGER,
    effective_date TEXT,
    expiration_date TEXT,
    is_super_admin INTEGER,
    has_picture INTEGER,
    ha_user_id TEXT,
    is_master_code INTEGER NOT NULL DEFAULT 0,
    master_scope TEXT NOT NULL DEFAULT 'none'
);
CREATE TABLE IF NOT EXISTS user_master_sites (
    user_id INTEGER NOT NULL,
    site_id INTEGER NOT NULL,
    PRIMARY KEY (user_id, site_id)
);
CREATE TABLE IF NOT EXISTS user_site_access (
    user_id INTEGER,
    site_id INTEGER,
    site_permissions TEXT,
    PRIMARY KEY (user_id, site_id)
);
CREATE TABLE IF NOT EXISTS credentials (
    cred_hash TEXT PRIMARY KEY,
    user_id INTEGER,
    cred_type TEXT,
    is_enabled INTEGER,
    display_hint TEXT,
    pin_wrapped TEXT
);
CREATE TABLE IF NOT EXISTS site_user_lock_slots (
    site_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    slot INTEGER NOT NULL,
    PRIMARY KEY (site_id, user_id)
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_site_user_lock_slots_site_slot
    ON site_user_lock_slots(site_id, slot);
CREATE TABLE IF NOT EXISTS access_groups (
    group_id INTEGER PRIMARY KEY,
    customer_id INTEGER,
    name TEXT,
    effect TEXT,
    status_flag TEXT
);
CREATE TABLE IF NOT EXISTS user_group_assignments (
    user_id INTEGER,
    group_id INTEGER,
    enabled INTEGER,
    PRIMARY KEY (user_id, group_id)
);
CREATE TABLE IF NOT EXISTS group_door_rules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    group_id INTEGER,
    door_id TEXT,
    schedule_id INTEGER
);
CREATE TABLE IF NOT EXISTS user_door_overrides (
    user_id INTEGER,
    door_id TEXT,
    effect TEXT,
    schedule_id INTEGER,
    PRIMARY KEY (user_id, door_id)
);
CREATE TABLE IF NOT EXISTS schedules (
    schedule_id INTEGER PRIMARY KEY,
    customer_id INTEGER,
    name TEXT,
    holiday_calendar_id INTEGER,
    status_flag TEXT
);
CREATE TABLE IF NOT EXISTS schedule_windows (
    window_id INTEGER PRIMARY KEY,
    schedule_id INTEGER,
    days TEXT,
    start_time TEXT,
    end_time TEXT,
    sort_order INTEGER
);
CREATE TABLE IF NOT EXISTS holiday_calendars (
    calendar_id INTEGER PRIMARY KEY,
    customer_id INTEGER,
    name TEXT,
    status_flag TEXT
);
CREATE TABLE IF NOT EXISTS holiday_exceptions (
    exception_id INTEGER PRIMARY KEY,
    calendar_id INTEGER,
    exception_date TEXT,
    effect TEXT,
    start_time TEXT,
    end_time TEXT,
    name TEXT,
    status_flag TEXT
);
CREATE TABLE IF NOT EXISTS schedule_exceptions (
    exception_id INTEGER PRIMARY KEY,
    schedule_id INTEGER,
    exception_date TEXT,
    effect TEXT,
    start_time TEXT,
    end_time TEXT,
    status_flag TEXT
);
CREATE INDEX IF NOT EXISTS idx_doors_key_hash ON doors(door_api_key_hash);
CREATE INDEX IF NOT EXISTS idx_creds_user ON credentials(user_id);
CREATE INDEX IF NOT EXISTS idx_users_username ON users(username);
"""

_TABLES = (
    "schedule_exceptions",
    "holiday_exceptions",
    "holiday_calendars",
    "schedule_windows",
    "schedules",
    "user_door_overrides",
    "group_door_rules",
    "user_group_assignments",
    "access_groups",
    "credentials",
    "site_user_lock_slots",
    "user_site_access",
    "user_master_sites",
    "users",
    "doors",
    "sites",
)

# Edge-local (not wiped on every replica apply)
_LOCAL_TABLES_SQL = """
CREATE TABLE IF NOT EXISTS door_lock_sync (
    door_id TEXT NOT NULL,
    user_id INTEGER NOT NULL,
    cred_hash TEXT,
    code_fp TEXT,
    last_sync_at REAL,
    last_sync_ok INTEGER,
    last_error TEXT,
    PRIMARY KEY (door_id, user_id)
);
"""


def connect(path: Path):
    """
    Open replica SQLite. Returns (conn, schema_upgraded).
    schema_upgraded True means tables were wiped and a fresh replica pull is required.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
    row = conn.execute(
        "SELECT value FROM meta WHERE key = ?", ("schema_version",)
    ).fetchone()
    current = int(row["value"]) if row and str(row["value"]).isdigit() else 0
    upgraded = current != SCHEMA_VERSION
    if upgraded:
        for t in _TABLES:
            conn.execute(f"DROP TABLE IF EXISTS {t}")
        conn.executescript(SCHEMA)
        conn.execute(
            "INSERT INTO meta(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            ("schema_version", str(SCHEMA_VERSION)),
        )
        conn.commit()
    else:
        conn.executescript(SCHEMA)
    conn.executescript(_LOCAL_TABLES_SQL)
    conn.commit()
    return conn, upgraded


def meta_get(conn: sqlite3.Connection, key: str) -> Optional[str]:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else None


def meta_set(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, value),
    )
    conn.commit()


def _clear_tables(conn: sqlite3.Connection) -> None:
    for t in _TABLES:
        conn.execute(f"DELETE FROM {t}")


def apply_replica(conn: sqlite3.Connection, payload: Dict[str, Any]) -> None:
    _clear_tables(conn)
    site = payload.get("site") or {}
    if site:
        conn.execute(
            """
            INSERT INTO sites(site_id, customer_id, name, timezone, status_flag, deployment_tier)
            VALUES(?,?,?,?,?,?)
            """,
            (
                site.get("site_id"),
                site.get("customer_id"),
                site.get("name"),
                site.get("timezone"),
                site.get("status_flag"),
                (site.get("deployment_tier") or "cloud"),
            ),
        )
    for d in payload.get("doors") or []:
        try:
            open_sec = int(d.get("open_seconds") or 5)
        except (TypeError, ValueError):
            open_sec = 5
        open_sec = max(1, min(open_sec, 300))
        try:
            stuck_sec = int(d.get("stuck_open_seconds") or 60)
        except (TypeError, ValueError):
            stuck_sec = 60
        stuck_sec = max(5, min(stuck_sec, 1800))
        cover = str(d.get("ha_cover_entity_id") or "").strip()
        if (
            not cover
            or "." not in cover
            or not cover.lower().startswith("cover.")
            or len(cover) > 128
        ):
            cover = ""
        lock = str(d.get("ha_lock_entity_id") or "").strip()
        if (
            not lock
            or "." not in lock
            or not lock.lower().startswith("lock.")
            or len(lock) > 128
        ):
            lock = ""
        contact = str(d.get("ha_contact_entity_id") or "").strip()
        if (
            not contact
            or "." not in contact
            or not (
                contact.lower().startswith("binary_sensor.")
                or contact.lower().startswith("sensor.")
            )
            or len(contact) > 128
        ):
            contact = ""
        unlock_sid = d.get("unlock_schedule_id")
        try:
            unlock_sid_i = int(unlock_sid) if unlock_sid not in (None, "") else None
        except (TypeError, ValueError):
            unlock_sid_i = None
        unlock_mode = str(d.get("unlock_schedule_mode") or "off").strip().lower()
        if unlock_mode not in ("off", "timed", "presence"):
            unlock_mode = "off"
        if unlock_mode == "off":
            unlock_sid_i = None
        cam_provider = (d.get("camera_provider") or "").strip().lower() or None
        if cam_provider and cam_provider not in (
            "synology_ss",
            "rtsp",
            "http_snapshot",
            "ha",
        ):
            cam_provider = None
        cam_cfg = d.get("camera_config_json")
        if isinstance(cam_cfg, dict):
            cam_cfg = json.dumps(cam_cfg)
        elif cam_cfg is not None:
            cam_cfg = str(cam_cfg)
        else:
            cam_cfg = None
        conn.execute(
            """
            INSERT INTO doors(
                door_id, name, door_type, is_active, status_flag,
                door_api_key_hash, edge_mode, site_id, customer_id,
                open_seconds, stuck_open_seconds, ha_cover_entity_id, ha_lock_entity_id,
                ha_contact_entity_id, camera_provider, camera_config_json,
                unlock_schedule_id, unlock_schedule_mode, attested
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                str(d.get("door_id")),
                d.get("name"),
                d.get("door_type"),
                1 if d.get("is_active", True) else 0,
                d.get("status_flag"),
                d.get("door_api_key_hash"),
                d.get("edge_mode") or "site_edge",
                d.get("site_id"),
                d.get("customer_id"),
                open_sec,
                stuck_sec,
                cover or None,
                lock or None,
                contact or None,
                cam_provider,
                cam_cfg,
                unlock_sid_i,
                unlock_mode,
                1 if d.get("attested") in (1, True, "1") else 0,
            ),
        )
    for u in payload.get("users") or []:
        conn.execute(
            """
            INSERT INTO users(
                user_id, customer_id, first_name, last_name, name, username,
                password_hash, is_active, status_flag, primary_site_id,
                effective_date, expiration_date, is_super_admin, has_picture,
                ha_user_id, is_master_code, master_scope
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                u.get("user_id"),
                u.get("customer_id"),
                u.get("first_name"),
                u.get("last_name"),
                u.get("name"),
                u.get("username"),
                # Defense in depth: never persist SA login hashes even if cloud mis-sends.
                None
                if u.get("is_super_admin") in (1, True, "1")
                else u.get("password_hash"),
                1 if u.get("is_active", True) else 0,
                u.get("status_flag"),
                u.get("primary_site_id"),
                u.get("effective_date"),
                u.get("expiration_date"),
                # Site replica must not elevate platform SA on the Pi.
                0,
                1 if u.get("has_picture") in (1, True, "1") else 0,
                (str(u.get("ha_user_id")).strip() if u.get("ha_user_id") else None)
                or None,
                1 if u.get("is_master_code") in (1, True, "1") else 0,
                str(u.get("master_scope") or "none"),
            ),
        )
    for ums in payload.get("user_master_sites") or []:
        try:
            conn.execute(
                """
                INSERT OR REPLACE INTO user_master_sites(user_id, site_id)
                VALUES(?,?)
                """,
                (int(ums["user_id"]), int(ums["site_id"])),
            )
        except (TypeError, ValueError, KeyError):
            pass
    for r in payload.get("user_site_access") or []:
        perms = r.get("site_permissions") or {}
        if isinstance(perms, dict):
            perms_s = json.dumps(perms)
        else:
            perms_s = str(perms) if perms else "{}"
        conn.execute(
            """
            INSERT OR REPLACE INTO user_site_access(user_id, site_id, site_permissions)
            VALUES(?,?,?)
            """,
            (r.get("user_id"), r.get("site_id"), perms_s            ),
        )
    for r in payload.get("site_user_lock_slots") or []:
        try:
            slot = int(r.get("slot"))
            if slot < 2 or slot > 30:
                continue
            conn.execute(
                """
                INSERT OR REPLACE INTO site_user_lock_slots(site_id, user_id, slot)
                VALUES(?,?,?)
                """,
                (int(r.get("site_id")), int(r.get("user_id")), slot),
            )
        except (TypeError, ValueError, KeyError):
            pass
    for c in payload.get("credentials") or []:
        conn.execute(
            """
            INSERT OR REPLACE INTO credentials(
                cred_hash, user_id, cred_type, is_enabled, display_hint, pin_wrapped
            )
            VALUES(?,?,?,?,?,?)
            """,
            (
                c.get("cred_hash"),
                c.get("user_id"),
                c.get("cred_type"),
                1 if c.get("is_enabled", True) else 0,
                c.get("display_hint"),
                c.get("pin_wrapped") or None,
            ),
        )
    for g in payload.get("access_groups") or []:
        conn.execute(
            """
            INSERT INTO access_groups(group_id, customer_id, name, effect, status_flag)
            VALUES(?,?,?,?,?)
            """,
            (
                g.get("group_id"),
                g.get("customer_id"),
                g.get("name"),
                g.get("effect"),
                g.get("status_flag"),
            ),
        )
    for a in payload.get("user_group_assignments") or []:
        conn.execute(
            """
            INSERT OR REPLACE INTO user_group_assignments(user_id, group_id, enabled)
            VALUES(?,?,?)
            """,
            (
                a.get("user_id"),
                a.get("group_id"),
                1 if a.get("enabled", True) else 0,
            ),
        )
    for r in payload.get("group_door_rules") or []:
        conn.execute(
            """
            INSERT INTO group_door_rules(group_id, door_id, schedule_id)
            VALUES(?,?,?)
            """,
            (r.get("group_id"), str(r.get("door_id")), r.get("schedule_id")),
        )
    for o in payload.get("user_door_overrides") or []:
        conn.execute(
            """
            INSERT OR REPLACE INTO user_door_overrides(user_id, door_id, effect, schedule_id)
            VALUES(?,?,?,?)
            """,
            (
                o.get("user_id"),
                str(o.get("door_id")),
                o.get("effect"),
                o.get("schedule_id"),
            ),
        )
    for s in payload.get("schedules") or []:
        conn.execute(
            """
            INSERT INTO schedules(
                schedule_id, customer_id, name, holiday_calendar_id, status_flag
            )
            VALUES(?,?,?,?,?)
            """,
            (
                s.get("schedule_id"),
                s.get("customer_id"),
                s.get("name"),
                s.get("holiday_calendar_id"),
                s.get("status_flag"),
            ),
        )
    for w in payload.get("schedule_windows") or []:
        days = w.get("days")
        if not isinstance(days, str):
            days = json.dumps(days or [])
        conn.execute(
            """
            INSERT INTO schedule_windows(window_id, schedule_id, days, start_time, end_time, sort_order)
            VALUES(?,?,?,?,?,?)
            """,
            (
                w.get("window_id"),
                w.get("schedule_id"),
                days,
                w.get("start_time"),
                w.get("end_time"),
                w.get("sort_order") or 0,
            ),
        )
    for c in payload.get("holiday_calendars") or []:
        conn.execute(
            """
            INSERT INTO holiday_calendars(calendar_id, customer_id, name, status_flag)
            VALUES(?,?,?,?)
            """,
            (
                c.get("calendar_id"),
                c.get("customer_id"),
                c.get("name"),
                c.get("status_flag"),
            ),
        )
    for e in payload.get("holiday_exceptions") or []:
        conn.execute(
            """
            INSERT INTO holiday_exceptions(
                exception_id, calendar_id, exception_date, effect,
                start_time, end_time, name, status_flag
            ) VALUES(?,?,?,?,?,?,?,?)
            """,
            (
                e.get("exception_id"),
                e.get("calendar_id"),
                e.get("exception_date"),
                e.get("effect"),
                e.get("start_time"),
                e.get("end_time"),
                e.get("name"),
                e.get("status_flag"),
            ),
        )
    for e in payload.get("schedule_exceptions") or []:
        conn.execute(
            """
            INSERT INTO schedule_exceptions(
                exception_id, schedule_id, exception_date, effect,
                start_time, end_time, status_flag
            ) VALUES(?,?,?,?,?,?,?)
            """,
            (
                e.get("exception_id"),
                e.get("schedule_id"),
                e.get("exception_date"),
                e.get("effect"),
                e.get("start_time"),
                e.get("end_time"),
                e.get("status_flag"),
            ),
        )
    pol = str(payload.get("master_code_policy") or "always").strip().lower()
    if pol not in ("always", "degraded_only"):
        pol = "always"
    meta_set(conn, "master_code_policy", pol)
    rev = payload.get("revision")
    if rev is not None:
        meta_set(conn, "applied_revision", str(rev))
    if payload.get("content_hash"):
        meta_set(conn, "content_hash", str(payload["content_hash"]))
    conn.commit()
