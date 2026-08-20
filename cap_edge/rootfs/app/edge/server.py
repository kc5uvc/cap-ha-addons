"""Minimal HTTP server for CAP Edge local APIs + CAP Command static UI."""
from __future__ import annotations

import json
import mimetypes
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Dict, Optional
from urllib.parse import parse_qs, unquote, urlparse

COMMAND_ROOT = Path(__file__).resolve().parent / "command"
SUPPORT_ROOT = Path(__file__).resolve().parent / "support"

FULL_RIGHTS = {
    "command_view": True,
    "command_interact": True,
    "command_edit": True,
}


def start_server(
    host: str,
    port: int,
    *,
    check_access_fn: Callable,
    claim_open_fn: Optional[Callable] = None,
    door_telemetry_fn: Optional[Callable] = None,
    local_access_fn: Optional[Callable] = None,
    command_api=None,
    ha_api=None,
    require_token_fn: Optional[Callable[[Optional[str]], bool]] = None,
    resolve_auth_fn: Optional[Callable[[Optional[str]], Optional[Dict[str, Any]]]] = None,
    command_auth=None,
    hub=None,
    command_root: Optional[Path] = None,
    pair_status_fn: Optional[Callable[[bool], Dict[str, Any]]] = None,
    log=print,
):
    """
    check_access_fn(body_dict) -> (response_dict, http_status)
    claim_open_fn(body_dict) -> (response_dict, http_status)  # door api_key auth
    door_telemetry_fn(body_dict) -> (response_dict, http_status)  # door api_key auth
    require_token_fn(authorization_header) -> bool  (legacy machine-only)
    resolve_auth_fn(authorization_header) -> auth dict or None
      {"kind":"machine"|"session", "rights": {...}, "username": ..., "user_id": ...}
    ha_api: optional HaApi for /api/ha/* (does not require Command license)
    pair_status_fn(reveal_token: bool) -> dict for /api/support/pair
    """
    static_root = (command_root or COMMAND_ROOT).resolve()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            try:
                msg = fmt % args
            except Exception:
                msg = fmt
            # claim_open / telemetry are high-rate; only log real pulses / odd failures.
            if "claim_open" in msg or "/telemetry" in msg:
                if " 200 " in msg or '" 200' in msg:
                    return
                if " 401 " in msg or '" 401' in msg:
                    return
            log(f"[http] {self.address_string()} {msg}")

        def _read_body(self) -> bytes:
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0:
                return b""
            return self.rfile.read(length)

        def _read_json(self):
            raw = self._read_body() or b"{}"
            try:
                return json.loads(raw.decode("utf-8") or "{}")
            except Exception:
                return None

        def _send_bytes(
            self,
            status: int,
            data: bytes,
            content_type: str,
            extra_headers: Optional[Dict[str, str]] = None,
        ):
            try:
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Cache-Control", "no-cache")
                if extra_headers:
                    for hk, hv in extra_headers.items():
                        self.send_header(hk, hv)
                self.end_headers()
                self.wfile.write(data)
            except Exception as exc:
                if self._client_gone(exc):
                    return
                raise

        def _client_gone(self, exc: BaseException) -> bool:
            return isinstance(
                exc,
                (BrokenPipeError, ConnectionResetError, ConnectionAbortedError),
            )

        def _send(self, status: int, payload: dict):
            body = json.dumps(payload).encode("utf-8")
            try:
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Access-Control-Allow-Origin", "*")
                if "source" in payload:
                    self.send_header("X-CAP-Access-Source", str(payload.get("source")))
                if "duration_ms" in payload:
                    self.send_header("X-CAP-Duration-Ms", str(payload["duration_ms"]))
                self.end_headers()
                self.wfile.write(body)
            except Exception as exc:
                # CAP Access / browsers often cancel slow polls; not an Edge fault.
                if self._client_gone(exc):
                    return
                raise

        def _send_redirect(self, location: str, status: int = 302):
            self.send_response(status)
            self.send_header("Location", location)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def _client_ip(self) -> str:
            return (self.client_address[0] if self.client_address else "") or ""

        def _resolve_auth(self) -> Optional[Dict[str, Any]]:
            header = self.headers.get("Authorization")
            # <img src> cannot send Authorization — allow ?access_token= for streams.
            if not header:
                try:
                    qs = urlparse(self.path).query
                    from urllib.parse import parse_qs

                    params = parse_qs(qs)
                    tok = (params.get("access_token") or params.get("token") or [""])[0]
                    tok = (tok or "").strip()
                    if tok:
                        header = f"Bearer {tok}"
                except Exception:
                    pass
            if resolve_auth_fn is not None:
                return resolve_auth_fn(header)
            if require_token_fn is None:
                return {"kind": "machine", "rights": dict(FULL_RIGHTS)}
            if require_token_fn(header):
                return {"kind": "machine", "rights": dict(FULL_RIGHTS)}
            return None

        def _require_builder_auth(self, *, write: bool = False) -> Optional[Dict[str, Any]]:
            """
            Notification Builder routes — trusted on the Edge LAN.
            Prefer Bearer/session when present; otherwise allow same-origin Builder
            without pasting edge_token (page is hosted on this node).
            """
            auth = self._resolve_auth()
            if auth:
                if auth.get("kind") == "machine":
                    return auth
                rights = auth.get("rights") or {}
                need = "command_interact" if write else "command_view"
                if rights.get(need) or rights.get("command_interact") or rights.get(
                    "command_view"
                ):
                    return auth
                # Fall through to local Builder trust rather than 403 for operators
                # who opened /support without a Command session.
            return {"kind": "local_builder", "rights": dict(FULL_RIGHTS)}

        def _require_ha_auth(self, *, write: bool = False) -> Optional[Dict[str, Any]]:
            """
            HA bridge auth — edge_token / session. Does NOT require Command license
            so Edge-tier sites can still expose doors to Home Assistant.
            """
            auth = self._resolve_auth()
            if not auth:
                self._send(401, {"error": "Unauthorized"})
                return None
            if auth.get("kind") == "machine":
                return auth
            rights = auth.get("rights") or {}
            need = "command_interact" if write else "command_view"
            if not rights.get(need) and not rights.get("command_interact"):
                if write or not rights.get("command_view"):
                    self._send(403, {"error": "Forbidden", "need": need})
                    return None
            return auth

        def _require_right(self, right: str) -> Optional[Dict[str, Any]]:
            if command_auth is not None and not command_auth.command_licensed():
                self._send(
                    403,
                    {
                        "error": (
                            "CAP Command is not licensed for this site — "
                            "set deployment tier to Command in Admin."
                        ),
                        "deployment_tier": command_auth.site_deployment_tier(),
                        "command": False,
                    },
                )
                return None
            auth = self._resolve_auth()
            if not auth:
                self._send(401, {"error": "Unauthorized"})
                return None
            rights = auth.get("rights") or {}
            if not rights.get(right):
                self._send(403, {"error": "Forbidden", "need": right})
                return None
            return auth

        def _handle_ha(self, method: str, path: str) -> bool:
            """Return True if path was an /api/ha/* route (handled)."""
            if ha_api is None or not path.startswith("/api/ha"):
                return False
            if path == "/api/ha/status" and method == "GET":
                auth = self._require_ha_auth(write=False)
                if not auth:
                    return True
                resp, status = ha_api.status()
                self._send(status, resp)
                return True
            if path == "/api/ha/doors" and method == "GET":
                auth = self._require_ha_auth(write=False)
                if not auth:
                    return True
                resp, status = ha_api.list_doors()
                self._send(status, resp)
                return True
            if (
                path.startswith("/api/ha/doors/")
                and path.endswith("/status")
                and method == "GET"
            ):
                auth = self._require_ha_auth(write=False)
                if not auth:
                    return True
                door_id = unquote(path[len("/api/ha/doors/") : -len("/status")])
                resp, status = ha_api.door_status(door_id)
                self._send(status, resp)
                return True
            if (
                path.startswith("/api/ha/doors/")
                and path.endswith("/open")
                and method == "POST"
            ):
                auth = self._require_ha_auth(write=True)
                if not auth:
                    return True
                door_id = unquote(path[len("/api/ha/doors/") : -len("/open")])
                data = self._read_json()
                if data is None:
                    self._send(400, {"error": "Invalid JSON"})
                    return True
                body = dict(data or {})
                body.setdefault("user_hint", "Home Assistant")
                body["source"] = "Home Assistant"
                resp, status = ha_api.door_open(door_id, body)
                self._send(status, resp)
                return True
            if (
                path.startswith("/api/ha/doors/")
                and path.endswith("/control")
                and method == "POST"
            ):
                auth = self._require_ha_auth(write=True)
                if not auth:
                    return True
                door_id = unquote(path[len("/api/ha/doors/") : -len("/control")])
                data = self._read_json()
                if data is None:
                    self._send(400, {"error": "Invalid JSON"})
                    return True
                body = dict(data or {})
                body.setdefault("user_hint", "Home Assistant")
                body["source"] = "Home Assistant"
                resp, status = ha_api.door_control(door_id, body)
                self._send(status, resp)
                return True
            if path == "/api/ha/config" and method == "GET":
                auth = self._require_ha_auth(write=True)
                if not auth:
                    return True
                resp, status = ha_api.get_config()
                self._send(status, resp)
                return True
            if path == "/api/ha/config" and method == "PUT":
                auth = self._require_ha_auth(write=True)
                if not auth:
                    return True
                data = self._read_json()
                if data is None:
                    self._send(400, {"error": "Invalid JSON"})
                    return True
                resp, status = ha_api.put_config(data or {})
                self._send(status, resp)
                return True
            if path == "/api/ha/test" and method == "POST":
                auth = self._require_ha_auth(write=True)
                if not auth:
                    return True
                # consume body if present
                self._read_json()
                resp, status = ha_api.test()
                self._send(status, resp)
                return True
            if path == "/api/ha/builder_options" and method == "GET":
                auth = self._require_builder_auth(write=False)
                if not auth:
                    return True
                resp, status = ha_api.builder_options()
                self._send(status, resp)
                return True
            if path == "/api/ha/notify_services" and method == "GET":
                auth = self._require_builder_auth(write=False)
                if not auth:
                    return True
                resp, status = ha_api.builder_options()
                if status != 200:
                    self._send(status, resp)
                    return True
                self._send(
                    200,
                    {
                        "ok": True,
                        "services": resp.get("notify_services") or [],
                        "ha_ready": resp.get("ha_ready"),
                        "ha_error": resp.get("ha_error"),
                    },
                )
                return True
            if path == "/api/ha/automations/preview" and method == "POST":
                auth = self._require_builder_auth(write=False)
                if not auth:
                    return True
                data = self._read_json()
                if data is None:
                    self._send(400, {"error": "Invalid JSON"})
                    return True
                resp, status = ha_api.preview_automation(data or {})
                self._send(status, resp)
                return True
            if path == "/api/ha/automations/install" and method == "POST":
                auth = self._require_builder_auth(write=True)
                if not auth:
                    return True
                data = self._read_json()
                if data is None:
                    self._send(400, {"error": "Invalid JSON"})
                    return True
                resp, status = ha_api.install_automation(data or {})
                self._send(status, resp)
                return True
            if (
                path.startswith("/api/ha/automations/")
                and method == "GET"
                and path.count("/") == 4
            ):
                auth = self._require_builder_auth(write=False)
                if not auth:
                    return True
                automation_id = unquote(path[len("/api/ha/automations/") :])
                resp, status = ha_api.get_builder_automation(automation_id)
                self._send(status, resp)
                return True
            if path.startswith("/api/ha"):
                self._send(404, {"error": "Not found"})
                return True
            return False

        def _serve_command_static(self, path: str) -> bool:
            """Serve /command/* from static_root. Returns True if handled."""
            if path == "/command":
                self._send_redirect("/command/")
                return True
            if not path.startswith("/command/"):
                return False
            rel = path[len("/command/") :]
            if rel == "" or rel.endswith("/"):
                rel = "index.html"
            candidate = (static_root / rel).resolve()
            try:
                candidate.relative_to(static_root)
            except ValueError:
                self._send(404, {"error": "Not found"})
                return True
            if not candidate.is_file():
                self._send(404, {"error": "Not found"})
                return True
            data = candidate.read_bytes()
            ctype = mimetypes.guess_type(str(candidate))[0] or "application/octet-stream"
            if candidate.suffix == ".js":
                ctype = "application/javascript"
            elif candidate.suffix == ".css":
                ctype = "text/css"
            elif candidate.suffix == ".html":
                ctype = "text/html; charset=utf-8"
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(data)
            return True

        def _serve_support_static(self, path: str) -> bool:
            """Public Builder / pairing pages (no Command license)."""
            if path in ("/support/ha-automations", "/support/ha-automations/"):
                candidate = (SUPPORT_ROOT / "ha_automations.html").resolve()
            elif path in ("/support/pair", "/support/pair/"):
                candidate = (SUPPORT_ROOT / "pair.html").resolve()
            else:
                return False
            try:
                candidate.relative_to(SUPPORT_ROOT.resolve())
            except ValueError:
                self._send(404, {"error": "Not found"})
                return True
            if not candidate.is_file():
                self._send(404, {"error": "Support page missing — update Edge agent"})
                return True
            text = candidate.read_text(encoding="utf-8")
            if "ha_automations" in path:
                ver = ""
                if ha_api is not None:
                    ver = str(getattr(ha_api, "agent_version", "") or "")
                inject = (
                    "<script>window.CAP_BUILDER="
                    + json.dumps(
                        {
                            "mode": "edge",
                            "agentVersion": ver,
                            "sameOrigin": True,
                        }
                    )
                    + ";</script>\n"
                )
                if "</head>" in text:
                    text = text.replace("</head>", inject + "</head>", 1)
                else:
                    text = inject + text
            data = text.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(data)
            return True

        def _handle_pair_api(self) -> bool:
            if pair_status_fn is None:
                self._send(503, {"error": "Pairing status unavailable"})
                return True
            try:
                from edge.pair import request_may_reveal_token

                reveal = request_may_reveal_token(
                    self.headers, require_token_fn=require_token_fn
                )
            except Exception:
                reveal = False
            try:
                body = pair_status_fn(reveal)
            except Exception as e:
                self._send(500, {"error": f"pair status failed: {e}"})
                return True
            self._send(200, body)
            return True

        def do_OPTIONS(self):
            self.send_response(204)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header(
                "Access-Control-Allow-Methods", "GET, POST, PUT, PATCH, DELETE, OPTIONS"
            )
            self.send_header(
                "Access-Control-Allow-Headers", "Authorization, Content-Type"
            )
            self.end_headers()

        def do_GET(self):
            parsed = urlparse(self.path)
            path = parsed.path

            if path == "/":
                # Ingress default: pairing; LAN root still useful for Command.
                self._send_redirect("/support/pair")
                return

            if path == "/health":
                if command_api is not None:
                    self._send(200, command_api.health())
                else:
                    self._send(200, {"ok": True, "service": "cap-edge"})
                return

            if path == "/api/support/pair":
                self._handle_pair_api()
                return

            if self._handle_ha("GET", path):
                return

            if self._serve_support_static(path):
                return

            if self._serve_command_static(path):
                return

            if path == "/api/command/me":
                auth = self._require_right("command_view")
                if not auth:
                    return
                uid = auth.get("user_id")
                photo_uid = auth.get("photo_user_id")
                photo_url = None
                if command_api is not None:
                    uid = command_api.resolve_actor_user_id(
                        user_id=photo_uid if photo_uid is not None else uid,
                        username=auth.get("username"),
                        display_name=auth.get("name") or auth.get("username"),
                    )
                    if uid is None and getattr(command_api, "data_dir", None):
                        try:
                            from edge.command_operator import operator_user_id

                            uid = operator_user_id(command_api.data_dir)
                        except Exception:
                            pass
                    photo_url = command_api.session_photo_url(uid)
                self._send(
                    200,
                    {
                        "ok": True,
                        "kind": auth.get("kind"),
                        "user_id": uid,
                        "photo_user_id": uid,
                        "username": auth.get("username"),
                        "name": auth.get("name") or auth.get("username"),
                        "photo_url": photo_url,
                        "rights": auth.get("rights") or {},
                    },
                )
                return

            if path.startswith("/api/command/user_photos/"):
                auth = self._require_right("command_view")
                if not auth:
                    return
                mid = unquote(path[len("/api/command/user_photos/") :])
                try:
                    uid = int(mid)
                except (TypeError, ValueError):
                    self._send(400, {"error": "Invalid user id"})
                    return
                from edge.user_photos import photo_path

                data_dir = None
                if command_api is not None:
                    data_dir = getattr(command_api, "data_dir", None)
                if data_dir is None:
                    self._send(404, {"error": "No photo"})
                    return
                p = photo_path(data_dir, uid)
                if not p:
                    self._send(404, {"error": "No photo"})
                    return
                raw = p.read_bytes()
                mime = (
                    "image/png"
                    if raw[:8].startswith(b"\x89PNG\r\n\x1a\n")
                    else "image/jpeg"
                )
                self._send_bytes(200, raw, mime)
                return

            if path == "/api/events/stream":
                if not self._require_right("command_view"):
                    return
                self._sse_stream()
                return

            if command_api is None:
                self._send(404, {"error": "Not found"})
                return

            if path == "/api/doors":
                if not self._require_right("command_view"):
                    return
                resp, status = command_api.list_doors()
                self._send(status, resp)
                return

            if path == "/api/command/layouts":
                if not self._require_right("command_view"):
                    return
                resp, status = command_api.get_layouts()
                self._send(status, resp)
                return

            if path.startswith("/api/command/layouts/backgrounds/"):
                if not self._require_right("command_view"):
                    return
                bg_id = unquote(path[len("/api/command/layouts/backgrounds/") :])
                data, status, mime = command_api.get_background(bg_id)
                if status != 200:
                    self._send(status, data if isinstance(data, dict) else {"error": "Not found"})
                    return
                self._send_bytes(200, data, mime or "application/octet-stream")
                return

            if path == "/api/command/layout":
                if not self._require_right("command_view"):
                    return
                resp, status = command_api.get_layout()
                self._send(status, resp)
                return

            if path.startswith("/api/doors/") and path.endswith("/status"):
                if not self._require_right("command_view"):
                    return
                door_id = unquote(path[len("/api/doors/") : -len("/status")])
                resp, status = command_api.door_status(door_id)
                self._send(status, resp)
                return

            if path.startswith("/api/doors/") and path.endswith("/recent"):
                if not self._require_right("command_view"):
                    return
                door_id = unquote(path[len("/api/doors/") : -len("/recent")])
                resp, status = command_api.door_recent(door_id)
                self._send(status, resp)
                return

            if path.startswith("/api/doors/") and path.endswith("/camera/snapshot"):
                if not self._require_right("command_view"):
                    return
                door_id = unquote(
                    path[len("/api/doors/") : -len("/camera/snapshot")]
                )
                raw, status, mime = command_api.get_camera_snapshot_bytes(door_id)
                if status != 200 or not raw:
                    self._send(status if status else 404, {"error": "No snapshot"})
                    return
                self._send_bytes(200, raw, mime or "image/jpeg")
                return

            if path.startswith("/api/doors/") and path.endswith("/camera/grant_still"):
                if not self._require_right("command_view"):
                    return
                door_id = unquote(
                    path[len("/api/doors/") : -len("/camera/grant_still")]
                )
                raw, status, mime = command_api.get_grant_still_bytes(door_id)
                if status != 200 or not raw:
                    self._send(status if status else 404, {"error": "No grant still"})
                    return
                qs = parse_qs(parsed.query or "")
                as_dl = (qs.get("download") or [""])[0] in ("1", "true", "yes")
                extra = {}
                if as_dl:
                    extra["Content-Disposition"] = (
                        f'attachment; filename="grant_{door_id}.jpg"'
                    )
                self._send_bytes(200, raw, mime or "image/jpeg", extra_headers=extra)
                return

            if "/camera/event_still/" in path and path.startswith("/api/doors/"):
                if not self._require_right("command_view"):
                    return
                # /api/doors/{door_id}/camera/event_still/{event_id}
                mid = "/camera/event_still/"
                idx = path.find(mid)
                door_id = unquote(path[len("/api/doors/") : idx])
                event_id = unquote(path[idx + len(mid) :])
                raw, status, mime = command_api.get_event_still_bytes(door_id, event_id)
                if status != 200 or not raw:
                    self._send(status if status else 404, {"error": "No event still"})
                    return
                self._send_bytes(200, raw, mime or "image/jpeg")
                return

            if path.startswith("/api/doors/") and path.endswith("/camera/grant_compare"):
                if not self._require_right("command_view"):
                    return
                door_id = unquote(
                    path[len("/api/doors/") : -len("/camera/grant_compare")]
                )
                resp, status = command_api.grant_compare(door_id)
                self._send(status, resp)
                return

            if path.startswith("/api/doors/") and path.endswith("/camera/stream"):
                if not self._require_right("command_view"):
                    return
                door_id = unquote(path[len("/api/doors/") : -len("/camera/stream")])
                gen = command_api.camera_stream_generator(door_id)
                if gen is None:
                    self._send(404, {"error": "No camera"})
                    return
                self.send_response(200)
                self.send_header(
                    "Content-Type", "multipart/x-mixed-replace; boundary=frame"
                )
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                try:
                    for chunk in gen:
                        self.wfile.write(chunk)
                        self.wfile.flush()
                except Exception:
                    pass
                return

            self._send(404, {"error": "Not found"})

        def do_PUT(self):
            parsed = urlparse(self.path)
            path = parsed.path
            if self._handle_ha("PUT", path):
                return
            if command_api is None:
                self._send(404, {"error": "Not found"})
                return
            data = self._read_json()
            if data is None:
                self._send(400, {"error": "Invalid JSON"})
                return
            if path == "/api/command/layouts":
                if not self._require_right("command_edit"):
                    return
                resp, status = command_api.put_layouts(data or {})
                self._send(status, resp)
                return
            if path == "/api/command/layout":
                if not self._require_right("command_edit"):
                    return
                resp, status = command_api.put_layout(data or {})
                self._send(status, resp)
                return
            self._send(404, {"error": "Not found"})

        def do_PATCH(self):
            parsed = urlparse(self.path)
            path = parsed.path
            if command_api is None:
                self._send(404, {"error": "Not found"})
                return
            data = self._read_json()
            if data is None:
                self._send(400, {"error": "Invalid JSON"})
                return
            if path.startswith("/api/command/layouts/pages/"):
                if not self._require_right("command_edit"):
                    return
                page_id = unquote(path[len("/api/command/layouts/pages/") :])
                if "/" in page_id:
                    self._send(404, {"error": "Not found"})
                    return
                resp, status = command_api.patch_page(page_id, data or {})
                self._send(status, resp)
                return
            self._send(404, {"error": "Not found"})

        def do_DELETE(self):
            parsed = urlparse(self.path)
            path = parsed.path
            if command_api is None:
                self._send(404, {"error": "Not found"})
                return
            if path.startswith("/api/command/layouts/pages/") and path.endswith(
                "/background"
            ):
                if not self._require_right("command_edit"):
                    return
                mid = path[len("/api/command/layouts/pages/") : -len("/background")]
                page_id = unquote(mid)
                resp, status = command_api.clear_background(page_id)
                self._send(status, resp)
                return
            if path.startswith("/api/command/layouts/pages/"):
                if not self._require_right("command_edit"):
                    return
                page_id = unquote(path[len("/api/command/layouts/pages/") :])
                if "/" in page_id:
                    self._send(404, {"error": "Not found"})
                    return
                resp, status = command_api.delete_page(page_id)
                self._send(status, resp)
                return
            self._send(404, {"error": "Not found"})

        def do_POST(self):
            parsed = urlparse(self.path)
            path = parsed.path

            if self._handle_ha("POST", path):
                return

            if path == "/api/check_access":
                data = self._read_json()
                if data is None:
                    self._send(400, {"error": "Invalid JSON"})
                    return
                try:
                    resp, status = check_access_fn(data)
                except Exception as e:
                    self._send(
                        500, {"access": False, "granted": False, "reason": str(e)}
                    )
                    return
                self._send(status, resp)
                return

            if path == "/api/doors/claim_open":
                # Door board polls for Command/HA remote-open pulse (api_key auth).
                if claim_open_fn is None:
                    self._send(503, {"pulse": False, "error": "claim_open unavailable"})
                    return
                data = self._read_json()
                if data is None:
                    self._send(400, {"pulse": False, "error": "Invalid JSON"})
                    return
                try:
                    resp, status = claim_open_fn(data or {})
                except Exception as e:
                    self._send(500, {"pulse": False, "error": str(e)})
                    return
                self._send(status, resp)
                return

            if path == "/api/doors/telemetry":
                # Door board contact / online (api_key auth; no Bearer).
                if door_telemetry_fn is None:
                    self._send(503, {"ok": False, "error": "telemetry unavailable"})
                    return
                data = self._read_json()
                if data is None:
                    self._send(400, {"ok": False, "error": "Invalid JSON"})
                    return
                try:
                    resp, status = door_telemetry_fn(data or {})
                except Exception as e:
                    self._send(500, {"ok": False, "error": str(e)})
                    return
                self._send(status, resp)
                return

            if path == "/api/local_access":
                # Door board reports REX / Motion after unlock (api_key auth).
                if local_access_fn is None:
                    self._send(503, {"ok": False, "error": "local_access unavailable"})
                    return
                data = self._read_json()
                if data is None:
                    self._send(400, {"ok": False, "error": "Invalid JSON"})
                    return
                try:
                    resp, status = local_access_fn(data or {})
                except Exception as e:
                    self._send(500, {"ok": False, "error": str(e)})
                    return
                self._send(status, resp)
                return

            if path == "/api/command/login":
                if command_auth is None:
                    self._send(503, {"error": "Command login unavailable"})
                    return
                data = self._read_json()
                if data is None:
                    self._send(400, {"error": "Invalid JSON"})
                    return
                grant = (data.get("grant") or data.get("assist_code") or "").strip()
                if grant:
                    resp, status = command_auth.login_with_cloud_grant(
                        grant,
                        client_ip=self._client_ip(),
                    )
                else:
                    resp, status = command_auth.login(
                        data.get("username") or "",
                        data.get("password") or "",
                        client_ip=self._client_ip(),
                    )
                self._send(status, resp)
                return

            if command_api is None:
                self._send(404, {"error": "Not found"})
                return

            if path == "/api/command/layouts/pages":
                if not self._require_right("command_edit"):
                    return
                data = self._read_json()
                if data is None:
                    self._send(400, {"error": "Invalid JSON"})
                    return
                resp, status = command_api.create_page(data or {})
                self._send(status, resp)
                return

            if path.startswith("/api/command/layouts/pages/") and path.endswith(
                "/background"
            ):
                if not self._require_right("command_edit"):
                    return
                mid = path[len("/api/command/layouts/pages/") : -len("/background")]
                page_id = unquote(mid)
                raw = self._read_body()
                from edge.layout_store import MAX_BACKGROUND_BYTES

                if len(raw) > MAX_BACKGROUND_BYTES:
                    self._send(400, {"error": "image too large (max 8 MB)"})
                    return
                resp, status = command_api.upload_background(page_id, raw)
                self._send(status, resp)
                return

            data = self._read_json()
            if data is None:
                self._send(400, {"error": "Invalid JSON"})
                return

            if path.startswith("/api/doors/") and path.endswith("/open"):
                auth = self._require_right("command_interact")
                if not auth:
                    return
                door_id = unquote(path[len("/api/doors/") : -len("/open")])
                body = dict(data or {})
                display = (
                    auth.get("name") or auth.get("username") or ""
                ).strip()
                if display and not body.get("user_hint"):
                    body["user_hint"] = display
                if auth.get("username"):
                    body["username"] = auth.get("username")
                # Always resolve from the live session — Assist tokens often omit uid.
                if command_api is not None:
                    body["user_id"] = command_api.resolve_actor_user_id(
                        user_id=auth.get("photo_user_id")
                        if auth.get("photo_user_id") is not None
                        else auth.get("user_id")
                        if auth.get("user_id") is not None
                        else body.get("user_id"),
                        username=auth.get("username") or body.get("username"),
                        display_name=display
                        or body.get("user_hint")
                        or auth.get("username"),
                    )
                    if body.get("user_id") is None and getattr(command_api, "data_dir", None):
                        try:
                            from edge.command_operator import operator_user_id

                            body["user_id"] = operator_user_id(command_api.data_dir)
                        except Exception:
                            pass
                    body["photo_user_id"] = body.get("user_id")
                elif auth.get("user_id") is not None:
                    body["user_id"] = auth.get("user_id")
                body["actor"] = "command"
                resp, status = command_api.door_open(door_id, body)
                self._send(status, resp)
                return

            if path.startswith("/api/doors/") and path.endswith("/control"):
                auth = self._require_right("command_interact")
                if not auth:
                    return
                door_id = unquote(path[len("/api/doors/") : -len("/control")])
                body = dict(data or {})
                display = (
                    auth.get("name") or auth.get("username") or ""
                ).strip()
                if display and not body.get("user_hint"):
                    body["user_hint"] = display
                if auth.get("user_id") is not None:
                    body["user_id"] = auth.get("user_id")
                resp, status = command_api.door_control(door_id, body)
                self._send(status, resp)
                return

            if path.startswith("/api/doors/") and path.endswith("/camera/snapshot"):
                auth = self._require_right("command_interact")
                if not auth:
                    return
                door_id = unquote(
                    path[len("/api/doors/") : -len("/camera/snapshot")]
                )
                resp, status = command_api.capture_camera_snapshot(
                    door_id,
                    user_id=auth.get("user_id"),
                    source="CAP Command",
                    kind="manual",
                    upload=True,
                )
                self._send(status, resp)
                return

            if path == "/api/cameras/synology/list":
                # CAP Board proxy uses edge_token (machine). No Command license gate —
                # camera bind is useful on Edge-tier sites too.
                auth = self._require_ha_auth(write=False)
                if not auth:
                    return
                from edge.camera import list_synology_cameras

                cfg = dict(data or {})
                cams, detail, attempts = list_synology_cameras(cfg, timeout=8.0)
                if detail != "ok":
                    self._send(
                        502,
                        {"error": detail, "cameras": [], "attempts": attempts},
                    )
                    return
                self._send(
                    200,
                    {"cameras": cams, "count": len(cams), "attempts": attempts},
                )
                return

            if path.startswith("/api/doors/") and path.endswith("/usercode_sync"):
                # Machine edge_token (cloud board proxy) or Command session.
                auth = self._require_ha_auth(write=True)
                if not auth:
                    return
                door_id = unquote(path[len("/api/doors/") : -len("/usercode_sync")])
                resp, status = command_api.door_usercode_sync(door_id)
                self._send(status, resp)
                return

            if path.startswith("/api/doors/") and path.endswith("/usercode_audit"):
                auth = self._require_ha_auth(write=True)
                if not auth:
                    return
                door_id = unquote(path[len("/api/doors/") : -len("/usercode_audit")])
                repair = bool((data or {}).get("repair"))
                resp, status = command_api.door_usercode_audit(
                    door_id, repair=repair
                )
                self._send(status, resp)
                return

            if path.startswith("/api/doors/") and path.endswith("/telemetry"):
                # Machine / edge_token (or session with interact)
                auth = self._resolve_auth()
                if not auth:
                    self._send(401, {"error": "Unauthorized"})
                    return
                door_id = unquote(path[len("/api/doors/") : -len("/telemetry")])
                resp, status = command_api.door_telemetry(door_id, data or {})
                self._send(status, resp)
                return

            self._send(404, {"error": "Not found"})

        def _sse_stream(self):
            if hub is None:
                self._send(503, {"error": "SSE unavailable"})
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            last_seq = 0
            try:
                hello = json.dumps({"type": "hello", "at": __import__("time").time()})
                self.wfile.write(f"data: {hello}\n\n".encode("utf-8"))
                self.wfile.flush()
                while True:
                    events = hub.wait_after(last_seq, timeout=20.0)
                    if not events:
                        self.wfile.write(b": keepalive\n\n")
                        self.wfile.flush()
                        continue
                    for evt in events:
                        last_seq = evt["seq"]
                        chunk = f"data: {json.dumps(evt)}\n\n".encode("utf-8")
                        self.wfile.write(chunk)
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                return

    httpd = ThreadingHTTPServer((host, port), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    log(f"[http] listening on http://{host}:{port}")
    log(f"[http] CAP Command UI at http://{host}:{port}/command/")
    return httpd
