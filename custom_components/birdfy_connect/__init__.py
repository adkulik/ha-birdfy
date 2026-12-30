"""The Birdfy integration: bird visit events from Birdfy feeder cameras."""

from __future__ import annotations

from homeassistant.const import CONF_EMAIL, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.loader import async_get_integration

from . import archive_storage
from .api import BirdfyApi
from .archive import async_remove_archive
from .const import CONF_PASSWORD_HASH, CONF_UDID, DOMAIN
from .coordinator import BirdfyConfigEntry, BirdfyCoordinator
from .frontend import async_setup_frontend
from .history import async_remove_history
from .views import BirdfyPhotoView, BirdfyVideoView, BirdfyVisitPhotoView, BirdfyVisitVideoView

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.CAMERA,
    Platform.EVENT,
    Platform.IMAGE,
    Platform.LIGHT,
    Platform.SENSOR,
    Platform.SIREN,
]


async def async_setup_entry(hass: HomeAssistant, entry: BirdfyConfigEntry) -> bool:
    """Set up Birdfy from a config entry."""
    api = BirdfyApi(
        async_get_clientsession(hass),
        entry.data[CONF_EMAIL],
        entry.data[CONF_PASSWORD_HASH],
        entry.data[CONF_UDID],
    )
    archive_storage.set_media_folder(hass.config.media_dirs.get("local"))
    coordinator = BirdfyCoordinator(hass, entry, api)
    await coordinator.history.async_load()
    await coordinator.archive.async_load()
    await coordinator.async_load_species_names()
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    _async_remove_unsupported_vicohome_entities(hass, coordinator)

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
    coordinator.archive.async_start(coordinator)
    return True


async def _async_reload(hass: HomeAssistant, entry: BirdfyConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: BirdfyConfigEntry) -> bool:
    """Unload a config entry."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        await entry.runtime_data.archive.async_stop()
    return unloaded


def _async_remove_unsupported_vicohome_entities(
    hass: HomeAssistant, coordinator: BirdfyCoordinator
) -> None:
    """Remove registry entries the VicoHome status route can never populate.

    Older versions created low-battery and battery-temperature entities for
    every status device. The VicoHome route reports neither field, so those
    entries would otherwise linger as permanently unknown/unavailable.
    """
    registry = er.async_get(hass)
    for serial, state in coordinator.states.items():
        if not state.device.is_vicohome:
            continue
        for domain, key in (
            (Platform.BINARY_SENSOR, "low_battery"),
            (Platform.SENSOR, "battery_temperature"),
        ):
            entity_id = registry.async_get_entity_id(domain, DOMAIN, f"{serial}_{key}")
            if entity_id is not None:
                registry.async_remove(entity_id)


async def async_remove_entry(hass: HomeAssistant, entry: BirdfyConfigEntry) -> None:
    """Delete the stored visit history when the integration is removed.

    Saved photos and videos stay in the media folder.
    """
    await async_remove_history(hass, entry.entry_id)
    await async_remove_archive(hass, entry.entry_id)
