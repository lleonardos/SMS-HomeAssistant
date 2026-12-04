"""Sensores: um por medidor/fase, os estados que não são liga/desliga e o tipo de UPS."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .api import Meter, slugify
from .coordinator import PowerViewConfigEntry, PowerViewCoordinator
from .entity import PowerViewEntity

# As leituras vêm todas do coordenador; não há chamadas por entidade.
PARALLEL_UPDATES = 0

MAX_STATE_LENGTH = 255

_DEVICE_CLASS_BY_UNIT = {
    "V": SensorDeviceClass.VOLTAGE,
    "A": SensorDeviceClass.CURRENT,
    "Hz": SensorDeviceClass.FREQUENCY,
    "°C": SensorDeviceClass.TEMPERATURE,
    "W": SensorDeviceClass.POWER,
    "VA": SensorDeviceClass.APPARENT_POWER,
}

# Medidores vistos num equipamento real (nome sem acento -> chave de tradução).
# Os demais aparecem com o nome que o equipamento informa.
_METER_TRANSLATIONS = {
    "tensao_de_entrada": "input_voltage",
    "tensao_de_saida": "output_voltage",
    "nivel_da_bateria": "battery_level",
    "potencia_de_saida": "output_load",
    "temperatura": "temperature",
    "frequencia_de_saida": "output_frequency",
    "tipo": "topology",
}
_DIAGNOSTIC_METERS = frozenset({"tipo"})


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _as_text(value: Any) -> str | None:
    """Valor original como texto, no limite de tamanho de um estado."""
    if value is None:
        return None
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)[:MAX_STATE_LENGTH]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: PowerViewConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Cria os sensores e acrescenta os que surgirem em leituras futuras."""
    coordinator = entry.runtime_data
    known: set[str] = set()

    @callback
    def _async_discover() -> None:
        data = coordinator.data
        if data is None:
            return
        entities: list[SensorEntity] = []
        for key in data.meters:
            if f"medidor_{key}" not in known:
                known.add(f"medidor_{key}")
                entities.append(PowerViewMeterSensor(coordinator, key))
        for key, state in data.states.items():
            # Estados liga/desliga ficam na plataforma binary_sensor.
            if f"estado_{key}" not in known and not isinstance(state.value, bool):
                known.add(f"estado_{key}")
                entities.append(PowerViewStateSensor(coordinator, key))
        if data.ups_type is not None and "tipo_ups" not in known:
            known.add("tipo_ups")
            entities.append(PowerViewUpsTypeSensor(coordinator))
        if entities:
            async_add_entities(entities)

    _async_discover()
    entry.async_on_unload(coordinator.async_add_listener(_async_discover))


class PowerViewMeterSensor(PowerViewEntity, SensorEntity):
    """Um medidor em uma fase."""

    def __init__(self, coordinator: PowerViewCoordinator, key: str) -> None:
        """Define nome, unidade e classe a partir da primeira leitura."""
        super().__init__(coordinator)
        self._key = key
        meter = coordinator.data.meters[key]
        slug = slugify(meter.name)
        self._attr_unique_id = f"{coordinator.unique_prefix}_medidor_{key}"
        if meter.phase_count == 1 and meter.phase_name is None and slug in _METER_TRANSLATIONS:
            self._attr_translation_key = _METER_TRANSLATIONS[slug]
        else:
            self._attr_name = _meter_name(meter)
        if slug in _DIAGNOSTIC_METERS:
            self._attr_entity_category = EntityCategory.DIAGNOSTIC
        # Medidor numérico ganha unidade e estatísticas; texto fica como veio.
        self._numeric = _is_number(meter.value) or (meter.value is None and meter.unit is not None)
        if self._numeric:
            self._attr_native_unit_of_measurement = meter.unit
            self._attr_state_class = SensorStateClass.MEASUREMENT
            self._attr_device_class = _device_class(key, meter.unit)

    @property
    def available(self) -> bool:
        """Indisponível se o medidor sumir da resposta."""
        return super().available and self._key in self.coordinator.data.meters

    @property
    def native_value(self) -> float | int | str | None:
        """Valor atual; texto num medidor numérico vira desconhecido."""
        meter = self.coordinator.data.meters.get(self._key)
        if meter is None:
            return None
        if self._numeric:
            return meter.value if _is_number(meter.value) else None
        return _as_text(meter.value)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Mínimo e máximo que o próprio equipamento registra, quando informa."""
        meter = self.coordinator.data.meters.get(self._key)
        if meter is None or not self._numeric:
            return None
        attributes = {
            name: value
            for name, value in (("min", meter.minimum), ("max", meter.maximum))
            if _is_number(value)
        }
        return attributes or None


class PowerViewStateSensor(PowerViewEntity, SensorEntity):
    """Um estado que não é liga/desliga, com o valor original."""

    def __init__(self, coordinator: PowerViewCoordinator, key: str) -> None:
        """Usa o nome que o equipamento informa."""
        super().__init__(coordinator)
        self._key = key
        self._attr_unique_id = f"{coordinator.unique_prefix}_estado_{key}"
        self._attr_name = coordinator.data.states[key].name

    @property
    def available(self) -> bool:
        """Indisponível se o estado sumir da resposta."""
        return super().available and self._key in self.coordinator.data.states

    @property
    def native_value(self) -> str | None:
        """Valor original, como texto."""
        state = self.coordinator.data.states.get(self._key)
        return None if state is None else _as_text(state.value)


class PowerViewUpsTypeSensor(PowerViewEntity, SensorEntity):
    """O campo ``tipoUPS`` da resposta (um código interno do equipamento)."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False
    _attr_translation_key = "ups_type"

    def __init__(self, coordinator: PowerViewCoordinator) -> None:
        """Sensor de diagnóstico único por equipamento."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.unique_prefix}_tipo_ups"

    @property
    def native_value(self) -> str | None:
        """Valor original de ``tipoUPS``."""
        return _as_text(self.coordinator.data.ups_type)


def _meter_name(meter: Meter) -> str:
    """Nome do medidor; com mais de uma fase, acrescenta a fase."""
    label = meter.phase_name or (str(meter.phase_index + 1) if meter.phase_count > 1 else "")
    return f"{meter.name} {label}".strip()


def _device_class(key: str, unit: str | None) -> SensorDeviceClass | None:
    """Classe do sensor pela unidade; percentual só é bateria se o nome disser."""
    if unit == "%":
        return SensorDeviceClass.BATTERY if "bateria" in key else None
    return _DEVICE_CLASS_BY_UNIT.get(unit) if unit else None
