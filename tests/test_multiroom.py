"""Tests for AirLino multiroom groups."""

import asyncio
from collections.abc import Awaitable, Callable, Generator
from datetime import timedelta
import logging
from typing import Any
from unittest.mock import MagicMock, create_autospec, patch

from airlino_api import (
    DEFAULT_PORT,
    PLAYER_STATE_PAUSED,
    PLAYER_STATE_PLAYING,
    PLAYER_STATE_STOPPED,
    RECEIVER_STATE_NOT_PLAYING,
    RECEIVER_STATE_OFF,
    RECEIVER_STATE_PLAYING,
    SENDER_STATE_PLAYING,
    SENDER_STATE_STOPPED,
    AirlinoApi,
    AirlinoApiConnectionError,
    AirlinoApiError,
)
from aiohttp.test_utils import TestClient
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.components.repairs import (
    process_repair_fix_flow,
    start_repair_fix_flow,
)
from pytest_homeassistant.typing import ClientSessionGenerator

from custom_components.airlino.const import DOMAIN, UPDATE_INTERVAL
from homeassistant.components.media_player import (
    ATTR_GROUP_MEMBERS,
    ATTR_MEDIA_CONTENT_ID,
    ATTR_MEDIA_CONTENT_TYPE,
    ATTR_MEDIA_VOLUME_LEVEL,
    DOMAIN as MEDIA_PLAYER_DOMAIN,
    SERVICE_JOIN,
    SERVICE_PLAY_MEDIA,
    SERVICE_UNJOIN,
    MediaPlayerEntityFeature,
)
from homeassistant.const import (
    ATTR_ENTITY_ID,
    ATTR_SUPPORTED_FEATURES,
    CONF_API_VERSION,
    CONF_HOST,
    CONF_PORT,
    SERVICE_MEDIA_NEXT_TRACK,
    SERVICE_MEDIA_PAUSE,
    SERVICE_MEDIA_PLAY,
    SERVICE_MEDIA_PLAY_PAUSE,
    SERVICE_MEDIA_PREVIOUS_TRACK,
    SERVICE_MEDIA_STOP,
    SERVICE_VOLUME_SET,
    STATE_IDLE,
    STATE_PAUSED,
    STATE_PLAYING,
    STATE_UNAVAILABLE,
    Platform,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component

LIVING_ROOM = "media_player.living_room"
KITCHEN = "media_player.kitchen"
BEDROOM = "media_player.bedroom"

RECEIVER_FEATURES = (
    MediaPlayerEntityFeature.VOLUME_SET
    | MediaPlayerEntityFeature.VOLUME_STEP
    | MediaPlayerEntityFeature.GROUPING
)


def _yielding(func: Callable[..., Any]) -> Callable[..., Awaitable[Any]]:
    """Return an async version of func that lets other tasks run first."""

    async def _call(*args: Any) -> Any:
        await asyncio.sleep(0)
        return func(*args)

    return _call


class FakeAirlino:
    """An AirLino whose multiroom state follows the commands it receives."""

    def __init__(self, name: str, host: str, mac: str, uuid: str) -> None:
        """Initialize the fake device."""
        self.name = name
        self.uuid = uuid
        self.sender: dict[str, Any] = {
            "enabled": False,
            "uuid": uuid,
            "state": SENDER_STATE_STOPPED,
        }
        self.receiver: dict[str, Any] = {"state": RECEIVER_STATE_OFF}
        self.entry = MockConfigEntry(
            domain=DOMAIN,
            title=name,
            data={CONF_HOST: host, CONF_PORT: DEFAULT_PORT, CONF_API_VERSION: "v22"},
            unique_id=mac,
        )
        api = create_autospec(AirlinoApi, instance=True)
        api.async_get_device_info.return_value = {
            "devicename": name,
            "model": "AirLino",
            "firmware": "6.4.1",
        }
        api.async_get_player_status.return_value = {
            "state": PLAYER_STATE_PLAYING,
            "status": {"source": "radio", "station": {"name": "Radio"}},
        }
        api.async_get_master_volume.return_value = 64
        # Like a network request, every multiroom call lets other tasks run.
        api.async_get_sender_status.side_effect = _yielding(lambda: dict(self.sender))
        api.async_get_receiver_state.side_effect = _yielding(
            lambda: dict(self.receiver)
        )
        api.async_enable_sender.side_effect = _yielding(self._enable_sender)
        api.async_disable_sender.side_effect = _yielding(self._disable_sender)
        api.async_receiver_link.side_effect = _yielding(self._link)
        api.async_receiver_unlink.side_effect = _yielding(self._unlink)
        self.api = api

    def _enable_sender(self, groupname: str, *args: Any) -> dict[str, Any]:
        self.sender.update(enabled=True, state=SENDER_STATE_PLAYING)
        return {}

    def _disable_sender(self) -> None:
        self.sender.update(enabled=False, state=SENDER_STATE_STOPPED)

    def _link(self, uuid: str) -> None:
        self.receiver = {"state": RECEIVER_STATE_PLAYING, "sender": uuid}

    def _unlink(self) -> None:
        self.receiver = {"state": RECEIVER_STATE_OFF}

    def make_master(self) -> None:
        """Make this device a master on the device side only."""
        self._enable_sender("")

    def link_to(self, master: FakeAirlino) -> None:
        """Link this device to a master on the device side only."""
        self._link(master.uuid)


@pytest.fixture(autouse=True)
def platforms() -> Generator[None]:
    """Only set up the media player platform."""
    with patch("custom_components.airlino._PLATFORMS", [Platform.MEDIA_PLAYER]):
        yield


@pytest.fixture
def living_room() -> FakeAirlino:
    """Return the living room AirLino."""
    return FakeAirlino("Living room", "192.0.2.1", "00:23:b1:00:00:01", "uuid-1")


@pytest.fixture
def kitchen() -> FakeAirlino:
    """Return the kitchen AirLino."""
    return FakeAirlino("Kitchen", "192.0.2.2", "00:23:b1:00:00:02", "uuid-2")


@pytest.fixture
def bedroom() -> FakeAirlino:
    """Return the bedroom AirLino."""
    return FakeAirlino("Bedroom", "192.0.2.3", "00:23:b1:00:00:03", "uuid-3")


@pytest.fixture
def setup_devices(
    hass: HomeAssistant,
    mock_airlino_api_class: MagicMock,
    living_room: FakeAirlino,
    kitchen: FakeAirlino,
    bedroom: FakeAirlino,
):
    """Return a function that sets up AirLinos like Home Assistant at startup."""
    apis = {
        device.entry.data[CONF_HOST]: device.api
        for device in (living_room, kitchen, bedroom)
    }
    mock_airlino_api_class.side_effect = lambda **kwargs: apis[kwargs[CONF_HOST]]

    async def _setup(*devices: FakeAirlino) -> None:
        for device in devices:
            device.entry.add_to_hass(hass)
        assert await async_setup_component(hass, DOMAIN, {})
        await hass.async_block_till_done()

    return _setup


async def _update(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """Let all AirLinos poll once."""
    # Updates run at a random fraction of a second after the interval.
    freezer.tick(UPDATE_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    # Scheduled updates run as background tasks.
    await hass.async_block_till_done(wait_background_tasks=True)


def _members(hass: HomeAssistant, entity_id: str) -> list[str] | None:
    return hass.states.get(entity_id).attributes.get(ATTR_GROUP_MEMBERS)


async def _join(hass: HomeAssistant, entity_id: str, members: list[str]) -> None:
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        SERVICE_JOIN,
        {ATTR_ENTITY_ID: entity_id, ATTR_GROUP_MEMBERS: members},
        blocking=True,
    )


async def _unjoin(hass: HomeAssistant, entity_id: str) -> None:
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN, SERVICE_UNJOIN, {ATTR_ENTITY_ID: entity_id}, blocking=True
    )


async def test_existing_group_is_shown_at_startup(
    hass: HomeAssistant,
    setup_devices,
    living_room: FakeAirlino,
    kitchen: FakeAirlino,
    bedroom: FakeAirlino,
) -> None:
    """Read existing groups from the devices, with the master first."""
    living_room.make_master()
    kitchen.link_to(living_room)
    bedroom.link_to(living_room)

    await setup_devices(bedroom, kitchen, living_room)

    expected = [LIVING_ROOM, BEDROOM, KITCHEN]
    assert _members(hass, LIVING_ROOM) == expected
    assert _members(hass, KITCHEN) == expected
    assert _members(hass, BEDROOM) == expected


async def test_receiver_state_and_features(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    setup_devices,
    living_room: FakeAirlino,
    kitchen: FakeAirlino,
) -> None:
    """Show a receiver's own state and only offer volume and grouping."""
    living_room.make_master()
    kitchen.link_to(living_room)
    await setup_devices(living_room, kitchen)

    master = hass.states.get(LIVING_ROOM)
    receiver = hass.states.get(KITCHEN)
    assert master.state == STATE_PLAYING
    assert master.attributes[ATTR_SUPPORTED_FEATURES] & MediaPlayerEntityFeature.PLAY
    assert receiver.state == STATE_PLAYING
    assert receiver.attributes[ATTR_SUPPORTED_FEATURES] == RECEIVER_FEATURES

    # Nothing to receive: the receiver is idle, as it cannot pause on its own.
    kitchen.receiver["state"] = RECEIVER_STATE_NOT_PLAYING
    await _update(hass, freezer)
    assert hass.states.get(KITCHEN).state == STATE_IDLE


@pytest.mark.parametrize(
    ("player_state", "expected"),
    [
        (PLAYER_STATE_PLAYING, STATE_PLAYING),
        (PLAYER_STATE_PAUSED, STATE_PAUSED),
        (PLAYER_STATE_STOPPED, STATE_IDLE),
    ],
)
async def test_master_shows_its_player_state(
    hass: HomeAssistant,
    setup_devices,
    living_room: FakeAirlino,
    kitchen: FakeAirlino,
    player_state: int,
    expected: str,
) -> None:
    """Show the master's player state, not whether the group stream runs."""
    living_room.make_master()
    kitchen.link_to(living_room)
    living_room.api.async_get_player_status.return_value = {"state": player_state}
    await setup_devices(living_room, kitchen)

    assert living_room.sender["state"] == SENDER_STATE_PLAYING
    assert hass.states.get(LIVING_ROOM).state == expected


@pytest.mark.parametrize(
    ("service", "data"),
    [
        (SERVICE_MEDIA_PLAY, {}),
        (SERVICE_MEDIA_PAUSE, {}),
        (SERVICE_MEDIA_PLAY_PAUSE, {}),
        (SERVICE_MEDIA_STOP, {}),
        (SERVICE_MEDIA_NEXT_TRACK, {}),
        (SERVICE_MEDIA_PREVIOUS_TRACK, {}),
        (
            SERVICE_PLAY_MEDIA,
            {
                ATTR_MEDIA_CONTENT_ID: "http://example.test/stream.mp3",
                ATTR_MEDIA_CONTENT_TYPE: "music",
            },
        ),
    ],
)
async def test_receiver_rejects_playback_commands(
    hass: HomeAssistant,
    setup_devices,
    living_room: FakeAirlino,
    kitchen: FakeAirlino,
    service: str,
    data: dict[str, Any],
) -> None:
    """Reject playback commands on a receiver, which follows its master."""
    living_room.make_master()
    kitchen.link_to(living_room)
    await setup_devices(living_room, kitchen)

    # The features are checked by Home Assistant first, so call the entity.
    entity = hass.data["entity_components"][MEDIA_PLAYER_DOMAIN].get_entity(KITCHEN)
    method = {
        SERVICE_MEDIA_PLAY: entity.async_media_play,
        SERVICE_MEDIA_PAUSE: entity.async_media_pause,
        SERVICE_MEDIA_PLAY_PAUSE: entity.async_media_play_pause,
        SERVICE_MEDIA_STOP: entity.async_media_stop,
        SERVICE_MEDIA_NEXT_TRACK: entity.async_media_next_track,
        SERVICE_MEDIA_PREVIOUS_TRACK: entity.async_media_previous_track,
    }.get(service)
    with pytest.raises(ServiceValidationError) as err:
        if method:
            await method()
        else:
            await entity.async_play_media(
                data[ATTR_MEDIA_CONTENT_TYPE], data[ATTR_MEDIA_CONTENT_ID]
            )
    assert err.value.translation_key == "multiroom_receiver_control"
    kitchen.api.async_play.assert_not_awaited()
    kitchen.api.async_play_station.assert_not_awaited()

    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        SERVICE_VOLUME_SET,
        {ATTR_ENTITY_ID: KITCHEN, ATTR_MEDIA_VOLUME_LEVEL: 0.5},
        blocking=True,
    )
    kitchen.api.async_set_master_volume.assert_awaited_once()


async def test_join_creates_group(
    hass: HomeAssistant,
    setup_devices,
    living_room: FakeAirlino,
    kitchen: FakeAirlino,
    bedroom: FakeAirlino,
) -> None:
    """Create a group, skipping the target itself and repeated players."""
    await setup_devices(living_room, kitchen, bedroom)

    await _join(hass, LIVING_ROOM, [LIVING_ROOM, KITCHEN, BEDROOM, KITCHEN])

    living_room.api.async_enable_sender.assert_awaited_once_with("Living room Group")
    kitchen.api.async_receiver_link.assert_awaited_once_with("uuid-1")
    bedroom.api.async_receiver_link.assert_awaited_once_with("uuid-1")
    living_room.api.async_receiver_link.assert_not_awaited()
    expected = [LIVING_ROOM, BEDROOM, KITCHEN]
    assert _members(hass, LIVING_ROOM) == expected
    assert _members(hass, KITCHEN) == expected
    assert hass.states.get(KITCHEN).attributes[ATTR_SUPPORTED_FEATURES] == (
        RECEIVER_FEATURES
    )


async def test_join_extends_group_without_changing_members(
    hass: HomeAssistant,
    setup_devices,
    living_room: FakeAirlino,
    kitchen: FakeAirlino,
    bedroom: FakeAirlino,
) -> None:
    """Neither enable the sender again nor relink a linked receiver."""
    living_room.make_master()
    kitchen.link_to(living_room)
    await setup_devices(living_room, kitchen, bedroom)

    await _join(hass, LIVING_ROOM, [KITCHEN, BEDROOM])

    living_room.api.async_enable_sender.assert_not_awaited()
    kitchen.api.async_receiver_link.assert_not_awaited()
    bedroom.api.async_receiver_link.assert_awaited_once_with("uuid-1")


async def test_join_without_other_players_does_nothing(
    hass: HomeAssistant, setup_devices, living_room: FakeAirlino
) -> None:
    """Do nothing when join only names the target itself."""
    await setup_devices(living_room)
    living_room.api.async_get_sender_status.reset_mock()

    await _join(hass, LIVING_ROOM, [LIVING_ROOM])

    living_room.api.async_get_sender_status.assert_not_awaited()
    living_room.api.async_enable_sender.assert_not_awaited()


@pytest.mark.parametrize(
    ("prepare", "members", "translation_key"),
    [
        (lambda devices: None, ["media_player.unknown"], "entity_not_found"),
        (
            lambda devices: devices[1].make_master(),
            [KITCHEN],
            "member_already_grouped",
        ),
        (
            lambda devices: devices[1].link_to(devices[2]),
            [KITCHEN],
            "member_already_grouped",
        ),
        (
            lambda devices: devices[0].sender.pop("uuid"),
            [KITCHEN],
            "sender_uuid_missing",
        ),
    ],
)
async def test_join_rejected_before_changes(
    hass: HomeAssistant,
    setup_devices,
    living_room: FakeAirlino,
    kitchen: FakeAirlino,
    bedroom: FakeAirlino,
    prepare,
    members: list[str],
    translation_key: str,
) -> None:
    """Check all players before changing any device."""
    prepare((living_room, kitchen, bedroom))
    await setup_devices(living_room, kitchen, bedroom)

    with pytest.raises(ServiceValidationError) as err:
        await _join(hass, LIVING_ROOM, [BEDROOM, *members])

    assert err.value.translation_key == translation_key
    living_room.api.async_enable_sender.assert_not_awaited()
    bedroom.api.async_receiver_link.assert_not_awaited()


async def test_join_rejects_unavailable_player(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    setup_devices,
    living_room: FakeAirlino,
    kitchen: FakeAirlino,
) -> None:
    """Reject a player that is unavailable."""
    await setup_devices(living_room, kitchen)
    kitchen.api.async_get_player_status.side_effect = AirlinoApiConnectionError("off")
    await _update(hass, freezer)
    assert hass.states.get(KITCHEN).state == STATE_UNAVAILABLE

    with pytest.raises(ServiceValidationError) as err:
        await _join(hass, LIVING_ROOM, [KITCHEN])

    assert err.value.translation_key == "device_unavailable"
    living_room.api.async_enable_sender.assert_not_awaited()


async def test_join_command_error(
    hass: HomeAssistant,
    setup_devices,
    living_room: FakeAirlino,
    kitchen: FakeAirlino,
) -> None:
    """Raise a translated error when a device command fails."""
    await setup_devices(living_room, kitchen)
    kitchen.api.async_receiver_link.side_effect = AirlinoApiError("failed")

    with pytest.raises(HomeAssistantError) as err:
        await _join(hass, LIVING_ROOM, [KITCHEN])

    assert err.value.translation_key == "api_error"


async def test_overlapping_joins_do_not_share_a_player(
    hass: HomeAssistant,
    setup_devices,
    living_room: FakeAirlino,
    kitchen: FakeAirlino,
    bedroom: FakeAirlino,
) -> None:
    """Run group changes one after another, so a player joins only one group."""
    await setup_devices(living_room, kitchen, bedroom)

    results = await asyncio.gather(
        _join(hass, LIVING_ROOM, [KITCHEN]),
        _join(hass, BEDROOM, [KITCHEN]),
        return_exceptions=True,
    )

    assert results[0] is None
    assert isinstance(results[1], ServiceValidationError)
    assert results[1].translation_key == "member_already_grouped"
    assert kitchen.receiver["sender"] == "uuid-1"
    bedroom.api.async_enable_sender.assert_not_awaited()


async def test_receiver_join_with_current_group_does_nothing(
    hass: HomeAssistant,
    setup_devices,
    living_room: FakeAirlino,
    kitchen: FakeAirlino,
) -> None:
    """Accept the group dialog of a receiver when nothing changes."""
    living_room.make_master()
    kitchen.link_to(living_room)
    await setup_devices(living_room, kitchen)

    await _join(hass, KITCHEN, [LIVING_ROOM])

    living_room.api.async_enable_sender.assert_not_awaited()
    kitchen.api.async_receiver_link.assert_not_awaited()


async def test_receiver_join_adds_players_to_master_group(
    hass: HomeAssistant,
    setup_devices,
    living_room: FakeAirlino,
    kitchen: FakeAirlino,
    bedroom: FakeAirlino,
) -> None:
    """Add players ticked in a receiver's group dialog to the master's group."""
    living_room.make_master()
    kitchen.link_to(living_room)
    await setup_devices(living_room, kitchen, bedroom)

    await _join(hass, KITCHEN, [LIVING_ROOM, BEDROOM])

    bedroom.api.async_receiver_link.assert_awaited_once_with("uuid-1")
    assert _members(hass, KITCHEN) == [LIVING_ROOM, BEDROOM, KITCHEN]


async def test_receiver_join_without_master_is_rejected(
    hass: HomeAssistant,
    setup_devices,
    living_room: FakeAirlino,
    kitchen: FakeAirlino,
    bedroom: FakeAirlino,
) -> None:
    """Reject adding players when the receiver's master is not set up."""
    kitchen.link_to(living_room)
    await setup_devices(kitchen, bedroom)

    with pytest.raises(ServiceValidationError) as err:
        await _join(hass, KITCHEN, [BEDROOM])

    assert err.value.translation_key == "multiroom_receiver_control"
    bedroom.api.async_receiver_link.assert_not_awaited()


async def test_unjoin_master_ends_group(
    hass: HomeAssistant,
    setup_devices,
    living_room: FakeAirlino,
    kitchen: FakeAirlino,
    bedroom: FakeAirlino,
) -> None:
    """Unlink the master's receivers only and switch its sender off."""
    living_room.make_master()
    kitchen.link_to(living_room)
    bedroom.make_master()
    await setup_devices(living_room, kitchen, bedroom)

    await _unjoin(hass, LIVING_ROOM)

    kitchen.api.async_receiver_unlink.assert_awaited_once()
    bedroom.api.async_receiver_unlink.assert_not_awaited()
    living_room.api.async_disable_sender.assert_awaited_once()
    assert _members(hass, LIVING_ROOM) is None
    assert _members(hass, KITCHEN) is None


async def test_unjoin_master_unlinks_receiver_not_yet_polled(
    hass: HomeAssistant,
    setup_devices,
    living_room: FakeAirlino,
    kitchen: FakeAirlino,
    bedroom: FakeAirlino,
) -> None:
    """Unlink a receiver whose new link the polled data does not show yet."""
    living_room.make_master()
    await setup_devices(living_room, kitchen, bedroom)
    # Linked after the last update, e.g. moments ago or in the AirLino app.
    kitchen.link_to(living_room)
    bedroom.api.async_get_receiver_state.side_effect = AirlinoApiConnectionError("x")

    await _unjoin(hass, LIVING_ROOM)

    kitchen.api.async_receiver_unlink.assert_awaited_once()
    bedroom.api.async_receiver_unlink.assert_not_awaited()
    living_room.api.async_disable_sender.assert_awaited_once()


async def test_unjoin_last_receiver_removes_group(
    hass: HomeAssistant,
    setup_devices,
    living_room: FakeAirlino,
    kitchen: FakeAirlino,
) -> None:
    """Switch the master's sender off when its last receiver leaves."""
    living_room.make_master()
    kitchen.link_to(living_room)
    await setup_devices(living_room, kitchen)

    await _unjoin(hass, KITCHEN)

    kitchen.api.async_receiver_unlink.assert_awaited_once()
    living_room.api.async_disable_sender.assert_awaited_once()
    assert _members(hass, LIVING_ROOM) is None


async def test_unjoin_receiver_keeps_group_with_other_receiver(
    hass: HomeAssistant,
    setup_devices,
    living_room: FakeAirlino,
    kitchen: FakeAirlino,
    bedroom: FakeAirlino,
) -> None:
    """Keep the group while another receiver is still linked."""
    living_room.make_master()
    kitchen.link_to(living_room)
    bedroom.link_to(living_room)
    await setup_devices(living_room, kitchen, bedroom)

    await _unjoin(hass, KITCHEN)

    living_room.api.async_disable_sender.assert_not_awaited()
    assert _members(hass, LIVING_ROOM) == [LIVING_ROOM, BEDROOM]


async def test_unjoin_receiver_keeps_group_when_device_cannot_be_asked(
    hass: HomeAssistant,
    setup_devices,
    living_room: FakeAirlino,
    kitchen: FakeAirlino,
    bedroom: FakeAirlino,
) -> None:
    """Keep the group when another device does not answer."""
    living_room.make_master()
    kitchen.link_to(living_room)
    await setup_devices(living_room, kitchen, bedroom)
    bedroom.api.async_get_receiver_state.side_effect = AirlinoApiConnectionError("x")

    await _unjoin(hass, KITCHEN)

    living_room.api.async_disable_sender.assert_not_awaited()


async def test_unjoin_receiver_skips_unavailable_devices(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    setup_devices,
    living_room: FakeAirlino,
    kitchen: FakeAirlino,
    bedroom: FakeAirlino,
) -> None:
    """Do not ask unavailable devices whether they are still linked."""
    living_room.make_master()
    kitchen.link_to(living_room)
    await setup_devices(living_room, kitchen, bedroom)
    bedroom.api.async_get_player_status.side_effect = AirlinoApiConnectionError("x")
    await _update(hass, freezer)
    bedroom.api.async_get_receiver_state.reset_mock()

    await _unjoin(hass, KITCHEN)

    bedroom.api.async_get_receiver_state.assert_not_awaited()
    living_room.api.async_disable_sender.assert_awaited_once()


async def test_unjoin_receiver_keeps_group_of_unavailable_receiver(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    setup_devices,
    living_room: FakeAirlino,
    kitchen: FakeAirlino,
    bedroom: FakeAirlino,
) -> None:
    """Keep the group for an unavailable device that was last linked to it."""
    living_room.make_master()
    kitchen.link_to(living_room)
    bedroom.link_to(living_room)
    await setup_devices(living_room, kitchen, bedroom)
    bedroom.api.async_get_player_status.side_effect = AirlinoApiConnectionError("x")
    await _update(hass, freezer)

    await _unjoin(hass, KITCHEN)

    kitchen.api.async_receiver_unlink.assert_awaited_once()
    living_room.api.async_disable_sender.assert_not_awaited()

    # The device rejoins the group when it is back.
    bedroom.api.async_get_player_status.side_effect = None
    await _update(hass, freezer)
    assert _members(hass, LIVING_ROOM) == [LIVING_ROOM, BEDROOM]


async def test_unjoin_receiver_succeeds_when_group_removal_fails(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    setup_devices,
    living_room: FakeAirlino,
    kitchen: FakeAirlino,
) -> None:
    """Report a failed group removal only in the log."""
    living_room.make_master()
    kitchen.link_to(living_room)
    await setup_devices(living_room, kitchen)
    living_room.api.async_disable_sender.side_effect = AirlinoApiError("failed")

    with caplog.at_level(logging.WARNING):
        await _unjoin(hass, KITCHEN)

    kitchen.api.async_receiver_unlink.assert_awaited_once()
    assert "Could not remove the empty multiroom group" in caplog.text


async def test_unjoin_receiver_without_known_master(
    hass: HomeAssistant,
    setup_devices,
    living_room: FakeAirlino,
    kitchen: FakeAirlino,
) -> None:
    """Unlink a receiver whose master is not set up in Home Assistant."""
    kitchen.link_to(living_room)
    await setup_devices(kitchen)

    await _unjoin(hass, KITCHEN)

    kitchen.api.async_receiver_unlink.assert_awaited_once()
    assert _members(hass, KITCHEN) is None


async def test_group_follows_device_changes_immediately(
    hass: HomeAssistant,
    setup_devices,
    living_room: FakeAirlino,
    kitchen: FakeAirlino,
) -> None:
    """Update every player as soon as one device reports a group change."""
    kitchen.link_to(living_room)
    await setup_devices(living_room, kitchen)
    assert _members(hass, KITCHEN) == [KITCHEN]

    # Only the master polls; the receiver shows the group right away.
    living_room.make_master()
    await living_room.entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert _members(hass, KITCHEN) == [LIVING_ROOM, KITCHEN]

    # Removing a player from Home Assistant updates the others at once.
    await hass.config_entries.async_unload(kitchen.entry.entry_id)
    await hass.async_block_till_done()
    assert _members(hass, LIVING_ROOM) == [LIVING_ROOM]


async def test_unavailable_master_leaves_group(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    setup_devices,
    living_room: FakeAirlino,
    kitchen: FakeAirlino,
) -> None:
    """Do not show an unavailable master in the group."""
    living_room.make_master()
    kitchen.link_to(living_room)
    await setup_devices(living_room, kitchen)

    living_room.api.async_get_player_status.side_effect = AirlinoApiConnectionError(
        "off"
    )
    await _update(hass, freezer)

    assert hass.states.get(LIVING_ROOM).state == STATE_UNAVAILABLE
    assert _members(hass, KITCHEN) == [KITCHEN]


async def test_multiroom_state_kept_when_it_cannot_be_read(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    setup_devices,
    living_room: FakeAirlino,
    kitchen: FakeAirlino,
) -> None:
    """Keep the last known group when only the multiroom state fails."""
    living_room.make_master()
    kitchen.link_to(living_room)
    await setup_devices(living_room, kitchen)

    kitchen.api.async_get_receiver_state.side_effect = AirlinoApiError("busy")
    await _update(hass, freezer)

    assert hass.states.get(KITCHEN).state == STATE_PLAYING
    assert _members(hass, KITCHEN) == [LIVING_ROOM, KITCHEN]


async def test_master_not_found_issue(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    issue_registry: ir.IssueRegistry,
    setup_devices,
    living_room: FakeAirlino,
    kitchen: FakeAirlino,
) -> None:
    """Raise a fixable issue once the master was missing for two updates."""
    living_room.make_master()
    kitchen.link_to(living_room)
    await setup_devices(living_room, kitchen)
    issue_id = f"master_not_found_{kitchen.entry.entry_id}"

    living_room.api.async_get_player_status.side_effect = AirlinoApiConnectionError(
        "off"
    )
    await _update(hass, freezer)
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None

    await _update(hass, freezer)
    issue = issue_registry.async_get_issue(DOMAIN, issue_id)
    assert issue is not None
    assert issue.is_fixable
    assert issue.severity is ir.IssueSeverity.ERROR
    assert issue.translation_key == "master_not_found"
    assert issue.translation_placeholders == {"name": "Kitchen"}

    living_room.api.async_get_player_status.side_effect = None
    await _update(hass, freezer)
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


async def test_no_issue_without_group(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    issue_registry: ir.IssueRegistry,
    setup_devices,
    living_room: FakeAirlino,
) -> None:
    """Do not raise the issue for a player that is not a receiver."""
    await setup_devices(living_room)

    for _ in range(3):
        await _update(hass, freezer)

    assert not issue_registry.issues


@pytest.fixture
async def repair_client(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    setup_devices,
    living_room: FakeAirlino,
    kitchen: FakeAirlino,
) -> TestClient:
    """Return a client for the repairs API, with the kitchen's issue raised."""
    assert await async_setup_component(hass, "repairs", {})
    kitchen.link_to(living_room)
    await setup_devices(kitchen)
    await _update(hass, freezer)
    await _update(hass, freezer)
    return await hass_client()


async def test_fix_unlinks_receiver(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    repair_client: TestClient,
    kitchen: FakeAirlino,
) -> None:
    """Unlink the receiver after confirmation and remove the issue."""
    issue_id = f"master_not_found_{kitchen.entry.entry_id}"
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None

    result = await start_repair_fix_flow(repair_client, DOMAIN, issue_id)
    assert result["step_id"] == "confirm"
    assert result["description_placeholders"] == {"name": "Kitchen"}
    kitchen.api.async_receiver_unlink.assert_not_awaited()

    result = await process_repair_fix_flow(repair_client, result["flow_id"])
    assert result["type"] == "create_entry"
    kitchen.api.async_receiver_unlink.assert_awaited_once()
    await hass.async_block_till_done()
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None
    assert hass.states.get(KITCHEN).attributes[ATTR_SUPPORTED_FEATURES] & (
        MediaPlayerEntityFeature.PLAY
    )


async def test_fix_shows_error_when_unlink_fails(
    repair_client: TestClient, kitchen: FakeAirlino
) -> None:
    """Keep the dialog open with an error when the device does not answer."""
    issue_id = f"master_not_found_{kitchen.entry.entry_id}"
    kitchen.api.async_receiver_unlink.side_effect = AirlinoApiConnectionError("x")

    result = await start_repair_fix_flow(repair_client, DOMAIN, issue_id)
    result = await process_repair_fix_flow(repair_client, result["flow_id"])

    assert result["type"] == "form"
    assert result["errors"] == {"base": "cannot_connect"}


async def test_fix_aborts_when_device_not_loaded(
    hass: HomeAssistant, repair_client: TestClient, kitchen: FakeAirlino
) -> None:
    """Abort when the AirLino is not set up at the moment."""
    issue_id = f"master_not_found_{kitchen.entry.entry_id}"
    await hass.config_entries.async_unload(kitchen.entry.entry_id)
    await hass.async_block_till_done()

    result = await start_repair_fix_flow(repair_client, DOMAIN, issue_id)

    assert result["type"] == "abort"
    assert result["reason"] == "device_not_loaded"
