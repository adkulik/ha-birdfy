"""The Birdfy integration: bird visit events from Birdfy feeder cameras."""

from __future__ import annotations

from homeassistant.const import CONF_EMAIL, Platform
from homeassistant.core import HomeAssistant
from homeassistant.loader import async_get_integration
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import BirdfyApi
from .const import CONF_PASSWORD_HASH, CONF_UDID, DOMAIN
from .coordinator import BirdfyConfigEntry, BirdfyCoordinator
from .frontend import async_setup_frontend
from .views import BirdfyPhotoView, BirdfyVideoView, BirdfyVisitPhotoView, BirdfyVisitVideoView

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.CAMERA,
    Platform.EVENT,
    Platform.IMAGE,
    Platform.SENSOR,
]


async def async_setup_entry(hass: HomeAssistant, entry: BirdfyConfigEntry) -> bool:
    """Set up Birdfy from a config entry."""
    api = BirdfyApi(
        async_get_clientsession(hass),
        entry.data[CONF_EMAIL],
        entry.data[CONF_PASSWORD_HASH],
        entry.data[CONF_UDID],
    )
    coordinator = BirdfyCoordinator(hass, entry, api)
    await coordinator.async_load_species_names()
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator

    if not hass.data.get(f"{DOMAIN}_views"):
        hass.http.register_view(BirdfyVideoView())
        hass.http.register_view(BirdfyPhotoView())
        hass.http.register_view(BirdfyVisitPhotoView())
        hass.http.register_view(BirdfyVisitVideoView())
        hass.data[f"{DOMAIN}_views"] = True
    integration = await async_get_integration(hass, DOMAIN)
    await async_setup_frontend(hass, str(integration.version))

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_reload))
    return True


async def _async_reload(hass: HomeAssistant, entry: BirdfyConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: BirdfyConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
