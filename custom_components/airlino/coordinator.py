"""DataUpdateCoordinator for AirLino."""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, override

from airlino_api import AirlinoApi, AirlinoApiConnectionError, AirlinoApiError

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import (
    TimestampDataUpdateCoordinator,
    UpdateFailed,
    UpdateFailedUnreachable,
)

from .const import DATA_GROUP_LOCK, DOMAIN, LOGGER, UPDATE_INTERVAL

type AirlinoConfigEntry = ConfigEntry[AirlinoDataUpdateCoordinator]


def async_get_group_lock(hass: HomeAssistant) -> asyncio.Lock:
    """Return the lock shared by all changes of AirLino multiroom groups."""
    return hass.data.setdefault(DATA_GROUP_LOCK, asyncio.Lock())


@dataclass
class AirlinoData:
    """Data polled from an AirLino device."""

    player: dict[str, Any]
    volume: int
    # Multiroom (Songcast) state; None if the device has not reported it yet.
    sender: dict[str, Any] | None = None
    receiver: dict[str, Any] | None = None


class AirlinoDataUpdateCoordinator(TimestampDataUpdateCoordinator[AirlinoData]):
    """Coordinate AirLino updates."""

    config_entry: AirlinoConfigEntry
    device_info: dict[str, Any]

    def __init__(
        self,
        hass: HomeAssistant,
        entry: AirlinoConfigEntry,
        api: AirlinoApi,
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            LOGGER,
            config_entry=entry,
            name="AirLino",
            update_interval=UPDATE_INTERVAL,
        )
        self.api = api

    async def _async_request[T](self, request: Callable[[], Awaitable[T]]) -> T:
        """Run an API request and raise UpdateFailed on errors."""
        try:
            return await request()
        except AirlinoApiConnectionError as err:
            raise UpdateFailedUnreachable(
                translation_domain=DOMAIN, translation_key="cannot_connect"
            ) from err
        except AirlinoApiError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN, translation_key="api_error"
            ) from err

    @override
    async def _async_setup(self) -> None:
        """Fetch the static device information."""
        self.device_info = await self._async_request(self.api.async_get_device_info)

    @override
    async def _async_update_data(self) -> AirlinoData:
        """Fetch the playback status, volume and multiroom state."""
        player = await self._async_request(self.api.async_get_player_status)
        volume = await self._async_request(self.api.async_get_master_volume)
        sender = self.data.sender if self.data else None
        receiver = self.data.receiver if self.data else None
        try:
            sender = await self.api.async_get_sender_status()
            receiver = await self.api.async_get_receiver_state()
        except (AirlinoApiConnectionError, AirlinoApiError) as err:
            # The playback status was just read, so this is most likely a
            # passing failure. Keep the last known multiroom state, so the
            # group does not seem to fall apart until the next update.
            LOGGER.debug("Could not read the multiroom state: %s", err)
        return AirlinoData(
            player=player, volume=volume, sender=sender, receiver=receiver
        )
