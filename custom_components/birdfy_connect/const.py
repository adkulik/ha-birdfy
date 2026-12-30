"""Constants for the Birdfy integration."""

from __future__ import annotations

from datetime import timedelta
from typing import Final

DOMAIN: Final = "birdfy_connect"

CONF_PASSWORD_HASH: Final = "password_hash"
CONF_UDID: Final = "udid"
CONF_SCAN_INTERVAL: Final = "scan_interval"
CONF_SPECIES_LANGUAGE: Final = "species_language"
CONF_HISTORY_DAYS: Final = "history_days"

DEFAULT_SCAN_INTERVAL: Final = 60  # seconds
MIN_SCAN_INTERVAL: Final = 30
MAX_SCAN_INTERVAL: Final = 900

# How many recent events are requested on each poll.
EVENT_FETCH_LIMIT: Final = 100
# Visits kept when motion events fill the list above.
OLDER_VISITS_WANTED: Final = 100
OLDER_VISITS_KEPT: Final = timedelta(days=30)  # Birdfy deletes the clips after about this long
OLDER_VISITS_ENOUGH: Final = 10  # look further back after a start if there are fewer visits
OLDER_VISITS_PAGES: Final = 10  # of 100 events

EVENT_TYPE_VISIT: Final = "bird_visit"
EVENT_TYPE_ANIMAL: Final = "animal_visit"

DEVICE_REFRESH_INTERVAL: Final = timedelta(hours=6)

# The camera status (battery, Wi-Fi) changes slowly; read it this often.
STATUS_REFRESH_INTERVAL: Final = timedelta(minutes=15)
# Without a successful read for this long, the last known status counts as outdated.
STATUS_OUTDATED_AFTER: Final = timedelta(hours=1)

# The camera turns its light off when it falls asleep: about this long after the
# command when nobody watches the live view (measured on an N11: 7-10 seconds).
LIGHT_SLEEP_DELAY: Final = 10  # seconds

# How long the siren sounds when no duration is given (measured on an N11).
SIREN_DEFAULT_DURATION: Final = 10  # seconds
