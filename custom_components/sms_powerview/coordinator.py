"""Coordenador: uma leitura periódica compartilhada por todas as entidades."""

from __future__ import annotations

from datetime import timedelta
import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_SCAN_INTERVAL
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import (
    PowerViewAuthError,
    PowerViewCertificateError,
    PowerViewClient,
    PowerViewData,
    PowerViewError,
)
from .const import DEFAULT_SCAN_INTERVAL, DOMAIN, MAX_SCAN_INTERVAL, MIN_SCAN_INTERVAL

_LOGGER = logging.getLogger(__name__)

type PowerViewConfigEntry = ConfigEntry[PowerViewCoordinator]


def scan_interval(entry: ConfigEntry) -> timedelta:
    """Intervalo de leitura escolhido nas opções, dentro dos limites."""
    try:
        seconds = int(entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL))
    except (TypeError, ValueError):
        seconds = DEFAULT_SCAN_INTERVAL
    return timedelta(seconds=max(MIN_SCAN_INTERVAL, min(MAX_SCAN_INTERVAL, seconds)))


class PowerViewCoordinator(DataUpdateCoordinator[PowerViewData]):
    """Busca ``medidores/`` no intervalo configurado."""

    config_entry: PowerViewConfigEntry

    def __init__(
        self, hass: HomeAssistant, entry: PowerViewConfigEntry, client: PowerViewClient
    ) -> None:
        """Prepara o coordenador para uma entrada de configuração."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} ({entry.title})",
            update_interval=scan_interval(entry),
            always_update=False,
        )
        self.client = client
        # Prefixo dos unique_id: o número de série quando o equipamento informa.
        self.unique_prefix = entry.unique_id or entry.entry_id

    async def _async_update_data(self) -> PowerViewData:
        """Lê o equipamento; credencial ou certificado recusado pede nova autenticação."""
        try:
            return await self.client.async_get_data()
        except (PowerViewAuthError, PowerViewCertificateError) as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except PowerViewError as err:
            raise UpdateFailed(str(err)) from err
