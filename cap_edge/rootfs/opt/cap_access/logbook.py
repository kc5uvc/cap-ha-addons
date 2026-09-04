"""Logbook: show CAP access / forced / stuck on the door device activity feed."""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from homeassistant.components.logbook import (
    LOGBOOK_ENTRY_ENTITY_ID,
    LOGBOOK_ENTRY_MESSAGE,
    LOGBOOK_ENTRY_NAME,
)
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er

from .const import DOMAIN, EVENT_ACCESS


def _lock_entity_id(hass: HomeAssistant, door_id: str) -> str | None:
    """Resolve lock entity for a CAP door_id across config entries."""
    if not door_id:
        return None
    registry = er.async_get(hass)
    for entry in hass.config_entries.async_entries(DOMAIN):
        eid = registry.async_get_entity_id(
            "lock", DOMAIN, f"{entry.entry_id}_{door_id}"
        )
        if eid:
            return eid
    return None


def _log_message(data: dict[str, Any]) -> str:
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


@callback
def async_describe_events(
    hass: HomeAssistant,
    async_describe_event: Callable[
        [str, str, Callable[[Event], dict[str, str]]], None
    ],
) -> None:
    """Describe Edge-fired cap_access events for the device Logbook."""

    @callback
    def async_describe_cap_access(event: Event) -> dict[str, str]:
        data = event.data or {}
        door_id = str(data.get("door_id") or "").strip()
        name = str(data.get("door_name") or door_id or "Door")
        entry: dict[str, str] = {
            LOGBOOK_ENTRY_NAME: name,
            LOGBOOK_ENTRY_MESSAGE: _log_message(data),
        }
        entity_id = _lock_entity_id(hass, door_id)
        if entity_id:
            entry[LOGBOOK_ENTRY_ENTITY_ID] = entity_id
        return entry

    async_describe_event(DOMAIN, EVENT_ACCESS, async_describe_cap_access)
