"""Constants for the AirLino integration."""

import asyncio
from datetime import timedelta
import logging

from awesomeversion import AwesomeVersion

from homeassistant.util.hass_dict import HassKey

DOMAIN = "airlino"

# One lock for all AirLino devices: multiroom changes read the state of
# several devices and then change it, so they must not overlap.
DATA_GROUP_LOCK: HassKey[asyncio.Lock] = HassKey(DOMAIN)

# Sent when the data of an AirLino device was updated, so the other AirLino
# media players can update their group members.
SIGNAL_DEVICE_UPDATED = f"{DOMAIN}_device_updated"

# Repair issue for a receiver whose multiroom master cannot be found.
ISSUE_MASTER_NOT_FOUND = "master_not_found"

MIN_API_VERSION = AwesomeVersion("v19")

UPDATE_INTERVAL = timedelta(seconds=30)

LOGGER = logging.getLogger(__package__)
