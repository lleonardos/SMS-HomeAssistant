"""Base das entidades da integração SMS PowerView."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, MANUFACTURER
from .coordinator import PowerViewCoordinator


class PowerViewEntity(CoordinatorEntity[PowerViewCoordinator]):
    """Entidade ligada ao nobreak de uma entrada de configuração."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: PowerViewCoordinator) -> None:
        """Associa a entidade ao dispositivo."""
        super().__init__(coordinator)
        info = coordinator.client.session_info
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, coordinator.unique_prefix)},
            manufacturer=MANUFACTURER,
            name=coordinator.config_entry.title,
            serial_number=info.serial if info else None,
        )
