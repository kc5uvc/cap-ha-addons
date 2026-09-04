"""DataUpdateCoordinator for CAP Edge doors."""
from __future__ import annotations

from datetime import timedelta
import logging
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import CapEdgeClient, CapEdgeError
from .const import DEFAULT_SCAN_INTERVAL, DOMAIN

_LOGGER = logging.getLogger(__name__)


class CapAccessCoordinator(DataUpdateCoordinator[dict[str, dict[str, Any]]]):
    """Poll Edge door list/status."""

    def __init__(self, hass: HomeAssistant, client: CapEdgeClient) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=timedelta(seconds=DEFAULT_SCAN_INTERVAL),
        )
        self.client = client

    async def _async_update_data(self) -> dict[str, dict[str, Any]]:
        try:
            doors = await self.client.list_doors()
        except CapEdgeError as err:
            raise UpdateFailed(str(err)) from err
        return {str(d["door_id"]): d for d in doors}
