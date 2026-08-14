"""
Shared door-access evaluation (schedules + override/group hierarchy).

Used by CAP Cloud (PyMySQL) and CAP Edge (SQLite via %s→? adapter).
Callers must supply site-local wall-clock context via site_timezone / when.
"""
from __future__ import annotations

import json
from datetime import datetime, time as dt_time, timezone

import pytz

DEFAULT_SITE_TIMEZONE = "America/Chicago"


def normalize_site_timezone(name):
    raw = (name or "").strip() or DEFAULT_SITE_TIMEZONE
    try:
        pytz.timezone(raw)
        return raw
    except Exception:
        return DEFAULT_SITE_TIMEZONE


def get_tz(name):
    try:
        return pytz.timezone(normalize_site_timezone(name))
    except Exception:
        return pytz.timezone(DEFAULT_SITE_TIMEZONE)


def to_site_local(when, tz_name):
    """
    Return naive site-local datetime for schedule wall-clock matching.
    - when is None: current instant in site TZ
    - when is aware: convert to site TZ
    - when is naive: treat as already site-local
    """
    tz = get_tz(tz_name)
    if when is None:
        return datetime.now(pytz.UTC).astimezone(tz).replace(tzinfo=None)
    if when.tzinfo is not None:
        return when.astimezone(tz).replace(tzinfo=None)
    return when


def parse_hhmm(value):
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    for fmt in ("%H:%M:%S", "%H:%M"):
        try:
            return datetime.strptime(text, fmt).time()
        except ValueError:
            continue
    return None


def coerce_time(value):
    if value is None:
        return None
    if isinstance(value, dt_time):
        return value
    if hasattr(value, "hour") and hasattr(value, "minute"):
        try:
            return dt_time(
                int(value.hour),
                int(value.minute),
                int(getattr(value, "second", 0) or 0),
            )
        except Exception:
            pass
    return parse_hhmm(value)


def parse_days(days_raw):
    try:
        days = json.loads(days_raw) if isinstance(days_raw, str) else (days_raw or [])
    except (TypeError, json.JSONDecodeError):
        days = []
    return days if isinstance(days, list) else []


def day_matches(days, when):
    if not days:
        return True
    weekday = when.weekday()
    day_names = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    return (
        weekday in days
        or str(weekday) in [str(d) for d in days]
        or day_names[weekday] in days
        or day_names[weekday].lower() in [str(d).lower() for d in days]
    )


def time_in_window(now_t, start_t, end_t):
    if not start_t and not end_t:
        return True
    if start_t and end_t:
        if start_t <= end_t:
            return start_t <= now_t <= end_t
        return now_t >= start_t or now_t <= end_t
    if start_t:
        return now_t >= start_t
    return now_t <= end_t


def window_active_at(window, when):
    days = parse_days(window.get("days"))
    if not day_matches(days, when):
        return False
    return time_in_window(
        when.time(),
        coerce_time(window.get("start_time")),
        coerce_time(window.get("end_time")),
    )


def schedule_name(cursor, schedule_id, cache=None):
    if not schedule_id:
        return "no schedule (24/7)"
    if cache is not None:
        names = cache.setdefault("names", {})
        if schedule_id in names:
            return names[schedule_id]
    try:
        cursor.execute(
            """
            SELECT name FROM schedules
            WHERE schedule_id = %s
              AND (status_flag IS NULL OR status_flag != 'deleted')
            """,
            (schedule_id,),
        )
        row = cursor.fetchone()
        if row and row.get("name"):
            name = row["name"]
            if cache is not None:
                cache.setdefault("names", {})[schedule_id] = name
            return name
    except Exception:
        pass
    return f"schedule #{schedule_id}"


def prefetch_schedule_cache(cursor, schedule_ids, when):
    cache = {
        "when": when,
        "meta": {},
        "names": {},
        "windows": {},
        "exceptions": {},
    }
    ids = []
    for sid in schedule_ids or []:
        if sid is None or sid == "":
            continue
        try:
            ids.append(int(sid))
        except (TypeError, ValueError):
            continue
    ids = sorted(set(ids))
    if not ids:
        return cache

    placeholders = ",".join(["%s"] * len(ids))
    try:
        cursor.execute(
            f"""
            SELECT schedule_id, name, status_flag
            FROM schedules
            WHERE schedule_id IN ({placeholders})
            """,
            ids,
        )
        for row in cursor.fetchall() or []:
            sid = row["schedule_id"]
            cache["meta"][sid] = row
            if row.get("name"):
                cache["names"][sid] = row["name"]
    except Exception:
        pass

    try:
        cursor.execute(
            f"""
            SELECT schedule_id, days, start_time, end_time, sort_order, window_id
            FROM schedule_windows
            WHERE schedule_id IN ({placeholders})
            ORDER BY schedule_id, sort_order, window_id
            """,
            ids,
        )
        for row in cursor.fetchall() or []:
            cache["windows"].setdefault(row["schedule_id"], []).append(row)
    except Exception:
        pass

    try:
        cursor.execute(
            f"""
            SELECT s.schedule_id, he.effect, he.start_time, he.end_time
            FROM schedules s
            JOIN holiday_exceptions he
              ON he.calendar_id = s.holiday_calendar_id
            WHERE s.schedule_id IN ({placeholders})
              AND s.holiday_calendar_id IS NOT NULL
              AND he.exception_date = %s
              AND (he.status_flag IS NULL OR he.status_flag != 'deleted')
            """,
            ids + [when.date()],
        )
        for row in cursor.fetchall() or []:
            cache["exceptions"].setdefault(row["schedule_id"], []).append(row)
    except Exception:
        pass

    # Legacy per-schedule exceptions (pre-calendar) — only if no calendar hit yet.
    try:
        cursor.execute(
            f"""
            SELECT schedule_id, effect, start_time, end_time
            FROM schedule_exceptions
            WHERE schedule_id IN ({placeholders})
              AND exception_date = %s
              AND (status_flag IS NULL OR status_flag != 'deleted')
            """,
            ids + [when.date()],
        )
        for row in cursor.fetchall() or []:
            sid = row["schedule_id"]
            if cache["exceptions"].get(sid):
                continue
            cache["exceptions"].setdefault(sid, []).append(row)
    except Exception:
        pass

    return cache


def schedule_is_active(cursor, schedule_id, when=None, cache=None):
    if schedule_id is None or schedule_id == "":
        return True
    now = when or (cache or {}).get("when") or to_site_local(None, DEFAULT_SITE_TIMEZONE)
    try:
        sid = int(schedule_id)
    except (TypeError, ValueError):
        return False

    if cache is not None and "meta" in cache:
        row = cache["meta"].get(sid)
        if not row or (row.get("status_flag") or "active") == "deleted":
            return False
        exceptions = cache.get("exceptions", {}).get(sid) or []
        if exceptions:
            deny_hit = False
            allow_hit = False
            for ex in exceptions:
                if not time_in_window(
                    now.time(),
                    coerce_time(ex.get("start_time")),
                    coerce_time(ex.get("end_time")),
                ):
                    continue
                effect = (ex.get("effect") or "deny").lower()
                if effect == "deny":
                    deny_hit = True
                elif effect == "allow":
                    allow_hit = True
            if deny_hit:
                return False
            if allow_hit:
                return True
            return False
        windows = cache.get("windows", {}).get(sid) or []
        if not windows:
            return False
        for w in windows:
            if window_active_at(w, now):
                return True
        return False

    try:
        cursor.execute(
            """
            SELECT schedule_id, status_flag FROM schedules
            WHERE schedule_id = %s
            """,
            (sid,),
        )
        row = cursor.fetchone()
    except Exception:
        return False
    if not row or (row.get("status_flag") or "active") == "deleted":
        return False

    try:
        cursor.execute(
            """
            SELECT he.effect, he.start_time, he.end_time
            FROM schedules s
            JOIN holiday_exceptions he
              ON he.calendar_id = s.holiday_calendar_id
            WHERE s.schedule_id = %s
              AND s.holiday_calendar_id IS NOT NULL
              AND he.exception_date = %s
              AND (he.status_flag IS NULL OR he.status_flag != 'deleted')
            """,
            (sid, now.date()),
        )
        exceptions = cursor.fetchall() or []
    except Exception:
        exceptions = []

    if not exceptions:
        try:
            cursor.execute(
                """
                SELECT effect, start_time, end_time FROM schedule_exceptions
                WHERE schedule_id = %s
                  AND exception_date = %s
                  AND (status_flag IS NULL OR status_flag != 'deleted')
                """,
                (sid, now.date()),
            )
            exceptions = cursor.fetchall() or []
        except Exception:
            exceptions = []

    if exceptions:
        deny_hit = False
        allow_hit = False
        for ex in exceptions:
            if not time_in_window(
                now.time(),
                coerce_time(ex.get("start_time")),
                coerce_time(ex.get("end_time")),
            ):
                continue
            effect = (ex.get("effect") or "deny").lower()
            if effect == "deny":
                deny_hit = True
            elif effect == "allow":
                allow_hit = True
        if deny_hit:
            return False
        if allow_hit:
            return True
        return False

    try:
        cursor.execute(
            """
            SELECT days, start_time, end_time FROM schedule_windows
            WHERE schedule_id = %s
            ORDER BY sort_order, window_id
            """,
            (sid,),
        )
        windows = cursor.fetchall() or []
    except Exception:
        windows = []

    if not windows:
        return False

    for w in windows:
        if window_active_at(w, now):
            return True
    return False


def site_timezone_for_door(cursor, door_id):
    cursor.execute(
        """
        SELECT s.timezone
        FROM doors d
        JOIN sites s ON s.site_id = d.site_id
        WHERE d.door_id = %s
        """,
        (door_id,),
    )
    row = cursor.fetchone() or {}
    return normalize_site_timezone(row.get("timezone"))


def evaluate_door_access(cursor, user_id, door_id, when=None, site_timezone=None):
    """
    Fixed hierarchy:
      1) In-window user override (deny or allow) wins over groups
      2) Within groups: deny over allow
    Returns (granted: bool, reason: str, trace: list).
    """
    tz_name = normalize_site_timezone(
        site_timezone or site_timezone_for_door(cursor, door_id)
    )
    now = to_site_local(when, tz_name)
    trace = []

    ov = None
    try:
        cursor.execute(
            """
            SELECT schedule_id, effect
            FROM user_door_overrides
            WHERE user_id = %s AND door_id = %s
            """,
            (user_id, door_id),
        )
        ov = cursor.fetchone()
    except Exception:
        ov = None

    rules = []
    try:
        cursor.execute(
            """
            SELECT ag.group_id, ag.name AS group_name, ag.effect, gdr.schedule_id
            FROM user_group_assignments uga
            JOIN access_groups ag ON uga.group_id = ag.group_id
            JOIN group_door_rules gdr ON gdr.group_id = ag.group_id
            WHERE uga.user_id = %s
              AND gdr.door_id = %s
              AND (uga.enabled = 1 OR uga.enabled IS NULL)
              AND (ag.status_flag IS NULL OR ag.status_flag != 'deleted')
            """,
            (user_id, door_id),
        )
        rules = cursor.fetchall() or []
    except Exception:
        rules = []

    sched_ids = []
    if ov and ov.get("schedule_id") not in (None, ""):
        sched_ids.append(ov.get("schedule_id"))
    for rule in rules:
        if rule.get("schedule_id") not in (None, ""):
            sched_ids.append(rule.get("schedule_id"))
    cache = prefetch_schedule_cache(cursor, sched_ids, now)

    if ov:
        sid = ov.get("schedule_id") or None
        effect = (ov.get("effect") or "allow").strip().lower()
        if effect not in ("allow", "deny"):
            effect = "allow"
        in_win = schedule_is_active(cursor, sid, now, cache=cache)
        sname = schedule_name(cursor, sid, cache=cache)
        step = {
            "level": "override",
            "effect": effect,
            "schedule_id": str(sid) if sid else "",
            "schedule_name": sname,
            "in_window": bool(in_win),
            "decided": False,
        }
        if in_win:
            step["decided"] = True
            trace.append(step)
            granted = effect == "allow"
            verb = "Allowed" if granted else "Denied"
            return (
                granted,
                f"{verb} by user door override ({effect}, {sname})",
                trace,
            )
        trace.append(step)

    if not rules and not ov:
        return (
            False,
            "No group→door rule — user is not in any access group that grants this door",
            trace,
        )
    if not rules:
        return (
            False,
            "No in-window user override and no group→door rule for this door",
            trace,
        )

    deny_candidates = []
    allow_candidates = []
    outside = []

    for rule in rules:
        effect = (rule.get("effect") or "allow").lower()
        sid = rule.get("schedule_id")
        in_win = schedule_is_active(cursor, sid, now, cache=cache)
        gname = rule.get("group_name") or f"group:{rule.get('group_id')}"
        sname = schedule_name(cursor, sid, cache=cache)
        step = {
            "level": "group",
            "group_id": rule.get("group_id"),
            "group_name": gname,
            "effect": effect,
            "schedule_id": str(sid) if sid else "",
            "schedule_name": sname,
            "in_window": bool(in_win),
            "decided": False,
        }
        trace.append(step)
        if not in_win:
            outside.append(f"'{gname}' ({sname})")
            continue
        if effect == "deny":
            deny_candidates.append(step)
        elif effect == "allow":
            allow_candidates.append(step)

    if deny_candidates:
        winner = deny_candidates[0]
        winner["decided"] = True
        return (
            False,
            f"Denied by access group '{winner['group_name']}' "
            f"(deny effect, {winner['schedule_name']})",
            trace,
        )

    if allow_candidates:
        winner = allow_candidates[0]
        winner["decided"] = True
        return (
            True,
            f"Allowed by access group '{winner['group_name']}' "
            f"(door rule, {winner['schedule_name']})",
            trace,
        )

    if outside:
        return (
            False,
            "Outside schedule for group " + ", ".join(outside),
            trace,
        )
    return False, "No allow-group rule matched for this door", trace


def group_door_access_decision(cursor, user_id, door_id, when=None, site_timezone=None):
    granted, reason, _trace = evaluate_door_access(
        cursor, user_id, door_id, when=when, site_timezone=site_timezone
    )
    return granted, reason


class SqliteParamCursor:
    """Adapt access_evaluate SQL (%s) to sqlite3 (?). Expects dict rows."""

    def __init__(self, conn):
        self._conn = conn
        self._cur = conn.cursor()

    def execute(self, sql, args=None):
        q = sql.replace("%s", "?")
        if args is None:
            self._cur.execute(q)
        else:
            self._cur.execute(q, tuple(args))
        return self

    def fetchone(self):
        row = self._cur.fetchone()
        if row is None:
            return None
        if isinstance(row, dict):
            return row
        cols = [d[0] for d in self._cur.description or ()]
        return dict(zip(cols, row))

    def fetchall(self):
        rows = self._cur.fetchall() or []
        if not rows:
            return []
        if isinstance(rows[0], dict):
            return list(rows)
        cols = [d[0] for d in self._cur.description or ()]
        return [dict(zip(cols, r)) for r in rows]
