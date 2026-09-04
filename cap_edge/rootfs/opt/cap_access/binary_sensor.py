"""Binary sensors for CAP door status (contact, online, deny-all, unlocked)."""
from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import ATTR_DOOR_ID, DOMAIN
from .coordinator import CapAccessCoordinator

# (key on door dict, entity name, unique suffix, device_class, invert)
# invert=True → HA "on" when door[key] is False
SENSOR_SPECS: tuple[tuple[str, str, str, BinarySensorDeviceClass | None, bool], ...] = (
    (
        "contact_open",
        "Door",
        "contact",
        BinarySensorDeviceClass.DOOR,
        False,  # on = open
    ),
    (
        "online",
        "Online",
        "online",
        BinarySensorDeviceClass.CONNECTIVITY,
        False,  # on = online
    ),
    (
        "unlocked",
        "Unlocked",
        "unlocked",
        BinarySensorDeviceClass.LOCK,
        False,  # on = unlocked (HA LOCK class: on means unlocked)
    ),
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
        entities: list[CapDoorBinarySensor] = []
        for door_id, door in (coordinator.data or {}).items():
            if door_id in known:
                continue
            known.add(door_id)
            for key, name, suffix, device_class, invert in SENSOR_SPECS:
                entities.append(
                    CapDoorBinarySensor(
                        coordinator,
                        entry,
                        door,
                        data_key=key,
                        name=name,
                        uid_suffix=suffix,
                        device_class=device_class,
                        invert=invert,
                    )
                )
        if entities:
            async_add_entities(entities)

    _add_new_doors()
    entry.async_on_unload(coordinator.async_add_listener(_add_new_doors))


class CapDoorBinarySensor(
    CoordinatorEntity[CapAccessCoordinator], BinarySensorEntity
):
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
        device_class: BinarySensorDeviceClass | None,
        invert: bool,
    ) -> None:
        super().__init__(coordinator)
        self._entry = entry
        self._door_id = str(door["door_id"])
        self._data_key = data_key
        self._invert = invert
        self._attr_name = name
        self._attr_unique_id = f"{entry.entry_id}_{self._door_id}_{uid_suffix}"
        if device_class is not None:
            self._attr_device_class = device_class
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
        if not door:
            return None
        if self._data_key not in door:
            return None
        on = bool(door.get(self._data_key))
        return (not on) if self._invert else on

    @property
    def available(self) -> bool:
        door = self.door
        if not door:
            return False
        if door.get("is_active") is False:
            return False
        # Online sensor stays available so "off" can mean offline
        if self._data_key == "online":
            return True
        return bool(door.get("online", True))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {ATTR_DOOR_ID: self._door_id}
