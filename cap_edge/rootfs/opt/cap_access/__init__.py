"""CAP Access Home Assistant integration (REST → CAP Edge)."""
from __future__ import annotations

from typing import Any

from homeassistant.components import logbook as logbook_component
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.device_registry import DeviceEntryType
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from .api import CapEdgeClient
from .const import DOMAIN, EVENT_ACCESS, EVENT_DOOR_STATUS
from .coordinator import CapAccessCoordinator

PLATFORMS: list[Platform] = [
    Platform.LOCK,
    Platform.BINARY_SENSOR,
    Platform.SWITCH,
]

_STATUS_KEYS = (
    "contact_open",
    "online",
    "held_unlocked",
    "deny_all",
    "unlocked",
    "door_name",
    "name",
)


def _access_log_message(data: dict[str, Any]) -> str:
    msg = (data.get("message") or "").strip()
    if msg:
        return msg
    kind = str(data.get("kind") or "").strip().lower()
    person = (data.get("user_name") or "").strip()
    reason = (data.get("reason") or "").strip()
    if kind == "door_forced":
        return "Door forced open"
    if kind == "door_stuck":
        return "Door stuck open"
    if kind == "remote_open":
        return f"Opened — {person or 'remote'}"
    outcome = str(data.get("outcome") or "").strip().lower()
    if outcome == "granted" or data.get("granted"):
        return f"Granted — {person or 'user'}"
    return f"Denied — {reason or 'access denied'}"


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    session = async_get_clientsession(hass)
    client = CapEdgeClient.from_config(session, dict(entry.data))
    coordinator = CapAccessCoordinator(hass, client)
    await coordinator.async_config_entry_first_refresh()

    hass.data.setdefault(DOMAIN, {})
    hass.data[DOMAIN][entry.entry_id] = {
        "client": client,
        "coordinator": coordinator,
    }

    registry = dr.async_get(hass)
    registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, entry.entry_id)},
        name=entry.title,
        manufacturer="Cloud Access Pro",
        model="CAP Edge",
        entry_type=DeviceEntryType.SERVICE,
    )

    @callback
    def _on_door_status(event: Event) -> None:
        """Edge pushed contact/lock state — update entities without waiting on poll."""
        data = event.data or {}
        door_id = str(data.get("door_id") or "").strip()
        if not door_id:
            return
        current = dict(coordinator.data or {})
        door = dict(current.get(door_id) or {"door_id": door_id})
        for key in _STATUS_KEYS:
            if key not in data:
                continue
            if key in ("door_name", "name"):
                name = data.get(key)
                if name:
                    door["name"] = name
                continue
            door[key] = data[key]
        door["door_id"] = door_id
        current[door_id] = door
        coordinator.async_set_updated_data(current)

    @callback
    def _on_cap_access(event: Event) -> None:
        """Write access/forced/stuck into the door entity Logbook (recorder-backed)."""
        data = event.data or {}
        door_id = str(data.get("door_id") or "").strip()
        if not door_id:
            return
        # Only doors that belong to this Edge / config entry.
        entity_id = er.async_get(hass).async_get_entity_id(
            "lock", DOMAIN, f"{entry.entry_id}_{door_id}"
        )
        if not entity_id:
            return
        name = str(data.get("door_name") or door_id or "Door")
        logbook_component.async_log_entry(
            hass,
            name,
            _access_log_message(data),
            DOMAIN,
            entity_id,
        )

    entry.async_on_unload(
        hass.bus.async_listen(EVENT_DOOR_STATUS, _on_door_status)
    )
    entry.async_on_unload(hass.bus.async_listen(EVENT_ACCESS, _on_cap_access))

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    # Restore before platforms unload so coordinator snapshot is still available.
    from .lock import restore_native_locks_for_entry

    restore_native_locks_for_entry(hass, entry)
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        hass.data.get(DOMAIN, {}).pop(entry.entry_id, None)
    return unload_ok


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Unhide/re-enable native locks if unload did not (or entry was deleted)."""
    from .lock import restore_native_locks_for_entry

    restore_native_locks_for_entry(hass, entry)
