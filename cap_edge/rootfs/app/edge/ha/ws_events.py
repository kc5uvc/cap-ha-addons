"""Durable Home Assistant WebSocket: auth + subscribe_events."""
from __future__ import annotations

import json
import ssl
import threading
import time
from typing import Any, Callable, Dict, Optional
from urllib.parse import urlparse

from edge.ha.config import HaConfig


def _ws_url(base_url: str) -> str:
    base = (base_url or "").rstrip("/")
    if base.startswith("https://"):
        return "wss://" + base[len("https://") :] + "/api/websocket"
    if base.startswith("http://"):
        return "ws://" + base[len("http://") :] + "/api/websocket"
    parsed = urlparse(base if "://" in base else f"http://{base}")
    scheme = "wss" if parsed.scheme == "https" else "ws"
    netloc = parsed.netloc or parsed.path
    return f"{scheme}://{netloc}/api/websocket"


def fetch_entity_registry(cfg: HaConfig, *, timeout: float = 12.0) -> list:
    """Full entity registry list (dicts with entity_id, device_id, platform, …)."""
    return _ws_command_result(
        cfg, "config/entity_registry/list", timeout=timeout
    )


def fetch_ha_users(cfg: HaConfig, *, timeout: float = 12.0) -> list:
    """
    HA People / auth users via config/auth/list (requires admin LLAT).
    Each item typically includes id, name, is_active, system_generated, …
    """
    return _ws_command_result(cfg, "config/auth/list", timeout=timeout)


def _ws_command_result(
    cfg: HaConfig, command_type: str, *, timeout: float = 12.0
) -> list:
    token = (cfg.token or "").strip()
    if not token or not (cfg.base_url or "").strip():
        return []
    try:
        from websocket import create_connection
    except ImportError:
        return []
    url = _ws_url(cfg.base_url)
    sslopt: Optional[Dict[str, Any]] = None
    if url.startswith("wss://") and not cfg.verify_tls:
        sslopt = {"cert_reqs": ssl.CERT_NONE, "check_hostname": False}
    ws = None
    try:
        ws = create_connection(url, timeout=timeout, sslopt=sslopt)
        hello = json.loads(ws.recv())
        if hello.get("type") != "auth_required":
            return []
        ws.send(json.dumps({"type": "auth", "access_token": token}))
        auth = json.loads(ws.recv())
        if auth.get("type") != "auth_ok":
            return []
        ws.send(json.dumps({"id": 1, "type": command_type}))
        deadline = time.monotonic() + float(timeout)
        while time.monotonic() < deadline:
            msg = json.loads(ws.recv())
            if msg.get("id") == 1 and msg.get("type") == "result" and msg.get("success"):
                result = msg.get("result") or []
                return result if isinstance(result, list) else []
        return []
    except Exception:
        return []
    finally:
        try:
            if ws is not None:
                ws.close()
        except Exception:
            pass


EventHandler = Callable[[str, Dict[str, Any]], None]


class HaEventSubscriber:
    """Reconnect loop: subscribe to HA events and invoke handler(event_type, data)."""

    def __init__(
        self,
        cfg_loader: Callable[[], HaConfig],
        on_event: EventHandler,
        *,
        event_types: Optional[list] = None,
        log: Optional[Callable[[str], None]] = None,
    ):
        self._cfg_loader = cfg_loader
        self._on_event = on_event
        self._event_types = event_types or [
            "zwave_js_notification",
            "state_changed",
        ]
        self._log = log or (lambda m: None)
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run, name="ha-ws-events", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        backoff = 2.0
        while not self._stop.is_set():
            try:
                cfg = self._cfg_loader()
                if not cfg or not cfg.ready_for_api():
                    self._stop.wait(10.0)
                    continue
                self._session(cfg)
                backoff = 2.0
            except Exception as exc:
                self._log(f"[ha-ws] session ended: {exc}")
                self._stop.wait(backoff)
                backoff = min(60.0, backoff * 1.5)

    def _session(self, cfg: HaConfig) -> None:
        try:
            from websocket import WebSocketTimeoutException, create_connection
        except ImportError as exc:
            raise RuntimeError("websocket-client not installed") from exc

        url = _ws_url(cfg.base_url)
        sslopt: Optional[Dict[str, Any]] = None
        if url.startswith("wss://") and not cfg.verify_tls:
            sslopt = {"cert_reqs": ssl.CERT_NONE, "check_hostname": False}
        ws = create_connection(url, timeout=30, sslopt=sslopt)
        try:
            hello = json.loads(ws.recv())
            if hello.get("type") != "auth_required":
                raise RuntimeError("unexpected hello")
            ws.send(
                json.dumps(
                    {"type": "auth", "access_token": (cfg.token or "").strip()}
                )
            )
            auth = json.loads(ws.recv())
            if auth.get("type") != "auth_ok":
                raise RuntimeError("HA WS auth failed")
            msg_id = 1
            for et in self._event_types:
                msg_id += 1
                ws.send(
                    json.dumps(
                        {
                            "id": msg_id,
                            "type": "subscribe_events",
                            "event_type": et,
                        }
                    )
                )
                # Drain result ack (best-effort)
                ws.settimeout(5)
                try:
                    ack = json.loads(ws.recv())
                    if not ack.get("success", True) and ack.get("type") == "result":
                        self._log(f"[ha-ws] subscribe {et} failed: {ack}")
                except Exception:
                    pass
            self._log("[ha-ws] subscribed to HA events")
            ws.settimeout(30)
            while not self._stop.is_set():
                try:
                    raw = ws.recv()
                except WebSocketTimeoutException:
                    # Keepalive ping
                    try:
                        msg_id += 1
                        ws.send(json.dumps({"id": msg_id, "type": "ping"}))
                    except Exception:
                        break
                    continue
                if not raw:
                    break
                try:
                    msg = json.loads(raw)
                except Exception:
                    continue
                if msg.get("type") == "event":
                    event = msg.get("event") or {}
                    et = str(event.get("event_type") or "")
                    data = event.get("data") or {}
                    if isinstance(data, dict) and et:
                        try:
                            self._on_event(et, data)
                        except Exception as exc:
                            self._log(f"[ha-ws] handler error: {exc}")
                elif msg.get("type") == "pong":
                    continue
        finally:
            try:
                ws.close()
            except Exception:
                pass
