"""Media player platform for AirLino."""

from collections.abc import Awaitable, Callable
from datetime import datetime
import logging
from typing import TYPE_CHECKING, Any, override
from urllib.parse import urlsplit

from airlino_api import (
    PLAYER_STATE_PAUSED,
    PLAYER_STATE_PLAYING,
    PLAYER_STATE_STOPPED,
    RECEIVER_STATE_PLAYING,
    VOLUME_MAX,
    AirlinoApiConnectionError,
    AirlinoApiError,
)

from homeassistant.components import media_source
from homeassistant.components.media_player import (
    BrowseMedia,
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    MediaPlayerState,
    MediaType,
    async_process_play_media_url,
)
from homeassistant.components.media_source import is_media_source_id
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, DeviceInfo
from homeassistant.helpers.dispatcher import (
    async_dispatcher_connect,
    async_dispatcher_send,
)
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, ISSUE_MASTER_NOT_FOUND, SIGNAL_DEVICE_UPDATED
from .coordinator import (
    AirlinoConfigEntry,
    AirlinoDataUpdateCoordinator,
    async_get_group_lock,
)

_LOGGER = logging.getLogger(__name__)

PARALLEL_UPDATES = 1

STATE_MAP = {
    PLAYER_STATE_STOPPED: MediaPlayerState.IDLE,
    PLAYER_STATE_PLAYING: MediaPlayerState.PLAYING,
    PLAYER_STATE_PAUSED: MediaPlayerState.PAUSED,
}

# An entry only becomes loaded after its media player was added, and at
# startup all AirLinos are set up at the same time, so entries that are still
# being set up count as well.
_ACTIVE_ENTRY_STATES = (ConfigEntryState.LOADED, ConfigEntryState.SETUP_IN_PROGRESS)

# Updates in a row without a master before the repair issue is shown, so a
# rebooting master or a Home Assistant restart does not raise it.
MASTER_MISSING_POLLS = 2

RECEIVER_FEATURES = (
    MediaPlayerEntityFeature.VOLUME_SET
    | MediaPlayerEntityFeature.VOLUME_STEP
    | MediaPlayerEntityFeature.GROUPING
)

SOURCE_TO_MEDIA_TYPE = {
    "radio": MediaType.CHANNEL,
    "tidal": MediaType.MUSIC,
    "qobuz": MediaType.MUSIC,
    "other": MediaType.MUSIC,
}


def _is_valid_media_url(media_id: str) -> bool:
    """Return whether the media ID is an HTTP(S) URL or a Home Assistant path."""
    if media_id.startswith("/"):
        return True
    url = urlsplit(media_id)
    return url.scheme in ("http", "https") and bool(url.hostname)


def _sender_uuid(coordinator: AirlinoDataUpdateCoordinator) -> str | None:
    """Return the sender UUID of a reachable device that is a multiroom master."""
    if not coordinator.last_update_success:
        return None
    sender = coordinator.data.sender or {}
    return sender.get("uuid") if sender.get("enabled") else None


def _receiver_sender_uuid(coordinator: AirlinoDataUpdateCoordinator) -> str | None:
    """Return the sender UUID a reachable device is linked to as a receiver."""
    if not coordinator.last_update_success:
        return None
    receiver = coordinator.data.receiver or {}
    return receiver.get("sender")


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AirlinoConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the AirLino media player from a config entry."""
    async_add_entities([AirlinoMediaPlayer(entry.runtime_data, entry)])


class AirlinoMediaPlayer(
    CoordinatorEntity[AirlinoDataUpdateCoordinator], MediaPlayerEntity
):
    """Representation of an AirLino media player."""

    _attr_has_entity_name = True
    _attr_name = None
    _attr_supported_features = (
        MediaPlayerEntityFeature.PLAY
        | MediaPlayerEntityFeature.PAUSE
        | MediaPlayerEntityFeature.STOP
        | MediaPlayerEntityFeature.NEXT_TRACK
        | MediaPlayerEntityFeature.PREVIOUS_TRACK
        | MediaPlayerEntityFeature.VOLUME_SET
        | MediaPlayerEntityFeature.VOLUME_STEP
        | MediaPlayerEntityFeature.PLAY_MEDIA
        | MediaPlayerEntityFeature.BROWSE_MEDIA
        | MediaPlayerEntityFeature.GROUPING
    )

    def __init__(
        self,
        coordinator: AirlinoDataUpdateCoordinator,
        entry: AirlinoConfigEntry,
    ) -> None:
        """Initialize the media player."""
        super().__init__(coordinator)
        if TYPE_CHECKING:
            assert entry.unique_id is not None
        self._attr_unique_id = entry.unique_id
        device = coordinator.device_info
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.unique_id)},
            connections={(CONNECTION_NETWORK_MAC, entry.unique_id)},
            name=device.get("devicename") or entry.title,
            manufacturer="LinTech GmbH",
            model=device.get("model"),
            sw_version=device.get("firmware"),
        )
        self._display_name = device.get("devicename") or entry.title
        self._master_missing_polls = 0

    @override
    async def async_added_to_hass(self) -> None:
        """Also update when another AirLino device was updated."""
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, SIGNAL_DEVICE_UPDATED, self._async_other_device_updated
            )
        )
        # The other AirLino media players include this device in their groups.
        async_dispatcher_send(self.hass, SIGNAL_DEVICE_UPDATED, self.coordinator)

    @override
    async def async_will_remove_from_hass(self) -> None:
        """Tell the other AirLino media players that this device is gone."""
        await super().async_will_remove_from_hass()
        async_dispatcher_send(self.hass, SIGNAL_DEVICE_UPDATED, self.coordinator)

    @override
    @callback
    def _handle_coordinator_update(self) -> None:
        """Write the new state and tell the other AirLino media players."""
        super()._handle_coordinator_update()
        self._async_update_master_issue(count_update=True)
        async_dispatcher_send(self.hass, SIGNAL_DEVICE_UPDATED, self.coordinator)

    @callback
    def _async_other_device_updated(
        self, coordinator: AirlinoDataUpdateCoordinator
    ) -> None:
        """Rewrite the state, because group_members uses the other devices' data."""
        if coordinator is not self.coordinator:
            self.async_write_ha_state()
            self._async_update_master_issue(count_update=False)

    @property
    def is_multiroom_receiver(self) -> bool:
        """Return whether this device follows a multiroom master."""
        if _sender_uuid(self.coordinator):
            return False
        return bool(_receiver_sender_uuid(self.coordinator))

    @override
    @property
    def supported_features(self) -> MediaPlayerEntityFeature:
        """Return the supported features.

        A multiroom receiver plays the master's stream; only its own volume
        and the group can be changed.
        """
        if self.is_multiroom_receiver:
            return RECEIVER_FEATURES
        return self._attr_supported_features

    @override
    @property
    def state(self) -> MediaPlayerState | None:
        """Return the current playback state.

        A receiver plays its master's stream, so it is idle when it receives
        nothing; it cannot be paused on its own. A master shows its own player
        state: the sender state only tells whether the group stream runs.
        """
        data = self.coordinator.data
        if self.is_multiroom_receiver:
            receiver = data.receiver or {}
            if receiver.get("state") == RECEIVER_STATE_PLAYING:
                return MediaPlayerState.PLAYING
            return MediaPlayerState.IDLE
        return STATE_MAP.get(data.player.get("state"))

    @override
    @property
    def volume_level(self) -> float | None:
        """Return the volume level (0.0 - 1.0)."""
        return self.coordinator.data.volume / VOLUME_MAX

    @override
    @property
    def media_content_type(self) -> MediaType | None:
        """Content type of current playing media."""
        status = self.coordinator.data.player.get("status") or {}
        return SOURCE_TO_MEDIA_TYPE.get(status.get("source", ""))

    @override
    @property
    def media_title(self) -> str | None:
        """Return the title of the current media."""
        status = self.coordinator.data.player.get("status") or {}
        station = status.get("station") or {}
        meta = station.get("meta") or {}
        if meta.get("now_playing"):
            return meta["now_playing"]
        if station.get("name"):
            return station["name"]
        track = status.get("track") or {}
        track_meta = track.get("meta") or {}
        if track_meta.get("title"):
            title = track_meta["title"]
            if track_meta.get("artist"):
                title = f"{track_meta['artist']} - {title}"
            return title
        return None

    @override
    @property
    def media_channel(self) -> str | None:
        """Return the name of the current radio station."""
        status = self.coordinator.data.player.get("status") or {}
        station = status.get("station") or {}
        return station.get("name")

    @override
    @property
    def media_image_url(self) -> str | None:
        """Return the image URL of the current media."""
        status = self.coordinator.data.player.get("status") or {}
        station = status.get("station") or {}
        track = status.get("track") or {}
        return station.get("image") or track.get("image")

    @override
    @property
    def media_duration(self) -> int | None:
        """Return the duration of the current track in seconds."""
        status = self.coordinator.data.player.get("status") or {}
        track = status.get("track") or {}
        return track.get("totaltime")

    @override
    @property
    def media_position(self) -> int | None:
        """Return the elapsed playback time in seconds."""
        status = self.coordinator.data.player.get("status") or {}
        return status.get("elapsedtime")

    @override
    @property
    def media_position_updated_at(self) -> datetime | None:
        """When the media position was last updated."""
        return self.coordinator.last_update_success_time

    async def _async_call(
        self, action: Callable[..., Awaitable[Any]], *args: Any
    ) -> Any:
        """Call an API action, raise on failure and return the response."""
        try:
            return await action(*args)
        except AirlinoApiConnectionError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="cannot_connect"
            ) from err
        except AirlinoApiError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="api_error"
            ) from err

    def _ensure_not_multiroom_receiver(self) -> None:
        """Reject commands that a multiroom receiver cannot carry out."""
        if self.is_multiroom_receiver:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="multiroom_receiver_control",
            )

    def _all_coordinators(
        self,
    ) -> list[tuple[AirlinoConfigEntry, AirlinoDataUpdateCoordinator]]:
        """Return the config entries and coordinators of all AirLino devices."""
        return [
            (entry, entry.runtime_data)
            for entry in self.hass.config_entries.async_entries(DOMAIN)
            if entry.state in _ACTIVE_ENTRY_STATES
            and isinstance(
                getattr(entry, "runtime_data", None), AirlinoDataUpdateCoordinator
            )
        ]

    def _entity_id_for_entry(self, entry: AirlinoConfigEntry) -> str | None:
        """Return the media player entity ID of an AirLino config entry."""
        if TYPE_CHECKING:
            assert entry.unique_id is not None
        registry = er.async_get(self.hass)
        return registry.async_get_entity_id("media_player", DOMAIN, entry.unique_id)

    def _find_coordinator(self, entity_id: str) -> AirlinoDataUpdateCoordinator | None:
        """Return the coordinator of the device behind a media player entity ID."""
        for entry, coordinator in self._all_coordinators():
            if self._entity_id_for_entry(entry) == entity_id:
                return coordinator
        return None

    def _find_master(
        self, sender_uuid: str
    ) -> tuple[AirlinoConfigEntry, AirlinoDataUpdateCoordinator] | None:
        """Return the reachable master with this sender UUID."""
        for entry, coordinator in self._all_coordinators():
            if _sender_uuid(coordinator) == sender_uuid:
                return entry, coordinator
        return None

    @override
    @property
    def group_members(self) -> list[str] | None:
        """Return the members of the multiroom group, the master first."""
        sender_uuid = _sender_uuid(self.coordinator) or _receiver_sender_uuid(
            self.coordinator
        )
        if not sender_uuid:
            return None
        masters: set[str] = set()
        receivers: set[str] = set()
        for entry, coordinator in self._all_coordinators():
            if _sender_uuid(coordinator) == sender_uuid:
                group = masters
            elif _receiver_sender_uuid(coordinator) == sender_uuid:
                group = receivers
            else:
                continue
            if entity_id := self._entity_id_for_entry(entry):
                group.add(entity_id)
        return sorted(masters) + sorted(receivers) or None

    @callback
    def _async_update_master_issue(self, *, count_update: bool) -> None:
        """Show a repair issue while this receiver's master cannot be found.

        The AirLino keeps its link to the master, even when the master is
        unreachable or not set up in Home Assistant. Like the "Master not
        found" message of the AirLino app, the issue offers to unlink it.
        """
        entry_id = self.coordinator.config_entry.entry_id
        issue_id = f"{ISSUE_MASTER_NOT_FOUND}_{entry_id}"
        master_uuid = (
            _receiver_sender_uuid(self.coordinator)
            if self.is_multiroom_receiver
            else None
        )
        if master_uuid is None or self._find_master(master_uuid) is not None:
            self._master_missing_polls = 0
            ir.async_delete_issue(self.hass, DOMAIN, issue_id)
            return
        if count_update:
            self._master_missing_polls += 1
        if self._master_missing_polls >= MASTER_MISSING_POLLS:
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                issue_id,
                is_fixable=True,
                severity=ir.IssueSeverity.ERROR,
                translation_key=ISSUE_MASTER_NOT_FOUND,
                translation_placeholders={"name": self._display_name},
                config_entry_id=entry_id,
                data={"entry_id": entry_id},
            )

    @override
    async def async_join_players(self, group_members: list[str]) -> None:
        """Add players to the multiroom group of this player."""
        async with async_get_group_lock(self.hass):
            requested = list(
                dict.fromkeys(
                    entity_id
                    for entity_id in group_members
                    if entity_id != self.entity_id
                )
            )
            if self.is_multiroom_receiver:
                await self._async_join_via_master(requested)
            elif requested:
                await self._async_add_to_group(
                    self.coordinator.config_entry, self.coordinator, requested
                )

    async def _async_join_via_master(self, requested: list[str]) -> None:
        """Handle a join called on a receiver.

        The group dialog of Home Assistant calls join on the player it was
        opened for, with all players that are still ticked. Players already in
        the group need nothing; new players join the group of the master.
        """
        current_members = set(self.group_members or [])
        new_members = [
            entity_id for entity_id in requested if entity_id not in current_members
        ]
        if not new_members:
            return
        master_uuid = _receiver_sender_uuid(self.coordinator)
        if master_uuid and (master := self._find_master(master_uuid)):
            await self._async_add_to_group(*master, new_members)
            return
        # The master cannot be reached, so its group cannot be changed.
        self._ensure_not_multiroom_receiver()

    async def _async_add_to_group(
        self,
        master_entry: AirlinoConfigEntry,
        master: AirlinoDataUpdateCoordinator,
        requested: list[str],
    ) -> None:
        """Add players to the group of a master, creating the group if needed."""
        # A group is an enabled sender plus receivers linked to it; a linked
        # receiver starts playing the sender's stream on its own.
        sender_status = await self._async_call(master.api.async_get_sender_status)
        uuid: str | None = sender_status.get("uuid")
        if not uuid:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="sender_uuid_missing",
            )

        # Check every player before changing anything, so a failing check
        # leaves no half-made group behind.
        members: list[tuple[AirlinoDataUpdateCoordinator, str | None]] = []
        for entity_id in requested:
            coordinator = self._find_coordinator(entity_id)
            if coordinator is None:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="entity_not_found",
                    translation_placeholders={"entity_id": entity_id},
                )
            if not coordinator.last_update_success:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="device_unavailable",
                    translation_placeholders={"entity_id": entity_id},
                )
            receiver_state = await self._async_call(
                coordinator.api.async_get_receiver_state
            )
            member_sender = await self._async_call(
                coordinator.api.async_get_sender_status
            )
            linked_to = receiver_state.get("sender")
            if (linked_to and linked_to != uuid) or member_sender.get("enabled"):
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="member_already_grouped",
                    translation_placeholders={"entity_id": entity_id},
                )
            members.append((coordinator, linked_to))

        if not sender_status.get("enabled"):
            await self._async_call(
                master.api.async_enable_sender, f"{master_entry.title} Group"
            )
        for coordinator, linked_to in members:
            if linked_to != uuid:
                await self._async_call(coordinator.api.async_receiver_link, uuid)
            await coordinator.async_request_refresh()
        await master.async_request_refresh()

    @override
    async def async_unjoin_player(self) -> None:
        """Remove this player from its multiroom group."""
        async with async_get_group_lock(self.hass):
            if uuid := _sender_uuid(self.coordinator):
                # The master leaves: the whole group ends. Devices not known
                # as receivers are asked directly, because a device reports a
                # new link only once its receiver runs, which the polled data
                # may not show yet.
                for _, coordinator in self._all_coordinators():
                    if (
                        coordinator is self.coordinator
                        or not coordinator.last_update_success
                    ):
                        continue
                    linked_to = _receiver_sender_uuid(coordinator)
                    if linked_to != uuid:
                        try:
                            receiver_state = (
                                await coordinator.api.async_get_receiver_state()
                            )
                        except (AirlinoApiConnectionError, AirlinoApiError) as err:
                            _LOGGER.debug("Could not read the multiroom state: %s", err)
                            continue
                        linked_to = receiver_state.get("sender")
                    if linked_to == uuid:
                        await self._async_call(coordinator.api.async_receiver_unlink)
                        await coordinator.async_request_refresh()
                await self._async_call(self.coordinator.api.async_disable_sender)
            else:
                master_uuid = _receiver_sender_uuid(self.coordinator)
                await self._async_call(self.coordinator.api.async_receiver_unlink)
                if master_uuid:
                    await self._async_remove_empty_group(master_uuid)
            await self.coordinator.async_request_refresh()

    async def _async_remove_empty_group(self, sender_uuid: str) -> None:
        """Switch the master's sender off when no receiver is linked to it.

        The AirLino keeps an enabled sender until it is switched off, even
        across reboots, so a group without receivers would otherwise remain.
        The receivers are asked directly, because the polled data can be
        outdated. If a device cannot be asked, the group is kept. An
        unavailable device is not asked: the group is kept if it was last
        known as linked, so the device rejoins when it is back.
        """
        master: AirlinoDataUpdateCoordinator | None = None
        others: list[AirlinoDataUpdateCoordinator] = []
        for _, coordinator in self._all_coordinators():
            if coordinator is self.coordinator:
                continue
            if _sender_uuid(coordinator) == sender_uuid:
                master = coordinator
            else:
                others.append(coordinator)
        if master is None:
            return
        for coordinator in others:
            if not coordinator.last_update_success:
                # The coordinator keeps the data of its last successful update.
                last_receiver = coordinator.data.receiver or {}
                if last_receiver.get("sender") == sender_uuid:
                    return
                continue
            try:
                receiver_state = await coordinator.api.async_get_receiver_state()
            except (AirlinoApiConnectionError, AirlinoApiError) as err:
                _LOGGER.debug("Keeping the multiroom group: %s", err)
                return
            if receiver_state.get("sender") == sender_uuid:
                return
        try:
            await master.api.async_disable_sender()
        except (AirlinoApiConnectionError, AirlinoApiError) as err:
            # This player has already left the group, so the action succeeded.
            _LOGGER.warning("Could not remove the empty multiroom group: %s", err)
            return
        await master.async_request_refresh()

    @override
    async def async_browse_media(
        self,
        media_content_type: MediaType | str | None = None,
        media_content_id: str | None = None,
    ) -> BrowseMedia:
        """Browse Home Assistant media sources."""
        return await media_source.async_browse_media(
            self.hass,
            media_content_id,
            content_filter=lambda item: item.media_content_type.startswith("audio/"),
        )

    @override
    async def async_play_media(
        self, media_type: MediaType | str, media_id: str, **kwargs: Any
    ) -> None:
        """Play a piece of media (URL or media source)."""
        self._ensure_not_multiroom_receiver()
        if is_media_source_id(media_id):
            play_item = await media_source.async_resolve_media(
                self.hass, media_id, self.entity_id
            )
            media_id = play_item.url
        elif media_type not in (
            MediaType.URL,
            MediaType.MUSIC,
        ) and not media_type.startswith("audio/"):
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="media_type_unsupported",
                translation_placeholders={"media_type": media_type},
            )
        elif not _is_valid_media_url(media_id):
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="media_url_invalid",
                translation_placeholders={"media_id": media_id},
            )

        media_id = async_process_play_media_url(self.hass, media_id)

        _LOGGER.debug("Playing media on AirLino")
        await self._async_call(self.coordinator.api.async_play_station, media_id)
        await self.coordinator.async_request_refresh()

    async def _async_is_playing(self) -> bool:
        """Return whether the device is playing, bypassing the cached state."""
        status = await self._async_call(self.coordinator.api.async_get_player_status)
        return status.get("state") == PLAYER_STATE_PLAYING

    @override
    async def async_media_play(self) -> None:
        """Start playback."""
        self._ensure_not_multiroom_receiver()
        if await self._async_is_playing():
            return
        await self._async_call(self.coordinator.api.async_play)
        await self.coordinator.async_request_refresh()

    @override
    async def async_media_pause(self) -> None:
        """Pause playback when it is currently playing."""
        self._ensure_not_multiroom_receiver()
        # The device only offers a toggle, so pausing must not resume playback.
        if not await self._async_is_playing():
            return
        await self._async_call(self.coordinator.api.async_playpause)
        await self.coordinator.async_request_refresh()

    @override
    async def async_media_play_pause(self) -> None:
        """Toggle between play and pause."""
        self._ensure_not_multiroom_receiver()
        await self._async_call(self.coordinator.api.async_playpause)
        await self.coordinator.async_request_refresh()

    @override
    async def async_media_stop(self) -> None:
        """Stop playback."""
        self._ensure_not_multiroom_receiver()
        await self._async_call(self.coordinator.api.async_stop)
        await self.coordinator.async_request_refresh()

    @override
    async def async_media_next_track(self) -> None:
        """Play next track."""
        self._ensure_not_multiroom_receiver()
        await self._async_call(self.coordinator.api.async_next)
        await self.coordinator.async_request_refresh()

    @override
    async def async_media_previous_track(self) -> None:
        """Play previous track."""
        self._ensure_not_multiroom_receiver()
        await self._async_call(self.coordinator.api.async_previous)
        await self.coordinator.async_request_refresh()

    @override
    async def async_set_volume_level(self, volume: float) -> None:
        """Set the volume level (0.0 - 1.0)."""
        await self._async_call(
            self.coordinator.api.async_set_master_volume,
            round(volume * VOLUME_MAX),
        )
        await self.coordinator.async_request_refresh()

    @override
    async def async_volume_up(self) -> None:
        """Increase the volume."""
        await self._async_call(self.coordinator.api.async_volume_up)
        await self.coordinator.async_request_refresh()

    @override
    async def async_volume_down(self) -> None:
        """Decrease the volume."""
        await self._async_call(self.coordinator.api.async_volume_down)
        await self.coordinator.async_request_refresh()
