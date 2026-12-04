"""Fluxo de configuração da integração SMS PowerView."""

from __future__ import annotations

from collections.abc import Mapping
import logging
from typing import Any

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_PASSWORD, CONF_SCAN_INTERVAL, CONF_URL, CONF_USERNAME
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
import voluptuous as vol

from .api import (
    InvalidUrl,
    PowerViewAuthError,
    PowerViewCertificateError,
    PowerViewClient,
    PowerViewConnectionError,
    PowerViewError,
    PowerViewResponseError,
    SessionInfo,
    async_check_verified_tls,
    async_fetch_certificate_fingerprint,
    create_no_verify_context,
    default_device_id,
    normalize_base_url,
)
from .const import (
    CONF_CODE,
    CONF_DEVICE_ID,
    CONF_FINGERPRINT,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_TITLE,
    DOMAIN,
    MAX_SCAN_INTERVAL,
    MIN_SCAN_INTERVAL,
)

_LOGGER = logging.getLogger(__name__)

_TEXT = TextSelector(TextSelectorConfig(type=TextSelectorType.TEXT, autocomplete="off"))
_USERNAME = TextSelector(TextSelectorConfig(type=TextSelectorType.TEXT, autocomplete="username"))
_PASSWORD = TextSelector(
    TextSelectorConfig(type=TextSelectorType.PASSWORD, autocomplete="current-password")
)

_CREDENTIALS = {
    vol.Required(CONF_USERNAME): _USERNAME,
    vol.Required(CONF_PASSWORD): _PASSWORD,
}
USER_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_URL): _TEXT,
        **_CREDENTIALS,
        vol.Optional(CONF_DEVICE_ID): _TEXT,
        vol.Optional(CONF_CODE): _TEXT,
    }
)
REAUTH_SCHEMA = vol.Schema({**_CREDENTIALS, vol.Optional(CONF_CODE): _TEXT})


class _FlowError(Exception):
    """Falha de validação, já com a chave da mensagem traduzida."""

    def __init__(self, key: str) -> None:
        super().__init__(key)
        self.key = key


def _optional(data: Mapping[str, Any], key: str) -> str | None:
    """Campo opcional do formulário: vazio vira None."""
    value = data.get(key)
    return str(value).strip() or None if value is not None else None


async def _async_validate(
    hass: HomeAssistant, user_input: Mapping[str, Any], device_id: str | None = None
) -> tuple[dict[str, Any], SessionInfo | None]:
    """Confere endereço, certificado e credenciais com um único login.

    Devolve os dados a gravar na entrada e o que o login informou.
    """
    try:
        base_url = normalize_base_url(user_input[CONF_URL])
    except InvalidUrl:
        raise _FlowError("invalid_url") from None

    session = async_get_clientsession(hass)
    code = _optional(user_input, CONF_CODE)
    try:
        # O módulo Wi-Fi usa um certificado próprio, que a validação comum
        # recusa: nesse caso a integração guarda a impressão digital dele e
        # passa a exigir exatamente esse certificado.
        fingerprint: str | None = None
        if not await async_check_verified_tls(session, base_url):
            context = await hass.async_add_executor_job(create_no_verify_context)
            fingerprint = await async_fetch_certificate_fingerprint(base_url, context)
        device_id = (
            _optional(user_input, CONF_DEVICE_ID)
            or device_id
            or default_device_id(fingerprint or base_url)
        )
        client = PowerViewClient(
            session,
            base_url,
            str(user_input[CONF_USERNAME]).strip(),
            user_input[CONF_PASSWORD],
            device_id,
            code=code,
            fingerprint=fingerprint,
        )
        await client.async_get_data()
    except PowerViewAuthError as err:
        _LOGGER.warning("Validação recusada: %s", err)
        raise _FlowError("invalid_auth") from None
    except PowerViewCertificateError as err:
        _LOGGER.warning("Falha de certificado: %s", err)
        raise _FlowError("certificate_error") from None
    except PowerViewConnectionError as err:
        _LOGGER.warning("Falha de conexão: %s", err)
        raise _FlowError("cannot_connect") from None
    except PowerViewResponseError as err:
        _LOGGER.warning("Resposta inesperada: %s", err)
        raise _FlowError("unexpected_response") from None
    except PowerViewError as err:
        _LOGGER.warning("Falha na validação: %s", err)
        raise _FlowError("unknown") from None
    except Exception as err:
        # Só o tipo: a mensagem de um erro desconhecido pode trazer a URL de
        # login, que leva a senha.
        _LOGGER.error("Erro inesperado na validação: %s", type(err).__name__)
        raise _FlowError("unknown") from None

    data: dict[str, Any] = {
        CONF_URL: base_url,
        CONF_USERNAME: str(user_input[CONF_USERNAME]).strip(),
        CONF_PASSWORD: user_input[CONF_PASSWORD],
        CONF_DEVICE_ID: device_id,
        CONF_FINGERPRINT: fingerprint,
    }
    if code:
        data[CONF_CODE] = code
    return data, client.session_info


def _title(info: SessionInfo | None) -> str:
    """Nome da entrada: o que o equipamento informa, ou um nome genérico.

    O endereço fica de fora porque o título vira o prefixo das entidades.
    """
    return info.deploy_name if info and info.deploy_name else DEFAULT_TITLE


def _without_password(values: Mapping[str, Any] | None) -> dict[str, Any]:
    """Valores para repor no formulário; a senha nunca volta para a tela."""
    return {key: value for key, value in (values or {}).items() if key != CONF_PASSWORD}


class PowerViewConfigFlow(ConfigFlow, domain=DOMAIN):
    """Adiciona um nobreak pela interface."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> PowerViewOptionsFlow:
        """Opções: intervalo de leitura."""
        return PowerViewOptionsFlow()

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Formulário inicial: endereço e conta."""
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                # Endereço repetido aborta antes de gastar um login.
                self._async_abort_entries_match(
                    {CONF_URL: normalize_base_url(user_input[CONF_URL])}
                )
                data, info = await _async_validate(self.hass, user_input)
            except InvalidUrl:
                errors["base"] = "invalid_url"
            except _FlowError as err:
                errors["base"] = err.key
            else:
                if info and info.serial:
                    await self.async_set_unique_id(info.serial)
                    self._abort_if_unique_id_configured()
                return self.async_create_entry(title=_title(info), data=data)
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                USER_SCHEMA, _without_password(user_input)
            ),
            errors=errors,
        )

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        """O equipamento passou a recusar a conta ou trocou de certificado."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Pede usuário e senha de novo; endereço e ID do dispositivo ficam."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                data, info = await _async_validate(
                    self.hass,
                    {**user_input, CONF_URL: entry.data[CONF_URL]},
                    entry.data.get(CONF_DEVICE_ID),
                )
            except _FlowError as err:
                errors["base"] = err.key
            else:
                if _is_other_device(entry, info):
                    return self.async_abort(reason="wrong_device")
                return self.async_update_reload_and_abort(entry, data=data)
        suggested = _without_password(user_input) or {
            CONF_USERNAME: entry.data.get(CONF_USERNAME),
            CONF_CODE: entry.data.get(CONF_CODE),
        }
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=self.add_suggested_values_to_schema(REAUTH_SCHEMA, suggested),
            description_placeholders={"name": entry.title},
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Troca endereço, conta ou ID do dispositivo de uma entrada existente."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                data, info = await _async_validate(self.hass, user_input)
            except _FlowError as err:
                errors["base"] = err.key
            else:
                if _is_other_device(entry, info):
                    return self.async_abort(reason="wrong_device")
                return self.async_update_reload_and_abort(entry, data=data)
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                USER_SCHEMA, _without_password(user_input or entry.data)
            ),
            description_placeholders={"name": entry.title},
            errors=errors,
        )


def _is_other_device(entry: ConfigEntry, info: SessionInfo | None) -> bool:
    """Verdadeiro quando o login informa um número de série diferente do gravado."""
    return bool(entry.unique_id and info and info.serial and info.serial != entry.unique_id)


class PowerViewOptionsFlow(OptionsFlowWithReload):
    """Opções da entrada; a integração é recarregada quando elas mudam."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Intervalo entre leituras."""
        if user_input is not None:
            return self.async_create_entry(
                data={CONF_SCAN_INTERVAL: int(user_input[CONF_SCAN_INTERVAL])}
            )
        current = self.config_entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
        schema = vol.Schema(
            {
                vol.Required(CONF_SCAN_INTERVAL, default=current): NumberSelector(
                    NumberSelectorConfig(
                        min=MIN_SCAN_INTERVAL,
                        max=MAX_SCAN_INTERVAL,
                        step=1,
                        unit_of_measurement="s",
                        mode=NumberSelectorMode.BOX,
                    )
                )
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)
