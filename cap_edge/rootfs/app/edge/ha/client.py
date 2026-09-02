"""Minimal Home Assistant REST client (long-lived access token)."""
from __future__ import annotations

import json
import ssl
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

from edge.ha.config import HaConfig


class HaClient:
    def __init__(self, cfg: HaConfig, *, timeout: float = 8.0):
        self.cfg = cfg
        self.timeout = timeout

    def _ssl_context(self) -> Optional[ssl.SSLContext]:
        if not self.cfg.verify_tls:
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            return ctx
        return None

    def _headers(self) -> Dict[str, str]:
        return {
            "Authorization": f"Bearer {self.cfg.token}",
            "Content-Type": "application/json",
        }

    def _url(self, path: str) -> str:
        base = (self.cfg.base_url or "").rstrip("/")
        if not path.startswith("/"):
            path = "/" + path
        return base + path

    def request_bytes(
        self,
        method: str,
        path: str,
        body: Optional[Dict[str, Any]] = None,
    ) -> Tuple[Optional[bytes], int, str]:
        """Binary GET/POST (e.g. camera_proxy). Returns (bytes|None, status, content_type)."""
        data = None
        headers = self._headers()
        if body is not None:
            data = json.dumps(body).encode("utf-8")
        else:
            headers = {k: v for k, v in headers.items() if k.lower() != "content-type"}
            headers["Accept"] = "image/jpeg,image/*,*/*"
        req = urllib.request.Request(
            self._url(path),
            data=data,
            headers=headers,
            method=method.upper(),
        )
        try:
            with urllib.request.urlopen(
                req, timeout=self.timeout, context=self._ssl_context()
            ) as resp:
                raw = resp.read()
                status = int(getattr(resp, "status", 200) or 200)
                ctype = resp.headers.get("Content-Type") or "application/octet-stream"
                return raw, status, ctype
        except urllib.error.HTTPError as e:
            try:
                e.read()
            except Exception:
                pass
            return None, int(e.code), ""
        except Exception:
            return None, 0, ""

    def request(
        self,
        method: str,
        path: str,
        body: Optional[Dict[str, Any]] = None,
    ) -> Tuple[Dict[str, Any], int]:
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
        req = urllib.request.Request(
            self._url(path),
            data=data,
            headers=self._headers(),
            method=method.upper(),
        )
        try:
            with urllib.request.urlopen(
                req, timeout=self.timeout, context=self._ssl_context()
            ) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                status = int(getattr(resp, "status", 200) or 200)
                if not raw.strip():
                    return {}, status
                try:
                    parsed = json.loads(raw)
                except Exception:
                    return {"raw": raw[:500]}, status
                if isinstance(parsed, dict):
                    return parsed, status
                return {"data": parsed}, status
        except urllib.error.HTTPError as e:
            err = e.read().decode("utf-8", errors="replace")
            try:
                payload = json.loads(err) if err else {"error": f"HTTP {e.code}"}
            except Exception:
                payload = {"error": err[:500] or f"HTTP {e.code}"}
            if not isinstance(payload, dict):
                payload = {"error": str(payload)}
            return payload, int(e.code)
        except Exception as e:
            return {"error": str(e)}, 0

    def ping(self) -> Tuple[Dict[str, Any], int]:
        """Validate base URL + token via GET /api/."""
        return self.request("GET", "/api/")

    def call_service(
        self,
        domain: str,
        service: str,
        service_data: Optional[Dict[str, Any]] = None,
        *,
        return_response: bool = False,
    ) -> Tuple[Dict[str, Any], int]:
        domain = (domain or "").strip()
        service = (service or "").strip()
        if not domain or not service:
            return {"error": "domain and service required"}, 400
        path = f"/api/services/{domain}/{service}"
        if return_response:
            # HA services that return data (e.g. get_lock_usercode) need this flag.
            path += "?return_response"
        return self.request(
            "POST",
            path,
            body=service_data or {},
        )

    def fire_event(
        self,
        event_type: str,
        event_data: Optional[Dict[str, Any]] = None,
    ) -> Tuple[Dict[str, Any], int]:
        """POST /api/events/<event_type> — HA automation trigger."""
        et = (event_type or "").strip()
        if not et:
            return {"error": "event_type required"}, 400
        return self.request(
            "POST",
            f"/api/events/{et}",
            body=event_data or {},
        )

    def notify(
        self,
        service: str,
        *,
        title: str,
        message: str,
        data: Optional[Dict[str, Any]] = None,
    ) -> Tuple[Dict[str, Any], int]:
        """
        service: full 'notify.mobile_app_x' or short 'mobile_app_x'
        """
        svc = (service or "").strip()
        if "." in svc:
            domain, name = svc.split(".", 1)
        else:
            domain, name = "notify", svc
        payload: Dict[str, Any] = {
            "title": title,
            "message": message,
        }
        if data:
            payload["data"] = data
        return self.call_service(domain, name, payload)

    def list_services(self) -> Tuple[List[Dict[str, Any]], int]:
        """GET /api/services — list of {domain, services: {...}}."""
        body, status = self.request("GET", "/api/services")
        if status < 200 or status >= 300:
            return [], status
        if isinstance(body, list):
            return [x for x in body if isinstance(x, dict)], status
        if isinstance(body, dict):
            data = body.get("data")
            if isinstance(data, list):
                return [x for x in data if isinstance(x, dict)], status
        return [], status

    def list_notify_services(self) -> Tuple[List[str], int]:
        """Sorted notify.<name> service ids from HA."""
        rows, status = self.list_services()
        if status < 200 or status >= 300:
            return [], status
        names: List[str] = []
        for row in rows:
            if str(row.get("domain") or "") != "notify":
                continue
            services = row.get("services")
            if isinstance(services, dict):
                for key in services.keys():
                    key_s = str(key).strip()
                    if key_s:
                        names.append(f"notify.{key_s}")
            elif isinstance(services, list):
                for item in services:
                    if isinstance(item, str) and item.strip():
                        names.append(
                            item
                            if item.startswith("notify.")
                            else f"notify.{item.strip()}"
                        )
                    elif isinstance(item, dict):
                        key_s = str(item.get("service") or item.get("name") or "").strip()
                        if key_s:
                            names.append(
                                key_s
                                if key_s.startswith("notify.")
                                else f"notify.{key_s}"
                            )
        return sorted(set(names)), status

    def create_automation(
        self,
        automation_id: str,
        config: Dict[str, Any],
    ) -> Tuple[Dict[str, Any], int]:
        """
        Create/update a UI-stored automation via HA config API.
        POST /api/config/automation/config/<id>
        """
        aid = (automation_id or "").strip()
        if not aid:
            return {"error": "automation_id required"}, 400
        if not isinstance(config, dict):
            return {"error": "config must be an object"}, 400
        body = dict(config)
        body["id"] = aid
        return self.request(
            "POST",
            f"/api/config/automation/config/{aid}",
            body=body,
        )

    def get_automation(
        self, automation_id: str
    ) -> Tuple[Dict[str, Any], int]:
        """GET /api/config/automation/config/<id>."""
        aid = (automation_id or "").strip()
        if not aid:
            return {"error": "automation_id required"}, 400
        return self.request("GET", f"/api/config/automation/config/{aid}")

    def list_states(self) -> Tuple[List[Dict[str, Any]], int]:
        """GET /api/states — entity state list."""
        body, status = self.request("GET", "/api/states")
        if status < 200 or status >= 300:
            return [], status
        if isinstance(body, list):
            return [x for x in body if isinstance(x, dict)], status
        if isinstance(body, dict) and isinstance(body.get("data"), list):
            return [x for x in body["data"] if isinstance(x, dict)], status
        return [], status

    def list_domain_state_map(self, domain: str) -> Tuple[Dict[str, str], int]:
        """
        entity_id → state for one HA domain (lock/cover/binary_sensor/…).
        Status path only — does not open the entity-registry WebSocket.
        """
        prefix = (domain or "").strip().lower()
        if not prefix:
            return {}, 400
        if not prefix.endswith("."):
            prefix = prefix + "."
        states, status = self.list_states()
        if status < 200 or status >= 300:
            return {}, status
        out: Dict[str, str] = {}
        for st in states:
            eid = str((st or {}).get("entity_id") or "").strip()
            if not eid.startswith(prefix):
                continue
            out[eid] = str((st or {}).get("state") or "").strip().lower() or "unknown"
        return out, status

    def get_state(self, entity_id: str) -> Tuple[Dict[str, Any], int]:
        """GET /api/states/<entity_id> — single entity."""
        eid = (entity_id or "").strip()
        if not eid or "." not in eid:
            return {"error": "entity_id required"}, 400
        return self.request("GET", f"/api/states/{eid}")

    def list_cap_notify_automations(self) -> Tuple[List[Dict[str, Any]], int]:
        """
        Automations we created (id starts with cap_notify_) via HA states.
        """
        states, status = self.list_states()
        if status < 200 or status >= 300:
            return [], status
        out: List[Dict[str, Any]] = []
        for st in states:
            eid = str(st.get("entity_id") or "")
            if not eid.startswith("automation."):
                continue
            attrs = st.get("attributes") if isinstance(st.get("attributes"), dict) else {}
            aid = str(attrs.get("id") or "").strip()
            if not aid.startswith("cap_notify_"):
                continue
            out.append(
                {
                    "automation_id": aid,
                    "alias": str(attrs.get("friendly_name") or aid),
                    "entity_id": eid,
                    "state": st.get("state"),
                }
            )
        out.sort(key=lambda x: (x.get("alias") or "").lower())
        return out, status

    def list_camera_entities(self) -> Tuple[List[Dict[str, str]], int]:
        """Sorted camera.* entities from HA states."""
        states, status = self.list_states()
        if status < 200 or status >= 300:
            return [], status
        out: List[Dict[str, str]] = []
        for st in states:
            eid = str(st.get("entity_id") or "").strip()
            if not eid.startswith("camera."):
                continue
            attrs = st.get("attributes") if isinstance(st.get("attributes"), dict) else {}
            name = str(attrs.get("friendly_name") or eid).strip() or eid
            out.append({"entity_id": eid, "name": name})
        out.sort(key=lambda x: (x.get("name") or "").lower())
        return out, status

    def list_cover_entities(self) -> Tuple[List[Dict[str, Any]], int]:
        """Sorted cover.* entities from HA states (bay / garage), with state."""
        states, status = self.list_states()
        if status < 200 or status >= 300:
            return [], status
        out: List[Dict[str, Any]] = []
        for st in states:
            eid = str(st.get("entity_id") or "").strip()
            if not eid.startswith("cover."):
                continue
            attrs = st.get("attributes") if isinstance(st.get("attributes"), dict) else {}
            name = str(attrs.get("friendly_name") or eid).strip() or eid
            out.append(
                {
                    "entity_id": eid,
                    "name": name,
                    "state": str(st.get("state") or "").strip().lower() or None,
                }
            )
        out.sort(key=lambda x: (x.get("name") or "").lower())
        return out, status

    def _entity_platforms(self) -> Dict[str, str]:
        """Process-cached entity_id → integration platform (picker / phone-home)."""
        from edge.ha.state_cache import get_or_fetch

        key = ("platforms", (self.cfg.base_url or "").rstrip("/"))

        def _fetch() -> Dict[str, str]:
            try:
                from edge.ha.ws_registry import fetch_entity_platforms

                raw = fetch_entity_platforms(self.cfg, timeout=min(8.0, float(self.timeout)))
            except Exception:
                raw = {}
            return raw if isinstance(raw, dict) else {}

        # Registry rarely changes; avoid WS on every door-list poll.
        return get_or_fetch(key, _fetch, ttl_s=300.0)

    def list_lock_entities(self) -> Tuple[List[Dict[str, Any]], int]:
        """Sorted lock.* entities from HA states (Z-Wave / Zigbee), with state."""
        locks, _cap_ids, status = self.list_lock_entities_with_meta()
        return locks, status

    def list_lock_entities_with_meta(
        self,
    ) -> Tuple[List[Dict[str, Any]], List[str], int]:
        """
        Lock picker list plus CapDoorLock entity_ids that were omitted.
        Cap ids are uploaded so CAP Admin can scrub stale phone-home caches.
        Prefers HA entity-registry platform == cap_access (integration filter).
        """
        states, status = self.list_states()
        if status < 200 or status >= 300:
            return [], [], status
        try:
            from edge.ha.ws_registry import platform_blocked_for_picker
        except Exception:

            def platform_blocked_for_picker(platform: str) -> bool:  # type: ignore
                return (platform or "").strip().lower() == "cap_access"

        platforms = self._entity_platforms()
        out: List[Dict[str, Any]] = []
        cap_ids: List[str] = []
        for st in states:
            eid = str(st.get("entity_id") or "").strip()
            if not eid.startswith("lock."):
                continue
            attrs = st.get("attributes") if isinstance(st.get("attributes"), dict) else {}
            platform = str(platforms.get(eid) or "").strip()
            # Primary: HA integration (entity registry platform).
            if platform_blocked_for_picker(platform):
                cap_ids.append(eid[:128])
                continue
            # Fallbacks when registry WS is unavailable / incomplete.
            if (
                eid.startswith("lock.cap_")
                or attrs.get("cap_access") is True
                or attrs.get("door_id")
            ):
                cap_ids.append(eid[:128])
                continue
            name = str(attrs.get("friendly_name") or eid).strip() or eid
            row: Dict[str, Any] = {
                "entity_id": eid,
                "name": name,
                "state": str(st.get("state") or "").strip().lower() or None,
            }
            if platform:
                row["platform"] = platform[:64]
            out.append(row)
        out.sort(key=lambda x: (x.get("name") or "").lower())
        return out, cap_ids, status

    def list_contact_entities(self) -> Tuple[List[Dict[str, Any]], int]:
        """
        Door-ish binary_sensor.* (and a few sensor.*) from HA for open/closed.
        Prefer device_class door/opening/window/garage_door; still include other
        binary_sensors so Other... is not the only path when classes are missing.
        """
        states, status = self.list_states()
        if status < 200 or status >= 300:
            return [], status
        try:
            from edge.ha.ws_registry import platform_blocked_for_picker
        except Exception:

            def platform_blocked_for_picker(platform: str) -> bool:  # type: ignore
                return (platform or "").strip().lower() == "cap_access"

        platforms = self._entity_platforms()
        doorish = {"door", "opening", "window", "garage_door", "safety"}
        preferred: List[Dict[str, Any]] = []
        other: List[Dict[str, Any]] = []
        for st in states:
            eid = str(st.get("entity_id") or "").strip()
            if not eid.startswith("binary_sensor."):
                continue
            attrs = st.get("attributes") if isinstance(st.get("attributes"), dict) else {}
            platform = str(platforms.get(eid) or "").strip()
            if platform_blocked_for_picker(platform):
                continue
            name = str(attrs.get("friendly_name") or eid).strip() or eid
            dclass = str(attrs.get("device_class") or "").strip().lower()
            # CAP Access binary sensors expose door_id — not physical contacts.
            if attrs.get("door_id") is not None:
                continue
            row = {
                "entity_id": eid,
                "name": name,
                "state": str(st.get("state") or "").strip().lower() or None,
                "device_class": dclass or None,
            }
            if platform:
                row["platform"] = platform[:64]
            if dclass in doorish:
                preferred.append(row)
            else:
                other.append(row)
        preferred.sort(key=lambda x: (x.get("name") or "").lower())
        other.sort(key=lambda x: (x.get("name") or "").lower())
        # Cap list size for phone-home; doorish first.
        return (preferred + other)[:200], status

    def set_lock_usercode(
        self, entity_id: str, code_slot: int, code: str
    ) -> Tuple[Dict[str, Any], int]:
        """HA zwave_js.set_lock_usercode (entity_id, code_slot, usercode)."""
        return self.call_service(
            "zwave_js",
            "set_lock_usercode",
            {
                "entity_id": (entity_id or "").strip(),
                "code_slot": int(code_slot),
                # HA field is usercode (not code) — wrong key → 400 on every set.
                "usercode": str(code),
            },
        )

    def clear_lock_usercode(
        self, entity_id: str, code_slot: int
    ) -> Tuple[Dict[str, Any], int]:
        """HA zwave_js.clear_lock_usercode."""
        return self.call_service(
            "zwave_js",
            "clear_lock_usercode",
            {
                "entity_id": (entity_id or "").strip(),
                "code_slot": int(code_slot),
            },
        )

    def get_lock_usercode(
        self, entity_id: str, code_slot: Optional[int] = None
    ) -> Tuple[Dict[str, Any], int]:
        """HA zwave_js.get_lock_usercode — one slot or all (omit code_slot).

        Response includes plaintext usercodes from the lock when supported.
        Callers must fingerprint in memory and never log/display codes.
        """
        data: Dict[str, Any] = {"entity_id": (entity_id or "").strip()}
        if code_slot is not None:
            data["code_slot"] = int(code_slot)
        return self.call_service(
            "zwave_js",
            "get_lock_usercode",
            data,
            return_response=True,
        )

    def invoke_cc_api(
        self,
        entity_id: str,
        *,
        command_class: int,
        method_name: str,
        parameters: Optional[List[Any]] = None,
    ) -> Tuple[Dict[str, Any], int]:
        """HA zwave_js.invoke_cc_api — e.g. User Code CC99 get for live slot refresh."""
        data: Dict[str, Any] = {
            "entity_id": (entity_id or "").strip(),
            "command_class": int(command_class),
            "method_name": str(method_name),
        }
        if parameters is not None:
            data["parameters"] = list(parameters)
        return self.call_service("zwave_js", "invoke_cc_api", data)

    def refresh_lock_usercode_slot(
        self, entity_id: str, code_slot: int
    ) -> Tuple[Dict[str, Any], int]:
        """Force User Code CC get for one slot, then return get_lock_usercode for that slot.

        KeyMaster-style live read — avoids HA's cached usercode values.
        """
        self.invoke_cc_api(
            entity_id,
            command_class=99,
            method_name="get",
            parameters=[int(code_slot)],
        )
        return self.get_lock_usercode(entity_id, int(code_slot))
