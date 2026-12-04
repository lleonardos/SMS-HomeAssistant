"""Sensores binários: os estados liga/desliga que o equipamento informa."""

from __future__ import annotations

from dataclasses import dataclass

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import PowerViewConfigEntry, PowerViewCoordinator
from .entity import PowerViewEntity

# As leituras vêm todas do coordenador; não há chamadas por entidade.
PARALLEL_UPDATES = 0


@dataclass(frozen=True, slots=True)
class _Known:
    """Como apresentar um estado já visto num equipamento real."""

    translation_key: str
    device_class: BinarySensorDeviceClass | None = None
    diagnostic: bool = False


# Estados vistos num equipamento real (nome sem acento -> apresentação). Só
# ganham classe os de sentido inequívoco; os demais ficam como liga/desliga.
_KNOWN_STATES = {
    "rede_eletrica": _Known("mains", BinarySensorDeviceClass.POWER),
    "carga_da_bateria": _Known("battery_charging", BinarySensorDeviceClass.BATTERY_CHARGING),
    "potencia_elevada": _Known("overload", BinarySensorDeviceClass.PROBLEM),
    "nobreak": _Known("ups"),
    "teste": _Known("test"),
    "boost": _Known("boost"),
    "bypass": _Known("bypass"),
    "alerta_24h": _Known("alerta_24h", diagnostic=True),
    "ups_wifi": _Known("wifi_module", diagnostic=True),
    "led_rgb": _Known("led_rgb", diagnostic=True),
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: PowerViewConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Cria os sensores binários e acrescenta os que surgirem depois."""
    coordinator = entry.runtime_data
    known: set[str] = set()

    @callback
    def _async_discover() -> None:
        data = coordinator.data
        if data is None:
            return
        entities = []
        for key, state in data.states.items():
            if key not in known and isinstance(state.value, bool):
                known.add(key)
                entities.append(PowerViewStateBinarySensor(coordinator, key))
        if entities:
            async_add_entities(entities)

    _async_discover()
    entry.async_on_unload(coordinator.async_add_listener(_async_discover))


class PowerViewStateBinarySensor(PowerViewEntity, BinarySensorEntity):
    """Um estado liga/desliga do equipamento."""

    def __init__(self, coordinator: PowerViewCoordinator, key: str) -> None:
        """Usa a apresentação conhecida, ou o nome que o equipamento informa."""
        super().__init__(coordinator)
        self._key = key
        self._attr_unique_id = f"{coordinator.unique_prefix}_estado_{key}"
        known = _KNOWN_STATES.get(key)
        if known is None:
            self._attr_name = coordinator.data.states[key].name
            return
        self._attr_translation_key = known.translation_key
        self._attr_device_class = known.device_class
        if known.diagnostic:
            self._attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def available(self) -> bool:
        """Indisponível se o estado sumir da resposta."""
        return super().available and self._key in self.coordinator.data.states

    @property
    def is_on(self) -> bool | None:
        """Valor do estado; qualquer coisa que não seja booleano vira desconhecido."""
        state = self.coordinator.data.states.get(self._key)
        return state.value if state is not None and isinstance(state.value, bool) else None
