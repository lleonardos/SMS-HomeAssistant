"""Diagnóstico: a última resposta do equipamento, sem credenciais."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_PASSWORD, CONF_URL, CONF_USERNAME
from homeassistant.core import HomeAssistant

from .const import CONF_CODE, CONF_DEVICE_ID, CONF_FINGERPRINT
from .coordinator import PowerViewConfigEntry

TO_REDACT = {
    CONF_PASSWORD,
    CONF_USERNAME,
    CONF_CODE,
    CONF_DEVICE_ID,
    CONF_URL,
    CONF_FINGERPRINT,
    "title",
    "deploy_name",
    "deployName",
    "token",
    "refresh_token",
    "refreshToken",
    "deploy_id",
    "deployId",
    "serial",
    "serie",
    "user",
    "usuario",
    "unique_id",
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: PowerViewConfigEntry
) -> dict[str, Any]:
    """Monta o arquivo de diagnóstico baixado pela interface."""
    coordinator = entry.runtime_data
    info = coordinator.client.session_info
    data = coordinator.data
    return {
        "entry": async_redact_data(entry.as_dict(), TO_REDACT),
        "session": async_redact_data(asdict(info), TO_REDACT) if info else None,
        "last_update_success": coordinator.last_update_success,
        "update_interval_seconds": (
            coordinator.update_interval.total_seconds() if coordinator.update_interval else None
        ),
        "meters": {key: asdict(meter) for key, meter in data.meters.items()} if data else None,
        "states": {key: asdict(state) for key, state in data.states.items()} if data else None,
        "ups_type": data.ups_type if data else None,
        "raw_response": async_redact_data(data.raw, TO_REDACT) if data else None,
    }
