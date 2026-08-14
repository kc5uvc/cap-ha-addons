"""Build CAP → HA notify automations (JSON for install + YAML for copy)."""
from __future__ import annotations

import json
import re
import secrets
from typing import Any, Dict, List, Optional, Sequence, Tuple

EVENT_KINDS = (
    "granted",
    "denied",
    "remote_open",
    "door_forced",
    "door_stuck",
)

WHEN_MODES = ("any", "weekdays", "weekends", "custom")

_WEEKDAYS = ("mon", "tue", "wed", "thu", "fri")
_WEEKENDS = ("sat", "sun")
_ALL_DAYS = _WEEKDAYS + _WEEKENDS

_TIME_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)(?::([0-5]\d))?$")

CAP_ID_PREFIX = "cap_notify_"
CAP_SPEC_PREFIX = "CAP_SPEC:"
CAP_DESC_BASE = "Created by CAP Notification YAML Builder"

# User-facing placeholders → HA Jinja (trigger.event.data / now).
MESSAGE_PLACEHOLDERS = {
    "user": "{{ trigger.event.data.user_name or 'Someone' }}",
    "door": "{{ trigger.event.data.door_name }}",
    "time": "{{ trigger.event.data.ts or now().strftime('%Y-%m-%d %H:%M') }}",
    "message": "{{ trigger.event.data.message }}",
    "outcome": "{{ trigger.event.data.outcome }}",
    "kind": "{{ trigger.event.data.kind }}",
    "reason": "{{ trigger.event.data.reason or '' }}",
}

MESSAGE_PRESETS = (
    {
        "id": "default",
        "label": "Door name / CAP message",
        "title": "{door}",
        "message": "{message}",
    },
    {
        "id": "opened",
        "label": "User opened door at time",
        "title": "{door}",
        "message": "{user} opened door {door} at {time}",
    },
    {
        "id": "alert",
        "label": "Outcome alert",
        "title": "CAP · {door}",
        "message": "{outcome}: {user} — {reason}",
    },
)

# iOS Companion interruption-level (Focus / DND behavior).
IOS_INTERRUPTION_LEVELS = ("", "passive", "active", "time-sensitive", "critical")

# Suggested per-event severity when "customize per event" is enabled in the UI.
EVENT_DELIVERY_PRESETS = {
    "door_forced": {
        "ios_interruption": "critical",
        "android_high_priority": True,
        "android_alarm_stream": True,
    },
    "door_stuck": {
        "ios_interruption": "critical",
        "android_high_priority": True,
        "android_alarm_stream": True,
    },
    "denied": {
        "ios_interruption": "time-sensitive",
        "android_high_priority": True,
        "android_alarm_stream": False,
    },
    "granted": {
        "ios_interruption": "active",
        "android_high_priority": False,
        "android_alarm_stream": False,
    },
    "remote_open": {
        "ios_interruption": "active",
        "android_high_priority": False,
        "android_alarm_stream": False,
    },
}

_SEVERITY_KEYS = (
    "ios_interruption",
    "android_high_priority",
    "android_alarm_stream",
    "sticky",
)


def _norm_time(raw: Optional[str]) -> Optional[str]:
    s = (raw or "").strip()
    if not s:
        return None
    m = _TIME_RE.match(s)
    if not m:
        return None
    h, mi, sec = m.group(1), m.group(2), m.group(3) or "00"
    return f"{int(h):02d}:{mi}:{sec}"


def _yaml_quote(s: str) -> str:
    return '"' + str(s).replace("\\", "\\\\").replace('"', '\\"') + '"'


def mint_automation_id() -> str:
    return CAP_ID_PREFIX + secrets.token_hex(4)


def is_cap_automation_id(automation_id: Optional[str]) -> bool:
    return str(automation_id or "").startswith(CAP_ID_PREFIX)


def render_message_template(user_tmpl: str) -> str:
    """Expand {user}/{door}/… into HA Jinja for notify data fields."""
    out = str(user_tmpl or "")
    # Longer keys first if we add any later.
    for key, jinja in sorted(
        MESSAGE_PLACEHOLDERS.items(), key=lambda kv: -len(kv[0])
    ):
        out = out.replace("{" + key + "}", jinja)
    return out


def normalize_builder_spec(body: Dict[str, Any]) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Validate install/preview body → normalized spec or error message."""
    if not isinstance(body, dict):
        return None, "JSON object required"

    alias = (body.get("alias") or "CAP door alerts").strip()[:120] or "CAP door alerts"

    door_ids: List[str] = []
    raw_doors = body.get("door_ids")
    if isinstance(raw_doors, str) and raw_doors.strip():
        raw_doors = [raw_doors]
    if isinstance(raw_doors, list):
        for d in raw_doors:
            ds = str(d or "").strip()
            if ds and ds not in door_ids:
                door_ids.append(ds[:128])

    kinds: List[str] = []
    raw_kinds = body.get("event_kinds") or body.get("events")
    if isinstance(raw_kinds, str):
        raw_kinds = [raw_kinds]
    if isinstance(raw_kinds, list):
        for k in raw_kinds:
            ks = str(k or "").strip().lower()
            if ks in EVENT_KINDS and ks not in kinds:
                kinds.append(ks)
    if not kinds:
        kinds = list(EVENT_KINDS)

    when_in = body.get("when") if isinstance(body.get("when"), dict) else {}
    mode = str(when_in.get("mode") or "any").strip().lower()
    if mode not in WHEN_MODES:
        return None, "when.mode must be any, weekdays, weekends, or custom"
    days: List[str] = []
    if mode == "weekdays":
        days = list(_WEEKDAYS)
    elif mode == "weekends":
        days = list(_WEEKENDS)
    elif mode == "custom":
        raw_days = when_in.get("days") or []
        if isinstance(raw_days, str):
            raw_days = [raw_days]
        if isinstance(raw_days, list):
            for d in raw_days:
                ds = str(d or "").strip().lower()[:3]
                if ds in _ALL_DAYS and ds not in days:
                    days.append(ds)
        if not days:
            return None, "when.days required for custom mode"
    time_start = _norm_time(when_in.get("time_start") or when_in.get("after"))
    time_end = _norm_time(when_in.get("time_end") or when_in.get("before"))
    if (when_in.get("time_start") or when_in.get("after")) and not time_start:
        return None, "when.time_start must be HH:MM or HH:MM:SS"
    if (when_in.get("time_end") or when_in.get("before")) and not time_end:
        return None, "when.time_end must be HH:MM or HH:MM:SS"

    notify: List[str] = []
    raw_notify = body.get("notify_services") or body.get("notify")
    if isinstance(raw_notify, str) and raw_notify.strip():
        raw_notify = [raw_notify]
    if isinstance(raw_notify, list):
        for n in raw_notify:
            ns = str(n or "").strip()
            if not ns:
                continue
            if "." not in ns:
                ns = f"notify.{ns}"
            if not ns.lower().startswith("notify."):
                return None, f"notify service must be notify.* ({ns})"
            if len(ns) > 128:
                continue
            if ns not in notify:
                notify.append(ns)
    if not notify:
        return None, "At least one notify service is required"

    title_tmpl = (body.get("title_template") or "{door}").strip()[:300] or "{door}"
    message_tmpl = (
        body.get("message_template") or "{message}"
    ).strip()[:500] or "{message}"

    delivery_in = body.get("delivery") if isinstance(body.get("delivery"), dict) else {}
    delivery, derr = _normalize_delivery(delivery_in, allow_actions=True)
    if derr or not delivery:
        return None, derr or "delivery invalid"

    by_event_in = body.get("delivery_by_event")
    delivery_by_event: Dict[str, Dict[str, Any]] = {}
    if isinstance(by_event_in, dict):
        for kind, raw in by_event_in.items():
            ks = str(kind or "").strip().lower()
            if ks not in EVENT_KINDS or ks not in kinds:
                continue
            if not isinstance(raw, dict):
                continue
            sev, serr = _normalize_delivery(raw, allow_actions=False, severity_only=True)
            if serr:
                return None, f"delivery_by_event.{ks}: {serr}"
            if sev and _severity_has_override(sev):
                delivery_by_event[ks] = sev

    automation_id = (body.get("automation_id") or "").strip()
    if automation_id and not is_cap_automation_id(automation_id):
        return None, "automation_id must be a CAP-created id (cap_notify_…)"

    return {
        "alias": alias,
        "door_ids": door_ids,
        "event_kinds": kinds,
        "when": {
            "mode": mode,
            "days": days,
            "time_start": time_start,
            "time_end": time_end,
        },
        "notify_services": notify,
        "title_template": title_tmpl,
        "message_template": message_tmpl,
        "delivery": delivery,
        "delivery_by_event": delivery_by_event,
        "automation_id": automation_id or None,
    }, None


def _normalize_ios_level(raw: Any) -> Tuple[str, Optional[str]]:
    ios_level = str(raw or "").strip().lower()
    if ios_level in ("default",):
        ios_level = ""
    if ios_level and ios_level not in (
        "passive",
        "active",
        "time-sensitive",
        "critical",
    ):
        return "", "ios_interruption invalid"
    return ios_level, None


def _normalize_delivery(
    delivery_in: Dict[str, Any],
    *,
    allow_actions: bool,
    severity_only: bool = False,
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    ios_level, ierr = _normalize_ios_level(delivery_in.get("ios_interruption"))
    if ierr:
        return None, ierr
    android_alarm = bool(delivery_in.get("android_alarm_stream"))
    android_high = bool(delivery_in.get("android_high_priority")) or android_alarm
    sticky = bool(delivery_in.get("sticky"))

    out: Dict[str, Any] = {
        "ios_interruption": ios_level,
        "android_high_priority": android_high,
        "android_alarm_stream": android_alarm,
        "sticky": sticky,
    }
    if severity_only:
        return out, None

    tag = str(delivery_in.get("tag") or "").strip()[:64]
    group = str(delivery_in.get("group") or "").strip()[:64]
    camera = str(delivery_in.get("camera_entity_id") or "").strip()[:128]
    if camera and not camera.startswith("camera."):
        return None, "delivery.camera_entity_id must be camera.*"
    camera_mode = str(delivery_in.get("camera_mode") or "snapshot").strip().lower()
    if camera_mode not in ("snapshot", "stream"):
        return None, "delivery.camera_mode must be snapshot or stream"
    if not camera:
        camera_mode = "snapshot"
    click = str(delivery_in.get("click_action") or "").strip()[:500]
    out["tag"] = tag
    out["group"] = group
    out["camera_entity_id"] = camera
    out["camera_mode"] = camera_mode
    out["click_action"] = click
    # Action buttons + image force Watch to re-fetch the attachment (often fails).
    out["actions_with_camera"] = bool(delivery_in.get("actions_with_camera"))
    public_base = str(delivery_in.get("image_public_base") or "").strip().rstrip("/")[:300]
    if public_base and not (
        public_base.startswith("https://") or public_base.startswith("http://")
    ):
        return None, "delivery.image_public_base must be http(s) URL"
    out["image_public_base"] = public_base

    actions: List[Dict[str, str]] = []
    if allow_actions:
        raw_actions = delivery_in.get("actions") or []
        if isinstance(raw_actions, list):
            for item in raw_actions[:5]:
                if not isinstance(item, dict):
                    continue
                title = str(item.get("title") or "").strip()[:40]
                uri = str(item.get("uri") or "").strip()[:500]
                if not title or not uri:
                    continue
                actions.append(
                    {
                        "action": "URI",
                        "title": title,
                        "uri": uri,
                    }
                )
    out["actions"] = actions
    return out, None


def _severity_has_override(sev: Dict[str, Any]) -> bool:
    if str(sev.get("ios_interruption") or "").strip():
        return True
    if sev.get("android_alarm_stream") or sev.get("android_high_priority"):
        return True
    if sev.get("sticky"):
        return True
    return False


def merge_delivery(
    base: Optional[Dict[str, Any]], override: Optional[Dict[str, Any]]
) -> Dict[str, Any]:
    """Merge base delivery with a per-event severity override."""
    out = dict(base or {})
    if not isinstance(override, dict):
        return out
    for key in _SEVERITY_KEYS:
        if key in override:
            out[key] = override[key]
    return out


def empty_delivery() -> Dict[str, Any]:
    return {
        "ios_interruption": "",
        "android_high_priority": False,
        "android_alarm_stream": False,
        "sticky": False,
        "tag": "",
        "group": "",
        "camera_entity_id": "",
        "camera_mode": "snapshot",
        "click_action": "",
        "actions_with_camera": False,
        "image_public_base": "",
        "actions": [],
    }


def camera_snapshot_paths(automation_id: str) -> Tuple[str, str]:
    """
    Return (ha_filesystem_path, notify_url_path) for camera.snapshot → Companion.
    Uses /config/www so /local/... is always served (no Media Source required).
    """
    safe = re.sub(r"[^a-zA-Z0-9_]+", "_", str(automation_id or "cap_notify"))[:48]
    if not safe:
        safe = "cap_notify"
    name = f"{safe}_snap.jpg"
    return f"/config/www/{name}", f"/local/{name}"


def embed_spec_description(spec: Dict[str, Any]) -> str:
    """Description with machine-readable CAP_SPEC for reliable edit reload."""
    slim = {
        "alias": spec.get("alias"),
        "door_ids": spec.get("door_ids") or [],
        "event_kinds": spec.get("event_kinds") or [],
        "when": spec.get("when") or {},
        "notify_services": spec.get("notify_services") or [],
        "title_template": spec.get("title_template") or "{door}",
        "message_template": spec.get("message_template") or "{message}",
        "delivery": spec.get("delivery") or {},
        "delivery_by_event": spec.get("delivery_by_event") or {},
    }
    payload = json.dumps(slim, separators=(",", ":"), sort_keys=True)
    return f"{CAP_DESC_BASE}\n{CAP_SPEC_PREFIX}{payload}"


def extract_spec_from_description(description: Optional[str]) -> Optional[Dict[str, Any]]:
    text = str(description or "")
    idx = text.find(CAP_SPEC_PREFIX)
    if idx < 0:
        return None
    raw = text[idx + len(CAP_SPEC_PREFIX) :].strip()
    # Spec is one JSON object (possibly followed by noise).
    try:
        data = json.loads(raw)
    except Exception:
        # Truncate to first balanced object if HA wrapped lines oddly.
        try:
            end = raw.rfind("}")
            if end >= 0:
                data = json.loads(raw[: end + 1])
            else:
                return None
        except Exception:
            return None
    if not isinstance(data, dict):
        return None
    return data


def _event_condition_templates(kinds: Sequence[str]) -> List[str]:
    """HA template snippets (without outer quotes) matching cap_access payload."""
    templates: List[str] = []
    kind_set = set(kinds)
    if "door_forced" in kind_set:
        templates.append("trigger.event.data.kind == 'door_forced'")
    if "door_stuck" in kind_set:
        templates.append("trigger.event.data.kind == 'door_stuck'")
    if "remote_open" in kind_set:
        templates.append("trigger.event.data.kind == 'remote_open'")
    if "granted" in kind_set:
        templates.append(
            "(trigger.event.data.outcome == 'granted' and "
            "trigger.event.data.kind != 'remote_open')"
        )
    if "denied" in kind_set:
        templates.append(
            "(trigger.event.data.outcome == 'denied' and "
            "trigger.event.data.kind not in ['door_forced', 'door_stuck'])"
        )
    return templates


def build_companion_data(delivery: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Nested notify data payload for HA Companion (iOS/Android)."""
    d = delivery if isinstance(delivery, dict) else {}
    out: Dict[str, Any] = {}
    ios = str(d.get("ios_interruption") or "").strip().lower()
    if ios in ("passive", "active", "time-sensitive", "critical"):
        push: Dict[str, Any] = {"interruption-level": ios}
        if ios == "critical":
            # Classic critical sound payload (also pairs with interruption-level).
            push["sound"] = {"name": "default", "critical": 1, "volume": 1.0}
        out["push"] = push
    if d.get("android_alarm_stream"):
        out["ttl"] = 0
        out["priority"] = "high"
        out["channel"] = "alarm_stream"
    elif d.get("android_high_priority"):
        out["ttl"] = 0
        out["priority"] = "high"
    if d.get("sticky"):
        out["sticky"] = True
    tag = str(d.get("tag") or "").strip()
    if tag:
        out["tag"] = tag
    group = str(d.get("group") or "").strip()
    if group:
        out["group"] = group
    camera = str(d.get("camera_entity_id") or "").strip()
    has_image = False
    if camera.startswith("camera."):
        mode = str(d.get("camera_mode") or "snapshot").strip().lower()
        if mode == "stream":
            # Live stream on iPhone; Apple Watch often fails (ObjectMapper / media controls).
            out["image"] = f"/api/camera_proxy/{camera}"
            out["entity_id"] = camera
            has_image = True
        else:
            # Static JPEG — preferred for Watch + phone. Path set by build_automation_config.
            snap = str(d.get("camera_snapshot_url") or "").strip()
            if snap:
                base = str(d.get("image_public_base") or "").strip().rstrip("/")
                if base and snap.startswith("/"):
                    out["image"] = base + snap
                else:
                    out["image"] = snap
                has_image = True
    click = str(d.get("click_action") or "").strip()
    if click:
        # Android key; iOS uses url for tap — set both for Companion.
        out["clickAction"] = click
        out["url"] = click
    actions = d.get("actions") if isinstance(d.get("actions"), list) else []
    clean_actions: List[Dict[str, str]] = []
    # WatchOS: image + inline actions ⇒ Watch must download image itself and often
    # fails ("Failed to load attachment"). Skip actions unless explicitly allowed.
    allow_actions = bool(d.get("actions_with_camera")) or not has_image
    if allow_actions:
        for item in actions[:5]:
            if not isinstance(item, dict):
                continue
            title = str(item.get("title") or "").strip()
            uri = str(item.get("uri") or "").strip()
            if not title or not uri:
                continue
            clean_actions.append({"action": "URI", "title": title, "uri": uri})
    if clean_actions:
        out["actions"] = clean_actions
    return out


def parse_delivery_from_action_data(data: Dict[str, Any]) -> Dict[str, Any]:
    """Reverse companion data → Builder delivery fields."""
    nested = data.get("data") if isinstance(data.get("data"), dict) else {}
    push = nested.get("push") if isinstance(nested.get("push"), dict) else {}
    ios = str(push.get("interruption-level") or "").strip().lower()
    channel = str(nested.get("channel") or "").strip()
    alarm = channel == "alarm_stream"
    high = alarm or (
        str(nested.get("priority") or "").lower() == "high" or nested.get("ttl") == 0
    )
    camera = ""
    camera_mode = "snapshot"
    eid = str(nested.get("entity_id") or "").strip()
    if eid.startswith("camera."):
        camera = eid
        camera_mode = "stream"
    image = str(nested.get("image") or "").strip()
    if not camera and image.startswith("/api/camera_proxy/"):
        camera = image[len("/api/camera_proxy/") :].strip()
        camera_mode = "stream"
    actions_out: List[Dict[str, str]] = []
    raw_actions = nested.get("actions") if isinstance(nested.get("actions"), list) else []
    for item in raw_actions[:5]:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()
        uri = str(item.get("uri") or "").strip()
        if title and uri:
            actions_out.append({"action": "URI", "title": title, "uri": uri})
    return {
        "ios_interruption": ios
        if ios in ("passive", "active", "time-sensitive", "critical")
        else "",
        "android_high_priority": bool(high),
        "android_alarm_stream": alarm,
        "sticky": bool(nested.get("sticky")),
        "tag": str(nested.get("tag") or "").strip()[:64],
        "group": str(nested.get("group") or "").strip()[:64],
        "camera_entity_id": camera[:128],
        "camera_mode": camera_mode,
        "actions_with_camera": bool(nested.get("actions")),
        "click_action": str(nested.get("clickAction") or nested.get("click_action") or nested.get("url") or "").strip()[
            :500
        ],
        "actions": actions_out,
    }


def build_automation_config(
    spec: Dict[str, Any],
    *,
    automation_id: Optional[str] = None,
) -> Dict[str, Any]:
    """HA UI automation JSON (singular trigger/condition/action keys — widely compatible)."""
    aid = (automation_id or spec.get("automation_id") or mint_automation_id()).strip()
    kinds = list(spec.get("event_kinds") or EVENT_KINDS)
    door_ids = list(spec.get("door_ids") or [])
    when = spec.get("when") or {}
    notify = list(spec.get("notify_services") or [])
    title = render_message_template(spec.get("title_template") or "{door}")
    message = render_message_template(spec.get("message_template") or "{message}")

    conditions: List[Dict[str, Any]] = []

    event_tmpls = _event_condition_templates(kinds)
    if event_tmpls and set(kinds) != set(EVENT_KINDS):
        if len(event_tmpls) == 1:
            conditions.append(
                {
                    "condition": "template",
                    "value_template": "{{ " + event_tmpls[0] + " }}",
                }
            )
        else:
            conditions.append(
                {
                    "condition": "or",
                    "conditions": [
                        {
                            "condition": "template",
                            "value_template": "{{ " + t + " }}",
                        }
                        for t in event_tmpls
                    ],
                }
            )

    if door_ids:
        if len(door_ids) == 1:
            did = door_ids[0].replace("\\", "\\\\").replace("'", "\\'")
            conditions.append(
                {
                    "condition": "template",
                    "value_template": "{{ trigger.event.data.door_id == '%s' }}"
                    % did,
                }
            )
        else:
            parts = []
            for d in door_ids:
                parts.append("'" + d.replace("\\", "\\\\").replace("'", "\\'") + "'")
            conditions.append(
                {
                    "condition": "template",
                    "value_template": (
                        "{{ trigger.event.data.door_id in ["
                        + ", ".join(parts)
                        + "] }}"
                    ),
                }
            )

    days = list(when.get("days") or [])
    time_start = when.get("time_start")
    time_end = when.get("time_end")
    if days or time_start or time_end:
        time_cond: Dict[str, Any] = {"condition": "time"}
        if days:
            time_cond["weekday"] = days
        if time_start:
            time_cond["after"] = time_start
        if time_end:
            time_cond["before"] = time_end
        conditions.append(time_cond)

    actions: List[Dict[str, Any]] = []
    base_delivery = dict(
        spec.get("delivery") if isinstance(spec.get("delivery"), dict) else {}
    )
    by_event = (
        spec.get("delivery_by_event")
        if isinstance(spec.get("delivery_by_event"), dict)
        else {}
    )
    overrides: Dict[str, Dict[str, Any]] = {}
    for kind in kinds:
        raw = by_event.get(kind)
        if isinstance(raw, dict) and _severity_has_override(raw):
            overrides[kind] = raw

    camera = str(base_delivery.get("camera_entity_id") or "").strip()
    camera_mode = str(base_delivery.get("camera_mode") or "snapshot").strip().lower()
    if camera.startswith("camera.") and camera_mode != "stream":
        fs_path, url_path = camera_snapshot_paths(aid)
        base_delivery["camera_snapshot_url"] = url_path
        actions.append(
            {
                "service": "camera.snapshot",
                "target": {"entity_id": camera},
                "data": {"filename": fs_path},
            }
        )
        actions.append({"delay": {"milliseconds": 1500}})

    def _notify_sequence(delivery: Dict[str, Any]) -> List[Dict[str, Any]]:
        merged = dict(delivery or {})
        if base_delivery.get("camera_snapshot_url"):
            merged["camera_snapshot_url"] = base_delivery["camera_snapshot_url"]
            merged.setdefault("camera_mode", base_delivery.get("camera_mode") or "snapshot")
            merged.setdefault(
                "camera_entity_id", base_delivery.get("camera_entity_id") or ""
            )
        if base_delivery.get("image_public_base"):
            merged["image_public_base"] = base_delivery["image_public_base"]
        if "actions_with_camera" in base_delivery:
            merged["actions_with_camera"] = base_delivery["actions_with_camera"]
        if base_delivery.get("actions") and "actions" not in merged:
            merged["actions"] = base_delivery["actions"]
        companion = build_companion_data(merged)
        seq: List[Dict[str, Any]] = []
        for svc in notify:
            domain, name = svc.split(".", 1)
            payload: Dict[str, Any] = {
                "title": title,
                "message": message,
            }
            if companion:
                payload["data"] = companion
            seq.append(
                {
                    "service": f"{domain}.{name}",
                    "data": payload,
                }
            )
        return seq

    if overrides:
        choose_branches: List[Dict[str, Any]] = []
        for kind, sev in overrides.items():
            tmpls = _event_condition_templates([kind])
            if not tmpls:
                continue
            conds = [
                {
                    "condition": "template",
                    "value_template": "{{ " + t + " }}",
                }
                for t in tmpls
            ]
            if len(conds) == 1:
                branch_conds = conds
            else:
                branch_conds = [{"condition": "or", "conditions": conds}]
            choose_branches.append(
                {
                    "conditions": branch_conds,
                    "sequence": _notify_sequence(merge_delivery(base_delivery, sev)),
                }
            )
        if choose_branches:
            actions.append(
                {
                    "choose": choose_branches,
                    "default": _notify_sequence(base_delivery),
                }
            )
        else:
            actions.extend(_notify_sequence(base_delivery))
    else:
        actions.extend(_notify_sequence(base_delivery))

    return {
        "id": aid,
        "alias": spec.get("alias") or "CAP door alerts",
        "description": embed_spec_description(spec),
        "mode": "single",
        "trigger": [
            {
                "platform": "event",
                "event_type": "cap_access",
            }
        ],
        "condition": conditions,
        "action": actions,
    }


def _walk_conditions(conditions: Sequence[Any]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for cond in conditions or []:
        if not isinstance(cond, dict):
            continue
        out.append(cond)
        nested = cond.get("conditions")
        if isinstance(nested, list):
            out.extend(_walk_conditions(nested))
    return out


def _jinja_to_user_template(jinja: str) -> str:
    """Best-effort reverse of render_message_template for edit UI."""
    s = str(jinja or "")
    # Exact known expansions first.
    for key, expansion in MESSAGE_PLACEHOLDERS.items():
        s = s.replace(expansion, "{" + key + "}")
    # Common variants.
    s = s.replace("{{ trigger.event.data.door_name }}", "{door}")
    s = s.replace("{{ trigger.event.data.message }}", "{message}")
    s = s.replace("{{ trigger.event.data.user_name }}", "{user}")
    s = s.replace("{{ trigger.event.data.ts }}", "{time}")
    return s


def parse_automation_to_spec(
    config: Dict[str, Any],
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """
    Rebuild a Builder spec from HA automation JSON.
    Prefers CAP_SPEC in description; falls back to condition/action parsing.
    """
    if not isinstance(config, dict):
        return None, "Invalid automation config"

    from_desc = extract_spec_from_description(config.get("description"))
    if from_desc:
        spec, err = normalize_builder_spec(
            {
                **from_desc,
                "alias": config.get("alias") or from_desc.get("alias"),
                "automation_id": config.get("id"),
            }
        )
        if spec:
            spec["automation_id"] = str(config.get("id") or "") or None
            return spec, None
        # fall through if CAP_SPEC stale/invalid

    conditions = config.get("condition") or config.get("conditions") or []
    if not isinstance(conditions, list):
        conditions = []
    flat = _walk_conditions(conditions)

    kinds: List[str] = []
    door_ids: List[str] = []
    days: List[str] = []
    time_start = None
    time_end = None
    saw_event_filter = False

    for cond in flat:
        ctype = cond.get("condition")
        if ctype == "template":
            vt = str(cond.get("value_template") or "")
            if "door_forced" in vt:
                kinds.append("door_forced")
                saw_event_filter = True
            if "door_stuck" in vt:
                kinds.append("door_stuck")
                saw_event_filter = True
            if "remote_open" in vt and "kind" in vt:
                kinds.append("remote_open")
                saw_event_filter = True
            if "outcome == 'granted'" in vt or 'outcome == "granted"' in vt:
                kinds.append("granted")
                saw_event_filter = True
            if "outcome == 'denied'" in vt or 'outcome == "denied"' in vt:
                kinds.append("denied")
                saw_event_filter = True
            # door_id == 'x'
            m = re.search(
                r"door_id\s*==\s*'([^']+)'|door_id\s*==\s*\"([^\"]+)\"", vt
            )
            if m:
                did = m.group(1) or m.group(2)
                if did and did not in door_ids:
                    door_ids.append(did)
            # door_id in ['a', 'b']
            m2 = re.search(r"door_id\s+in\s+\[([^\]]+)\]", vt)
            if m2:
                for part in re.findall(r"'([^']+)'|\"([^\"]+)\"", m2.group(1)):
                    did = part[0] or part[1]
                    if did and did not in door_ids:
                        door_ids.append(did)
        elif ctype == "time":
            wd = cond.get("weekday") or []
            if isinstance(wd, list):
                for d in wd:
                    ds = str(d).strip().lower()[:3]
                    if ds in _ALL_DAYS and ds not in days:
                        days.append(ds)
            time_start = _norm_time(cond.get("after"))
            time_end = _norm_time(cond.get("before"))

    if not saw_event_filter:
        kinds = list(EVENT_KINDS)
    else:
        uniq: List[str] = []
        for k in kinds:
            if k not in uniq:
                uniq.append(k)
        kinds = uniq
    mode = "any"
    if days:
        if set(days) == set(_WEEKDAYS):
            mode = "weekdays"
        elif set(days) == set(_WEEKENDS):
            mode = "weekends"
        else:
            mode = "custom"

    actions = config.get("action") or config.get("actions") or []
    notify: List[str] = []
    title_tmpl = "{door}"
    message_tmpl = "{message}"
    delivery: Dict[str, Any] = empty_delivery()
    delivery_by_event: Dict[str, Any] = {}
    if isinstance(actions, list):
        for act in actions:
            if not isinstance(act, dict):
                continue
            if isinstance(act.get("choose"), list):
                # Prefer CAP_SPEC for choose trees; still harvest notify targets.
                for branch in act.get("choose") or []:
                    if not isinstance(branch, dict):
                        continue
                    for seq in branch.get("sequence") or []:
                        if not isinstance(seq, dict):
                            continue
                        svc = str(seq.get("service") or "").strip()
                        if svc.startswith("notify.") and svc not in notify:
                            notify.append(svc)
                for seq in act.get("default") or []:
                    if not isinstance(seq, dict):
                        continue
                    svc = str(seq.get("service") or "").strip()
                    if svc.startswith("notify.") and svc not in notify:
                        notify.append(svc)
                    data = seq.get("data") if isinstance(seq.get("data"), dict) else {}
                    if data.get("title"):
                        title_tmpl = _jinja_to_user_template(str(data.get("title")))
                    if data.get("message"):
                        message_tmpl = _jinja_to_user_template(str(data.get("message")))
                    delivery = parse_delivery_from_action_data(data)
                continue
            svc = str(act.get("service") or "").strip()
            if svc.startswith("notify.") and svc not in notify:
                notify.append(svc)
            data = act.get("data") if isinstance(act.get("data"), dict) else {}
            if data.get("title"):
                title_tmpl = _jinja_to_user_template(str(data.get("title")))
            if data.get("message"):
                message_tmpl = _jinja_to_user_template(str(data.get("message")))
            delivery = parse_delivery_from_action_data(data)

    if not notify:
        return None, "No notify.* actions found on this automation"

    spec, err = normalize_builder_spec(
        {
            "alias": config.get("alias") or "CAP door alerts",
            "door_ids": door_ids,
            "event_kinds": kinds,
            "when": {
                "mode": mode,
                "days": days if mode == "custom" else [],
                "time_start": time_start,
                "time_end": time_end,
            },
            "notify_services": notify,
            "title_template": title_tmpl,
            "message_template": message_tmpl,
            "delivery": delivery,
            "delivery_by_event": delivery_by_event,
            "automation_id": config.get("id"),
        }
    )
    if err or not spec:
        return None, err or "Could not parse automation"
    return spec, None


def automation_config_to_yaml(config: Dict[str, Any]) -> str:
    """Emit pasteable automation YAML (list under automation:)."""
    lines: List[str] = ["automation:"]
    alias = config.get("alias") or "CAP door alerts"
    lines.append(f"  - alias: {_yaml_quote(alias)}")
    if config.get("id"):
        lines.append(f"    id: {_yaml_quote(str(config['id']))}")
    lines.append("    mode: single")
    lines.append("    trigger:")
    for tr in config.get("trigger") or config.get("triggers") or []:
        lines.append("      - platform: event")
        lines.append(f"        event_type: {tr.get('event_type') or 'cap_access'}")
    conditions = config.get("condition") or config.get("conditions") or []
    if conditions:
        lines.append("    condition:")
        _emit_conditions_yaml(lines, conditions, indent=6)
    lines.append("    action:")
    for act in config.get("action") or config.get("actions") or []:
        if not isinstance(act, dict):
            continue
        if isinstance(act.get("choose"), list):
            lines.append("      - choose:")
            for branch in act.get("choose") or []:
                if not isinstance(branch, dict):
                    continue
                lines.append("          - conditions:")
                _emit_conditions_yaml(
                    lines, branch.get("conditions") or [], indent=12
                )
                lines.append("            sequence:")
                for seq in branch.get("sequence") or []:
                    _emit_action_yaml(lines, seq, indent=14)
            default = act.get("default") or []
            if default:
                lines.append("        default:")
                for seq in default:
                    _emit_action_yaml(lines, seq, indent=10)
            continue
        _emit_action_yaml(lines, act, indent=6)
    lines.append("")
    return "\n".join(lines)


def _emit_action_yaml(lines: List[str], act: Dict[str, Any], *, indent: int) -> None:
    pad = " " * indent
    if isinstance(act.get("delay"), dict):
        lines.append(f"{pad}- delay:")
        for k, v in act["delay"].items():
            lines.append(f"{pad}    {k}: {v}")
        return
    svc = str(act.get("service") or "").strip()
    if not svc:
        return
    lines.append(f"{pad}- service: {svc}")
    target = act.get("target") if isinstance(act.get("target"), dict) else None
    if target:
        lines.append(f"{pad}  target:")
        for k, v in target.items():
            lines.append(f"{pad}    {k}: {_yaml_quote(str(v))}")
    data = act.get("data") if isinstance(act.get("data"), dict) else {}
    if svc.startswith("notify."):
        lines.append(f"{pad}  data:")
        lines.append(f"{pad}    title: {_yaml_quote(str(data.get('title') or ''))}")
        lines.append(f"{pad}    message: {_yaml_quote(str(data.get('message') or ''))}")
        nested = data.get("data") if isinstance(data.get("data"), dict) else None
        if nested:
            lines.append(f"{pad}    data:")
            _emit_nested_yaml(lines, nested, indent=indent + 6)
        return
    if data:
        lines.append(f"{pad}  data:")
        _emit_nested_yaml(lines, data, indent=indent + 4)


def _emit_nested_yaml(lines: List[str], obj: Any, *, indent: int) -> None:
    pad = " " * indent
    if isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(v, dict):
                lines.append(f"{pad}{k}:")
                _emit_nested_yaml(lines, v, indent=indent + 2)
            elif isinstance(v, list):
                lines.append(f"{pad}{k}:")
                for item in v:
                    if isinstance(item, dict):
                        keys = list(item.keys())
                        if not keys:
                            lines.append(f"{pad}  - {{}}")
                            continue
                        first = keys[0]
                        fv = item[first]
                        if isinstance(fv, (dict, list)):
                            lines.append(f"{pad}  - {first}:")
                            _emit_nested_yaml(lines, fv, indent=indent + 6)
                        elif isinstance(fv, bool):
                            lines.append(
                                f"{pad}  - {first}: {'true' if fv else 'false'}"
                            )
                        elif isinstance(fv, (int, float)):
                            lines.append(f"{pad}  - {first}: {fv}")
                        else:
                            lines.append(f"{pad}  - {first}: {_yaml_quote(str(fv))}")
                        for rk in keys[1:]:
                            rv = item[rk]
                            if isinstance(rv, dict):
                                lines.append(f"{pad}    {rk}:")
                                _emit_nested_yaml(lines, rv, indent=indent + 6)
                            elif isinstance(rv, list):
                                lines.append(f"{pad}    {rk}:")
                                _emit_nested_yaml(lines, {rk: rv}.get(rk), indent=indent + 6)
                            elif isinstance(rv, bool):
                                lines.append(
                                    f"{pad}    {rk}: {'true' if rv else 'false'}"
                                )
                            elif isinstance(rv, (int, float)):
                                lines.append(f"{pad}    {rk}: {rv}")
                            else:
                                lines.append(f"{pad}    {rk}: {_yaml_quote(str(rv))}")
                    else:
                        lines.append(f"{pad}  - {_yaml_quote(str(item))}")
            elif isinstance(v, bool):
                lines.append(f"{pad}{k}: {'true' if v else 'false'}")
            elif isinstance(v, (int, float)):
                lines.append(f"{pad}{k}: {v}")
            else:
                lines.append(f"{pad}{k}: {_yaml_quote(str(v))}")
    elif isinstance(obj, list):
        for item in obj:
            lines.append(f"{pad}- {_yaml_quote(str(item))}")
    else:
        lines.append(f"{pad}{_yaml_quote(str(obj))}")


def _emit_conditions_yaml(
    lines: List[str], conditions: Sequence[Dict[str, Any]], *, indent: int
) -> None:
    pad = " " * indent
    for cond in conditions:
        ctype = cond.get("condition")
        if ctype == "or":
            lines.append(f"{pad}- condition: or")
            lines.append(f"{pad}  conditions:")
            _emit_conditions_yaml(
                lines, cond.get("conditions") or [], indent=indent + 4
            )
        elif ctype == "template":
            vt = str(cond.get("value_template") or "")
            lines.append(f"{pad}- condition: template")
            lines.append(f"{pad}  value_template: {_yaml_quote(vt)}")
        elif ctype == "time":
            lines.append(f"{pad}- condition: time")
            days = cond.get("weekday") or []
            if days:
                lines.append(f"{pad}  weekday:")
                for d in days:
                    lines.append(f"{pad}    - {d}")
            if cond.get("after"):
                lines.append(f"{pad}  after: {_yaml_quote(str(cond['after']))}")
            if cond.get("before"):
                lines.append(f"{pad}  before: {_yaml_quote(str(cond['before']))}")
