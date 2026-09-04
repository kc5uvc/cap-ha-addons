"""CAP Access lock entities (pulse unlock via Edge / Z-Wave proxy)."""
from __future__ import annotations

import logging
import re
from typing import Any

from homeassistant.components.lock import LockEntity, LockEntityFeature
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import ATTR_DOOR_ID, DOMAIN
from .coordinator import CapAccessCoordinator

_LOGGER = logging.getLogger(__name__)


def _door_device_info(
    entry: ConfigEntry, door_id: str, door: dict
) -> DeviceInfo:
    name = door.get("name") or door_id
    return DeviceInfo(
        identifiers={(DOMAIN, door_id)},
        name=str(name),
        manufacturer="Cloud Access Pro",
        model="CAP Door",
        via_device=(DOMAIN, entry.entry_id),
    )


def _slug_door_id(door_id: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "_", (door_id or "").lower())
    s = re.sub(r"_+", "_", s).strip("_")
    return s or "door"


def _cap_lock_entity_id(door_id: str) -> str:
    """Stable, filterable entity_id — never collide with Z-Wave lock.* names."""
    return f"lock.cap_{_slug_door_id(door_id)}"


def _is_ha_native_lock(door: dict[str, Any]) -> bool:
    """Z-Wave/Zigbee (etc.) locks mapped in Configure Door."""
    if door.get("is_lock"):
        return True
    mapped = str(door.get("ha_lock_entity_id") or "").strip()
    return bool(mapped)


def _migrate_cap_lock_entity_id(
    hass: HomeAssistant, entry: ConfigEntry, door_id: str
) -> None:
    """Rename legacy CapDoorLock entity_ids to lock.cap_<door_id>."""
    registry = er.async_get(hass)
    unique_id = f"{entry.entry_id}_{door_id}"
    entity_id = registry.async_get_entity_id("lock", DOMAIN, unique_id)
    wanted = _cap_lock_entity_id(door_id)
    if entity_id and entity_id != wanted:
        try:
            registry.async_update_entity(entity_id, new_entity_id=wanted)
            _LOGGER.info(
                "Renamed CAP Access lock %s → %s", entity_id, wanted
            )
        except Exception as err:
            _LOGGER.warning(
                "Could not rename CAP Access lock %s → %s: %s",
                entity_id,
                wanted,
                err,
            )


def _set_native_lock_ui_suppressed(
    hass: HomeAssistant, entity_id: str, *, suppress: bool
) -> str | None:
    """
    Keep Companion on lock.cap_* without breaking Edge online/state.

    disabled_by removes the entity from HA's state machine (404 / unavailable),
    which made Command mark every Z-Wave door offline. Prefer hidden_by so the
    native lock stays pollable for Edge while staying out of default UI lists.

    Returns config_entry_id when we clear INTEGRATION disabled_by (caller should
    reload that entry so Z-Wave re-adds the entity to the state machine).
    """
    eid = (entity_id or "").strip()
    if not eid.startswith("lock.") or eid.startswith("lock.cap_"):
        return None
    registry = er.async_get(hass)
    entry = registry.async_get(eid)
    if not entry:
        return None
    reload_entry_id: str | None = None
    try:
        # Clear disable first — hide can fail independently; disable must not stick.
        if entry.disabled_by == er.RegistryEntryDisabler.INTEGRATION:
            registry.async_update_entity(eid, disabled_by=None)
            reload_entry_id = entry.config_entry_id
            _LOGGER.info(
                "Re-enabled native lock %s (was disabled by CAP 0.5.0)", eid
            )
            entry = registry.async_get(eid) or entry

        if suppress:
            if entry.hidden_by is None:
                try:
                    registry.async_update_entity(
                        eid, hidden_by=er.RegistryEntryHider.INTEGRATION
                    )
                    _LOGGER.info("Hid native lock %s for CAP proxy", eid)
                except Exception as err:
                    _LOGGER.warning(
                        "Could not hide native lock %s: %s", eid, err
                    )
        else:
            if entry.hidden_by == er.RegistryEntryHider.INTEGRATION:
                registry.async_update_entity(eid, hidden_by=None)
                _LOGGER.info("Unhid native lock %s", eid)
    except Exception as err:
        _LOGGER.warning("Could not update native lock %s: %s", eid, err)
    return reload_entry_id


def _suppressed_store(hass: HomeAssistant, entry_id: str) -> set[str]:
    root = hass.data.setdefault(DOMAIN, {})
    by_entry = root.setdefault("suppressed_native_locks", {})
    return by_entry.setdefault(entry_id, set())


def track_suppressed_native_lock(
    hass: HomeAssistant, entry_id: str, entity_id: str, *, suppressed: bool
) -> None:
    eid = (entity_id or "").strip()
    if not eid:
        return
    store = _suppressed_store(hass, entry_id)
    if suppressed:
        store.add(eid)
    else:
        store.discard(eid)


def restore_native_locks_for_entry(
    hass: HomeAssistant, entry: ConfigEntry
) -> None:
    """
    Undo CAP hide/disable on mapped native locks (unload / uninstall).

    Restores tracked entity_ids plus any ha_lock_entity_id still on the
    coordinator snapshot if present.
    """
    entry_id = entry.entry_id
    to_restore: set[str] = set(
        hass.data.get(DOMAIN, {}).get("suppressed_native_locks", {}).get(
            entry_id, set()
        )
    )
    data = hass.data.get(DOMAIN, {}).get(entry_id) or {}
    coordinator = data.get("coordinator")
    if coordinator is not None:
        for door in (coordinator.data or {}).values():
            mapped = str((door or {}).get("ha_lock_entity_id") or "").strip()
            if mapped.startswith("lock.") and not mapped.startswith("lock.cap_"):
                to_restore.add(mapped)

    for eid in sorted(to_restore):
        _set_native_lock_ui_suppressed(hass, eid, suppress=False)
        track_suppressed_native_lock(
            hass, entry_id, eid, suppressed=False
        )

    try:
        hass.data.get(DOMAIN, {}).get("suppressed_native_locks", {}).pop(
            entry_id, None
        )
    except Exception:
        pass
    if to_restore:
        _LOGGER.info(
            "Restored %s native lock(s) for CAP Access entry %s",
            len(to_restore),
            entry_id,
        )

async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    data = hass.data[DOMAIN][entry.entry_id]
    coordinator: CapAccessCoordinator = data["coordinator"]

    known: set[str] = set()
    native_by_door: dict[str, str] = {}
    pending_reload: set[str] = set()
    reload_scheduled = False

    async def _reload_provider_entries(entry_ids: set[str]) -> None:
        for eid in entry_ids:
            try:
                _LOGGER.info(
                    "Reloading config entry %s so re-enabled locks return to state",
                    eid,
                )
                await hass.config_entries.async_reload(eid)
            except Exception as err:
                _LOGGER.warning(
                    "Could not reload config entry %s (reload Z-Wave JS manually): %s",
                    eid,
                    err,
                )

    def _schedule_reloads() -> None:
        nonlocal reload_scheduled
        if not pending_reload or reload_scheduled:
            return
        reload_scheduled = True
        ids = set(pending_reload)
        pending_reload.clear()

        async def _run() -> None:
            nonlocal reload_scheduled
            try:
                await _reload_provider_entries(ids)
            finally:
                reload_scheduled = False

        hass.async_create_task(_run())

    @callback
    def _add_new_doors() -> None:
        entities: list[CapDoorLock] = []
        for door_id, door in (coordinator.data or {}).items():
            mapped = str(door.get("ha_lock_entity_id") or "").strip()
            if mapped.startswith("lock.") and not mapped.startswith("lock.cap_"):
                prev = native_by_door.get(door_id)
                if prev and prev != mapped:
                    rid = _set_native_lock_ui_suppressed(
                        hass, prev, suppress=False
                    )
                    track_suppressed_native_lock(
                        hass, entry.entry_id, prev, suppressed=False
                    )
                    if rid:
                        pending_reload.add(rid)
                native_by_door[door_id] = mapped
                rid = _set_native_lock_ui_suppressed(
                    hass, mapped, suppress=True
                )
                track_suppressed_native_lock(
                    hass, entry.entry_id, mapped, suppressed=True
                )
                if rid:
                    pending_reload.add(rid)
            if door_id in known:
                continue
            known.add(door_id)
            _migrate_cap_lock_entity_id(hass, entry, door_id)
            entities.append(CapDoorLock(coordinator, entry, door))
        for door_id, mapped in list(native_by_door.items()):
            if door_id not in (coordinator.data or {}):
                rid = _set_native_lock_ui_suppressed(
                    hass, mapped, suppress=False
                )
                track_suppressed_native_lock(
                    hass, entry.entry_id, mapped, suppressed=False
                )
                if rid:
                    pending_reload.add(rid)
                native_by_door.pop(door_id, None)
            elif door_id in (coordinator.data or {}) and not str(
                (coordinator.data or {}).get(door_id, {}).get("ha_lock_entity_id")
                or ""
            ).strip():
                rid = _set_native_lock_ui_suppressed(
                    hass, mapped, suppress=False
                )
                track_suppressed_native_lock(
                    hass, entry.entry_id, mapped, suppressed=False
                )
                if rid:
                    pending_reload.add(rid)
                native_by_door.pop(door_id, None)
        if entities:
            async_add_entities(entities)
        _schedule_reloads()

    _add_new_doors()
    entry.async_on_unload(coordinator.async_add_listener(_add_new_doors))


class CapDoorLock(CoordinatorEntity[CapAccessCoordinator], LockEntity):
    """CAP door as HA lock — always unlocks via Edge (ACL for Companion)."""

    _attr_supported_features = LockEntityFeature(0)
    _attr_has_entity_name = False

    def __init__(
        self,
        coordinator: CapAccessCoordinator,
        entry: ConfigEntry,
        door: dict[str, Any],
    ) -> None:
        super().__init__(coordinator)
        self._entry = entry
        self._door_id = str(door["door_id"])
        name = str(door.get("name") or self._door_id)
        self._attr_name = f"CAP · {name}"
        self._attr_unique_id = f"{entry.entry_id}_{self._door_id}"
        self._attr_device_info = _door_device_info(entry, self._door_id, door)
        self.entity_id = _cap_lock_entity_id(self._door_id)

    @property
    def door(self) -> dict[str, Any]:
        return (self.coordinator.data or {}).get(self._door_id) or {}

    @callback
    def _handle_coordinator_update(self) -> None:
        door = self.door
        if door:
            self._attr_device_info = _door_device_info(
                self._entry, self._door_id, door
            )
            name = str(door.get("name") or self._door_id)
            self._attr_name = f"CAP · {name}"
        super()._handle_coordinator_update()

    @property
    def is_locked(self) -> bool | None:
        door = self.door
        if not door:
            return None
        if door.get("deny_all"):
            return True
        if door.get("lock_jammed"):
            return False
        return not bool(door.get("unlocked"))

    @property
    def available(self) -> bool:
        door = self.door
        if not door:
            return False
        if door.get("is_active") is False:
            return False
        # Prefer Edge/native lock reachability when reported.
        if "online" in door and door.get("online") is False:
            return False
        return True

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        door = self.door
        st = door.get("status") if isinstance(door.get("status"), dict) else {}
        attrs = {
            ATTR_DOOR_ID: self._door_id,
            "cap_access": True,
            "online": bool(door.get("online")),
            "contact_open": bool(door.get("contact_open")),
            "held_unlocked": bool(door.get("held_unlocked")),
            "deny_all": bool(door.get("deny_all")),
            "open_seconds": int(door.get("open_seconds") or 0),
            "ha_lock_entity_id": door.get("ha_lock_entity_id"),
            "lock_jammed": bool(door.get("lock_jammed") or st.get("lock_jammed")),
        }
        bat = door.get("battery_pct")
        if bat is None:
            bat = st.get("battery_pct")
        if bat is not None:
            attrs["battery_pct"] = bat
        return attrs

    async def async_unlock(self, **kwargs: Any) -> None:
        ha_user_id = None
        try:
            ctx = self._context
            if ctx is not None and getattr(ctx, "user_id", None):
                ha_user_id = str(ctx.user_id)
        except Exception:
            ha_user_id = None
        await self.coordinator.client.unlock(
            self._door_id, ha_user_id=ha_user_id
        )
        await self.coordinator.async_request_refresh()

    async def async_lock(self, **kwargs: Any) -> None:
        door = self.door
        if _is_ha_native_lock(door):
            await self.coordinator.client.lock(self._door_id)
        await self.coordinator.async_request_refresh()
