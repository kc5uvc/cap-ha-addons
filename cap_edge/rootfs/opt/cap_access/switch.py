"""Switches for held unlock and deny-all (HA automations + UI)."""
from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import ATTR_DOOR_ID, DOMAIN
from .coordinator import CapAccessCoordinator

SWITCH_SPECS: tuple[tuple[str, str, str], ...] = (
    ("held_unlocked", "Held unlocked", "held_unlocked"),
    ("deny_all", "Deny all", "deny_all"),
)


def _door_device_info(
    entry: ConfigEntry, door_id: str, door: dict[str, Any]
) -> DeviceInfo:
    name = door.get("name") or door_id
    return DeviceInfo(
        identifiers={(DOMAIN, door_id)},
        name=str(name),
        manufacturer="Cloud Access Pro",
        model="CAP Door",
        via_device=(DOMAIN, entry.entry_id),
    )


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    data = hass.data[DOMAIN][entry.entry_id]
    coordinator: CapAccessCoordinator = data["coordinator"]

    known: set[str] = set()

    @callback
    def _add_new_doors() -> None:
        entities: list[CapDoorSwitch] = []
        for door_id, door in (coordinator.data or {}).items():
            if door_id in known:
                continue
            known.add(door_id)
            for data_key, name, suffix in SWITCH_SPECS:
                entities.append(
                    CapDoorSwitch(
                        coordinator,
                        entry,
                        door,
                        data_key=data_key,
                        name=name,
                        uid_suffix=suffix,
                    )
                )
        if entities:
            async_add_entities(entities)

    _add_new_doors()
    entry.async_on_unload(coordinator.async_add_listener(_add_new_doors))


class CapDoorSwitch(CoordinatorEntity[CapAccessCoordinator], SwitchEntity):
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: CapAccessCoordinator,
        entry: ConfigEntry,
        door: dict[str, Any],
        *,
        data_key: str,
        name: str,
        uid_suffix: str,
    ) -> None:
        super().__init__(coordinator)
        self._entry = entry
        self._door_id = str(door["door_id"])
        self._data_key = data_key
        self._attr_name = name
        self._attr_unique_id = f"{entry.entry_id}_{self._door_id}_{uid_suffix}"
        self._attr_device_info = _door_device_info(entry, self._door_id, door)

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
        super()._handle_coordinator_update()

    @property
    def is_on(self) -> bool | None:
        door = self.door
        if not door or self._data_key not in door:
            return None
        return bool(door.get(self._data_key))

    @property
    def available(self) -> bool:
        door = self.door
        if not door:
            return False
        if door.get("is_active") is False:
            return False
        return True

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {ATTR_DOOR_ID: self._door_id}

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._async_set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._async_set(False)

    async def _async_set(self, value: bool) -> None:
        ha_user_id = None
        try:
            ctx = self._context
            if ctx is not None and getattr(ctx, "user_id", None):
                ha_user_id = str(ctx.user_id)
        except Exception:
            ha_user_id = None
        if self._data_key == "held_unlocked":
            await self.coordinator.client.control(
                self._door_id,
                held_unlocked=value,
                ha_user_id=ha_user_id,
            )
        elif self._data_key == "deny_all":
            await self.coordinator.client.control(
                self._door_id,
                deny_all=value,
                ha_user_id=ha_user_id,
            )
        await self.coordinator.async_request_refresh()
