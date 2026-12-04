"""Integração SMS PowerView: nobreaks SMS (Legrand) pela API local do aplicativo."""

from __future__ import annotations

from homeassistant.const import CONF_PASSWORD, CONF_URL, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import PowerViewClient
from .const import CONF_CODE, CONF_DEVICE_ID, CONF_FINGERPRINT, PLATFORMS
from .coordinator import PowerViewConfigEntry, PowerViewCoordinator


async def async_setup_entry(hass: HomeAssistant, entry: PowerViewConfigEntry) -> bool:
    """Configura um equipamento a partir da entrada criada na interface."""
    client = PowerViewClient(
        async_get_clientsession(hass),
        entry.data[CONF_URL],
        entry.data[CONF_USERNAME],
        entry.data[CONF_PASSWORD],
        entry.data[CONF_DEVICE_ID],
        code=entry.data.get(CONF_CODE),
        fingerprint=entry.data.get(CONF_FINGERPRINT),
    )
    coordinator = PowerViewCoordinator(hass, entry, client)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: PowerViewConfigEntry) -> bool:
    """Descarrega as plataformas. A API não tem logout, então nada é enviado."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
