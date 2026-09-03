"""LAN Command-floor handlers: doors, layout, recent events, SSE hub."""
from __future__ import annotations

import json
import sys
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from edge.layout_store import LayoutStore
from edge.recent_events import RecentEventsStore
from edge.runtime_store import RuntimeStore

try:
    from edge.user_photos import command_photo_url
except ImportError:  # pragma: no cover — older partial packages
    def command_photo_url(data_dir, user_id):  # type: ignore
        return None

DEFAULT_OPEN_SECONDS = 5.0


class EventHub:
    def __init__(self):
        self._lock = threading.Lock()
        self._cv = threading.Condition(self._lock)
        self._seq = 0
        self._buffer: List[Dict[str, Any]] = []

    def publish(self, event_type: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        with self._cv:
            self._seq += 1
            evt = {
                "seq": self._seq,
                "type": event_type,
                "at": time.time(),
                "payload": payload,
            }
            self._buffer.append(evt)
            if len(self._buffer) > 200:
                self._buffer = self._buffer[-200:]
            self._cv.notify_all()
            return evt

    def wait_after(self, last_seq: int, timeout: float = 25.0) -> List[Dict[str, Any]]:
        deadline = time.time() + timeout
        with self._cv:
            while True:
                newer = [e for e in self._buffer if e["seq"] > last_seq]
                if newer:
                    return newer
                remaining = deadline - time.time()
                if remaining <= 0:
                    return []
                self._cv.wait(timeout=remaining)


class CommandApi:
    def __init__(
        self,
        *,
        replica_conn,
        runtime: RuntimeStore,
        hub: EventHub,
        event_enqueue: Callable[[Dict[str, Any]], str],
        get_meta: Callable[[str, Any], Any],
        agent_version: str,
        layout: LayoutStore,
        recent: RecentEventsStore,
        data_dir=None,
        fetch_photo_fn=None,
    ):
        self.replica = replica_conn
        self.runtime = runtime
        self.hub = hub
        self.event_enqueue = event_enqueue
        self.get_meta = get_meta
        self.agent_version = agent_version
        self.layout = layout
        self.recent = recent
        self.fetch_photo_fn = fetch_photo_fn
        from pathlib import Path

        self.data_dir = Path(data_dir) if data_dir is not None else None
        self._last_usercode_audit: Dict[str, Dict[str, Any]] = {}

    @staticmethod
    def _coerce_user_id(raw) -> Optional[int]:
        if raw is None or raw is False:
            return None
        if isinstance(raw, str) and not raw.strip():
            return None
        try:
            return int(raw)
        except (TypeError, ValueError):
            return None

    def resolve_actor_user_id(
        self,
        *,
        user_id=None,
        username: Optional[str] = None,
        display_name: Optional[str] = None,
    ) -> Optional[int]:
        """Map Command session fields → replica user_id (Assist tokens may omit uid)."""
        direct = self._coerce_user_id(user_id)
        by_username = None
        uname = (username or "").strip()
        if uname and uname.lower() not in ("assist", "command", "edge", "sa"):
            try:
                row = self.replica.execute(
                    """
                    SELECT user_id FROM users
                    WHERE lower(username) = lower(?)
                    LIMIT 1
                    """,
                    (uname,),
                ).fetchone()
                if row and row["user_id"] is not None:
                    by_username = int(row["user_id"])
            except Exception:
                pass
        by_name = None
        person = (display_name or "").strip()
        if "·" in person:
            person = person.split("·", 1)[1].strip()
        if person and person.lower() not in (
            "command",
            "command operator",
            "assist",
            "edge",
        ):
            try:
                rows = self.replica.execute(
                    """
                    SELECT user_id, first_name, last_name, name, username FROM users
                    """,
                ).fetchall()
                want = " ".join(person.lower().split())
                for r in rows or []:
                    first = (r["first_name"] or "").strip()
                    last = (r["last_name"] or "").strip()
                    full = " ".join(p for p in (first, last) if p).strip()
                    name = (r["name"] or "").strip()
                    un = (r["username"] or "").strip()
                    candidates = {
                        " ".join(full.lower().split()) if full else "",
                        " ".join(name.lower().split()) if name else "",
                        " ".join(un.lower().split()) if un else "",
                        " ".join(f"{last} {first}".lower().split()) if first and last else "",
                        " ".join(f"{last}, {first}".lower().split()) if first and last else "",
                    }
                    if want in candidates and r["user_id"] is not None:
                        by_name = int(r["user_id"])
                        break
            except Exception:
                pass

        candidates = []
        for raw in (direct, by_username, by_name):
            if raw is None:
                continue
            if raw not in candidates:
                candidates.append(raw)
        if not candidates:
            return None
        # Prefer an id that already has a cached photo (tag path identity).
        if self.data_dir is not None:
            for uid in candidates:
                try:
                    if command_photo_url(self.data_dir, uid):
                        return uid
                except Exception:
                    pass
        return candidates[0]

    def ensure_user_photo(self, user_id) -> Optional[str]:
        """Return Command photo URL, fetching from CAP once if missing locally."""
        uid = self._coerce_user_id(user_id)
        if uid is None:
            return None
        url = self.session_photo_url(uid)
        if self.data_dir is not None and command_photo_url(self.data_dir, uid):
            return url
        fetch_fn = getattr(self, "fetch_photo_fn", None)
        if fetch_fn:
            try:
                fetch_fn(int(uid))
            except Exception:
                pass
        return url

    def session_photo_url(self, user_id) -> Optional[str]:
        uid = self._coerce_user_id(user_id)
        if uid is None:
            return None
        # Always return the Command photo route when we know the actor id.
        # Presence on disk is checked by the photo handler / client fetch.
        return f"/api/command/user_photos/{uid}"

    def _summary(self, door_id: str) -> Dict[str, Any]:
        summary = self.recent.summary(door_id)
        uid = self._coerce_user_id(summary.get("last_user_id"))
        if uid is not None:
            # Prefer a real file when present; otherwise still expose the route
            # so Command can fetch (or show initials on 404).
            url = command_photo_url(self.data_dir, uid) if self.data_dir else None
            summary["photo_url"] = url or f"/api/command/user_photos/{uid}"
        return summary

    def health(self) -> Dict[str, Any]:
        site = self.replica.execute(
            "SELECT site_id, customer_id, name, timezone, deployment_tier FROM sites LIMIT 1"
        ).fetchone()
        tier = "cloud"
        if site:
            try:
                tier = (site["deployment_tier"] or "cloud").strip().lower()
            except (KeyError, IndexError, TypeError):
                tier = "cloud"
            if tier not in ("cloud", "edge", "command"):
                tier = "cloud"
        # Prefer last phone-home cloud tier when replica is stale (common after OTA).
        try:
            cloud_tier = (self.get_meta("cloud_deployment_tier") or "").strip().lower()
            if cloud_tier == "command" and tier != "command":
                tier = "command"
        except Exception:
            pass
        return {
            "ok": True,
            "service": "cap-edge",
            "agent_version": self.agent_version,
            "site_id": site["site_id"] if site else self.get_meta("site_id"),
            "customer_id": site["customer_id"] if site else self.get_meta("customer_id"),
            "site_name": site["name"] if site else None,
            "timezone": site["timezone"] if site else None,
            "deployment_tier": tier,
            "command": tier == "command",
        }

    def get_layouts(self) -> Tuple[Dict[str, Any], int]:
        return {"layouts": self.layout.get_doc()}, 200

    def put_layouts(self, body: Dict[str, Any]) -> Tuple[Dict[str, Any], int]:
        doc = body.get("layouts") if isinstance(body, dict) and "layouts" in body else body
        layouts = self.layout.put_doc(doc if isinstance(doc, dict) else {})
        self.hub.publish("command.layouts", {"layouts": layouts})
        return {"ok": True, "layouts": layouts}, 200

    def create_page(self, body: Dict[str, Any]) -> Tuple[Dict[str, Any], int]:
        name = (body.get("name") if body else None) or "Page"
        ptype = (body.get("type") if body else None) or "grid"
        if str(ptype).lower() not in ("grid", "map"):
            return {"error": "type must be grid or map"}, 400
        page = self.layout.create_page(name=str(name), page_type=str(ptype).lower())
        layouts = self.layout.get_doc()
        self.hub.publish("command.layouts", {"layouts": layouts})
        return {"ok": True, "page": page, "layouts": layouts}, 200

    def patch_page(self, page_id: str, body: Dict[str, Any]) -> Tuple[Dict[str, Any], int]:
        try:
            if body.get("active") is True:
                layouts = self.layout.set_active(page_id)
                self.hub.publish("command.layouts", {"layouts": layouts})
                return {"ok": True, "layouts": layouts}, 200
            page = self.layout.patch_page(page_id, body or {})
            layouts = self.layout.get_doc()
            self.hub.publish("command.layouts", {"layouts": layouts})
            return {"ok": True, "page": page, "layouts": layouts}, 200
        except KeyError:
            return {"error": "Page not found"}, 404

    def delete_page(self, page_id: str) -> Tuple[Dict[str, Any], int]:
        try:
            layouts = self.layout.delete_page(page_id)
            self.hub.publish("command.layouts", {"layouts": layouts})
            return {"ok": True, "layouts": layouts}, 200
        except KeyError:
            return {"error": "Page not found"}, 404
        except ValueError as e:
            return {"error": str(e)}, 400

    def upload_background(
        self, page_id: str, data: bytes
    ) -> Tuple[Dict[str, Any], int]:
        try:
            page = self.layout.save_background(page_id, data)
            layouts = self.layout.get_doc()
            self.hub.publish("command.layouts", {"layouts": layouts})
            return {"ok": True, "page": page, "layouts": layouts}, 200
        except KeyError:
            return {"error": "Page not found"}, 404
        except ValueError as e:
            return {"error": str(e)}, 400

    def clear_background(self, page_id: str) -> Tuple[Dict[str, Any], int]:
        try:
            page = self.layout.clear_background(page_id)
            layouts = self.layout.get_doc()
            self.hub.publish("command.layouts", {"layouts": layouts})
            return {"ok": True, "page": page, "layouts": layouts}, 200
        except KeyError:
            return {"error": "Page not found"}, 404
        except ValueError as e:
            return {"error": str(e)}, 400

    def get_background(self, background_id: str) -> Tuple[Any, int, Optional[str]]:
        """Returns (bytes|error_dict, status, mime|None)."""
        try:
            data, mime = self.layout.read_background(background_id)
            return data, 200, mime
        except (KeyError, ValueError):
            return {"error": "Background not found"}, 404, None

    def get_layout(self) -> Tuple[Dict[str, Any], int]:
        """Deprecated: active grid page as single layout."""
        return {"layout": self.layout.get()}, 200

    def put_layout(self, body: Dict[str, Any]) -> Tuple[Dict[str, Any], int]:
        """Deprecated: PUT active grid page only."""
        try:
            layout = self.layout.put(body.get("layout") if "layout" in body else body)
        except ValueError as e:
            return {"error": str(e)}, 400
        self.hub.publish("command.layout", {"layout": layout})
        self.hub.publish("command.layouts", {"layouts": self.layout.get_doc()})
        return {"ok": True, "layout": layout}, 200

    def _open_seconds(self, door_row) -> float:
        try:
            keys = door_row.keys()
            if "open_seconds" in keys and door_row["open_seconds"] is not None:
                return float(max(1, min(int(door_row["open_seconds"]), 300)))
        except Exception:
            pass
        return DEFAULT_OPEN_SECONDS

    def list_doors(self) -> Tuple[Dict[str, Any], int]:
        try:
            doors = self.replica.execute(
                """
                SELECT door_id, name, door_type, is_active, status_flag, edge_mode, site_id,
                       open_seconds, ha_cover_entity_id, ha_lock_entity_id, ha_contact_entity_id,
                       camera_provider
                FROM doors
                WHERE status_flag IS NULL OR status_flag != 'deleted'
                ORDER BY name, door_id
                """
            ).fetchall()
        except Exception:
            try:
                doors = self.replica.execute(
                    """
                    SELECT door_id, name, door_type, is_active, status_flag, edge_mode, site_id,
                           open_seconds, ha_cover_entity_id, ha_lock_entity_id, ha_contact_entity_id
                    FROM doors
                    WHERE status_flag IS NULL OR status_flag != 'deleted'
                    ORDER BY name, door_id
                    """
                ).fetchall()
            except Exception:
                try:
                    doors = self.replica.execute(
                        """
                        SELECT door_id, name, door_type, is_active, status_flag, edge_mode, site_id,
                               open_seconds, ha_cover_entity_id
                        FROM doors
                        WHERE status_flag IS NULL OR status_flag != 'deleted'
                        ORDER BY name, door_id
                        """
                    ).fetchall()
                except Exception:
                    doors = self.replica.execute(
                        """
                        SELECT door_id, name, door_type, is_active, status_flag, edge_mode, site_id,
                               open_seconds
                        FROM doors
                        WHERE status_flag IS NULL OR status_flag != 'deleted'
                        ORDER BY name, door_id
                        """
                    ).fetchall()
        statuses = {s["door_id"]: s for s in self.runtime.list_statuses()}
        cover_states: Dict[str, str] = {}
        lock_states: Dict[str, str] = {}
        contact_states: Dict[str, str] = {}
        ha_reachable_covers = False
        ha_reachable_locks = False
        ha_reachable_contacts = False
        need_covers = False
        need_locks = False
        need_contacts = False
        for d in doors:
            dtype = str(d["door_type"] or "").upper()
            cover = ""
            lock = ""
            contact = ""
            try:
                cover = str(d["ha_cover_entity_id"] or "").strip()
            except (KeyError, IndexError, TypeError):
                cover = ""
            try:
                lock = str(d["ha_lock_entity_id"] or "").strip()
            except (KeyError, IndexError, TypeError):
                lock = ""
            try:
                contact = str(d["ha_contact_entity_id"] or "").strip()
            except (KeyError, IndexError, TypeError):
                contact = ""
            if dtype == "COVER" or cover:
                need_covers = True
            if dtype in ("ZWAVE", "ZIGBEE") or lock:
                need_locks = True
            if contact:
                need_contacts = True
        if need_covers and self.data_dir is not None:
            try:
                from edge.ha.covers import fetch_cover_states

                cover_states, ha_reachable_covers = fetch_cover_states(self.data_dir)
            except Exception:
                cover_states, ha_reachable_covers = {}, False
        if need_locks and self.data_dir is not None:
            try:
                from edge.ha.locks import fetch_lock_states

                lock_states, ha_reachable_locks = fetch_lock_states(self.data_dir)
            except Exception:
                lock_states, ha_reachable_locks = {}, False
        if need_contacts and self.data_dir is not None:
            try:
                from edge.ha.contacts import fetch_contact_states

                contact_states, ha_reachable_contacts = fetch_contact_states(self.data_dir)
            except Exception:
                contact_states, ha_reachable_contacts = {}, False
        out = []
        for d in doors:
            door_id = str(d["door_id"])
            cover = ""
            lock = ""
            contact = ""
            try:
                cover = str(d["ha_cover_entity_id"] or "").strip()
            except (KeyError, IndexError, TypeError):
                cover = ""
            try:
                lock = str(d["ha_lock_entity_id"] or "").strip()
            except (KeyError, IndexError, TypeError):
                lock = ""
            try:
                contact = str(d["ha_contact_entity_id"] or "").strip()
            except (KeyError, IndexError, TypeError):
                contact = ""
            dtype = str(d["door_type"] or "").upper()
            cam_provider = None
            try:
                cam_provider = (d["camera_provider"] or "").strip().lower() or None
            except (KeyError, IndexError, TypeError):
                cam_provider = None
            item = {
                "door_id": door_id,
                "name": d["name"],
                "door_type": d["door_type"],
                "is_active": bool(d["is_active"]),
                "edge_mode": d["edge_mode"] or "site_edge",
                "site_id": d["site_id"],
                "open_seconds": self._open_seconds(d),
                "ha_cover_entity_id": cover or None,
                "ha_lock_entity_id": lock or None,
                "ha_contact_entity_id": contact or None,
                "is_cover": dtype == "COVER" or bool(cover),
                "is_lock": dtype in ("ZWAVE", "ZIGBEE") or bool(lock),
                "camera_provider": cam_provider,
                "has_camera": bool(cam_provider),
                "camera_snapshot_url": self._door_snapshot_url(door_id, cam_provider),
            }
            st = statuses.get(door_id)
            if st:
                item["status"] = st
            item = self._enrich_cover_door(item, cover_states, ha_reachable_covers)
            item = self._enrich_lock_door(item, lock_states, ha_reachable_locks)
            item = self._enrich_contact_door(item, contact_states, ha_reachable_contacts)
            item = self._enrich_usercode_sync(item)
            item["summary"] = self._summary(door_id)
            out.append(item)
        return {"doors": out}, 200

    def _enrich_cover_door(
        self,
        item: Dict[str, Any],
        cover_states: Optional[Dict[str, str]] = None,
        ha_reachable: Optional[bool] = None,
    ) -> Dict[str, Any]:
        if not item.get("is_cover"):
            return item
        try:
            from edge.ha.covers import apply_cover_status_overlay, cover_snapshot_for_door
        except Exception:
            return item
        snap = cover_snapshot_for_door(
            self.data_dir,
            self.replica,
            item["door_id"],
            states_cache=cover_states,
            ha_reachable=ha_reachable,
        )
        item["ha_cover_entity_id"] = snap.get("ha_cover_entity_id") or item.get(
            "ha_cover_entity_id"
        )
        item["status"] = apply_cover_status_overlay(item.get("status"), snap)
        return item

    def _enrich_lock_door(
        self,
        item: Dict[str, Any],
        lock_states: Optional[Dict[str, str]] = None,
        ha_reachable: Optional[bool] = None,
    ) -> Dict[str, Any]:
        if not item.get("is_lock"):
            return item
        try:
            from edge.ha.locks import (
                apply_lock_status_overlay,
                lock_snapshot_for_door,
                stabilize_lock_snapshot,
            )
        except Exception:
            return item
        st0 = item.get("status") or {}
        snap = lock_snapshot_for_door(
            self.data_dir,
            self.replica,
            item["door_id"],
            states_cache=lock_states,
            ha_reachable=ha_reachable,
            battery_entity_id=st0.get("ha_battery_entity_id"),
            battery_pct=st0.get("battery_pct"),
        )
        snap = stabilize_lock_snapshot(self.runtime, item["door_id"], snap)
        item["ha_lock_entity_id"] = snap.get("ha_lock_entity_id") or item.get(
            "ha_lock_entity_id"
        )
        item["status"] = apply_lock_status_overlay(item.get("status"), snap)
        return item

    def _enrich_contact_door(
        self,
        item: Dict[str, Any],
        contact_states: Optional[Dict[str, str]] = None,
        ha_reachable: Optional[bool] = None,
    ) -> Dict[str, Any]:
        contact = (item.get("ha_contact_entity_id") or "").strip()
        if not contact and not (item.get("status") or {}).get("ha_contact_entity_id"):
            # Still try snapshot — replica may have contact without item field
            pass
        try:
            from edge.ha.contacts import (
                apply_contact_status_overlay,
                contact_entity_for_door,
                contact_snapshot_for_door,
            )
        except Exception:
            return item
        if not contact and not contact_entity_for_door(self.replica, item["door_id"]):
            return item
        snap = contact_snapshot_for_door(
            self.data_dir,
            self.replica,
            item["door_id"],
            states_cache=contact_states,
            ha_reachable=ha_reachable,
        )
        item["ha_contact_entity_id"] = snap.get("ha_contact_entity_id") or item.get(
            "ha_contact_entity_id"
        )
        item["status"] = apply_contact_status_overlay(item.get("status"), snap)
        return item

    def _enrich_usercode_sync(self, item: Dict[str, Any]) -> Dict[str, Any]:
        if not item.get("is_lock"):
            return item
        try:
            from edge.ha.usercode_sync import door_usercode_sync_info, load_edge_pepper
        except Exception:
            return item
        pepper = load_edge_pepper(self.data_dir)
        door_id = item["door_id"]
        deny = False
        try:
            deny = bool(self.runtime.is_deny_all(door_id))
        except Exception:
            deny = bool((item.get("status") or {}).get("deny_all"))
        info = door_usercode_sync_info(
            self.replica,
            door_id,
            pepper=pepper,
            data_dir=self.data_dir,
            deny_all=deny,
        )
        st = dict(item.get("status") or {})
        st["usercode_sync_stale"] = bool(info.get("stale"))
        st["usercode_sync"] = {
            "desired": info.get("desired"),
            "synced": info.get("synced"),
            "failed": info.get("failed"),
            "pending": info.get("pending"),
            "missing_wrap": info.get("missing_wrap"),
            "site_slots": info.get("site_slots"),
            "supported": info.get("supported"),
            "ha_ready": info.get("ha_ready"),
            "note": info.get("note"),
            "deny_all": info.get("deny_all"),
        }
        # Preserve last lock audit across list enrich (in-memory; set by door_usercode_audit).
        cached = getattr(self, "_last_usercode_audit", {}).get(door_id)
        if isinstance(cached, dict):
            st["usercode_audit"] = cached
        else:
            prev_audit = (item.get("status") or {}).get("usercode_audit")
            if isinstance(prev_audit, dict):
                st["usercode_audit"] = prev_audit
        item["status"] = st
        return item

    def _queue_lock_usercode_reconcile(self, door_id: str, *, deny_all: bool) -> None:
        """Background clear/restore CAP PINs after Deny all toggle (Z-Wave)."""
        if self.data_dir is None:
            return
        try:
            from edge.ha.locks import lock_entity_for_door
            from edge.ha.usercode_sync import (
                load_edge_pepper,
                reconcile_door_usercodes,
            )
        except Exception as e:
            print(f"[usercode] deny_all import failed: {e}", file=sys.stderr)
            return
        pepper = load_edge_pepper(self.data_dir)
        if not pepper:
            return
        row = self.replica.execute(
            """
            SELECT door_id, name, door_type, ha_lock_entity_id, site_id
            FROM doors WHERE door_id = ?
            """,
            (door_id,),
        ).fetchone()
        if not row:
            return
        lock = ""
        try:
            lock = str(row["ha_lock_entity_id"] or "").strip()
        except (KeyError, IndexError, TypeError):
            lock = ""
        if not lock:
            lock = lock_entity_for_door(self.replica, door_id)
        if not lock.lower().startswith("lock."):
            return
        if str(row["door_type"] or "").upper() == "ZIGBEE":
            return
        door = {
            "door_id": str(row["door_id"]),
            "name": row["name"],
            "door_type": str(row["door_type"] or "").upper(),
            "ha_lock_entity_id": lock,
            "site_id": row["site_id"],
        }

        def _run() -> None:
            try:
                summary = reconcile_door_usercodes(
                    self.replica,
                    self.data_dir,
                    door,
                    pepper,
                    deny_all=deny_all,
                )
                sets = int(summary.get("set") or 0)
                cleared = int(summary.get("cleared") or 0)
                errors = int(summary.get("errors") or 0)
                if sets or cleared or errors:
                    print(
                        f"[usercode] deny_all={int(deny_all)} door={door_id} "
                        f"set={sets} cleared={cleared} errors={errors}",
                        file=sys.stderr,
                    )
                # Refresh Command badge / PIN counts after clear or restore.
                try:
                    item = {
                        "door_id": door_id,
                        "is_lock": True,
                        "status": self.runtime.get_status(door_id) or {},
                    }
                    item = self._enrich_usercode_sync(item)
                    st = item.get("status") or {}
                    self.hub.publish("door.status", {"door_id": door_id, "status": st})
                except Exception:
                    pass
            except Exception as exc:
                print(f"[usercode] deny_all reconcile failed: {exc}", file=sys.stderr)

        threading.Thread(target=_run, daemon=True).start()

    def door_usercode_sync(
        self, door_id: str
    ) -> Tuple[Dict[str, Any], int]:
        """Force Z-Wave usercode reconcile for one door (Command)."""
        row = self.replica.execute(
            """
            SELECT door_id, name, door_type, ha_lock_entity_id, site_id, is_active, status_flag
            FROM doors WHERE door_id = ?
            """,
            (door_id,),
        ).fetchone()
        if not row:
            return {"error": "Door not found"}, 404
        if (row["status_flag"] or "active") == "deleted" or not row["is_active"]:
            return {"error": "Door inactive"}, 403
        try:
            from edge.ha.usercode_sync import (
                door_usercode_sync_info,
                load_edge_pepper,
                reconcile_door_usercodes,
            )
            from edge.ha.locks import lock_entity_for_door
        except Exception as e:
            return {"error": f"Usercode sync unavailable: {e}"}, 500
        if self.data_dir is None:
            return {"error": "HA data dir missing"}, 500
        pepper = load_edge_pepper(self.data_dir)
        if not pepper:
            return {
                "error": "Credential pepper not on Edge yet — wait for phone-home",
            }, 503
        lock = ""
        try:
            lock = str(row["ha_lock_entity_id"] or "").strip()
        except (KeyError, IndexError, TypeError):
            lock = ""
        if not lock:
            lock = lock_entity_for_door(self.replica, door_id)
        if not lock.lower().startswith("lock."):
            return {"error": "Door has no HA lock mapped"}, 400
        door = {
            "door_id": str(row["door_id"]),
            "name": row["name"],
            "door_type": str(row["door_type"] or "").upper(),
            "ha_lock_entity_id": lock,
            "site_id": row["site_id"],
        }
        deny = bool(self.runtime.is_deny_all(door_id))
        summary = reconcile_door_usercodes(
            self.replica, self.data_dir, door, pepper, deny_all=deny
        )
        info = door_usercode_sync_info(
            self.replica,
            door_id,
            pepper=pepper,
            data_dir=self.data_dir,
            deny_all=deny,
        )
        st = self.runtime.get_status(door_id) or {}
        st = dict(st)
        st["usercode_sync_stale"] = bool(info.get("stale"))
        st["usercode_sync"] = {
            "desired": info.get("desired"),
            "synced": info.get("synced"),
            "failed": info.get("failed"),
            "pending": info.get("pending"),
            "missing_wrap": info.get("missing_wrap"),
            "site_slots": info.get("site_slots"),
            "supported": info.get("supported"),
            "ha_ready": info.get("ha_ready"),
            "note": info.get("note"),
            "deny_all": info.get("deny_all"),
        }
        self.hub.publish("door.status", {"door_id": door_id, "status": st})
        return {
            "ok": True,
            "door_id": door_id,
            "summary": summary,
            "usercode_sync": st["usercode_sync"],
            "status": st,
        }, 200

    def door_usercode_audit(
        self, door_id: str, *, repair: bool = False
    ) -> Tuple[Dict[str, Any], int]:
        """Audit live Z-Wave lock slots vs CAP desired PINs (fingerprint only).

        When repair=True and audit is not ok, force-reprogram CAP slots then re-audit.
        Never returns plaintext PINs.
        """
        row = self.replica.execute(
            """
            SELECT door_id, name, door_type, ha_lock_entity_id, site_id, is_active, status_flag
            FROM doors WHERE door_id = ?
            """,
            (door_id,),
        ).fetchone()
        if not row:
            return {"error": "Door not found"}, 404
        if (row["status_flag"] or "active") == "deleted" or not row["is_active"]:
            return {"error": "Door inactive"}, 403
        try:
            from edge.ha.usercode_sync import (
                audit_door_usercodes,
                door_usercode_sync_info,
                load_edge_pepper,
                reconcile_door_usercodes,
            )
            from edge.ha.locks import lock_entity_for_door
        except Exception as e:
            return {"error": f"Usercode audit unavailable: {e}"}, 500
        if self.data_dir is None:
            return {"error": "HA data dir missing"}, 500
        pepper = load_edge_pepper(self.data_dir)
        if not pepper:
            return {
                "error": "Credential pepper not on Edge yet — wait for phone-home",
            }, 503
        lock = ""
        try:
            lock = str(row["ha_lock_entity_id"] or "").strip()
        except (KeyError, IndexError, TypeError):
            lock = ""
        if not lock:
            lock = lock_entity_for_door(self.replica, door_id)
        if not lock.lower().startswith("lock."):
            return {"error": "Door has no HA lock mapped"}, 400
        door = {
            "door_id": str(row["door_id"]),
            "name": row["name"],
            "door_type": str(row["door_type"] or "").upper(),
            "ha_lock_entity_id": lock,
            "site_id": row["site_id"],
        }
        deny = bool(self.runtime.is_deny_all(door_id))
        audit = audit_door_usercodes(
            self.replica, self.data_dir, door, pepper, deny_all=deny
        )
        repair_summary = None
        if repair and not audit.get("ok") and not audit.get("error"):
            # Stale/pending only (force=False) — RF-friendly; full re-set needs force=True.
            repair_summary = reconcile_door_usercodes(
                self.replica,
                self.data_dir,
                door,
                pepper,
                deny_all=deny,
                force=False,
                rewrite_lock=True,
            )
            audit = audit_door_usercodes(
                self.replica, self.data_dir, door, pepper, deny_all=deny
            )
        elif repair and audit.get("ok"):
            repair_summary = {"skipped": "already_ok"}

        info = door_usercode_sync_info(
            self.replica,
            door_id,
            pepper=pepper,
            data_dir=self.data_dir,
            deny_all=deny,
        )
        st = self.runtime.get_status(door_id) or {}
        st = dict(st)
        st["usercode_sync_stale"] = bool(info.get("stale"))
        st["usercode_sync"] = {
            "desired": info.get("desired"),
            "synced": info.get("synced"),
            "failed": info.get("failed"),
            "pending": info.get("pending"),
            "pending_settle": info.get("pending_settle"),
            "missing_wrap": info.get("missing_wrap"),
            "site_slots": info.get("site_slots"),
            "supported": info.get("supported"),
            "ha_ready": info.get("ha_ready"),
            "note": info.get("note"),
            "deny_all": info.get("deny_all"),
        }
        # Persist compact audit badge fields (no per-slot dump on status bus).
        st["usercode_audit"] = {
            "ok": bool(audit.get("ok")),
            "match_pct": int(audit.get("match_pct") or 0),
            "desired": audit.get("desired"),
            "matched": audit.get("matched"),
            "mismatched": audit.get("mismatched"),
            "missing_on_lock": audit.get("missing_on_lock"),
            "pending_settle": audit.get("pending_settle"),
            "extra_on_lock": audit.get("extra_on_lock"),
            "unverifiable": audit.get("unverifiable"),
            "unassigned": audit.get("unassigned"),
            "blocked_by_slot_1": audit.get("blocked_by_slot_1"),
            "audited_at": audit.get("audited_at"),
            "error": audit.get("error"),
            "repaired": bool(repair and repair_summary is not None),
        }
        if not hasattr(self, "_last_usercode_audit"):
            self._last_usercode_audit = {}
        self._last_usercode_audit[str(door_id)] = st["usercode_audit"]
        self.hub.publish("door.status", {"door_id": door_id, "status": st})
        out: Dict[str, Any] = {
            "ok": True,
            "door_id": door_id,
            "audit": audit,
            "usercode_sync": st["usercode_sync"],
            "usercode_audit": st["usercode_audit"],
            "status": st,
        }
        if repair_summary is not None:
            out["repair"] = repair_summary
        return out, 200

    def door_status(self, door_id: str) -> Tuple[Dict[str, Any], int]:
        try:
            row = self.replica.execute(
                """
                SELECT door_id, name, open_seconds, door_type, ha_cover_entity_id, ha_lock_entity_id,
                       ha_contact_entity_id
                FROM doors WHERE door_id = ?
                """,
                (door_id,),
            ).fetchone()
        except Exception:
            row = self.replica.execute(
                """
                SELECT door_id, name, open_seconds, door_type, ha_cover_entity_id
                FROM doors WHERE door_id = ?
                """,
                (door_id,),
            ).fetchone()
        if not row:
            return {"error": "Door not found"}, 404
        st = self.runtime.get_status(door_id)
        if not st:
            self.runtime.seed_from_replica(self.replica)
            st = self.runtime.get_status(door_id)
        if not st:
            return {"error": "Door runtime missing"}, 404
        cover = ""
        lock = ""
        try:
            cover = str(row["ha_cover_entity_id"] or "").strip()
        except (KeyError, IndexError, TypeError):
            cover = ""
        try:
            lock = str(row["ha_lock_entity_id"] or "").strip()
        except (KeyError, IndexError, TypeError):
            lock = ""
        try:
            contact = str(row["ha_contact_entity_id"] or "").strip()
        except (KeyError, IndexError, TypeError):
            contact = ""
        dtype = str(row["door_type"] or "").upper() if "door_type" in row.keys() else ""
        item = {
            "door_id": door_id,
            "name": row["name"],
            "door_type": row["door_type"] if "door_type" in row.keys() else None,
            "ha_cover_entity_id": cover or None,
            "ha_lock_entity_id": lock or None,
            "ha_contact_entity_id": contact or None,
            "is_cover": dtype == "COVER" or bool(cover),
            "is_lock": dtype in ("ZWAVE", "ZIGBEE") or bool(lock),
            "status": st,
            "open_seconds": self._open_seconds(row),
        }
        item = self._enrich_cover_door(item)
        item = self._enrich_lock_door(item)
        item = self._enrich_contact_door(item)
        item = self._enrich_usercode_sync(item)
        return {
            "door_id": door_id,
            "name": row["name"],
            "status": item.get("status") or st,
            "summary": self._summary(door_id),
            "open_seconds": self._open_seconds(row),
            "door_type": item.get("door_type"),
            "ha_cover_entity_id": item.get("ha_cover_entity_id"),
            "ha_lock_entity_id": item.get("ha_lock_entity_id"),
            "ha_contact_entity_id": item.get("ha_contact_entity_id"),
            "is_cover": item.get("is_cover"),
            "is_lock": item.get("is_lock"),
        }, 200

    def door_recent(self, door_id: str) -> Tuple[Dict[str, Any], int]:
        row = self.replica.execute(
            "SELECT door_id, name FROM doors WHERE door_id = ?", (door_id,)
        ).fetchone()
        if not row:
            return {"error": "Door not found"}, 404
        return {
            "door_id": door_id,
            "name": row["name"],
            "events": self.recent.recent(door_id, 5),
            "summary": self._summary(door_id),
        }, 200

    def record_access_for_command(self, evt: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Write recent ring + SSE after a local decision (non-blocking caller)."""
        door_id = evt.get("door_id")
        if not door_id:
            return None
        entry = self.recent.record(str(door_id), evt)
        summary = self._summary(str(door_id))
        self.hub.publish(
            "door.event",
            {"door_id": str(door_id), "event": entry, "summary": summary},
        )
        return entry

    def _record_ha_unlock_denied(
        self,
        row,
        reason: str,
        *,
        user_id: Optional[int] = None,
        user_name: Optional[str] = None,
    ) -> None:
        evt = {
            "door_id": row["door_id"],
            "door_name": row["name"],
            "granted": False,
            "reason": reason or "Access denied",
            "user_id": user_id,
            "user_hint": user_name or "Home Assistant",
            "source": "Home Assistant",
            "duration_ms": 0,
            "customer_id": row["customer_id"],
            "site_id": row["site_id"],
            "kind": "ha_unlock_denied",
            "badge": "denied",
        }
        self.event_enqueue(evt)
        self.record_access_for_command(evt)

    def _authorize_ha_unlock(self, row, body: Dict[str, Any]):
        """Resolve the HA actor within the door tenant and run normal door ACL."""
        ha_uid = (body.get("ha_user_id") or "").strip()
        if not ha_uid:
            reason = "Home Assistant user is not linked to a CAP user"
            self._record_ha_unlock_denied(row, reason)
            return None, None, (
                {"error": reason, "code": "ha_user_unlinked"},
                403,
            )

        try:
            urow = self.replica.execute(
                """
                SELECT user_id, name, first_name, last_name, username,
                       is_active, status_flag
                FROM users
                WHERE customer_id = ?
                  AND LOWER(TRIM(COALESCE(ha_user_id, ''))) = LOWER(?)
                  AND (status_flag IS NULL OR status_flag != 'deleted')
                LIMIT 1
                """,
                (row["customer_id"], ha_uid),
            ).fetchone()
        except Exception:
            urow = None
        if not urow or not urow["is_active"]:
            reason = "Home Assistant user is not linked to a CAP user"
            self._record_ha_unlock_denied(row, reason)
            return None, None, (
                {"error": reason, "code": "ha_user_unlinked"},
                403,
            )

        acl_user_id = int(urow["user_id"])
        acl_user_name = (
            (urow["name"] or "").strip()
            or f"{(urow['first_name'] or '').strip()} {(urow['last_name'] or '').strip()}".strip()
            or (urow["username"] or "").strip()
            or f"User {acl_user_id}"
        )
        try:
            from access_evaluate import (
                SqliteParamCursor,
                evaluate_door_access,
                normalize_site_timezone,
            )

            cur = SqliteParamCursor(self.replica)
            cur.execute(
                """
                SELECT 1 AS ok
                FROM users u
                WHERE u.user_id = %s
                  AND u.customer_id = %s
                  AND (
                        u.primary_site_id = %s
                     OR EXISTS (
                            SELECT 1 FROM user_site_access usa
                            WHERE usa.user_id = u.user_id AND usa.site_id = %s
                        )
                  )
                LIMIT 1
                """,
                (
                    acl_user_id,
                    row["customer_id"],
                    row["site_id"],
                    row["site_id"],
                ),
            )
            if not cur.fetchone():
                reason = "User not assigned to this site"
                self._record_ha_unlock_denied(
                    row,
                    reason,
                    user_id=acl_user_id,
                    user_name=acl_user_name,
                )
                return None, None, (
                    {"error": reason, "code": "ha_acl_denied", "granted": False},
                    403,
                )

            try:
                srow = self.replica.execute(
                    "SELECT timezone FROM sites WHERE site_id = ? AND customer_id = ?",
                    (row["site_id"], row["customer_id"]),
                ).fetchone()
                site_tz = normalize_site_timezone(
                    srow["timezone"] if srow else None
                )
            except Exception:
                site_tz = normalize_site_timezone(None)
            granted, reason, _trace = evaluate_door_access(
                cur, acl_user_id, row["door_id"], site_timezone=site_tz
            )
            if not granted:
                self._record_ha_unlock_denied(
                    row,
                    reason or "Access denied",
                    user_id=acl_user_id,
                    user_name=acl_user_name,
                )
                return None, None, (
                    {
                        "error": reason or "Access denied",
                        "code": "ha_acl_denied",
                        "granted": False,
                    },
                    403,
                )
        except Exception as e:
            print(
                f"[command] HA ACL check failed door={row['door_id']}: {e}",
                flush=True,
            )
            return None, None, (
                {"error": "Access check failed", "code": "ha_acl_error"},
                500,
            )
        return acl_user_id, acl_user_name, None

    def door_open(self, door_id: str, body: Dict[str, Any]) -> Tuple[Dict[str, Any], int]:
        row = self.replica.execute(
            """
            SELECT door_id, name, site_id, customer_id, is_active, status_flag, open_seconds
            FROM doors WHERE door_id = ?
            """,
            (door_id,),
        ).fetchone()
        if not row:
            return {"error": "Door not found"}, 404
        if (row["status_flag"] or "active") == "deleted" or not row["is_active"]:
            return {"error": "Door inactive"}, 403
        if self.runtime.is_deny_all(door_id):
            return {"error": "Deny all access is on for this door"}, 403
        raw_source = (body.get("source") or "").strip()
        if raw_source.lower() in ("home assistant", "ha", "home_assistant"):
            source = "Home Assistant"
        elif raw_source:
            source = raw_source[:64]
        else:
            source = "CAP Command"

        # Companion / HA UI unlock: require linked CAP user + ACL (no silent bypass).
        acl_user_id = None
        acl_user_name = None
        if source == "Home Assistant":
            acl_user_id, acl_user_name, auth_error = self._authorize_ha_unlock(
                row, body
            )
            if auth_error:
                return auth_error

        default_sec = self._open_seconds(row)
        try:
            seconds = float(
                body["seconds"] if body.get("seconds") is not None else default_sec
            )
        except (TypeError, ValueError):
            seconds = default_sec
        cover_mapped = False
        cover_entity = None
        lock_mapped = False
        lock_entity = None
        try:
            from edge.ha.covers import cover_entity_for_door, open_ha_cover

            cover_mapped = bool(cover_entity_for_door(self.replica, door_id))
            if cover_mapped and self.data_dir is not None:
                acted, detail, _body = open_ha_cover(
                    self.data_dir, self.replica, door_id
                )
                if acted:
                    cover_entity = detail
                else:
                    print(
                        f"[command] ha cover open failed door={door_id} detail={detail}",
                        flush=True,
                    )
        except Exception as e:
            print(f"[command] ha cover open error door={door_id}: {e}", flush=True)
        try:
            from edge.ha.locks import lock_entity_for_door, queue_lock_service

            lock_mapped = bool(lock_entity_for_door(self.replica, door_id))
            if lock_mapped and self.data_dir is not None:
                accepted, detail = queue_lock_service(
                    self.data_dir, self.replica, door_id, "unlock", log=print
                )
                if accepted:
                    lock_entity = detail
                else:
                    print(
                        f"[command] ha lock unlock queue failed door={door_id} detail={detail}",
                        flush=True,
                    )
        except Exception as e:
            print(f"[command] ha lock unlock error door={door_id}: {e}", flush=True)
        # Bay/cover/lock doors: never queue ESP32 strike pulse.
        st = self.runtime.remote_open(
            door_id,
            seconds=seconds,
            source=source,
            queue_board_pulse=not (cover_mapped or lock_mapped),
        )
        if not st:
            return {"error": "Door runtime missing"}, 404
        if acl_user_name:
            person = acl_user_name
        else:
            person = (body.get("user_hint") or body.get("actor") or "").strip()
        if source == "Home Assistant":
            if person.lower() in (
                "command",
                "cap command",
                "dashboard",
                "edge",
                "home assistant",
                "ha",
                "home_assistant",
                "",
            ):
                person = "Home Assistant"
            label = f"HA · {person}"
        else:
            if person.lower() in ("command", "cap command", "dashboard", "edge", ""):
                person = "Command operator"
            label = f"Command · {person}"
        uid = acl_user_id
        if uid is None:
            uid = self.resolve_actor_user_id(
                user_id=body.get("user_id"),
                username=body.get("username"),
                display_name=person,
            )
        # Fall back to Assist-login operator identity (door-agnostic).
        if uid is None and self.data_dir is not None:
            try:
                from edge.command_operator import operator_user_id

                uid = operator_user_id(self.data_dir)
            except Exception:
                pass
        photo_uid = body.get("photo_user_id")
        try:
            photo_uid = int(photo_uid) if photo_uid is not None else None
        except (TypeError, ValueError):
            photo_uid = None
        if photo_uid is None:
            photo_uid = uid
        if photo_uid is not None and self.data_dir is not None:
            # Prefer pictured site identity when the session uid has no photo.
            pictured = self.resolve_actor_user_id(
                user_id=photo_uid,
                username=body.get("username"),
                display_name=person,
            )
            if pictured is not None:
                photo_uid = pictured
                if uid is None:
                    uid = pictured
        photo_url = self.ensure_user_photo(photo_uid) if photo_uid is not None else None
        if photo_uid is not None and self.data_dir is not None:
            try:
                from edge.command_operator import save_operator

                save_operator(
                    self.data_dir,
                    user_id=photo_uid,
                    name=person,
                    photo_url=photo_url,
                )
            except Exception:
                pass
        evt = {
            "door_id": door_id,
            "door_name": row["name"],
            "granted": True,
            "reason": (
                f"Remote open cover {cover_entity}"
                if cover_entity
                else (
                    f"Remote unlock lock {lock_entity}"
                    if lock_entity
                    else f"Remote open ({seconds:.0f}s)"
                )
            ),
            "user_hint": label,
            "user_id": photo_uid or uid,
            "photo_url": photo_url,
            "source": source,
            "duration_ms": 0,
            "customer_id": row["customer_id"],
            "site_id": row["site_id"],
            "kind": "remote_open",
        }
        if cover_entity:
            evt["ha_cover_entity_id"] = cover_entity
        if lock_entity:
            evt["ha_lock_entity_id"] = lock_entity
        self.event_enqueue(evt)
        recorded = self.record_access_for_command(evt) or {}
        event_id = recorded.get("id")
        summary = self._summary(str(door_id))
        effective_uid = photo_uid or uid
        if effective_uid is not None:
            summary["last_user_id"] = effective_uid
        if photo_url:
            summary["photo_url"] = photo_url
        print(
            f"[command] door_open door={door_id} user_id={effective_uid} "
            f"photo={'yes' if photo_url else 'no'} actor={person!r}",
            flush=True,
        )
        # Only one Command SSE for unlock chrome; door.event already carries summary.
        if cover_mapped:
            try:
                from edge.ha.covers import apply_cover_status_overlay, cover_snapshot_for_door

                snap = cover_snapshot_for_door(self.data_dir, self.replica, door_id)
                if cover_entity and not snap.get("ha_cover_state"):
                    snap = dict(snap)
                    snap["ha_cover_state"] = "opening"
                    snap["ha_online"] = True
                    snap["ha_reachable"] = True
                st = apply_cover_status_overlay(st, snap)
            except Exception:
                pass
        if lock_mapped:
            try:
                from edge.ha.locks import (
                    apply_lock_status_overlay,
                    lock_snapshot_for_door,
                    stabilize_lock_snapshot,
                )

                snap = lock_snapshot_for_door(self.data_dir, self.replica, door_id)
                if lock_entity and not snap.get("ha_lock_state"):
                    snap = dict(snap)
                    snap["ha_lock_state"] = "unlocking"
                    snap["ha_online"] = True
                    snap["ha_reachable"] = True
                snap = stabilize_lock_snapshot(self.runtime, door_id, snap)
                st = apply_lock_status_overlay(st, snap)
            except Exception:
                pass
        self.hub.publish(
            "door.status",
            {"door_id": door_id, "status": st, "summary": summary},
        )
        out = {
            "ok": True,
            "door_id": door_id,
            "source": source,
            "status": st,
            "open_seconds": seconds,
            "summary": summary,
            "user_id": effective_uid,
            "photo_url": summary.get("photo_url"),
        }
        if cover_entity:
            out["ha_cover_entity_id"] = cover_entity
            out["opened_via"] = "ha_cover"
        if lock_entity:
            out["ha_lock_entity_id"] = lock_entity
            out["opened_via"] = "ha_lock"
        try:
            self.schedule_camera_snapshot(
                door_id,
                user_id=effective_uid,
                source=source,
                kind="command_open",
                event_id=event_id,
            )
        except Exception:
            pass
        return out, 200

    def _ha_lock_finished(
        self,
        door_id: str,
        row,
        lock_action: str,
        acted: bool,
        detail: str,
        body: Optional[Dict[str, Any]],
        *,
        source: str,
        default_hint: str,
    ) -> None:
        """Background HA lock call finished — audit + push true state to Command."""
        body = body or {}
        try:
            from edge.ha.locks import (
                apply_lock_status_overlay,
                lock_snapshot_for_door,
                stabilize_lock_snapshot,
            )
        except Exception as e:
            print(f"[command] ha lock finish import error door={door_id}: {e}", flush=True)
            return

        st = self.runtime.get_status(door_id) or {}
        snap = lock_snapshot_for_door(self.data_dir, self.replica, door_id)
        if acted:
            if not snap.get("ha_lock_state"):
                snap = dict(snap)
                snap["ha_lock_state"] = (
                    "unlocked" if lock_action == "unlock" else "locked"
                )
                snap["ha_online"] = True
                snap["ha_reachable"] = True
            snap = stabilize_lock_snapshot(self.runtime, door_id, snap)
            st = apply_lock_status_overlay(st, snap)
            kind = "remote_open" if lock_action == "unlock" else "lock"
            reason = f"Lock {lock_action} {detail}"
            evt = {
                "door_id": door_id,
                "door_name": row["name"] if row is not None else door_id,
                "granted": True,
                "reason": reason,
                "user_id": body.get("user_id"),
                "user_hint": body.get("user_hint") or default_hint,
                "source": source,
                "duration_ms": 0,
                "customer_id": row["customer_id"] if row is not None else None,
                "site_id": row["site_id"] if row is not None else None,
                "kind": kind,
                "ha_lock_entity_id": detail,
            }
            try:
                self.event_enqueue(evt)
                self.record_access_for_command(evt)
            except Exception as e:
                print(f"[command] ha lock event error door={door_id}: {e}", flush=True)
        else:
            print(
                f"[command] ha lock {lock_action} failed door={door_id} detail={detail}",
                flush=True,
            )
            # Prefer live HA state so UI does not stick on unlocking…
            if not snap.get("ha_lock_state"):
                snap = {
                    "ha_lock_entity_id": detail if detail and "." in str(detail) else None,
                    "ha_lock_state": "locked" if lock_action == "unlock" else "unlocked",
                    "ha_online": False,
                    "ha_reachable": False,
                }
            snap = stabilize_lock_snapshot(self.runtime, door_id, snap)
            st = apply_lock_status_overlay(st, snap)

        try:
            self.hub.publish("door.status", {"door_id": door_id, "status": st})
        except Exception as e:
            print(f"[command] ha lock status publish error door={door_id}: {e}", flush=True)

    def door_control(
        self, door_id: str, body: Dict[str, Any]
    ) -> Tuple[Dict[str, Any], int]:
        """Held unlock/lock, cover open/close, and deny-all (Command)."""
        row = self.replica.execute(
            "SELECT door_id, name, site_id, customer_id, is_active, status_flag FROM doors WHERE door_id = ?",
            (door_id,),
        ).fetchone()
        if not row:
            return {"error": "Door not found"}, 404
        if (row["status_flag"] or "active") == "deleted" or not row["is_active"]:
            return {"error": "Door inactive"}, 403

        raw_source = (body.get("source") or "").strip()
        if raw_source.lower() in ("home assistant", "ha", "home_assistant"):
            source = "Home Assistant"
            default_hint = "Home Assistant"
            reason_lock = "Locked (Home Assistant)"
        elif raw_source:
            source = raw_source[:64]
            default_hint = source
            reason_lock = f"Locked ({source})"
        else:
            source = "CAP Command"
            default_hint = "Command operator"
            reason_lock = "Locked (Command)"

        cover_action = (body.get("cover_action") or "").strip().lower()
        lock_action = (body.get("lock_action") or "").strip().lower()
        ha_unlock_requested = (
            cover_action == "open"
            or lock_action == "unlock"
            or (
                "held_unlocked" in body
                and bool(body.get("held_unlocked"))
            )
            or (
                "deny_all" in body
                and not bool(body.get("deny_all"))
            )
        )
        if source == "Home Assistant" and ha_unlock_requested:
            acl_user_id, acl_user_name, auth_error = self._authorize_ha_unlock(
                row, body
            )
            if auth_error:
                return auth_error
            body["user_id"] = acl_user_id
            body["user_hint"] = acl_user_name

        st = self.runtime.get_status(door_id)
        if not st:
            self.runtime.seed_from_replica(self.replica)
            st = self.runtime.get_status(door_id)
        if not st:
            return {"error": "Door runtime missing"}, 404

        changed = []

        if cover_action in ("open", "close"):
            try:
                from edge.ha.covers import (
                    apply_cover_status_overlay,
                    close_ha_cover,
                    cover_entity_for_door,
                    cover_snapshot_for_door,
                    open_ha_cover,
                )
            except Exception as e:
                return {"error": f"HA cover unavailable: {e}"}, 500
            if not cover_entity_for_door(self.replica, door_id):
                return {"error": "Door has no HA cover mapped"}, 400
            if self.data_dir is None:
                return {"error": "HA data dir missing"}, 500
            if cover_action == "open":
                acted, detail, _body = open_ha_cover(
                    self.data_dir, self.replica, door_id
                )
                kind = "remote_open"
                reason = f"Cover open {detail}" if acted else f"Cover open failed ({detail})"
            else:
                acted, detail, _body = close_ha_cover(
                    self.data_dir, self.replica, door_id
                )
                kind = "cover_close"
                reason = f"Cover close {detail}" if acted else f"Cover close failed ({detail})"
            if not acted:
                return {"error": reason, "detail": detail}, 502
            changed.append(f"cover_{cover_action}")
            snap = cover_snapshot_for_door(self.data_dir, self.replica, door_id)
            if not snap.get("ha_cover_state"):
                snap = dict(snap)
                snap["ha_cover_state"] = "opening" if cover_action == "open" else "closing"
                snap["ha_online"] = True
                snap["ha_reachable"] = True
            else:
                # Optimistically reflect motion until next poll.
                snap = dict(snap)
                if cover_action == "open" and snap.get("ha_cover_state") == "closed":
                    snap["ha_cover_state"] = "opening"
                if cover_action == "close" and snap.get("ha_cover_state") == "open":
                    snap["ha_cover_state"] = "closing"
            st = apply_cover_status_overlay(st, snap)
            evt = {
                "door_id": door_id,
                "door_name": row["name"],
                "granted": True,
                "reason": reason,
                "user_id": body.get("user_id"),
                "user_hint": body.get("user_hint") or default_hint,
                "source": source,
                "duration_ms": 0,
                "customer_id": row["customer_id"],
                "site_id": row["site_id"],
                "kind": kind,
                "ha_cover_entity_id": detail,
            }
            self.event_enqueue(evt)
            self.record_access_for_command(evt)

        if lock_action in ("unlock", "lock") and "cover_action" not in body:
            try:
                from edge.ha.locks import (
                    apply_lock_status_overlay,
                    lock_entity_for_door,
                    queue_lock_service,
                )
            except Exception as e:
                return {"error": f"HA lock unavailable: {e}"}, 500
            if not lock_entity_for_door(self.replica, door_id):
                return {"error": "Door has no HA lock mapped"}, 400
            if self.data_dir is None:
                return {"error": "HA data dir missing"}, 500

            # HA REST blocks until Z-Wave finishes (often 30–90s). Queue the call
            # and return optimistic locking/unlocking so Command stays interactive.
            row_snap = {
                "name": row["name"],
                "customer_id": row["customer_id"],
                "site_id": row["site_id"],
            }
            body_snap = dict(body or {})
            action_snap = lock_action
            source_snap = source
            hint_snap = default_hint

            def _on_lock_done(acted, d, _b, _door=door_id):
                self._ha_lock_finished(
                    _door,
                    row_snap,
                    action_snap,
                    acted,
                    d,
                    body_snap,
                    source=source_snap,
                    default_hint=hint_snap,
                )

            accepted, detail = queue_lock_service(
                self.data_dir,
                self.replica,
                door_id,
                lock_action,
                log=print,
                on_done=_on_lock_done,
            )
            if not accepted:
                if detail == "cap_access_proxy_lock":
                    return {
                        "error": (
                            "Door is mapped to a CAP Access lock entity — "
                            "remap Configure Door to the Z-Wave/Zigbee lock"
                        ),
                        "detail": detail,
                    }, 502
                return {
                    "error": f"Lock {lock_action} failed ({detail})",
                    "detail": detail,
                }, 502

            changed.append(f"lock_{lock_action}")
            snap = {
                "ha_lock_entity_id": detail,
                "ha_lock_state": (
                    "unlocking" if lock_action == "unlock" else "locking"
                ),
                "ha_online": True,
                "ha_reachable": True,
            }
            st = apply_lock_status_overlay(st, snap)
            # Access event + final state published when HA/Z-Wave finishes.

        if "held_unlocked" in body and "cover_action" not in body and "lock_action" not in body:
            held = bool(body.get("held_unlocked"))
            st = self.runtime.set_held_unlocked(door_id, held, source=source)
            changed.append("held_unlock" if held else "lock")
            evt = {
                "door_id": door_id,
                "door_name": row["name"],
                "granted": True,
                "reason": "Held unlock" if held else reason_lock,
                "user_id": body.get("user_id"),
                "user_hint": body.get("user_hint") or default_hint,
                "source": source,
                "duration_ms": 0,
                "customer_id": row["customer_id"],
                "site_id": row["site_id"],
                "kind": "held_unlock" if held else "lock",
            }
            self.event_enqueue(evt)
            self.record_access_for_command(evt)

        if "deny_all" in body:
            deny = bool(body.get("deny_all"))
            st = self.runtime.set_deny_all(door_id, deny)
            changed.append("deny_all_on" if deny else "deny_all_off")
            evt = {
                "door_id": door_id,
                "door_name": row["name"],
                "granted": False,
                "reason": "Deny all access ON" if deny else "Deny all access OFF",
                "user_id": body.get("user_id"),
                "user_hint": body.get("user_hint") or default_hint,
                "source": source,
                "duration_ms": 0,
                "customer_id": row["customer_id"],
                "site_id": row["site_id"],
                "kind": "deny_all",
                "badge": None,
            }
            self.event_enqueue(evt)
            self.record_access_for_command(evt)
            # Z-Wave: clear CAP keypad codes on, restore them off (slot 1 untouched).
            try:
                from edge.ha.locks import lock_entity_for_door

                if lock_entity_for_door(self.replica, door_id):
                    self._queue_lock_usercode_reconcile(door_id, deny_all=deny)
            except Exception:
                pass

        if not changed:
            return {"error": "No control fields (cover_action, lock_action, held_unlocked, deny_all)"}, 400

        # Re-enrich cover/lock presentation after any control change.
        # Skip lock re-fetch when we just queued HA lock — keep optimistic
        # locking/unlocking until the background call finishes.
        lock_queued = any(str(c).startswith("lock_") for c in changed)
        try:
            from edge.ha.covers import cover_entity_for_door

            if cover_entity_for_door(self.replica, door_id):
                item = {
                    "door_id": door_id,
                    "is_cover": True,
                    "status": st,
                }
                item = self._enrich_cover_door(item)
                st = item.get("status") or st
        except Exception:
            pass
        if not lock_queued:
            try:
                from edge.ha.locks import lock_entity_for_door

                if lock_entity_for_door(self.replica, door_id):
                    item = {
                        "door_id": door_id,
                        "is_lock": True,
                        "status": st,
                    }
                    item = self._enrich_lock_door(item)
                    st = item.get("status") or st
            except Exception:
                pass

        self.hub.publish("door.status", {"door_id": door_id, "status": st})
        return {"ok": True, "door_id": door_id, "status": st, "changed": changed}, 200

    def door_telemetry(
        self, door_id: str, body: Dict[str, Any]
    ) -> Tuple[Dict[str, Any], int]:
        row = self.replica.execute(
            "SELECT door_id, name FROM doors WHERE door_id = ?", (door_id,)
        ).fetchone()
        if not row:
            return {"error": "Door not found"}, 404
        online = body.get("online")
        contact = body.get("contact_open")
        if "contact" in body and contact is None:
            contact = body.get("contact")
        st = self.runtime.apply_telemetry(
            door_id,
            online=None if online is None else bool(online),
            contact_open=None if contact is None else bool(contact),
            rex=bool(body.get("rex")) if "rex" in body else None,
        )
        if not st:
            self.runtime.seed_from_replica(self.replica)
            st = self.runtime.apply_telemetry(
                door_id,
                online=None if online is None else bool(online),
                contact_open=None if contact is None else bool(contact),
                rex=bool(body.get("rex")) if "rex" in body else None,
            )
        if not st:
            return {"error": "Door runtime missing"}, 404
        self.hub.publish("door.status", {"door_id": door_id, "status": st})
        return {"ok": True, "door_id": door_id, "status": st}, 200

    def _local_snapshot_path(self, door_id: str):
        from pathlib import Path

        root = Path(self.data_dir or ".") / "camera_snapshots"
        return root / f"{door_id}.jpg"

    def _door_snapshot_url(self, door_id: str, cam_provider) -> Optional[str]:
        """Cache-busted still URL when a local JPEG exists (mtime in query)."""
        if not cam_provider:
            return None
        path = self._local_snapshot_path(door_id)
        if not path.is_file():
            return None
        try:
            mtime = int(path.stat().st_mtime)
        except OSError:
            mtime = 0
        return f"/api/doors/{door_id}/camera/snapshot?t={mtime}"

    def _local_grant_still_path(self, door_id: str):
        from pathlib import Path

        root = Path(self.data_dir or ".") / "camera_snapshots" / "grants"
        return root / f"{door_id}.jpg"

    def _local_grant_meta_path(self, door_id: str):
        from pathlib import Path

        root = Path(self.data_dir or ".") / "camera_snapshots" / "grants"
        return root / f"{door_id}.json"

    def _local_event_still_path(self, door_id: str, event_id: str):
        from pathlib import Path

        safe_door = "".join(
            ch if ch.isalnum() or ch in "-_" else "_" for ch in str(door_id)
        )[:128]
        safe_eid = "".join(
            ch if ch.isalnum() or ch in "-_" else "_" for ch in str(event_id)
        )[:128]
        root = (
            Path(self.data_dir or ".")
            / "camera_snapshots"
            / "events"
            / safe_door
        )
        return root / f"{safe_eid}.jpg"

    def schedule_camera_snapshot(
        self,
        door_id: str,
        *,
        user_id=None,
        source: str = "edge",
        kind: str = "snapshot",
        user_hint: str = "",
        door_name: str = "",
        event_id: str = "",
    ) -> None:
        """Async still capture — never blocks unlock."""

        def _run() -> None:
            try:
                self.capture_camera_snapshot(
                    door_id,
                    user_id=user_id,
                    source=source,
                    kind=kind,
                    upload=True,
                    user_hint=user_hint,
                    door_name=door_name,
                    event_id=event_id,
                )
            except Exception as e:
                print(f"[camera] snapshot failed door={door_id}: {e}", file=sys.stderr)

        threading.Thread(target=_run, daemon=True, name=f"cam-{door_id}").start()

    def capture_camera_snapshot(
        self,
        door_id: str,
        *,
        user_id=None,
        source: str = "edge",
        kind: str = "snapshot",
        upload: bool = True,
        user_hint: str = "",
        door_name: str = "",
        event_id: str = "",
    ) -> Tuple[Dict[str, Any], int]:
        from edge.camera import camera_config_from_door_row, grab_snapshot

        try:
            row = self.replica.execute(
                """
                SELECT door_id, name, camera_provider, camera_config_json
                FROM doors WHERE door_id = ?
                """,
                (door_id,),
            ).fetchone()
        except Exception:
            # Older replica without name column — fall back.
            try:
                row = self.replica.execute(
                    """
                    SELECT door_id, camera_provider, camera_config_json
                    FROM doors WHERE door_id = ?
                    """,
                    (door_id,),
                ).fetchone()
            except Exception:
                return {"error": "Camera columns missing — wait for replica"}, 503
        if not row:
            return {"error": "Door not found"}, 404
        provider, cfg = camera_config_from_door_row(row)
        if not provider:
            return {"error": "No camera configured"}, 404
        jpeg, detail = grab_snapshot(
            provider, cfg, data_dir=self.data_dir, timeout=8.0
        )
        if not jpeg:
            return {"error": f"Snapshot failed: {detail}"}, 502
        at = time.time()
        kind_l = (kind or "snapshot").strip().lower() or "snapshot"
        door_label = (door_name or "").strip()
        if not door_label:
            try:
                door_label = str(row["name"] or "").strip()
            except Exception:
                door_label = ""
        door_label = door_label or str(door_id)
        stamped = False
        # Stamp entry/archive captures (grant, local unlock, etc.) — not bare thumbs.
        try:
            from edge.image_stamp import (
                grant_stamp_lines,
                should_stamp_kind,
                stamp_jpeg,
            )

            do_stamp = should_stamp_kind(kind_l) or (
                bool(str(event_id or "").strip()) and kind_l != "snapshot"
            )
            if do_stamp:
                jpeg = stamp_jpeg(
                    jpeg,
                    lines=grant_stamp_lines(
                        door_id=str(door_id),
                        door_name=str(door_label or ""),
                        user_id=user_id,
                        user_hint=user_hint or "",
                        kind=kind_l,
                        at=at,
                    ),
                )
                stamped = True
        except Exception as e:
            print(f"[camera] stamp skipped door={door_id}: {e}", file=sys.stderr)
        path = self._local_snapshot_path(door_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(jpeg)
        grant_url = None
        if kind_l == "grant":
            gpath = self._local_grant_still_path(door_id)
            gpath.parent.mkdir(parents=True, exist_ok=True)
            gpath.write_bytes(jpeg)
            meta = {
                "door_id": str(door_id),
                "user_id": user_id,
                "user_hint": (user_hint or "")[:128] or None,
                "source": (source or "")[:64] or None,
                "kind": "grant",
                "at": at,
            }
            try:
                self._local_grant_meta_path(door_id).write_text(
                    json.dumps(meta), encoding="utf-8"
                )
            except Exception:
                pass
            grant_url = f"/api/doors/{door_id}/camera/grant_still?t={int(at)}"
        event_still_url = None
        eid = str(event_id or "").strip()
        # Per-event stills for Command Last 5 whenever we have an event id
        # (skip bare operator "snapshot" jobs with no event).
        if eid and kind_l != "snapshot":
            epath = self._local_event_still_path(door_id, eid)
            epath.parent.mkdir(parents=True, exist_ok=True)
            epath.write_bytes(jpeg)
            still_path = f"/api/doors/{door_id}/camera/event_still/{eid}"
            event_still_url = f"{still_path}?t={int(at)}"
            try:
                self.recent.attach_still(str(door_id), eid, still_path)
            except Exception as e:
                print(
                    f"[camera] attach still failed door={door_id}: {e}",
                    file=sys.stderr,
                )
        self.hub.publish(
            "door.camera",
            {
                "door_id": door_id,
                "snapshot_url": f"/api/doors/{door_id}/camera/snapshot?t={int(at)}",
                "grant_still_url": grant_url,
                "event_id": eid or None,
                "event_still_url": event_still_url,
                "kind": kind_l,
                "user_id": user_id,
                "at": at,
            },
        )
        if upload:
            stamped_flag = stamped

            def _bg_upload():
                try:
                    self._upload_snapshot_to_cloud(
                        door_id,
                        jpeg,
                        user_id=user_id,
                        source=source,
                        kind=kind_l,
                        stamped=stamped_flag,
                    )
                except Exception as e:
                    print(
                        f"[camera] upload failed door={door_id}: {e}",
                        file=sys.stderr,
                    )

            threading.Thread(
                target=_bg_upload, daemon=True, name=f"cam-up-{door_id}"
            ).start()
        return {
            "ok": True,
            "door_id": door_id,
            "bytes": len(jpeg),
            "detail": detail,
            "kind": kind_l,
            "snapshot_url": f"/api/doors/{door_id}/camera/snapshot",
            "grant_still_url": (
                f"/api/doors/{door_id}/camera/grant_still" if kind_l == "grant" else None
            ),
            "event_id": eid or None,
            "event_still_url": event_still_url,
        }, 200

    def get_grant_still_bytes(
        self, door_id: str
    ) -> Tuple[Optional[bytes], int, str]:
        path = self._local_grant_still_path(door_id)
        if path.is_file():
            return path.read_bytes(), 200, "image/jpeg"
        return None, 404, "application/json"

    def get_event_still_bytes(
        self, door_id: str, event_id: str
    ) -> Tuple[Optional[bytes], int, str]:
        eid = str(event_id or "").strip()
        if not eid:
            return None, 404, "application/json"
        path = self._local_event_still_path(door_id, eid)
        if path.is_file():
            return path.read_bytes(), 200, "image/jpeg"
        return None, 404, "application/json"

    def grant_compare(self, door_id: str) -> Tuple[Dict[str, Any], int]:
        """Account photo + latest grant still URLs for Fraud Assist A."""
        summary = self._summary(door_id)
        uid = self._coerce_user_id(summary.get("last_user_id"))
        meta: Dict[str, Any] = {}
        mpath = self._local_grant_meta_path(door_id)
        if mpath.is_file():
            try:
                raw = json.loads(mpath.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    meta = raw
            except Exception:
                meta = {}
        meta_uid = self._coerce_user_id(meta.get("user_id"))
        if meta_uid is not None:
            uid = meta_uid
        has_still = self._local_grant_still_path(door_id).is_file()
        photo_url = None
        has_photo = False
        if uid is not None:
            photo_url = self._photo_url_for_user(uid)
            has_photo = bool(photo_url) or (
                self.data_dir is not None
                and bool(command_photo_url(self.data_dir, uid))
            )
            if not photo_url and has_photo:
                photo_url = f"/api/command/user_photos/{uid}"
        at = meta.get("at")
        if at is None and has_still:
            try:
                at = self._local_grant_still_path(door_id).stat().st_mtime
            except Exception:
                at = None
        return (
            {
                "door_id": str(door_id),
                "user_id": uid,
                "user_hint": meta.get("user_hint") or summary.get("last_actor"),
                "at": at,
                "has_grant_still": has_still,
                "has_account_photo": bool(has_photo and uid is not None),
                "account_photo_url": photo_url if uid is not None else None,
                "grant_still_url": (
                    f"/api/doors/{door_id}/camera/grant_still" if has_still else None
                ),
                "download_url": (
                    f"/api/doors/{door_id}/camera/grant_still?download=1"
                    if has_still
                    else None
                ),
                "kind": "grant",
            },
            200,
        )

    def _photo_url_for_user(self, uid) -> Optional[str]:
        if uid is None:
            return None
        if self.data_dir is not None and command_photo_url(self.data_dir, uid):
            return f"/api/command/user_photos/{int(uid)}"
        return f"/api/command/user_photos/{int(uid)}"

    def _upload_snapshot_to_cloud(
        self,
        door_id: str,
        jpeg: bytes,
        *,
        user_id=None,
        source: str,
        kind: str,
        stamped: bool = False,
    ) -> None:
        import ssl
        import urllib.request

        api_base = (getattr(self, "api_base", None) or "").rstrip("/")
        token = self.get_meta("edge_token") if callable(self.get_meta) else None
        if not api_base or not token:
            return
        url = f"{api_base}/api/board/doors/{door_id}/camera/snapshot"
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "image/jpeg",
            "X-CAP-Source": (source or "edge")[:64],
            "X-CAP-Kind": (kind or "snapshot")[:64],
        }
        if stamped or (kind or "").strip().lower() == "grant":
            headers["X-CAP-Stamped"] = "1"
        if user_id is not None:
            headers["X-CAP-User-Id"] = str(user_id)
        # Actor label for Cloud soft-stamp fallback (when Edge stamp skipped).
        # Prefer not to invent — leave empty; Edge normally stamps first.
        req = urllib.request.Request(url, data=jpeg, headers=headers, method="POST")
        ctx = None
        if getattr(self, "ssl_insecure", False):
            ctx = ssl._create_unverified_context()
        with urllib.request.urlopen(req, timeout=20, context=ctx) as resp:
            resp.read()

    def get_camera_snapshot_bytes(
        self, door_id: str, *, max_age_s: float = 120.0
    ) -> Tuple[Optional[bytes], int, str]:
        """
        Serve door hot-cache JPEG immediately when present.

        Stale/missing: kick an async re-grab so tiles stay snappy even when the
        NVR is slow. Never block the GET on a multi-second Synology timeout —
        that made Command hide thumbs.
        """
        path = self._local_snapshot_path(door_id)
        cached: Optional[bytes] = None
        age = 1e9
        if path.is_file():
            try:
                age = time.time() - float(path.stat().st_mtime)
                cached = path.read_bytes()
                if not (cached and cached[:2] == b"\xff\xd8"):
                    cached = None
            except OSError:
                cached = None
                age = 1e9

        need_refresh = cached is None or age > float(max_age_s)
        if need_refresh:
            # Debounce: one in-flight refresh per door.
            if not hasattr(self, "_still_refresh_inflight"):
                self._still_refresh_inflight = set()
            inflight = self._still_refresh_inflight
            if door_id not in inflight:
                inflight.add(door_id)

                def _bg():
                    try:
                        self.capture_camera_snapshot(
                            door_id, upload=True, kind="snapshot"
                        )
                    except Exception as e:
                        print(
                            f"[camera] bg still refresh failed door={door_id}: {e}",
                            file=sys.stderr,
                        )
                    finally:
                        try:
                            inflight.discard(door_id)
                        except Exception:
                            pass

                threading.Thread(
                    target=_bg, daemon=True, name=f"still-ref-{door_id}"
                ).start()

        if cached is not None:
            return cached, 200, "image/jpeg"
        # No cache yet — one short blocking attempt so first paint can succeed.
        _resp, status = self.capture_camera_snapshot(
            door_id, upload=True, kind="snapshot"
        )
        if path.is_file():
            try:
                data = path.read_bytes()
                if data and data[:2] == b"\xff\xd8":
                    return data, 200, "image/jpeg"
            except OSError:
                pass
        if status and status != 200:
            return None, status, "application/json"
        return None, 404, "application/json"

    def camera_stream_generator(self, door_id: str):
        """
        Multipart MJPEG for Command / CAP live view.
        Prefer stored RTSP via ffmpeg; on Synology auth/path failure re-resolve
        GetLiveViewPath once; else refreshing stills that keep retrying grabs.
        Never lock onto a single overnight cached frame forever.
        """
        from edge.camera import (
            camera_config_from_door_row,
            grab_snapshot,
            mjpeg_from_rtsp,
            mjpeg_refreshing_stills,
            refresh_synology_rtsp,
        )

        try:
            row = self.replica.execute(
                """
                SELECT door_id, camera_provider, camera_config_json
                FROM doors WHERE door_id = ?
                """,
                (door_id,),
            ).fetchone()
        except Exception:
            return None
        if not row:
            return None
        provider, cfg = camera_config_from_door_row(row)
        if not provider:
            return None
        cfg = dict(cfg)

        def _try_rtsp(rtsp_url: str):
            gen = mjpeg_from_rtsp(rtsp_url, fps=5.0)
            try:
                first = next(gen)
            except StopIteration:
                first = None
            if not first:
                return None

            def _rtsp_chain():
                yield first
                yield from gen

            return _rtsp_chain()

        rtsp = (cfg.get("rtsp_url") or "").strip()
        if rtsp:
            chain = _try_rtsp(rtsp)
            if chain:
                return chain
            # Synology live paths expire (rtspPathTimeout) — refresh once locally.
            if provider == "synology_ss":
                try:
                    trial = dict(cfg)
                    trial["try_loopback"] = True
                    new_rtsp, detail = refresh_synology_rtsp(trial, timeout=3.5)
                    if new_rtsp and new_rtsp != rtsp:
                        cfg["rtsp_url"] = new_rtsp
                        try:
                            self.replica.execute(
                                """
                                UPDATE doors
                                SET camera_config_json = ?
                                WHERE door_id = ?
                                """,
                                (json.dumps(cfg), door_id),
                            )
                            self.replica.commit()
                            print(
                                f"[camera] refreshed rtsp door={door_id} detail={detail}",
                                file=sys.stderr,
                            )
                        except Exception as e:
                            print(
                                f"[camera] rtsp persist failed door={door_id}: {e}",
                                file=sys.stderr,
                            )
                        chain = _try_rtsp(new_rtsp)
                        if chain:
                            return chain
                except Exception as e:
                    print(
                        f"[camera] rtsp refresh failed door={door_id}: {e}",
                        file=sys.stderr,
                    )

        path = self._local_snapshot_path(door_id)
        seed = {"used": False}

        def _grab_and_cache():
            # First frame: serve hot-cache immediately so Live isn't blank/frozen
            # for the duration of a dead Synology TCP timeout.
            if not seed["used"] and path.is_file():
                seed["used"] = True
                try:
                    cached = path.read_bytes()
                    if cached and cached[:2] == b"\xff\xd8":
                        return cached, "seed_cache"
                except Exception:
                    pass
            seed["used"] = True
            jpeg, detail = grab_snapshot(
                provider, cfg, data_dir=self.data_dir, timeout=4.0
            )
            if jpeg and jpeg[:2] == b"\xff\xd8":
                try:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(jpeg)
                    at = time.time()
                    self.hub.publish(
                        "door.camera",
                        {
                            "door_id": door_id,
                            "snapshot_url": (
                                f"/api/doors/{door_id}/camera/snapshot?t={int(at)}"
                            ),
                            "kind": "live_refresh",
                            "at": at,
                        },
                    )
                except Exception:
                    pass
                return jpeg, detail
            if path.is_file():
                try:
                    cached = path.read_bytes()
                    if cached and cached[:2] == b"\xff\xd8":
                        return cached, (detail or "cached") + ";stale_cache"
                except Exception:
                    pass
            return None, detail

        return mjpeg_refreshing_stills(_grab_and_cache, interval_s=1.0)
