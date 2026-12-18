"""Botões: os comandos do aplicativo que não desligam a saída do nobreak."""

from __future__ import annotations

from dataclasses import dataclass

from homeassistant.components.button import ButtonEntity, ButtonEntityDescription
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .api import (
    COMMAND_BEEP,
    COMMAND_CANCEL_TEST,
    COMMAND_TEST_10_SECONDS,
    COMMAND_TEST_UNTIL_LOW_BATTERY,
    PowerViewData,
    PowerViewError,
)
from .coordinator import PowerViewConfigEntry, PowerViewCoordinator
from .entity import PowerViewEntity

# Um comando por vez: o cliente também serializa os pedidos.
PARALLEL_UPDATES = 1


@dataclass(frozen=True, kw_only=True)
class PowerViewButtonDescription(ButtonEntityDescription):
    """Um comando do equipamento."""

    event: str
    starts_battery_test: bool = False


BUTTONS: tuple[PowerViewButtonDescription, ...] = (
    PowerViewButtonDescription(
        key="teste_10_segundos",
        translation_key="battery_test_10s",
        event=COMMAND_TEST_10_SECONDS,
        starts_battery_test=True,
    ),
    PowerViewButtonDescription(
        key="teste_ate_bateria_baixa",
        translation_key="battery_test_until_low",
        event=COMMAND_TEST_UNTIL_LOW_BATTERY,
        starts_battery_test=True,
        # Descarrega a bateria até o nível baixo: só aparece se você ativar.
        entity_registry_enabled_default=False,
    ),
    PowerViewButtonDescription(
        key="cancelar_teste",
        translation_key="cancel_battery_test",
        event=COMMAND_CANCEL_TEST,
    ),
    PowerViewButtonDescription(
        key="beep",
        translation_key="beep",
        event=COMMAND_BEEP,
    ),
)


def battery_test_blocker(data: PowerViewData | None) -> str | None:
    """Motivo para não iniciar um teste de bateria agora, ou None.

    São as mesmas condições que o aplicativo confere antes de enviar o
    comando: rede presente, saída ligada e nobreak fora do modo bypass. Só
    vale o que o equipamento informa; leitura ausente não bloqueia.
    """
    if data is None:
        return "ainda não há leitura do nobreak"
    mains = data.states.get("rede_eletrica")
    if mains is not None and mains.value is False:
        return "o nobreak está sem rede elétrica"
    bypass = data.states.get("bypass")
    if bypass is not None and bypass.value is True:
        return "o nobreak está em modo bypass"
    output = data.meters.get("tensao_de_saida_0")
    if output is not None and output.value == 0:
        return "a saída do nobreak está desligada (0 V)"
    return None


async def async_setup_entry(
    hass: HomeAssistant,
    entry: PowerViewConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Cria os botões de comando."""
    coordinator = entry.runtime_data
    async_add_entities(PowerViewButton(coordinator, description) for description in BUTTONS)


class PowerViewButton(PowerViewEntity, ButtonEntity):
    """Envia um comando quando alguém aperta o botão; nada é enviado sozinho."""

    entity_description: PowerViewButtonDescription

    def __init__(
        self, coordinator: PowerViewCoordinator, description: PowerViewButtonDescription
    ) -> None:
        """Associa o botão ao comando."""
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{coordinator.unique_prefix}_comando_{description.key}"

    async def async_press(self) -> None:
        """Envia o comando uma única vez e atualiza as leituras."""
        if self.entity_description.starts_battery_test:
            reason = battery_test_blocker(self.coordinator.data)
            if reason:
                raise HomeAssistantError(f"Teste de bateria não iniciado: {reason}.")
        try:
            await self.coordinator.client.async_send_command(self.entity_description.event)
        except PowerViewError as err:
            raise HomeAssistantError(str(err)) from err
        await self.coordinator.async_request_refresh()
