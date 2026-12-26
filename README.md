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

Add this repository in the Home Assistant Marketplace, install **AirLino**, and restart Home Assistant if asked.

[![Open your Home Assistant instance and open this repository in the Marketplace.](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=Philipp-E&repository=airlino-homeassistant&category=integration)

<!-- ha-marketplace:exclude-start -->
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

The integration polls each device every 30 seconds.

### Example: start the radio every morning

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

## Known limitations

- TIDAL, Qobuz and source selection are not supported.
- Multiroom grouping (join and unjoin) is not supported yet.
- AirLino devices report themselves as idle while playing through Spotify Connect or Bluetooth. As a workaround, check the state of the Spotify integration.
- A text-to-speech MP3 stream repeats until it is stopped.
- Internet radio started from Home Assistant is reported by the device as source `other`.
- The device does not provide cover images of radio stations.
- AirLino devices have no unique ID, so the integration uses the MAC address of the network interface in use. If the device switches interface, for example from Ethernet to Wi-Fi, it shows up as a new device.

## Removal

Go to **Settings** > **Devices & services**, select **AirLino**, and delete each entry.
Then remove the integration in the Marketplace, or delete `custom_components/airlino` if you installed it manually, and restart Home Assistant.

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

As described in [Try it before you release](https://contributors.home-assistant.io/marketplace/guides/integrations/), either:

- copy `custom_components/airlino/` into the `custom_components/` folder of your Home Assistant configuration and restart Home Assistant, or
- use the [Home Assistant Core development environment](https://contributors.home-assistant.io/core/development/environment/): copy `custom_components/airlino/` into `config/custom_components/airlino/` of your Core checkout and start the **Run Home Assistant Core** task, or press `F5` to debug.

Restart Home Assistant after every change.

## Disclaimer

This integration is a third-party community project and is not affiliated with LinTech GmbH.
