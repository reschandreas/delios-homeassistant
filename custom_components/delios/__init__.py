"""Delios integration."""
import logging
from datetime import timedelta

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import DeliosApi
from .const import CONF_HOST, CONF_PASSWORD, CONF_USERNAME, CONF_IMPORT_HISTORY, DOMAIN
from .coordinator import DeliosCoordinator
from . import history as delios_history

_LOGGER = logging.getLogger(__name__)

PLATFORMS = ["sensor", "binary_sensor"]


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    session = async_get_clientsession(hass)
    api = DeliosApi(
        host=entry.data[CONF_HOST],
        username=entry.data[CONF_USERNAME],
        password=entry.data[CONF_PASSWORD],
        session=session,
    )
    scan = entry.options.get("scan_interval")
    if scan is not None:
        scan = timedelta(seconds=int(scan))
    coordinator = DeliosCoordinator(
        hass, api, scan
    )
    await coordinator.async_config_entry_first_refresh()
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator

    # Optional one-time historical import (opt-in via options).
    imported = hass.data.setdefault(f"{DOMAIN}_history_imported", set())
    if entry.options.get(CONF_IMPORT_HISTORY) and entry.entry_id not in imported:
        imported.add(entry.entry_id)
        try:
            await delios_history.async_backfill(hass, api, 0, 7)
        except Exception as err:  # noqa: BLE001
            _LOGGER.error("delios optional history import failed: %s", err)

    # Register the historical-import service once.
    if not hass.data.get(f"{DOMAIN}_service_registered"):
        hass.data[f"{DOMAIN}_service_registered"] = True

        async def _handle_import_history(call: ServiceCall):
            period = int(call.data.get("period", 0))
            days = int(call.data.get("days", 7))
            start_date = call.data.get("start_date")
            end_date = call.data.get("end_date")
            for entry_id, coord in list(hass.data.get(DOMAIN, {}).items()):
                try:
                    await delios_history.async_backfill(
                        hass, coord.api, period, days, start_date, end_date
                    )
                except Exception as err:  # noqa: BLE001
                    _LOGGER.error("delios history import failed: %s", err)

        hass.services.async_register(
            DOMAIN,
            "import_history",
            _handle_import_history,
            schema=vol.Schema(
                {
                    vol.Optional("period", default=0): vol.In([0, 1, 2]),
                    vol.Optional("days", default=7): cv.positive_int,
                    vol.Optional("start_date"): cv.string,
                    vol.Optional("end_date"): cv.string,
                }
            ),
        )

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        coordinator = hass.data[DOMAIN].pop(entry.entry_id)
        await coordinator.api.close()
    return unload_ok


async def _async_update_listener(hass, entry):
    await hass.config_entries.async_reload(entry.entry_id)