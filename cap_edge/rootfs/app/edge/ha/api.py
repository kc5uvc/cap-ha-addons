"""HTTP handlers for /api/ha/* (REST bridge for HA custom integration)."""
from __future__ import annotations

from typing import Any, Callable, Dict, Optional, Tuple

from edge.ha.config import load_ha_config, merge_ha_config
from edge.ha.notify import HaNotifier


class HaApi:
    def __init__(
        self,
        *,
        data_dir,
        command_api,
        agent_version: str,
        get_meta: Callable[[str, Any], Any],
        notifier: Optional[HaNotifier] = None,
    ):
        self.data_dir = data_dir
        self.command = command_api
        self.agent_version = agent_version
        self.get_meta = get_meta
        self.notifier = notifier or HaNotifier(data_dir)

    def status(self) -> Tuple[Dict[str, Any], int]:
        cfg = load_ha_config(self.data_dir)
        site_id = self.get_meta("site_id")
        customer_id = self.get_meta("customer_id")
        return {
            "ok": True,
            "integration": "cap_access",
            "agent_version": self.agent_version,
            "site_id": site_id,
            "customer_id": customer_id,
            "ha_bridge": {
                "enabled": cfg.enabled,
                "ready_for_events": cfg.ready_for_events(),
                "ready_for_notify": cfg.ready_for_notify(),
                "emit_events": bool(cfg.emit_events),
                "event_type": cfg.event_type,
                "notify_service_set": bool(cfg.notify_service),
            },
        }, 200

    def list_doors(self) -> Tuple[Dict[str, Any], int]:
        resp, status = self.command.list_doors()
        if status != 200:
            return resp, status
        doors = []
        for d in resp.get("doors") or []:
            st = d.get("status") or {}
            lock_eid = d.get("ha_lock_entity_id") or (st.get("ha_lock_entity_id") if isinstance(st, dict) else None)
            cover_eid = d.get("ha_cover_entity_id")
            doors.append(
                {
                    "door_id": d.get("door_id"),
                    "name": d.get("name"),
                    "door_type": d.get("door_type"),
                    "is_active": d.get("is_active"),
                    "open_seconds": d.get("open_seconds"),
                    "unlocked": bool(st.get("unlocked")),
                    "held_unlocked": bool(st.get("held_unlocked")),
                    "online": bool(st.get("online")),
                    "contact_open": bool(st.get("contact_open")),
                    "deny_all": bool(st.get("deny_all")),
                    "is_lock": bool(d.get("is_lock")),
                    "is_cover": bool(d.get("is_cover")),
                    "ha_lock_entity_id": (str(lock_eid).strip() if lock_eid else None) or None,
                    "ha_cover_entity_id": (str(cover_eid).strip() if cover_eid else None) or None,
                    "battery_pct": st.get("battery_pct"),
                    "lock_jammed": bool(st.get("lock_jammed")),
                    "status": {
                        "battery_pct": st.get("battery_pct"),
                        "lock_jammed": bool(st.get("lock_jammed")),
                    },
                }
            )
        return {"doors": doors, "agent_version": self.agent_version}, 200

    def door_status(self, door_id: str) -> Tuple[Dict[str, Any], int]:
        resp, status = self.command.door_status(door_id)
        if status != 200:
            return resp, status
        st = resp.get("status") or {}
        return {
            "door_id": resp.get("door_id"),
            "name": resp.get("name"),
            "open_seconds": resp.get("open_seconds"),
            "unlocked": bool(st.get("unlocked")),
            "held_unlocked": bool(st.get("held_unlocked")),
            "online": bool(st.get("online")),
            "contact_open": bool(st.get("contact_open")),
            "deny_all": bool(st.get("deny_all")),
            "battery_pct": st.get("battery_pct"),
            "lock_jammed": bool(st.get("lock_jammed")),
            "status": st,
        }, 200

    def door_open(
        self, door_id: str, body: Optional[Dict[str, Any]] = None
    ) -> Tuple[Dict[str, Any], int]:
        body = dict(body or {})
        body.setdefault("user_hint", "Home Assistant")
        body["source"] = "Home Assistant"
        body["actor"] = body.get("actor") or "home_assistant"
        return self.command.door_open(door_id, body)

    def door_control(
        self, door_id: str, body: Optional[Dict[str, Any]] = None
    ) -> Tuple[Dict[str, Any], int]:
        body = dict(body or {})
        body.setdefault("user_hint", "Home Assistant")
        body["source"] = "Home Assistant"
        body["actor"] = body.get("actor") or "home_assistant"
        return self.command.door_control(door_id, body)

    def get_config(self) -> Tuple[Dict[str, Any], int]:
        cfg = load_ha_config(self.data_dir)
        return {"ok": True, "config": cfg.public_dict()}, 200

    def put_config(self, patch: Dict[str, Any]) -> Tuple[Dict[str, Any], int]:
        if not isinstance(patch, dict):
            return {"error": "JSON object required"}, 400
        cfg = merge_ha_config(self.data_dir, patch)
        out = {"ok": True, "config": cfg.public_dict()}
        if patch.get("test"):
            out["test"] = self.notifier.test_connection()
            if cfg.ready_for_events():
                out["test_event"] = self.notifier.test_event()
        return out, 200

    def test(self) -> Tuple[Dict[str, Any], int]:
        result = self.notifier.test_connection()
        if result.get("ok") and load_ha_config(self.data_dir).ready_for_events():
            result["test_event"] = self.notifier.test_event()
        return result, 200 if result.get("ok") else 502

    def builder_options(self) -> Tuple[Dict[str, Any], int]:
        """Doors + notify.* + CAP automations for the Notification YAML Builder."""
        from edge.ha.client import HaClient
        from edge.ha.automation_builder import (
            EVENT_DELIVERY_PRESETS,
            EVENT_KINDS,
            MESSAGE_PLACEHOLDERS,
            MESSAGE_PRESETS,
            WHEN_MODES,
        )

        cfg = load_ha_config(self.data_dir)
        doors_resp, doors_status = self.list_doors()
        doors = []
        if doors_status == 200 and isinstance(doors_resp, dict):
            for d in doors_resp.get("doors") or []:
                doors.append(
                    {
                        "door_id": d.get("door_id"),
                        "name": d.get("name") or d.get("door_id"),
                        "is_active": d.get("is_active"),
                    }
                )

        notify_services: list = []
        cameras: list = []
        covers: list = []
        cap_automations: list = []
        ha_error = None
        ha_ready = cfg.ready_for_api()
        if ha_ready:
            client = HaClient(cfg)
            notify_services, nstatus = client.list_notify_services()
            if nstatus < 200 or nstatus >= 300:
                ha_error = f"HA services HTTP {nstatus}"
                notify_services = []
            cameras, cam_status = client.list_camera_entities()
            if cam_status < 200 or cam_status >= 300:
                cameras = []
            covers, cover_status = client.list_cover_entities()
            if cover_status < 200 or cover_status >= 300:
                covers = []
            cap_automations, cstatus = client.list_cap_notify_automations()
            if cstatus < 200 or cstatus >= 300:
                cap_automations = []
                if not ha_error:
                    ha_error = f"HA states HTTP {cstatus}"
        else:
            ha_error = "HA bridge not ready (enable + URL + token in ha.json)"

        command_url = ""
        reported = self.get_meta("reported_base_url")
        if reported:
            command_url = str(reported).rstrip("/") + "/command/"

        return {
            "ok": True,
            "agent_version": self.agent_version,
            "ha_ready": ha_ready,
            "ha_error": ha_error,
            "doors": doors,
            "notify_services": notify_services,
            "cameras": cameras,
            "covers": covers,
            "command_url": command_url,
            "ha_base_url": (cfg.base_url or "").rstrip("/"),
            "cap_automations": cap_automations,
            "event_kinds": list(EVENT_KINDS),
            "when_modes": list(WHEN_MODES),
            "message_presets": list(MESSAGE_PRESETS),
            "message_placeholders": sorted(MESSAGE_PLACEHOLDERS.keys()),
            "event_delivery_presets": EVENT_DELIVERY_PRESETS,
            "delivery_options": {
                "ios_interruption_levels": [
                    {"id": "", "label": "Default (no override)"},
                    {"id": "passive", "label": "Passive (quiet)"},
                    {"id": "active", "label": "Active (normal)"},
                    {
                        "id": "time-sensitive",
                        "label": "Time Sensitive (bypasses Focus)",
                    },
                    {
                        "id": "critical",
                        "label": "Critical (bypasses Focus + mute)",
                    },
                ],
            },
        }, 200

    def get_builder_automation(
        self, automation_id: str
    ) -> Tuple[Dict[str, Any], int]:
        """Load a CAP automation back into Builder form fields."""
        from edge.ha.client import HaClient
        from edge.ha.automation_builder import (
            is_cap_automation_id,
            parse_automation_to_spec,
        )

        aid = (automation_id or "").strip()
        if not is_cap_automation_id(aid):
            return {"ok": False, "error": "Not a CAP Builder automation id"}, 400

        cfg = load_ha_config(self.data_dir)
        if not cfg.ready_for_api():
            return {
                "ok": False,
                "error": "HA bridge not ready (enable + URL + token)",
            }, 503

        client = HaClient(cfg)
        config, status = client.get_automation(aid)
        if status < 200 or status >= 300 or not isinstance(config, dict):
            detail = ""
            if isinstance(config, dict):
                detail = str(config.get("error") or config)[:300]
            return {
                "ok": False,
                "error": f"Could not load automation (HTTP {status})",
                "detail": detail,
            }, 404 if status == 404 else 502

        if not config.get("id"):
            config["id"] = aid
        spec, err = parse_automation_to_spec(config)
        if err or not spec:
            return {"ok": False, "error": err or "Could not parse automation"}, 422
        return {"ok": True, "automation_id": aid, "spec": spec, "config": config}, 200

    def install_automation(
        self, body: Optional[Dict[str, Any]] = None
    ) -> Tuple[Dict[str, Any], int]:
        """Create or update a UI automation in HA from Builder selections."""
        from edge.ha.client import HaClient
        from edge.ha.automation_builder import (
            automation_config_to_yaml,
            build_automation_config,
            is_cap_automation_id,
            mint_automation_id,
            normalize_builder_spec,
        )

        cfg = load_ha_config(self.data_dir)
        if not cfg.ready_for_api():
            return {
                "ok": False,
                "error": "HA bridge not ready (enable + URL + token)",
            }, 503

        spec, err = normalize_builder_spec(body or {})
        if err or not spec:
            return {"ok": False, "error": err or "Invalid request"}, 400

        automation_id = (spec.get("automation_id") or "").strip()
        if automation_id:
            if not is_cap_automation_id(automation_id):
                return {"ok": False, "error": "Invalid automation_id"}, 400
            updated = True
        else:
            automation_id = mint_automation_id()
            updated = False

        config = build_automation_config(spec, automation_id=automation_id)
        client = HaClient(cfg)
        resp, status = client.create_automation(automation_id, config)
        if status < 200 or status >= 300:
            detail = ""
            if isinstance(resp, dict):
                detail = str(resp.get("error") or resp.get("message") or resp)[:300]
            return {
                "ok": False,
                "error": f"HA rejected automation (HTTP {status})",
                "detail": detail,
                "yaml": automation_config_to_yaml(config),
            }, 502

        print(
            f"[ha] automation {'updated' if updated else 'installed'} "
            f"id={automation_id} alias={config.get('alias')!r}",
            flush=True,
        )
        return {
            "ok": True,
            "automation_id": automation_id,
            "updated": updated,
            "alias": config.get("alias"),
            "yaml": automation_config_to_yaml(config),
            "config": config,
        }, 200

    def preview_automation(
        self, body: Optional[Dict[str, Any]] = None
    ) -> Tuple[Dict[str, Any], int]:
        """Build YAML/JSON without installing (optional helper)."""
        from edge.ha.automation_builder import (
            automation_config_to_yaml,
            build_automation_config,
            mint_automation_id,
            normalize_builder_spec,
        )

        spec, err = normalize_builder_spec(body or {})
        if err or not spec:
            return {"ok": False, "error": err or "Invalid request"}, 400
        automation_id = mint_automation_id()
        config = build_automation_config(spec, automation_id=automation_id)
        return {
            "ok": True,
            "automation_id": automation_id,
            "yaml": automation_config_to_yaml(config),
            "config": config,
        }, 200
