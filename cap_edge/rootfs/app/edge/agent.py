#!/usr/bin/env python3
"""
CAP Edge agent — phone-home, replica sync, local check_access, Command-floor APIs.

Python 3.8+. Stdlib HTTP server + sqlite3. Needs repo-root modules on PYTHONPATH
(access_evaluate, credential_crypto) when evaluating — run from repo or set PYTHONPATH.
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import ssl
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from edge.command_api import CommandApi, EventHub  # noqa: E402
from edge.command_auth import CommandAuth, expand_command_rights  # noqa: E402
from edge.contact_security import (  # noqa: E402
    alert_event,
    stuck_open_seconds_for_door,
)
from edge.evaluate import (  # noqa: E402
    check_access_local,
    claim_open_local,
    door_telemetry_local,
    local_access_local,
)
from edge.event_uplink import EventQueue, flush_events  # noqa: E402
from edge.ha.api import HaApi  # noqa: E402
from edge.ha.notify import HaNotifier  # noqa: E402
from edge.layout_store import LayoutStore  # noqa: E402
from edge.recent_events import RecentEventsStore  # noqa: E402
from edge.replica_store import apply_replica, connect as replica_connect  # noqa: E402
from edge.runtime_store import RuntimeStore  # noqa: E402
from edge.server import start_server  # noqa: E402
from edge.update import run_update  # noqa: E402

try:
    from edge.host_info import collect_host_info  # noqa: E402
except ImportError:  # pragma: no cover — older partial packages

    def collect_host_info(data_dir=None):  # type: ignore
        return {}


try:
    from edge.user_photos import fetch_one as fetch_user_photo  # noqa: E402
    from edge.user_photos import sync_from_replica  # noqa: E402
except ImportError:  # pragma: no cover — older partial packages

    def fetch_user_photo(*args, **kwargs):  # type: ignore
        return False

    def sync_from_replica(*args, **kwargs):  # type: ignore
        return 0


DEFAULT_API_BASE = "https://api.cloudaccesspro.net"
DEFAULT_PORT = 8080


def read_agent_version() -> str:
    env_ver = (os.environ.get("AGENT_VERSION") or "").strip()
    if env_ver:
        return env_ver
    ver_path = HERE / "VERSION"
    try:
        raw = ver_path.read_text(encoding="utf-8").strip()
        if raw:
            return raw
    except OSError:
        pass
    return "0.0.0-dev"


def _load_dotenv(path: Path) -> None:
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = val


def _read_machine_id() -> Optional[str]:
    for p in ("/etc/machine-id", "/var/lib/dbus/machine-id"):
        try:
            raw = Path(p).read_text(encoding="utf-8").strip()
            if raw:
                return raw[:128]
        except OSError:
            continue
    return None


def _iface_ipv4(iface: str) -> Optional[str]:
    try:
        import fcntl  # type: ignore
        import struct
    except ImportError:
        return None
    sock = None
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        packed = struct.pack("256s", iface[:15].encode("utf-8"))
        info = fcntl.ioctl(sock.fileno(), 0x8915, packed)
        return socket.inet_ntoa(info[20:24])
    except OSError:
        return None
    finally:
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass


def _is_ha_docker_ipv4(ip: str) -> bool:
    """True for HA Supervisor add-on / Docker bridge addresses (not browser-reachable)."""
    parts = (ip or "").strip().split(".")
    if len(parts) != 4:
        return False
    try:
        a, b = int(parts[0]), int(parts[1])
    except ValueError:
        return False
    # Default Docker bridge + HAOS hassio network (172.30.32.0/23).
    if a == 172 and b == 17:
        return True
    if a == 172 and b == 30:
        return True
    return False


def _ipv4_host_from_cidr(raw: Any) -> Optional[str]:
    if raw is None:
        return None
    if isinstance(raw, (list, tuple)):
        for item in raw:
            got = _ipv4_host_from_cidr(item)
            if got:
                return got
        return None
    text = str(raw).strip()
    if not text:
        return None
    host = text.split("/", 1)[0].strip()
    if not host or host.startswith("127.") or host.startswith("169.254."):
        return None
    if _is_ha_docker_ipv4(host):
        return None
    parts = host.split(".")
    if len(parts) != 4:
        return None
    try:
        if not all(0 <= int(p) <= 255 for p in parts):
            return None
    except ValueError:
        return None
    return host


def _supervisor_host_ipv4() -> Optional[str]:
    """
    When running as an HAOS add-on, ask Supervisor for the host LAN IP.
    Container eth0 is 172.30.x — browsers on the LAN cannot open that.
    Requires hassio_api: true (SUPERVISOR_TOKEN).
    """
    token = (os.environ.get("SUPERVISOR_TOKEN") or "").strip()
    if not token:
        return None

    def pick_from_iface(iface: Any) -> Optional[str]:
        if not isinstance(iface, dict):
            return None
        ipv4 = iface.get("ipv4")
        if not isinstance(ipv4, dict):
            return None
        # Newer Supervisor: address=[CIDR,…]; older: ip_address=str
        for key in ("address", "ip_address", "addresses"):
            got = _ipv4_host_from_cidr(ipv4.get(key))
            if got:
                return got
        return None

    def pick_from_payload(payload: Any) -> Optional[str]:
        if not isinstance(payload, dict):
            return None
        data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
        if not isinstance(data, dict):
            return None
        # Single-interface endpoint
        if "ipv4" in data and "interfaces" not in data:
            return pick_from_iface(data)
        ifaces = data.get("interfaces")
        if not isinstance(ifaces, list):
            return None
        for iface in ifaces:
            if isinstance(iface, dict) and iface.get("primary") and iface.get(
                "connected", True
            ):
                ip = pick_from_iface(iface)
                if ip:
                    return ip
        for iface in ifaces:
            if not isinstance(iface, dict):
                continue
            if iface.get("enabled") is False or iface.get("connected") is False:
                continue
            ip = pick_from_iface(iface)
            if ip:
                return ip
        return None

    headers = {"Authorization": f"Bearer {token}"}
    for path in (
        "http://supervisor/network/info",
        "http://supervisor/network/interface/default/info",
    ):
        try:
            req = urllib.request.Request(path, headers=headers, method="GET")
            with urllib.request.urlopen(req, timeout=2.5) as resp:
                payload = json.loads(resp.read().decode("utf-8", errors="replace"))
            ip = pick_from_payload(payload)
            if ip:
                return ip
        except Exception as e:
            print(f"[edge] supervisor {path} failed: {e}", file=sys.stderr)
            continue
    return None


def _primary_ipv4(preferred_iface: Optional[str] = None) -> Optional[str]:
    candidates = []
    if preferred_iface:
        candidates.append(preferred_iface)
    candidates.extend(["wlan0", "eth0", "en0"])
    seen = set()
    for iface in candidates:
        if iface in seen:
            continue
        seen.add(iface)
        ip = _iface_ipv4(iface)
        if ip and not ip.startswith("127.") and not _is_ha_docker_ipv4(ip):
            return ip
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.connect(("8.8.8.8", 80))
        ip = sock.getsockname()[0]
        sock.close()
        if ip and not ip.startswith("127.") and not _is_ha_docker_ipv4(ip):
            return ip
    except OSError:
        pass
    return None


def _mac_hardware_id() -> Optional[str]:
    for iface in ("wlan0", "eth0", "en0"):
        path = Path(f"/sys/class/net/{iface}/address")
        try:
            mac = path.read_text(encoding="utf-8").strip().lower()
            if mac and mac != "00:00:00:00:00:00":
                return f"mac-{mac.replace(':', '')}"
        except OSError:
            continue
    return None


def resolve_data_dir() -> Path:
    """Persist Edge state under EDGE_DATA_DIR when set (HAOS add-on /data)."""
    raw = (os.environ.get("EDGE_DATA_DIR") or "").strip()
    if raw:
        return Path(raw)
    return HERE / "data"


from edge.wipe import (  # noqa: E402
    WIPE_ACK_FLAG,
    apply_edge_local_wipe,
    consume_wipe_ack_flag,
    edge_wipe_ack_path,
)


def resolve_hardware_id(explicit: Optional[str], data_dir: Optional[Path] = None) -> str:
    if explicit:
        return explicit.strip()[:128]
    # Prefer a stable id file in the data dir (Supervisor /data survives rebuilds).
    if data_dir is not None:
        hid_path = Path(data_dir) / "hardware_id"
        try:
            if hid_path.is_file():
                stored = hid_path.read_text(encoding="utf-8").strip()
                if stored:
                    return stored[:128]
        except OSError:
            pass
    mid = _read_machine_id()
    if mid:
        hid = f"machine-{mid}"
    else:
        mac = _mac_hardware_id()
        if mac:
            hid = mac
        else:
            host = socket.gethostname() or "unknown-host"
            hid = f"host-{host}"[:128]
    if data_dir is not None:
        try:
            Path(data_dir).mkdir(parents=True, exist_ok=True)
            hid_path = Path(data_dir) / "hardware_id"
            if not hid_path.is_file():
                hid_path.write_text(hid, encoding="utf-8")
        except OSError:
            pass
    return hid


def reported_base_url(port: int, iface: Optional[str]) -> Optional[str]:
    """
    LAN URL browsers can reach for Command / pairing.
    Order: EDGE_REPORTED_BASE_URL override → Supervisor host IP (HAOS) →
    host NIC / route IP (Pi). Never publish HA Docker 172.30.x addresses.
    """
    override = (os.environ.get("EDGE_REPORTED_BASE_URL") or "").strip().rstrip("/")
    if override:
        if not override.startswith("http://") and not override.startswith("https://"):
            override = "http://" + override
        return override
    host_override = (os.environ.get("EDGE_REPORTED_HOST") or "").strip()
    if host_override:
        host_override = host_override.replace("http://", "").replace("https://", "")
        host_override = host_override.split("/")[0].strip()
        if host_override:
            if ":" in host_override and not host_override.startswith("["):
                # Already has port
                return f"http://{host_override}"
            return f"http://{host_override}:{int(port)}"
    ip = _supervisor_host_ipv4() or _primary_ipv4(iface)
    if not ip:
        return None
    return f"http://{ip}:{int(port)}"


class State:
    def __init__(self, data_dir: Path):
        self.data_dir = data_dir
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.path = data_dir / "state.json"
        self.db_path = data_dir / "replica.sqlite"
        self.runtime_path = data_dir / "runtime.sqlite"
        self.pepper_path = data_dir / "credential_pepper"
        self.events_path = data_dir / "event_queue.jsonl"
        self.layout_path = data_dir / "command_layouts.json"
        self.layout_legacy_path = data_dir / "command_layout.json"
        self.maps_dir = data_dir / "layouts" / "maps"
        self.recent_path = data_dir / "command_recent.json"
        self._data = {}
        if self.path.is_file():
            try:
                self._data = json.loads(self.path.read_text(encoding="utf-8"))
            except Exception:
                self._data = {}
        self.conn, schema_upgraded = replica_connect(self.db_path)
        # Schema bumps wipe tables — force a replica pull on next phone-home
        try:
            n_doors = self.conn.execute("SELECT COUNT(*) AS c FROM doors").fetchone()["c"]
            n_users = self.conn.execute("SELECT COUNT(*) AS c FROM users").fetchone()["c"]
            if (
                schema_upgraded
                or int(n_doors or 0) == 0
                or int(n_users or 0) == 0
            ) and self.get("applied_replica_revision") is not None:
                self.set("applied_replica_revision", -1)
                print(
                    "[replica] forcing re-pull "
                    f"(schema_upgraded={schema_upgraded} doors={n_doors} users={n_users})"
                )
        except Exception:
            pass
        self.runtime = RuntimeStore(self.runtime_path)
        self.events = EventQueue(self.events_path)
        self.layout = LayoutStore(
            self.layout_path,
            maps_dir=self.maps_dir,
            legacy_path=self.layout_legacy_path,
        )
        self.recent = RecentEventsStore(
            self.recent_path,
            event_stills_dir=self.data_dir / "camera_snapshots" / "events",
        )
        self.hub = EventHub()
        try:
            self.runtime.seed_from_replica(self.conn)
        except Exception:
            pass

    def save(self) -> None:
        self.path.write_text(json.dumps(self._data, indent=2), encoding="utf-8")
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    def get(self, key, default=None):
        return self._data.get(key, default)

    def set(self, key, value) -> None:
        self._data[key] = value
        self.save()

    def clear_edge_token(self, reason: str = "") -> None:
        """Drop machine bearer so next phone_home remints and delivers a fresh token."""
        if not self._data.get("edge_token"):
            return
        self._data.pop("edge_token", None)
        self.save()
        suffix = f" ({reason})" if reason else ""
        print(f"[auth] edge_token cleared{suffix}")

    def pepper_bytes(self) -> Optional[bytes]:
        if self.pepper_path.is_file():
            raw = self.pepper_path.read_text(encoding="utf-8").strip()
            if raw:
                return raw.encode("utf-8")
        return None

    def store_pepper(self, pepper: str) -> None:
        if not pepper:
            return
        self.pepper_path.write_text(pepper.strip(), encoding="utf-8")
        try:
            os.chmod(self.pepper_path, 0o600)
        except OSError:
            pass


def http_json(
    url: str,
    method: str = "GET",
    body: Optional[dict] = None,
    headers: Optional[dict] = None,
    ssl_context=None,
    timeout: int = 30,
) -> dict:
    data = None
    hdrs = {
        "Accept": "application/json",
        "User-Agent": f"CloudAccessPro-Edge/{read_agent_version()}",
    }
    if headers:
        hdrs.update(headers)
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    with urllib.request.urlopen(req, timeout=timeout, context=ssl_context) as resp:
        return json.loads(resp.read().decode("utf-8"))


def pull_replica(api_base: str, token: str, state: State, ssl_context) -> None:
    url = api_base.rstrip("/") + "/api/edge/replica"
    payload = http_json(
        url,
        headers={"Authorization": f"Bearer {token}"},
        ssl_context=ssl_context,
    )
    if payload.get("credential_pepper"):
        state.store_pepper(payload["credential_pepper"])
    apply_replica(state.conn, payload)
    if payload.get("site_id") is not None:
        state.set("site_id", payload.get("site_id"))
    if payload.get("customer_id") is not None:
        state.set("customer_id", payload.get("customer_id"))
    n = state.runtime.seed_from_replica(state.conn)
    rev = payload.get("revision")
    if rev is not None:
        state.set("applied_replica_revision", int(rev))
    print(
        f"[replica] applied revision={rev} doors={len(payload.get('doors') or [])} "
        f"users={len(payload.get('users') or [])} "
        f"credentials={len(payload.get('credentials') or [])} runtime={n}"
    )
    # Never block phone-home / check_access on photo downloads.
    def _bg_photos():
        try:
            n_photos = sync_from_replica(
                state.conn,
                data_dir=state.data_dir,
                api_base=api_base,
                token=token,
                ssl_context=ssl_context,
            )
            if n_photos:
                print(f"[photos] synced {n_photos} user photo(s)")
        except Exception as e:
            print(f"[photos] sync failed: {e}", file=sys.stderr)

    threading.Thread(target=_bg_photos, daemon=True).start()

    def _bg_usercodes():
        try:
            run_usercode_reconcile(state)
        except Exception as e:
            print(f"[usercode] sync failed: {e}", file=sys.stderr)

    threading.Thread(target=_bg_usercodes, daemon=True).start()


def drain_edge_jobs(api_base: str, token: str, ssl_context, state=None) -> int:
    """Claim and run outbound cloud jobs (e.g. Synology List cameras)."""
    base = api_base.rstrip("/")
    try:
        payload = http_json(
            base + "/api/edge/jobs",
            headers={"Authorization": f"Bearer {token}"},
            ssl_context=ssl_context,
            timeout=20,
        )
    except Exception as e:
        print(f"[jobs] claim failed: {e}", file=sys.stderr)
        return 0
    jobs = payload.get("jobs") if isinstance(payload, dict) else None
    if not isinstance(jobs, list) or not jobs:
        return 0
    done = 0
    for job in jobs:
        if not isinstance(job, dict):
            continue
        jid = job.get("job_id")
        jtype = (job.get("job_type") or "").strip()
        req = job.get("request") if isinstance(job.get("request"), dict) else {}
        ok = False
        result = None
        err = None
        try:
            if jtype == "synology_list":
                from edge.camera import list_synology_cameras

                cfg = {
                    "host": (req.get("host") or "").strip(),
                    "username": (req.get("username") or "").strip(),
                    "password": req.get("password") or "",
                    "verify_tls": bool(req.get("verify_tls", True)),
                    "try_loopback": False,
                }
                cams, detail, attempts = list_synology_cameras(cfg, timeout=15.0)
                from edge.camera import drain_synology_alerts

                syn_alerts = drain_synology_alerts()
                if detail == "ok":
                    ok = True
                    result = {
                        "cameras": cams,
                        "count": len(cams),
                        "detail": detail,
                        "attempts": attempts,
                    }
                else:
                    err = detail or "list_failed"
                    result = {
                        "cameras": [],
                        "count": 0,
                        "detail": detail,
                        "attempts": attempts,
                        "error": err,
                    }
                if syn_alerts:
                    result["synology_alerts"] = syn_alerts
                    # Prefer max latency from alerts for Cloud threshold checks.
                    try:
                        result["ss_latency_ms"] = max(
                            int(a.get("ms") or 0) for a in syn_alerts
                        )
                    except Exception:
                        pass
            elif jtype == "ha_camera_list":
                # List camera.* entities from the site HA bridge (LAN).
                if state is None:
                    err = "no_state"
                else:
                    try:
                        from edge.ha.client import HaClient
                        from edge.ha.config import load_ha_config
                    except Exception as e:
                        err = f"ha_import:{e}"[:160]
                        HaClient = None  # type: ignore
                        load_ha_config = None  # type: ignore
                    if not err:
                        ha_cfg = load_ha_config(state.data_dir)
                        if not ha_cfg.ready_for_api():
                            err = "ha_not_ready"
                        else:
                            client = HaClient(ha_cfg, timeout=12.0)
                            raw_cams, status = client.list_camera_entities()
                            if not (200 <= int(status or 0) < 300):
                                err = f"ha_states_{status}"
                            else:
                                cams = []
                                for c in raw_cams or []:
                                    if not isinstance(c, dict):
                                        continue
                                    eid = str(c.get("entity_id") or "").strip()
                                    if not eid.startswith("camera."):
                                        continue
                                    name = str(c.get("name") or eid).strip() or eid
                                    cams.append(
                                        {
                                            "camera_id": eid,
                                            "entity_id": eid,
                                            "name": name[:128],
                                        }
                                    )
                                ok = True
                                result = {
                                    "cameras": cams,
                                    "count": len(cams),
                                    "detail": "ok",
                                }
            elif jtype == "camera_snapshot":
                door_id = str(req.get("door_id") or "").strip()
                if not door_id:
                    err = "missing_door_id"
                else:
                    from edge.camera import (
                        camera_config_from_door_row,
                        grab_snapshot,
                    )

                    # Prefer config embedded by CAP (avoids replica race on newly
                    # bound door cameras). Fall back to local replica row.
                    provider = (req.get("camera_provider") or "").strip().lower() or None
                    cfg = req.get("camera_config")
                    if not isinstance(cfg, dict):
                        cfg = None
                    if not provider or cfg is None:
                        if state is None:
                            err = "no_state"
                            provider, cfg = None, None
                        else:
                            try:
                                row = state.conn.execute(
                                    """
                                    SELECT door_id, name, camera_provider,
                                           camera_config_json
                                    FROM doors WHERE door_id = ?
                                    """,
                                    (door_id,),
                                ).fetchone()
                            except Exception:
                                row = state.conn.execute(
                                    """
                                    SELECT door_id, camera_provider,
                                           camera_config_json
                                    FROM doors WHERE door_id = ?
                                    """,
                                    (door_id,),
                                ).fetchone()
                            if not row:
                                err = "door_not_found"
                                provider, cfg = None, None
                            else:
                                provider, cfg = camera_config_from_door_row(row)
                    if not err and not provider:
                        err = "no_camera"
                    elif not err:
                        jpeg, detail = grab_snapshot(
                            provider,
                            cfg or {},
                            data_dir=(state.data_dir if state is not None else None),
                            timeout=15.0,
                        )
                        from edge.camera import drain_synology_alerts

                        syn_alerts = drain_synology_alerts()
                        if not jpeg:
                            err = detail or "snapshot_failed"
                            result = {
                                "detail": detail,
                                "door_id": door_id,
                                "error": err,
                            }
                            if syn_alerts:
                                result["synology_alerts"] = syn_alerts
                        else:
                            # Warm Edge Command hot-cache. Cloud Admin / Cloud
                            # Command refresh jobs used to upload only — so
                            # hosted thumbs looked fine while Edge Command kept
                            # serving overnight local JPEGs.
                            if state is not None:
                                try:
                                    snap_path = (
                                        Path(state.data_dir)
                                        / "camera_snapshots"
                                        / f"{door_id}.jpg"
                                    )
                                    snap_path.parent.mkdir(
                                        parents=True, exist_ok=True
                                    )
                                    snap_path.write_bytes(jpeg)
                                    at = time.time()
                                    state.hub.publish(
                                        "door.camera",
                                        {
                                            "door_id": door_id,
                                            "snapshot_url": (
                                                f"/api/doors/{door_id}/"
                                                f"camera/snapshot?t={int(at)}"
                                            ),
                                            "kind": "snapshot",
                                            "source": "edge_job",
                                        },
                                    )
                                except Exception as cache_err:
                                    print(
                                        f"[jobs] local still cache failed "
                                        f"door={door_id}: {cache_err}",
                                        file=sys.stderr,
                                    )
                            # Upload still to CAP (same path as Command).
                            import urllib.request

                            up_url = (
                                f"{base}/api/board/doors/"
                                f"{door_id}/camera/snapshot"
                            )
                            headers = {
                                "Authorization": f"Bearer {token}",
                                "Content-Type": "image/jpeg",
                                "X-CAP-Source": "edge_job",
                                "X-CAP-Kind": "snapshot",
                                "User-Agent": (
                                    f"CloudAccessPro-Edge/{read_agent_version()}"
                                ),
                            }
                            up_req = urllib.request.Request(
                                up_url,
                                data=jpeg,
                                headers=headers,
                                method="POST",
                            )
                            with urllib.request.urlopen(
                                up_req, timeout=25, context=ssl_context
                            ) as resp:
                                resp.read()
                            ok = True
                            result = {
                                "uploaded": True,
                                "detail": detail or "ok",
                                "door_id": door_id,
                                "local_cached": True,
                            }
                            if syn_alerts:
                                result["synology_alerts"] = syn_alerts
                                try:
                                    result["ss_latency_ms"] = max(
                                        int(a.get("ms") or 0) for a in syn_alerts
                                    )
                                except Exception:
                                    pass
                            # Parse ;ms= from grab_snapshot detail when present.
                            if result.get("ss_latency_ms") is None and detail:
                                try:
                                    for part in str(detail).split(";"):
                                        part = part.strip()
                                        if part.startswith("ms="):
                                            result["ss_latency_ms"] = int(part[3:])
                                            break
                                except Exception:
                                    pass
            else:
                err = f"unknown_job_type:{jtype}"
        except Exception as e:
            err = str(e)[:400]
            print(f"[jobs] job {jid} failed: {e}", file=sys.stderr)
        try:
            http_json(
                f"{base}/api/edge/jobs/{int(jid)}/result",
                method="POST",
                body={"ok": ok, "result": result, "error": err},
                headers={"Authorization": f"Bearer {token}"},
                ssl_context=ssl_context,
                timeout=20,
            )
            done += 1
            print(f"[jobs] job {jid} ({jtype}) {'ok' if ok else 'fail'}")
        except Exception as e:
            print(f"[jobs] result post failed for {jid}: {e}", file=sys.stderr)
    return done


def run_usercode_reconcile(state: State) -> None:
    pepper = state.pepper_bytes()
    if not pepper:
        return
    try:
        from edge.ha.usercode_sync import reconcile_all_lock_usercodes
    except Exception as e:
        print(f"[usercode] import failed: {e}", file=sys.stderr)
        return
    results = reconcile_all_lock_usercodes(
        state.conn,
        state.data_dir,
        pepper,
        deny_all_fn=state.runtime.is_deny_all,
    )
    for r in results or []:
        door_id = r.get("door_id")
        if not door_id:
            continue
        sets = int(r.get("set") or 0)
        cleared = int(r.get("cleared") or 0)
        errors = int(r.get("errors") or 0)
        if sets or cleared or errors:
            print(
                f"[usercode] door={door_id} set={sets} cleared={cleared} "
                f"unchanged={r.get('unchanged', 0)} errors={errors}"
            )


def main() -> int:
    _load_dotenv(HERE / ".env")

    parser = argparse.ArgumentParser(description="CAP Edge agent")
    parser.add_argument("--api-base", default=os.environ.get("CAP_API_BASE", DEFAULT_API_BASE))
    parser.add_argument("--hardware-id", default=os.environ.get("HARDWARE_ID") or None)
    parser.add_argument("--port", type=int, default=int(os.environ.get("EDGE_LISTEN_PORT", DEFAULT_PORT)))
    parser.add_argument("--iface", default=os.environ.get("EDGE_IFACE") or None)
    parser.add_argument("--agent-version", default=None)
    parser.add_argument("--host", default=os.environ.get("EDGE_LISTEN_HOST", "0.0.0.0"))
    parser.add_argument("--once", action="store_true")
    parser.add_argument(
        "--insecure",
        action="store_true",
        default=os.environ.get("CAP_INSECURE", "").strip() in ("1", "true", "yes"),
    )
    parser.add_argument(
        "--no-auto-update",
        action="store_true",
        default=os.environ.get("CAP_EDGE_NO_AUTO_UPDATE", "").strip()
        in ("1", "true", "yes"),
        help="Do not download/apply agent packages offered by CAP",
    )
    args = parser.parse_args()
    if not args.agent_version:
        args.agent_version = read_agent_version()

    data_dir = resolve_data_dir()
    hardware_id = resolve_hardware_id(args.hardware_id, data_dir=data_dir)
    ssl_context = ssl._create_unverified_context() if args.insecure else None
    state = State(data_dir)

    def require_token(auth_header: Optional[str]) -> bool:
        token = state.get("edge_token")
        if not token:
            return False
        if not auth_header or not auth_header.startswith("Bearer "):
            return False
        return auth_header[7:].strip() == token

    def resolve_auth(auth_header: Optional[str]):
        if not auth_header or not auth_header.startswith("Bearer "):
            return None
        raw = auth_header[7:].strip()
        if not raw:
            return None
        edge_tok = state.get("edge_token")
        if edge_tok and raw == edge_tok:
            return {
                "kind": "machine",
                "rights": expand_command_rights({}, is_super_admin=True),
                "username": "edge",
                "user_id": None,
                "actor": "edge",
            }
        session = command_auth.verify_session(raw)
        if not session:
            return None
        return {
            "kind": "session",
            "rights": session.get("rights") or {},
            "username": session.get("username"),
            "user_id": session.get("user_id"),
            "photo_user_id": session.get("photo_user_id") or session.get("user_id"),
            "name": session.get("name") or session.get("username"),
            "actor": session.get("name")
            or session.get("username")
            or "command",
        }

    ha_notifier = HaNotifier(state.data_dir, log=print)

    def enqueue_access_event(evt: dict) -> str:
        eid = state.events.enqueue(evt)
        try:
            ha_notifier.emit(evt)
        except Exception:
            pass
        return eid

    def _door_meta(door_id: str) -> dict:
        try:
            row = state.conn.execute(
                """
                SELECT door_id, name, site_id, customer_id
                FROM doors WHERE door_id = ?
                """,
                (str(door_id),),
            ).fetchone()
        except Exception:
            row = None
        if not row:
            return {"door_id": str(door_id), "name": str(door_id)}
        return dict(row)

    def emit_contact_security_alerts(stubs: list) -> None:
        for stub in stubs or []:
            kind = stub.get("kind")
            door_id = stub.get("door_id")
            if not kind or not door_id:
                continue
            meta = _door_meta(door_id)
            reason = (
                "Door forced open — no unlock / REX / remote open"
                if kind == "door_forced"
                else "Door stuck open — did not close in time"
            )
            evt = alert_event(
                door_id,
                kind=kind,
                reason=reason,
                door_name=meta.get("name"),
                customer_id=meta.get("customer_id"),
                site_id=meta.get("site_id"),
            )
            try:
                enqueue_access_event(evt)
            except Exception:
                pass
            try:
                command.record_access_for_command(evt)
            except Exception:
                pass
            try:
                st = state.runtime.get_status(str(door_id))
                if st:
                    state.hub.publish(
                        "door.status", {"door_id": str(door_id), "status": st}
                    )
                    ha_notifier.emit_door_status(str(door_id), st, door_name=meta.get("name"))
            except Exception:
                pass
            print(f"[contact] {kind} door={door_id}", flush=True)

    def run_contact_security(
        door_id: str, *, contact_changed: bool = False
    ) -> None:
        stuck = stuck_open_seconds_for_door(state.conn, door_id)
        stubs = state.runtime.evaluate_contact_alerts(
            door_id,
            stuck_open_seconds=stuck,
            contact_changed=contact_changed,
        )
        emit_contact_security_alerts(stubs)

    def poll_all_contact_security() -> None:
        try:
            rows = state.conn.execute(
                "SELECT door_id, stuck_open_seconds FROM doors"
            ).fetchall()
        except Exception:
            return
        by_door = {}
        for r in rows:
            did = str(r["door_id"])
            try:
                by_door[did] = int(r["stuck_open_seconds"] or 60)
            except (TypeError, ValueError, KeyError):
                by_door[did] = 60
        stubs = state.runtime.poll_contact_alerts(by_door)
        emit_contact_security_alerts(stubs)

    ha_api = HaApi(
        data_dir=state.data_dir,
        command_api=None,  # set after CommandApi constructed
        agent_version=args.agent_version,
        get_meta=state.get,
        notifier=ha_notifier,
    )

    def get_site_id():
        sid = state.get("site_id")
        if sid is not None:
            try:
                return int(sid)
            except (TypeError, ValueError):
                pass
        try:
            row = state.conn.execute(
                "SELECT site_id FROM sites LIMIT 1"
            ).fetchone()
            return int(row["site_id"]) if row else None
        except Exception:
            return None

    def redeem_cloud_grant(grant: str) -> dict:
        token = state.get("edge_token")
        if not token:
            raise RuntimeError("Edge is not authenticated to CAP yet")
        try:
            return http_json(
                args.api_base.rstrip("/") + "/api/edge/command_grant/redeem",
                method="POST",
                body={"grant": grant},
                headers={"Authorization": f"Bearer {token}"},
                ssl_context=ssl_context,
                timeout=20,
            )
        except urllib.error.HTTPError as e:
            err = e.read().decode("utf-8", errors="replace")
            try:
                data = json.loads(err)
                msg = data.get("error") or err
            except Exception:
                msg = err or f"HTTP {e.code}"
            raise RuntimeError(msg) from e

    def fetch_session_photo(uid: int) -> None:
        token = state.get("edge_token")
        if not token:
            return
        fetch_user_photo(
            data_dir=state.data_dir,
            api_base=args.api_base,
            token=token,
            user_id=int(uid),
            ssl_context=ssl_context,
        )

    command_auth = CommandAuth(
        replica_conn=state.conn,
        data_dir=state.data_dir,
        get_site_id=get_site_id,
        redeem_cloud_grant=redeem_cloud_grant,
        fetch_photo_fn=fetch_session_photo,
        get_meta=state.get,
    )

    command = CommandApi(
        replica_conn=state.conn,
        runtime=state.runtime,
        hub=state.hub,
        event_enqueue=enqueue_access_event,
        get_meta=state.get,
        agent_version=args.agent_version,
        layout=state.layout,
        recent=state.recent,
        data_dir=state.data_dir,
        fetch_photo_fn=fetch_session_photo,
    )
    command.api_base = args.api_base
    command.ssl_insecure = bool(getattr(args, "insecure", False))
    ha_api.command = command

    # Z-Wave battery / jam / keypad notifications (HA WebSocket + REST poll).
    lock_telemetry = None
    try:
        from edge.ha.lock_telemetry import LockTelemetryService
        from edge.ha.ws_events import HaEventSubscriber

        lock_telemetry = LockTelemetryService(
            data_dir=state.data_dir,
            replica_conn=state.conn,
            runtime=state.runtime,
            hub=state.hub,
            event_enqueue=enqueue_access_event,
            record_access=command.record_access_for_command,
            get_meta=state.get,
            log=lambda m: print(m, flush=True),
        )

        def _on_lock_online_usercode(door_id: str) -> None:
            """When a Z-Wave lock returns Alive, retry queued PIN sync."""
            try:
                deny = bool(state.runtime.is_deny_all(door_id))
            except Exception:
                deny = False
            try:
                command._queue_lock_usercode_reconcile(door_id, deny_all=deny)
                print(
                    f"[usercode] queued retry after ha_lock_online door={door_id}",
                    flush=True,
                )
            except Exception as exc:
                print(
                    f"[usercode] online retry failed door={door_id}: {exc}",
                    file=sys.stderr,
                )

        lock_telemetry.on_lock_online = _on_lock_online_usercode

        def _urgent_lock_flush():
            token = state.get("edge_token")

            def _run():
                try:
                    if not token:
                        return
                    n = flush_events(
                        state.events,
                        args.api_base,
                        token,
                        ssl_context=ssl_context,
                    )
                    if n:
                        print(f"[events] urgent uplink {n} (lock)", flush=True)
                except Exception as e:
                    print(
                        f"[events] urgent lock uplink failed: {e}",
                        file=sys.stderr,
                    )

            threading.Thread(target=_run, daemon=True).start()

        lock_telemetry.urgent_flush = _urgent_lock_flush

        def _on_ha_event(et: str, data: dict):
            try:
                lock_telemetry.handle_ha_event(et, data)
            except Exception as exc:
                print(f"[lock-telemetry] event error: {exc}", file=sys.stderr)

        def _ha_cfg_loader():
            from edge.ha.config import load_ha_config

            return load_ha_config(state.data_dir)

        ha_events = HaEventSubscriber(
            _ha_cfg_loader, _on_ha_event, log=lambda m: print(m, flush=True)
        )
        ha_events.start()

        def _lock_telemetry_poll_loop():
            while True:
                try:
                    lock_telemetry.poll_once()
                except Exception as exc:
                    print(f"[lock-telemetry] poll error: {exc}", file=sys.stderr)
                time.sleep(120.0)

        threading.Thread(
            target=_lock_telemetry_poll_loop,
            name="lock-telemetry-poll",
            daemon=True,
        ).start()
    except Exception as exc:
        print(f"[lock-telemetry] init skipped: {exc}", file=sys.stderr)

    def handle_check_access(data: dict):
        pepper = state.pepper_bytes()
        if not pepper:
            return (
                {
                    "access": False,
                    "granted": False,
                    "reason": "Edge pepper not provisioned yet",
                    "source": "CAP Edge",
                },
                503,
            )
        raw_cred = (
            data.get("tag_id") or data.get("credential") or data.get("pin") or ""
        )
        raw_cred = str(raw_cred).strip()
        cred_type = data.get("type") or data.get("cred_type") or "tag"
        resp, status = check_access_local(
            state.conn,
            data.get("api_key") or data.get("door_api_key") or "",
            raw_cred,
            cred_type,
            pepper=pepper,
        )
        # Best-effort queue — never block unlock
        try:
            door_id = resp.get("door_id")
            site_id = state.get("site_id")
            customer_id = state.get("customer_id")
            if door_id:
                row = state.conn.execute(
                    "SELECT name, site_id, customer_id FROM doors WHERE door_id = ?",
                    (door_id,),
                ).fetchone()
                if row:
                    site_id = row["site_id"]
                    customer_id = row["customer_id"]
                    door_name = row["name"]
                else:
                    door_name = door_id
            else:
                door_name = None
            reason = resp.get("reason") or ""
            evt = {
                "door_id": door_id,
                "door_name": door_name,
                "granted": bool(resp.get("granted") or resp.get("access")),
                "reason": reason,
                "user_hint": resp.get("user"),
                "user_id": resp.get("user_id"),
                "source": resp.get("source") or "CAP Edge",
                "duration_ms": resp.get("duration_ms"),
                "customer_id": customer_id,
                "site_id": site_id,
                "kind": "check_access",
                "cred_type": cred_type,
            }
            # Enrollment: upload unknown tag/PIN plaintext to CAP Recent scans only.
            if (
                not evt["granted"]
                and raw_cred
                and "unknown credential" in reason.lower()
            ):
                evt["cred_value"] = raw_cred[:128]
            if door_id and state.runtime.is_deny_all(door_id):
                # Credential path blocked; REX/master override remain door-local (later).
                resp = {
                    "access": False,
                    "granted": False,
                    "reason": "Deny all access (Command)",
                    "source": resp.get("source") or "CAP Edge",
                    "door_id": door_id,
                    "user": resp.get("user"),
                    "duration_ms": resp.get("duration_ms"),
                }
                evt["granted"] = False
                evt["reason"] = resp["reason"]
                evt.pop("cred_value", None)
                status = 403
            enqueue_access_event(evt)
            # Always try to uplink soon so Live Logs stay current (not only on unknown).
            token = state.get("edge_token")

            def _urgent_flush():
                try:
                    if not token:
                        return
                    n = flush_events(
                        state.events,
                        args.api_base,
                        token,
                        ssl_context=ssl_context,
                    )
                    if n:
                        print(f"[events] urgent uplink {n}")
                except Exception as e:
                    print(f"[events] urgent uplink failed: {e}", file=sys.stderr)

            threading.Thread(target=_urgent_flush, daemon=True).start()
            if door_id:
                try:
                    st_phys = state.runtime.mark_physical(door_id)
                    if st_phys:
                        state.hub.publish(
                            "door.status", {"door_id": door_id, "status": st_phys}
                        )
                except Exception:
                    pass
                recorded = command.record_access_for_command(evt) or {}
                if recorded.get("id"):
                    evt["id"] = recorded["id"]
            if door_id and (resp.get("granted") or resp.get("access")):
                try:
                    from edge.unlock_schedule import arm_presence

                    arm_presence(
                        state.conn,
                        state.runtime,
                        door_id,
                        data_dir=state.data_dir,
                        source="grant",
                        log=print,
                    )
                except Exception as e:
                    print(f"[unlock_sched] arm on grant failed: {e}", file=sys.stderr)
                open_sec = 5.0
                try:
                    os_row = state.conn.execute(
                        "SELECT open_seconds FROM doors WHERE door_id = ?",
                        (door_id,),
                    ).fetchone()
                    if os_row and os_row["open_seconds"] is not None:
                        open_sec = float(
                            max(1, min(int(os_row["open_seconds"]), 300))
                        )
                except Exception:
                    pass
                # Bay/garage: open HA cover (ESP32 may still beep/pulse if wired —
                # opener itself should not be on the strike output).
                try:
                    from edge.ha.covers import open_ha_cover

                    open_ha_cover(state.data_dir, state.conn, door_id)
                except Exception as e:
                    print(f"[ha] cover on grant failed: {e}", file=sys.stderr)
                try:
                    from edge.ha.locks import queue_lock_service

                    queue_lock_service(
                        state.data_dir, state.conn, door_id, "unlock", log=print
                    )
                except Exception as e:
                    print(f"[ha] lock unlock on grant failed: {e}", file=sys.stderr)
                # Board already pulsed on grant — do not queue a second strike.
                st = state.runtime.remote_open(
                    door_id,
                    seconds=open_sec,
                    source="CAP Edge",
                    queue_board_pulse=False,
                )
                if st:
                    state.hub.publish(
                        "door.status", {"door_id": door_id, "status": st}
                    )
                try:
                    command.schedule_camera_snapshot(
                        door_id,
                        user_id=evt.get("user_id"),
                        source=evt.get("source") or "CAP Edge",
                        kind="grant",
                        user_hint=(evt.get("user_hint") or evt.get("name") or "")[:128],
                        event_id=evt.get("id"),
                    )
                except Exception:
                    pass
        except Exception:
            pass
        return resp, status

    def handle_claim_open(data: dict):
        pepper = state.pepper_bytes()
        if not pepper:
            return {"pulse": False, "error": "Edge pepper not provisioned yet"}, 503
        resp, status = claim_open_local(
            state.conn,
            state.runtime,
            data.get("api_key") or data.get("door_api_key") or "",
            pepper=pepper,
        )
        door_id = resp.get("door_id") if isinstance(resp, dict) else None
        if door_id and status == 200:
            try:
                st_phys = state.runtime.mark_physical(door_id)
                if st_phys:
                    state.hub.publish(
                        "door.status", {"door_id": door_id, "status": st_phys}
                    )
            except Exception:
                pass
        return resp, status

    def handle_door_telemetry(data: dict):
        """ESP32 contact / online → runtime + Command/HA SSE."""
        pepper = state.pepper_bytes()
        if not pepper:
            return {"ok": False, "error": "Edge pepper not provisioned yet"}, 503
        contact = data.get("contact_open")
        if contact is None and "contact" in data:
            contact = data.get("contact")
        online = data.get("online")
        if online is None:
            online = True
        resp, status = door_telemetry_local(
            state.conn,
            state.runtime,
            data.get("api_key") or data.get("door_api_key") or "",
            pepper=pepper,
            contact_open=None if contact is None else bool(contact),
            online=bool(online),
        )
        if status == 200 and isinstance(resp, dict) and resp.get("status"):
            door_id = resp.get("door_id")
            try:
                state.hub.publish(
                    "door.status",
                    {"door_id": door_id, "status": resp["status"]},
                )
            except Exception:
                pass
            if resp.get("contact_changed"):
                try:
                    ha_notifier.emit_door_status(
                        str(door_id),
                        resp.get("status") or {},
                    )
                except Exception:
                    pass
                try:
                    run_contact_security(str(door_id), contact_changed=True)
                except Exception as e:
                    print(f"[contact] evaluate error: {e}", flush=True)
        return resp, status

    def handle_local_access(data: dict):
        """REX / Motion audit from the door after it already unlocked."""
        pepper = state.pepper_bytes()
        if not pepper:
            return {"ok": False, "error": "Edge pepper not provisioned yet"}, 503
        event_raw = (
            data.get("event")
            or data.get("event_type")
            or data.get("type")
            or data.get("credential_kind")
            or ""
        )
        resp, status = local_access_local(
            state.conn,
            data.get("api_key") or data.get("door_api_key") or "",
            str(event_raw),
            pepper=pepper,
            outcome=str(data.get("outcome") or data.get("decision") or "approved"),
            reason=(data.get("reason") or None),
        )
        if status != 200 or not resp.get("ok"):
            return resp, status

        door_id = resp.get("door_id")
        evt = {
            "door_id": door_id,
            "door_name": resp.get("door_name"),
            "granted": bool(resp.get("granted")),
            "reason": resp.get("reason") or "",
            "user_hint": resp.get("user"),
            "user_id": None,
            "source": resp.get("source") or "Door Local",
            "customer_id": resp.get("customer_id") or state.get("customer_id"),
            "site_id": resp.get("site_id") or state.get("site_id"),
            "kind": resp.get("kind") or "local_access",
            "cred_type": resp.get("cred_type"),
        }
        # Do not enqueue for CAP uplink — firmware still POSTs cloud /api/local_access
        # for Live Logs; Edge only needs Command tile/state (+ optional HA notify).
        try:
            ha_notifier.emit(evt)
        except Exception:
            pass
        if door_id:
            try:
                state.runtime.mark_physical(door_id)
            except Exception:
                pass
            try:
                recorded = command.record_access_for_command(evt) or {}
                if recorded.get("id"):
                    evt["id"] = recorded["id"]
            except Exception as e:
                print(f"[local_access] command record failed: {e}", file=sys.stderr)
            if resp.get("granted"):
                try:
                    from edge.unlock_schedule import arm_presence

                    arm_presence(
                        state.conn,
                        state.runtime,
                        str(door_id),
                        data_dir=state.data_dir,
                        source=str(resp.get("kind") or "local_access"),
                        log=print,
                    )
                except Exception as e:
                    print(f"[unlock_sched] arm on local failed: {e}", file=sys.stderr)
                open_sec = 5.0
                try:
                    if resp.get("open_seconds") is not None:
                        open_sec = float(
                            max(1, min(int(resp["open_seconds"]), 300))
                        )
                except Exception:
                    pass
                st = state.runtime.remote_open(
                    door_id,
                    seconds=open_sec,
                    source="Door Local",
                    queue_board_pulse=False,
                )
                if st:
                    try:
                        state.hub.publish(
                            "door.status", {"door_id": door_id, "status": st}
                        )
                    except Exception:
                        pass
                try:
                    command.schedule_camera_snapshot(
                        str(door_id),
                        source=resp.get("source") or "Door Local",
                        kind=resp.get("kind") or "local_access",
                        event_id=evt.get("id"),
                    )
                except Exception:
                    pass
            else:
                try:
                    st = state.runtime.get_status(str(door_id))
                    if st:
                        state.hub.publish(
                            "door.status", {"door_id": door_id, "status": st}
                        )
                except Exception:
                    pass
        return {"ok": True, "door_id": door_id, "event": resp.get("cred_type")}, 200

    def _contact_security_loop():
        while True:
            try:
                poll_all_contact_security()
            except Exception:
                pass
            time.sleep(1.0)

    threading.Thread(
        target=_contact_security_loop, name="contact-security", daemon=True
    ).start()

    def pair_status(reveal_token: bool):
        from edge.pair import build_pair_status

        return build_pair_status(
            state=state,
            agent_version=args.agent_version,
            hardware_id=hardware_id,
            listen_port=args.port,
            reveal_token=reveal_token,
        )

    start_server(
        args.host,
        args.port,
        check_access_fn=handle_check_access,
        claim_open_fn=handle_claim_open,
        door_telemetry_fn=handle_door_telemetry,
        local_access_fn=handle_local_access,
        command_api=command,
        ha_api=ha_api,
        require_token_fn=require_token,
        resolve_auth_fn=resolve_auth,
        command_auth=command_auth,
        hub=state.hub,
        pair_status_fn=pair_status,
    )

    print(f"CAP Edge agent {args.agent_version}")
    print(f"  API:          {args.api_base}")
    print(f"  data_dir:     {state.data_dir}")
    print(f"  hardware_id:  {hardware_id}")
    print(f"  listen:       {args.host}:{args.port}")
    _boot_base = reported_base_url(args.port, args.iface)
    print(f"  reported LAN: {_boot_base or '(none — set reported_host in add-on options)'}")
    print(
        f"  supervisor:   "
        f"{'token present' if (os.environ.get('SUPERVISOR_TOKEN') or '').strip() else 'no token'}"
    )
    print(f"  Pairing:      http://{args.host}:{args.port}/support/pair")
    print(f"  Command UI:   http://{args.host}:{args.port}/command/")
    print(f"  HA bridge:    http://{args.host}:{args.port}/api/ha/status")
    print("  Ctrl+C to stop (or use systemd: cap-edge.service).\n")

    last_claim = None
    while True:
        base = reported_base_url(args.port, args.iface)
        host_info = collect_host_info(state.data_dir)
        try:
            from edge.ha.client import HaClient
            from edge.ha.config import load_ha_config

            ha_cfg = load_ha_config(state.data_dir)
            if ha_cfg.ready_for_api():
                client = HaClient(ha_cfg)
                # Prefer HA /api/config for version + installation_type (works
                # for Container/Core as well as HAOS when the bridge is ready).
                try:
                    cfg_payload, cfg_status = client.request("GET", "/api/config")
                    if (
                        200 <= int(cfg_status or 0) < 300
                        and isinstance(cfg_payload, dict)
                    ):
                        ver = str(cfg_payload.get("version") or "").strip()
                        if ver:
                            host_info["ha_version"] = ver[:64]
                        itype = str(
                            cfg_payload.get("installation_type") or ""
                        ).strip()
                        if itype:
                            host_info["ha_installation_type"] = itype[:64]
                except Exception:
                    pass
                covers, cstatus = client.list_cover_entities()
                if 200 <= int(cstatus or 0) < 300 and covers:
                    host_info["ha_covers"] = covers[:150]
                try:
                    cameras, cam_status = client.list_camera_entities()
                    if 200 <= int(cam_status or 0) < 300 and cameras:
                        host_info["ha_cameras"] = [
                            {
                                "entity_id": str(c.get("entity_id") or "").strip()[:128],
                                "name": str(c.get("name") or "").strip()[:128],
                            }
                            for c in cameras
                            if isinstance(c, dict)
                            and str(c.get("entity_id") or "")
                            .strip()
                            .startswith("camera.")
                        ][:150]
                except Exception:
                    pass
                locks, cap_lock_ids, lstatus = client.list_lock_entities_with_meta()
                if 200 <= int(lstatus or 0) < 300:
                    if locks:
                        host_info["ha_locks"] = locks[:150]
                    else:
                        # Clear stale cache when HA only had CapDoorLock proxies.
                        host_info["ha_locks"] = []
                    host_info["ha_cap_access_lock_ids"] = [
                        str(x).strip()[:128]
                        for x in (cap_lock_ids or [])
                        if str(x).strip()
                    ][:150]
                contacts, ctstatus = client.list_contact_entities()
                if 200 <= int(ctstatus or 0) < 300 and contacts:
                    host_info["ha_contacts"] = contacts[:200]
                try:
                    from edge.ha.ws_events import fetch_ha_users

                    raw_users = fetch_ha_users(ha_cfg)
                    users_out = []
                    for u in raw_users or []:
                        if not isinstance(u, dict):
                            continue
                        if u.get("system_generated"):
                            continue
                        uid = str(u.get("id") or "").strip()
                        if not uid or len(uid) > 64:
                            continue
                        name = str(u.get("name") or "").strip() or uid
                        users_out.append(
                            {
                                "id": uid,
                                "name": name[:128],
                                "is_active": bool(u.get("is_active", True)),
                                "is_owner": bool(u.get("is_owner")),
                            }
                        )
                    # Always set when HA bridge is ready so Admin can clear stale lists.
                    host_info["ha_users"] = users_out[:100]
                except Exception:
                    pass
        except Exception:
            pass
        body = {
            "hardware_id": hardware_id,
            "agent_version": args.agent_version,
            "pepper_present": bool(state.pepper_bytes()),
            "edge_token_present": bool(state.get("edge_token")),
            "host_info": host_info,
        }
        # Compact door status for multi-campus cloud board (ACL filtered in cloud).
        try:
            board_doors = []
            try:
                rows = state.conn.execute(
                    """
                    SELECT door_id, name, door_type, is_active, status_flag,
                           camera_provider
                    FROM doors
                    WHERE status_flag IS NULL OR status_flag != 'deleted'
                    ORDER BY name, door_id
                    """
                ).fetchall()
            except Exception:
                rows = state.conn.execute(
                    """
                    SELECT door_id, name, door_type, is_active, status_flag
                    FROM doors
                    WHERE status_flag IS NULL OR status_flag != 'deleted'
                    ORDER BY name, door_id
                    """
                ).fetchall()
            for r in rows:
                did = str(r["door_id"])
                st = state.runtime.get_status(did) or {}
                cam = None
                try:
                    cam = (r["camera_provider"] or "").strip() or None
                except Exception:
                    cam = None
                board_doors.append(
                    {
                        "door_id": did,
                        "name": r["name"],
                        "door_type": r["door_type"],
                        "is_active": bool(r["is_active"]),
                        "online": st.get("online"),
                        "unlocked": st.get("unlocked"),
                        "contact_open": st.get("contact_open"),
                        "deny_all": st.get("deny_all"),
                        "held_unlocked": st.get("held_unlocked"),
                        "battery_pct": st.get("battery_pct"),
                        "lock_jammed": st.get("lock_jammed"),
                        "camera_provider": cam,
                    }
                )
            host_info["board_doors"] = board_doors[:200]
            host_info["ha_bridge_ready"] = bool(
                host_info.get("ha_locks") is not None
                or host_info.get("ha_users") is not None
                or host_info.get("ha_covers") is not None
                or host_info.get("ha_cameras") is not None
            )
        except Exception:
            pass
        # Compact CRM counts for Admin Hardware banner (cloud also counts DB-side).
        try:
            def _cnt(sql: str) -> int:
                try:
                    row = state.conn.execute(sql).fetchone()
                    if row is None:
                        return 0
                    return int(row[0] if not hasattr(row, "keys") else list(row)[0])
                except Exception:
                    return 0

            body["stats"] = {
                "window_s": 30,
                "counts": {
                    "doors": _cnt(
                        "SELECT COUNT(*) FROM doors "
                        "WHERE status_flag IS NULL OR status_flag != 'deleted'"
                    ),
                    "users": _cnt(
                        "SELECT COUNT(*) FROM users "
                        "WHERE status_flag IS NULL OR status_flag != 'deleted'"
                    ),
                    "schedules": _cnt(
                        "SELECT COUNT(*) FROM schedules "
                        "WHERE status_flag IS NULL OR status_flag != 'deleted'"
                    ),
                    "groups": _cnt("SELECT COUNT(*) FROM access_groups"),
                },
            }
        except Exception:
            pass
        if base:
            body["reported_base_url"] = base
        applied = state.get("applied_replica_revision")
        if applied is not None:
            body["applied_replica_revision"] = applied
        if edge_wipe_ack_path(state.data_dir).is_file():
            body["wipe_status"] = "applied"

        try:
            resp = http_json(
                args.api_base.rstrip("/") + "/api/edge/phone_home",
                method="POST",
                body=body,
                ssl_context=ssl_context,
            )
        except urllib.error.HTTPError as e:
            err = e.read().decode("utf-8", errors="replace")
            print(f"[error] HTTP {e.code}: {err}", file=sys.stderr)
            time.sleep(30)
            if args.once:
                return 1
            continue
        except Exception as e:
            print(f"[error] {e}", file=sys.stderr)
            time.sleep(30)
            if args.once:
                return 1
            continue

        if body.get("wipe_status") == "applied":
            consume_wipe_ack_flag(state.data_dir)

        status = resp.get("status") or "unknown"
        poll = int(resp.get("poll_seconds") or 30)
        print(
            f"[{time.strftime('%H:%M:%S')}] status={status} "
            f"edge_device_id={resp.get('edge_device_id')} reported={base or '—'}"
        )
        state.set("phone_home_status", status)
        if resp.get("edge_device_id") is not None:
            state.set("edge_device_id", resp.get("edge_device_id"))

        if resp.get("wipe"):
            reason = (resp.get("wipe_reason") or "blank").strip() or "blank"
            print(f"[wipe] cloud Blank requested reason={reason!r}")
            try:
                # Close sqlite handles before deleting files.
                try:
                    state.conn.close()
                except Exception:
                    pass
                try:
                    state.runtime.conn.close()
                except Exception:
                    pass
            except Exception:
                pass
            apply_edge_local_wipe(state.data_dir, reason=reason)
            print("[wipe] restarting agent process for clean state")
            if args.once:
                return 0
            os.execv(sys.executable, [sys.executable] + sys.argv)

        if resp.get("edge_token"):
            state.set("edge_token", resp["edge_token"])
            print("[auth] edge_token stored")
        if resp.get("credential_pepper"):
            state.store_pepper(resp["credential_pepper"])
            print("[auth] credential pepper stored")

        if status == "unclaimed":
            # Unbind clears cloud hash but leaves local token; drop it so re-bind
            # phone_home can mint and deliver a matching bearer.
            state.clear_edge_token("unclaimed")
            if state.get("applied_replica_revision") is not None:
                state.set("applied_replica_revision", -1)
            code = resp.get("claim_code")
            if code:
                state.set("claim_code", str(code))
            if code and code != last_claim:
                print("")
                print("=" * 48)
                print(f"  CLAIM CODE:  {code}")
                print("  Bind in Admin → System → Edge nodes")
                print("  Or open Edge Ingress /support/pair")
                print("=" * 48)
                print("")
                last_claim = code
        elif status == "bound":
            last_claim = None
            if state.get("claim_code"):
                state.set("claim_code", None)
            if resp.get("site_id") is not None:
                state.set("site_id", resp.get("site_id"))
            if resp.get("customer_id") is not None:
                state.set("customer_id", resp.get("customer_id"))
            print(
                f"  bound site_id={resp.get('site_id')} "
                f"customer_id={resp.get('customer_id')}"
            )
            # Self-heal: if cloud says Command but local replica still cloud/edge
            # (or sites empty after agent OTA/schema wipe), force a replica pull.
            cloud_tier = (resp.get("deployment_tier") or "").strip().lower()
            if cloud_tier in ("cloud", "edge", "command"):
                try:
                    state.set("cloud_deployment_tier", cloud_tier)
                    local_row = state.conn.execute(
                        "SELECT deployment_tier FROM sites LIMIT 1"
                    ).fetchone()
                    local_tier = (
                        (local_row["deployment_tier"] or "cloud").strip().lower()
                        if local_row
                        else ""
                    )
                    if local_tier != cloud_tier:
                        print(
                            f"[replica] deployment_tier mismatch "
                            f"local={local_tier or '∅'} cloud={cloud_tier} — "
                            f"patching local + forcing pull"
                        )
                        try:
                            if local_row:
                                state.conn.execute(
                                    "UPDATE sites SET deployment_tier = ?",
                                    (cloud_tier,),
                                )
                                state.conn.commit()
                        except Exception as e:
                            print(
                                f"[replica] tier patch failed: {e}",
                                file=sys.stderr,
                            )
                        state.set("applied_replica_revision", -1)
                except Exception as e:
                    print(f"[replica] tier check failed: {e}", file=sys.stderr)

            pending = resp.get("pending_replica_revision")
            applied_local = state.get("applied_replica_revision")
            token = state.get("edge_token")
            if token and pending is not None and int(pending) != int(applied_local or -1):
                try:
                    pull_replica(args.api_base, token, state, ssl_context)
                except urllib.error.HTTPError as e:
                    err_body = e.read().decode("utf-8", errors="replace")
                    print(
                        f"[replica] pull failed: HTTP {e.code}: {err_body}",
                        file=sys.stderr,
                    )
                    if e.code == 401:
                        # Stale token after rebind — clear so next beat remints.
                        state.clear_edge_token("replica 401")
                        state.set("applied_replica_revision", -1)
                except Exception as e:
                    print(f"[replica] pull failed: {e}", file=sys.stderr)

            # Drain access-event queue (best-effort)
            if token:
                try:
                    n = flush_events(
                        state.events,
                        args.api_base,
                        token,
                        ssl_context=ssl_context,
                    )
                    if n:
                        print(f"[events] uploaded {n}")
                except Exception as e:
                    print(f"[events] uplink failed: {e}", file=sys.stderr)

                # Outbound Admin jobs (Synology List, …) — claim while Edge has token.
                try:
                    n_jobs = drain_edge_jobs(
                        args.api_base, token, ssl_context, state=state
                    )
                    if n_jobs:
                        print(f"[jobs] completed {n_jobs}")
                except Exception as e:
                    print(f"[jobs] drain failed: {e}", file=sys.stderr)

                # Retry missing avatars even when replica revision is unchanged
                # (e.g. photo sync failed earlier during a CAP outage).
                def _bg_photos_retry():
                    try:
                        extras = []
                        try:
                            for row in state.conn.execute(
                                "SELECT door_id FROM doors"
                            ).fetchall() or []:
                                did = row["door_id"] if row else None
                                if did is None:
                                    continue
                                s = state.recent.summary(str(did))
                                uid = s.get("last_user_id") if s else None
                                if uid is not None:
                                    extras.append(uid)
                        except Exception:
                            pass
                        n_photos = sync_from_replica(
                            state.conn,
                            data_dir=state.data_dir,
                            api_base=args.api_base,
                            token=token,
                            ssl_context=ssl_context,
                            extra_user_ids=extras,
                        )
                        if n_photos:
                            print(f"[photos] synced {n_photos} user photo(s)")
                    except Exception as e:
                        print(f"[photos] sync failed: {e}", file=sys.stderr)

                threading.Thread(target=_bg_photos_retry, daemon=True).start()

                # Periodic Z-Wave PIN slot reconcile (schedules / ACL drift).
                def _bg_usercodes_tick():
                    try:
                        run_usercode_reconcile(state)
                    except Exception as e:
                        print(f"[usercode] tick failed: {e}", file=sys.stderr)

                threading.Thread(target=_bg_usercodes_tick, daemon=True).start()

                # Door unlock schedules (timed / presence → held).
                def _bg_unlock_sched_tick():
                    try:
                        from edge.unlock_schedule import reconcile_all

                        summary = reconcile_all(
                            state.conn,
                            state.runtime,
                            data_dir=state.data_dir,
                            log=print,
                        )
                        if summary.get("held_on") or summary.get("held_off"):
                            print(f"[unlock_sched] {summary}")
                    except Exception as e:
                        print(f"[unlock_sched] tick failed: {e}", file=sys.stderr)

                threading.Thread(target=_bg_unlock_sched_tick, daemon=True).start()

            upd = resp.get("agent_update")
            if (
                upd
                and not args.no_auto_update
                and not args.once
                and isinstance(upd, dict)
                and upd.get("url")
                and upd.get("sha256")
                and (upd.get("version") or "") != args.agent_version
            ):
                token = state.get("edge_token")
                if not token:
                    print("[update] skipped — no edge_token yet", file=sys.stderr)
                else:
                    print(
                        f"[update] applying agent {args.agent_version} → {upd.get('version')}"
                    )
                    try:
                        run_update(
                            url=str(upd["url"]),
                            expected_sha256=str(upd["sha256"]),
                            token=token,
                            install_root=ROOT,
                            ssl_context=ssl_context,
                        )
                    except Exception as e:
                        print(f"[update] failed: {e}", file=sys.stderr)

        if args.once:
            print(json.dumps(resp, indent=2))
            return 0
        # Between phone-homes, wake often to claim outbound Admin jobs
        # (List cameras). Heartbeat cadence stays `poll_seconds`.
        remaining = max(5, poll)
        while remaining > 0:
            step = 2 if remaining > 2 else remaining
            time.sleep(step)
            remaining -= step
            if remaining <= 0:
                break
            tok = state.get("edge_token")
            if not tok:
                continue
            try:
                n_jobs = drain_edge_jobs(
                    args.api_base, tok, ssl_context, state=state
                )
                if n_jobs:
                    print(f"[jobs] completed {n_jobs}")
            except Exception as e:
                print(f"[jobs] drain failed: {e}", file=sys.stderr)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("\nStopped.")
        raise SystemExit(0)
