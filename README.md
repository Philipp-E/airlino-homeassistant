# AirLino for Home Assistant

Custom integration for [AirLino](https://www.lintech.de/) Wi-Fi audio streamers made by LinTech GmbH.
It controls AirLino devices locally through their HTTP API and exposes each device as a media player.

[![Open your Home Assistant instance and start setting up AirLino.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=airlino)

## Supported devices

- AirLino®
- AirLino® plus
- AirLino® max
- AirLino® pro

Devices with an API version older than v19 (firmware 5.0.4 or older) are not supported.

## Installation

### Marketplace

AirLino is listed in the Home Assistant Marketplace.
Go to **Settings** > **Marketplace**, search for **AirLino**, install it, and restart Home Assistant if asked.

<!-- ha-marketplace:exclude-start -->
[![Open your Home Assistant instance and open this repository in the Marketplace.](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=Philipp-E&repository=airlino-homeassistant&category=integration)

### Custom repository

If AirLino does not show up in your Marketplace, add this repository with **Add from link** in the Marketplace, then install it as above.
This needs an administrator account and a GitHub connection in the Marketplace.

### Manual

1. Copy the `custom_components/airlino` folder of this repository into the `custom_components` folder of your Home Assistant configuration directory.
2. Restart Home Assistant.
<!-- ha-marketplace:exclude-end -->

## Configuration

AirLino devices on your network are discovered automatically using Zeroconf.
You can also add one manually: go to **Settings** > **Devices & services** > **Add integration** and search for **AirLino**.

| Option | Description |
| ------ | ----------- |
| Host | IP address or hostname of the device, for example `192.168.1.100` or `AirLino-12AB.local`. You can find it in your router or in the AirLino app. |
| Port | Port of the device's HTTP API. The default is `8989`. |

There are no further options.

## Supported functionality

Each AirLino becomes a media player entity that supports:

- Play and pause
- Stop
- Volume control. The devices do not support mute.
- Playing MP3 or Ogg/Vorbis streams, for example radio stations or text-to-speech
- Next and previous item in the playlist, for example the next radio station
- Multiroom grouping with `media_player.join` and `media_player.unjoin`. A grouped receiver follows its sender, so only volume control is available on receivers. When the last receiver leaves a group, the group is removed. A receiver that is switched off still counts as a member, so it rejoins its group when it is back. A speaker that is already part of another group cannot be added; remove it from that group first.

In Home Assistant's group dialog, the player you opened it for is always ticked and can't be unticked.
To take a receiver out of a group, untick it in the master's dialog, or call `media_player.unjoin` on the receiver.
In a receiver's dialog, players you tick are added to the master's group, and unticking the master ends the whole group.

If a receiver's master is unreachable or no longer set up in Home Assistant for about a minute, a repair issue appears under **Settings** > **System** > **Repairs**, like the "Master not found" message in the AirLino app.
Select **Fix** to unlink the receiver. The issue disappears by itself when the master is back.
Disabling or deleting the master in Home Assistant does not change the devices: the group keeps playing until you unlink the receivers.

The integration polls each device every 30 seconds.

### Automation Example: start the radio every morning

```yaml
alias: "Play radio stream in the morning"
triggers:
  - trigger: time
    at: "07:30:00"
actions:
  - action: media_player.media_play
    target:
      entity_id: media_player.living_room
```

### Automation Example: group speakers and start playback

```yaml
alias: "Start party playback"
triggers:
  - trigger: state
    entity_id: input_boolean.party_mode
    to: "on"
actions:
  - action: media_player.join
    target:
      entity_id: media_player.living_room
    data:
      group_members:
        - media_player.kitchen
  - action: media_player.media_play
    target:
      entity_id: media_player.living_room
```

## Known limitations

- TIDAL, Qobuz and source selection are not supported.
- A new multiroom group shows up in Home Assistant up to 30 seconds after it was created, because the device reports a new link only with a delay and the new state shows up with the next polling trigger (30s).
- When a multiroom group is removed, the AirLino restarts Spotify Connect and stops AirPlay on the master, which interrupts playback from those sources. Radio keeps playing on the master after a short gap.
- AirLino devices report themselves as idle while playing through Spotify Connect or Bluetooth. As a workaround, check the state of the Spotify integration.
- A text-to-speech MP3 stream repeats until it is stopped.
- Internet radio started from Home Assistant is reported by the device as source `other`.
- The device does not provide cover images of radio stations.
- AirLino devices have no unique ID, so the integration uses the MAC address of the network interface in use. If the device switches interface, for example from Ethernet to Wi-Fi, it shows up as a new device.

## Troubleshooting

### "Devicename not a media renderer" when grouping

The device works, but multiroom, which needs UPnP, does not accept it.
Open the AirLino app, select the device, open its **settings** and enable UPnP under **Source Selection**.

## Removal

Go to **Settings** > **Devices & services**, select **AirLino**, and delete each entry.
Then remove the integration in the Marketplace, or delete `custom_components/airlino` if you installed it manually, and restart Home Assistant.

<!-- ha-marketplace:exclude-start -->
## Development

This follows the official guides
[Publish a custom integration](https://contributors.home-assistant.io/marketplace/guides/integrations/)
and [Test a custom integration](https://contributors.home-assistant.io/marketplace/guides/testing/).

### Tests

The tests use [pytest-homeassistant](https://pypi.org/project/pytest-homeassistant/) and need Python 3.14.
Keep its version in `requirements_test.txt` in step with the Home Assistant version you test against.

```bash
uv venv --python 3.14 .venv
source .venv/bin/activate
uv pip install -r requirements_test.txt
# Apply Home Assistant's own dependency pins (for example habluetooth)
uv pip install -r requirements_test.txt \
  -c "$(python -c 'import homeassistant, pathlib; print(pathlib.Path(homeassistant.__file__).parent / "package_constraints.txt")')"
pytest --cov=custom_components.airlino --cov-report=term-missing
```

### Try it in Home Assistant

To try a change, install it manually (see [Manual](#manual)) in a test instance of Home Assistant, and restart Home Assistant after every change.
<!-- ha-marketplace:exclude-end -->

## Disclaimer

This integration is a third-party community project and is not affiliated with LinTech GmbH.
