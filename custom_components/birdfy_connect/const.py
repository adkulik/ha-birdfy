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

# Saving photos and videos (the media archive). Birdfy Local Archive reads
# save_photos and save_videos to warn when both would save the same media.
CONF_SAVE_PHOTOS: Final = "save_photos"
CONF_SAVE_VIDEOS: Final = "save_videos"
CONF_SAVE_MOTION: Final = "save_motion"
CONF_SAVE_ANIMALS: Final = "save_animals"
CONF_PHOTO_LOCATION: Final = "photo_location"
CONF_PHOTO_DAYS: Final = "photo_days"
CONF_PHOTO_LIMIT: Final = "photo_limit_gb"
CONF_VIDEO_LOCATION: Final = "video_location"
CONF_VIDEO_DAYS: Final = "video_days"
CONF_VIDEO_LIMIT: Final = "video_limit_gb"

# Saving starts off, at the smallest limits; raising them is the user's choice.
ARCHIVE_DEFAULTS: Final = {
    CONF_SAVE_PHOTOS: False,
    CONF_SAVE_VIDEOS: False,
    CONF_SAVE_MOTION: False,
    CONF_SAVE_ANIMALS: False,
    CONF_PHOTO_LOCATION: "",
    CONF_PHOTO_DAYS: 7,
    CONF_PHOTO_LIMIT: 1,
    CONF_VIDEO_LOCATION: "",
    CONF_VIDEO_DAYS: 7,
    CONF_VIDEO_LIMIT: 1,
}

# Free space on the storage the media is saved to, whatever the limits say.
SETUP_WARNING_FREE_SPACE: Final = 16 * 1024**3  # a warning when choosing the location
LOW_FREE_SPACE: Final = 4 * 1024**3  # a Repairs warning
STOP_FREE_SPACE: Final = 2 * 1024**3  # nothing more is saved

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
