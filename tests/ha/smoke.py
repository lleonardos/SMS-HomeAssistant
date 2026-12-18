"""Exercita a integração dentro de um Home Assistant real, contra o nobreak falso."""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
import sys
import traceback

from homeassistant import bootstrap, config_entries, runner
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_PASSWORD, CONF_SCAN_INTERVAL, CONF_URL, CONF_USERNAME
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er, translation

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mock_ups import DEPLOY_ID, SERIAL, MockUps

DOMAIN = "sms_powerview"
USER = "usuario.ha"
PASSWORD = "Senha&Secreta=1 #x"
NEW_PASSWORD = "OutraSenha2"
URL = "127.0.0.1:8443"

RESULTS: list[tuple[str, bool, str]] = []
RECORDS: list[str] = []


class Capture(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        try:
            text = record.getMessage()
            if record.exc_info:
                text += "\n" + "".join(traceback.format_exception(*record.exc_info))
        except Exception as err:
            text = f"<erro ao formatar: {err!r}>"
        RECORDS.append(f"{record.levelname} {record.name}: {text}")


def check(name: str, condition: bool, detail: object = "") -> None:
    RESULTS.append((name, bool(condition), str(detail)))
    print(
        ("  ok   " if condition else "  FALHA ")
        + name
        + (f"  [{detail}]" if detail and not condition else "")
    )


async def settle(hass) -> None:
    await hass.async_block_till_done()
    await asyncio.sleep(0.2)
    await hass.async_block_till_done()


async def main() -> int:
    logging.getLogger().addHandler(Capture())
    logging.getLogger().setLevel(logging.DEBUG)
    logging.getLogger("aiohttp").setLevel(logging.DEBUG)

    ups = MockUps(USER, PASSWORD)
    await ups.start()

    hass = await bootstrap.async_setup_hass(
        runner.RuntimeConfig(config_dir="/config", skip_pip=True, verbose=False)
    )
    check("Home Assistant subiu", hass is not None)
    await hass.async_start()
    await settle(hass)
    from homeassistant.const import __version__ as ha_version

    print(f"Home Assistant {ha_version}")

    # ---------- traduções ----------
    for language in ("pt-BR", "en"):
        strings = await translation.async_get_translations(hass, language, "config", [DOMAIN])
        missing = [
            key
            for key in (
                "invalid_url",
                "invalid_auth",
                "cannot_connect",
                "certificate_error",
                "unexpected_response",
                "unknown",
            )
            if f"component.{DOMAIN}.config.error.{key}" not in strings
        ]
        missing += [
            key
            for key in (
                "already_configured",
                "reauth_successful",
                "reconfigure_successful",
                "wrong_device",
            )
            if f"component.{DOMAIN}.config.abort.{key}" not in strings
        ]
        check(f"traduções {language} completas", not missing, missing)

    flows = hass.config_entries.flow

    # ---------- fluxo do usuário ----------
    result = await flows.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    check(
        "fluxo abre formulário",
        result["type"] is FlowResultType.FORM and result["step_id"] == "user",
        result,
    )
    flow_id = result["flow_id"]

    result = await flows.async_configure(
        flow_id, {CONF_URL: "http://127.0.0.1:8443", CONF_USERNAME: USER, CONF_PASSWORD: PASSWORD}
    )
    check("http:// recusado", result.get("errors") == {"base": "invalid_url"}, result.get("errors"))
    check("endereço inválido não gera login", len(ups.logins) == 0, len(ups.logins))

    result = await flows.async_configure(
        flow_id, {CONF_URL: "127.0.0.1:9", CONF_USERNAME: USER, CONF_PASSWORD: PASSWORD}
    )
    check(
        "porta fechada = cannot_connect",
        result.get("errors") == {"base": "cannot_connect"},
        result.get("errors"),
    )

    result = await flows.async_configure(
        flow_id, {CONF_URL: URL, CONF_USERNAME: USER, CONF_PASSWORD: "errada"}
    )
    check(
        "senha errada = invalid_auth",
        result.get("errors") == {"base": "invalid_auth"},
        result.get("errors"),
    )
    check("senha errada gasta um único login", len(ups.logins) == 1, len(ups.logins))

    result = await flows.async_configure(
        flow_id, {CONF_URL: URL, CONF_USERNAME: USER, CONF_PASSWORD: PASSWORD}
    )
    check(
        "entrada criada",
        result["type"] is FlowResultType.CREATE_ENTRY,
        result.get("errors") or result["type"],
    )
    await settle(hass)
    entries = hass.config_entries.async_entries(DOMAIN)
    check("uma entrada", len(entries) == 1, len(entries))
    entry = entries[0]
    check(
        "senha com caracteres especiais chegou intacta", ups.logins[-1].get("password") == PASSWORD
    )
    check(
        "login manda iddevice e sodevice",
        len(ups.logins[-1].get("iddevice", "")) == 16
        and ups.logins[-1].get("sodevice") == "android",
        ups.logins[-1].keys(),
    )
    check("unique_id = número de série", entry.unique_id == SERIAL, entry.unique_id)
    check(
        "URL normalizada", entry.data[CONF_URL] == "https://127.0.0.1:8443/", entry.data[CONF_URL]
    )
    check("impressão digital gravada", len(entry.data.get("certificate_fingerprint") or "") == 64)
    check("título vem do deployName", entry.title == "Nobreak", entry.title)
    check("entrada carregada", entry.state is ConfigEntryState.LOADED, entry.state)
    check("logins até aqui: 1 errado + validação + setup", len(ups.logins) == 3, len(ups.logins))

    # ---------- entidades ----------
    registry = er.async_get(hass)
    entities = {e.unique_id: e for e in er.async_entries_for_config_entry(registry, entry.entry_id)}
    print("  entidades:", sorted(e.entity_id for e in entities.values()))
    check(
        "24 entidades (7 medidores, 11 binários, 1 estado de texto, tipo, 4 botões)",
        len(entities) == 24,
        len(entities),
    )
    check(
        "leitura mandou o deployid do login",
        ups.last_deploy_header == DEPLOY_ID,
        ups.last_deploy_header,
    )

    def state_of(suffix: str):
        item = entities.get(f"{SERIAL}_{suffix}")
        return hass.states.get(item.entity_id) if item else None

    def attr(state, name: str):
        return state.attributes.get(name) if state is not None else None

    tensao = state_of("medidor_tensao_de_entrada_0")
    check(
        "tensão de entrada 123.4 V",
        tensao is not None
        and tensao.state == "123.4"
        and attr(tensao, "unit_of_measurement") == "V"
        and attr(tensao, "device_class") == "voltage",
        tensao,
    )
    check(
        "mínimo e máximo como atributos",
        attr(tensao, "min") == 117.6 and attr(tensao, "max") == 123.7,
        tensao,
    )
    check(
        "nome traduzido (en)",
        attr(tensao, "friendly_name") == "Nobreak Input voltage",
        attr(tensao, "friendly_name"),
    )
    bateria = state_of("medidor_nivel_da_bateria_0")
    check(
        "bateria 100 % com classe battery",
        bateria is not None
        and bateria.state == "100.0"
        and attr(bateria, "device_class") == "battery",
        bateria,
    )
    carga = state_of("medidor_potencia_de_saida_0")
    check(
        "percentual que não é bateria fica sem classe",
        carga is not None
        and attr(carga, "device_class") is None
        and attr(carga, "unit_of_measurement") == "%",
        carga,
    )
    temp = state_of("medidor_temperatura_0")
    check(
        "temperatura em °C",
        attr(temp, "device_class") == "temperature" and temp.state == "40.0",
        temp,
    )
    freq = state_of("medidor_frequencia_de_saida_0")
    check(
        "frequência em Hz", attr(freq, "device_class") == "frequency" and freq.state == "59.9", freq
    )
    tipo = state_of("medidor_tipo_0")
    check(
        "medidor de texto (Tipo), diagnóstico",
        tipo is not None
        and tipo.state == "UPS Line Interative"
        and "unit_of_measurement" not in tipo.attributes
        and entities[f"{SERIAL}_medidor_tipo_0"].entity_category == "diagnostic",
        tipo,
    )
    rede = state_of("estado_rede_eletrica")
    check(
        "rede elétrica: binário ligado, classe power",
        rede is not None
        and rede.entity_id.startswith("binary_sensor.")
        and rede.state == "on"
        and attr(rede, "device_class") == "power",
        rede,
    )
    carregando = state_of("estado_carga_da_bateria")
    check(
        "carga da bateria: classe battery_charging",
        carregando is not None
        and carregando.state == "on"
        and attr(carregando, "device_class") == "battery_charging",
        carregando,
    )
    sobrecarga = state_of("estado_potencia_elevada")
    check(
        "potência elevada: desligado, classe problem",
        sobrecarga is not None
        and sobrecarga.state == "off"
        and attr(sobrecarga, "device_class") == "problem",
        sobrecarga,
    )
    nobreak = state_of("estado_nobreak")
    check(
        "estado sem sentido confirmado fica sem classe",
        nobreak is not None and nobreak.state == "off" and attr(nobreak, "device_class") is None,
        nobreak,
    )
    wifi = entities.get(f"{SERIAL}_estado_ups_wifi")
    check(
        "UPS_Wifi é diagnóstico",
        wifi is not None
        and wifi.entity_category == "diagnostic"
        and wifi.domain == "binary_sensor",
        wifi,
    )
    beep = state_of("estado_beep")
    check(
        "binário desconhecido usa o nome do equipamento",
        beep is not None and beep.state == "on" and attr(beep, "friendly_name") == "Nobreak Beep",
        beep,
    )
    modo = state_of("estado_modo")
    check(
        "estado de texto continua sensor",
        modo is not None and modo.entity_id.startswith("sensor.") and modo.state == "Rede",
        modo,
    )
    tipo_ups = entities.get(f"{SERIAL}_tipo_ups")
    check(
        "código tipoUPS registrado mas desativado",
        tipo_ups is not None and tipo_ups.disabled_by is not None,
        tipo_ups,
    )
    names = await translation.async_get_translations(hass, "pt-BR", "entity", [DOMAIN])
    check(
        "nomes em português com acento",
        names.get(f"component.{DOMAIN}.entity.sensor.input_voltage.name") == "Tensão de entrada"
        and names.get(f"component.{DOMAIN}.entity.binary_sensor.mains.name") == "Rede elétrica",
        len(names),
    )

    devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    check(
        "um dispositivo com número de série",
        len(devices) == 1
        and devices[0].serial_number == SERIAL
        and devices[0].manufacturer == "SMS (Legrand)"
        and devices[0].name == "Nobreak",
        devices,
    )

    # ---------- duplicata ----------
    before = len(ups.logins)
    result = await flows.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_USER},
        data={CONF_URL: f"https://{URL}/sms/mobile/", CONF_USERNAME: USER, CONF_PASSWORD: PASSWORD},
    )
    check(
        "mesmo endereço aborta",
        result["type"] is FlowResultType.ABORT and result["reason"] == "already_configured",
        result,
    )
    check("duplicata não gasta login", len(ups.logins) == before, len(ups.logins) - before)

    # ---------- sessão expirada ----------
    coordinator = entry.runtime_data
    before = len(ups.logins)
    ups.token = "trocado-pelo-nobreak"
    await coordinator.async_refresh()
    await settle(hass)
    check(
        "token expirado: um novo login e leitura ok",
        coordinator.last_update_success and len(ups.logins) == before + 1,
        (coordinator.last_update_success, len(ups.logins) - before),
    )

    # ---------- medidor novo e medidor que some ----------
    ups.extra_meter = True
    ups.drop_battery = True
    await coordinator.async_refresh()
    await settle(hass)
    entities = {e.unique_id: e for e in er.async_entries_for_config_entry(registry, entry.entry_id)}
    corrente = state_of("medidor_corrente_de_saida_0")
    check(
        "medidor novo vira entidade",
        corrente is not None
        and corrente.state == "1.2"
        and corrente.attributes.get("device_class") == "current",
        corrente,
    )
    bateria = state_of("medidor_nivel_da_bateria_0")
    check(
        "medidor que some fica indisponível",
        bateria is not None and bateria.state == "unavailable",
        bateria,
    )
    ups.drop_battery = False

    # ---------- comandos ----------
    entities = {e.unique_id: e for e in er.async_entries_for_config_entry(registry, entry.entry_id)}
    buttons = {
        uid.rsplit("_comando_", 1)[1]: e for uid, e in entities.items() if "_comando_" in uid
    }
    check(
        "4 botões, só o de bateria baixa desativado",
        sorted(buttons)
        == ["beep", "cancelar_teste", "teste_10_segundos", "teste_ate_bateria_baixa"]
        and [k for k, e in buttons.items() if e.disabled_by] == ["teste_ate_bateria_baixa"],
        {k: e.disabled_by for k, e in buttons.items()},
    )
    check(
        "nenhum comando enviado sem alguém apertar",
        ups.command_attempts == [],
        ups.command_attempts,
    )

    async def press(key: str):
        try:
            await hass.services.async_call(
                "button", "press", {"entity_id": buttons[key].entity_id}, blocking=True
            )
        except HomeAssistantError as err:
            return str(err)
        return None

    reads = ups.meter_calls
    error = await press("beep")
    await settle(hass)
    check(
        "beep: um único POST disparo com tipoEvento=5",
        error is None and ups.command_attempts == [({"tipoEvento": "5"}, "S001")],
        (error, ups.command_attempts),
    )
    check("leitura atualizada depois do comando", ups.meter_calls > reads, ups.meter_calls - reads)
    error = await press("teste_10_segundos")
    check(
        "teste de 10 s: tipoEvento=1",
        error is None
        and ups.commands[-1] == {"tipoEvento": "1"}
        and len(ups.command_attempts) == 2,
        (error, ups.command_attempts),
    )

    for flag, expected in (("bypass", "bypass"), ("output_off", "0 V")):
        setattr(ups, flag, True)
        await coordinator.async_refresh()
        await settle(hass)
        sent = len(ups.command_attempts)
        error = await press("teste_10_segundos")
        check(
            f"teste recusado com {flag}, sem enviar nada",
            error is not None and expected in error and len(ups.command_attempts) == sent,
            (error, len(ups.command_attempts) - sent),
        )
        error = await press("cancelar_teste")
        check(
            f"cancelar teste continua permitido com {flag}",
            error is None and ups.commands[-1] == {"tipoEvento": "4"},
            error,
        )
        setattr(ups, flag, False)
    await coordinator.async_refresh()
    await settle(hass)

    ups.token = "trocado-de-novo"
    logins, sent = len(ups.logins), len(ups.command_attempts)
    error = await press("beep")
    await settle(hass)
    check(
        "sessão expirada no comando: um novo login e um reenvio",
        error is None
        and len(ups.logins) == logins + 1
        and [status for _q, status in ups.command_attempts[sent:]] == ["S003", "S001"],
        (error, ups.command_attempts[sent:]),
    )

    # ---------- token vencido: 24 horas depois do login ----------
    coordinator = entry.runtime_data
    ups.expire_token()
    logins, reads = len(ups.logins), ups.meter_calls
    await coordinator.async_refresh()
    await settle(hass)
    tensao = state_of("medidor_tensao_de_entrada_0")
    check(
        "token vencido (S010): um novo login e as leituras continuam",
        coordinator.last_update_success
        and len(ups.logins) == logins + 1
        and ups.meter_calls == reads + 2
        and tensao is not None
        and tensao.state == "123.4",
        (coordinator.last_exception, len(ups.logins) - logins, ups.meter_calls - reads, tensao),
    )
    ups.expire_token()
    logins, sent = len(ups.logins), len(ups.command_attempts)
    error = await press("cancelar_teste")
    await settle(hass)
    check(
        "token vencido (S010) no comando: um novo login e um reenvio",
        error is None
        and len(ups.logins) == logins + 1
        and [status for _q, status in ups.command_attempts[sent:]] == ["S010", "S001"],
        (error, ups.command_attempts[sent:]),
    )

    # ---------- recusa desconhecida: falha, mas volta sozinho ----------
    ups.refuse_reads = "S255"
    logins = len(ups.logins)
    await coordinator.async_refresh()
    await settle(hass)
    tensao = state_of("medidor_tensao_de_entrada_0")
    check(
        "recusa desconhecida logo depois de um login: indisponível, sem outro login",
        not coordinator.last_update_success
        and tensao is not None
        and tensao.state == "unavailable"
        and len(ups.logins) == logins
        and not [f for f in flows.async_progress() if f["handler"] == DOMAIN],
        (tensao, len(ups.logins) - logins),
    )
    ups.refuse_reads = None
    await coordinator.async_refresh()
    await settle(hass)
    tensao = state_of("medidor_tensao_de_entrada_0")
    check(
        "recusa passou: a leitura seguinte volta sem recarregar a integração",
        coordinator.last_update_success
        and entry.runtime_data is coordinator
        and tensao is not None
        and tensao.state == "123.4",
        (coordinator.last_exception, tensao),
    )

    ups.forbid_commands = True
    sent = len(ups.command_attempts)
    error = await press("beep")
    await settle(hass)
    check(
        "sem permissão: erro claro, um pedido, sem reautenticação",
        error is not None
        and "permissão" in error
        and len(ups.command_attempts) == sent + 1
        and not [f for f in flows.async_progress() if f["handler"] == DOMAIN],
        (error, len(ups.command_attempts) - sent),
    )
    ups.forbid_commands = False
    commands_so_far = len(ups.command_attempts)

    # ---------- opções ----------
    result = await hass.config_entries.options.async_init(entry.entry_id)
    check("opções abrem formulário", result["type"] is FlowResultType.FORM, result)
    setups_before = len(ups.logins)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_SCAN_INTERVAL: 60.0}
    )
    await settle(hass)
    check(
        "opções gravadas como inteiro",
        entry.options.get(CONF_SCAN_INTERVAL) == 60
        and isinstance(entry.options.get(CONF_SCAN_INTERVAL), int),
        entry.options,
    )
    check(
        "opções recarregam a entrada com o intervalo novo",
        entry.state is ConfigEntryState.LOADED
        and entry.runtime_data is not coordinator
        and entry.runtime_data.update_interval.total_seconds() == 60
        and len(ups.logins) == setups_before + 1,
        (entry.state, entry.runtime_data.update_interval, len(ups.logins) - setups_before),
    )
    coordinator = entry.runtime_data

    # ---------- diagnóstico ----------
    from custom_components.sms_powerview.diagnostics import async_get_config_entry_diagnostics

    diag = json.dumps(
        await async_get_config_entry_diagnostics(hass, entry), default=str, ensure_ascii=False
    )
    leaks = [
        s
        for s in (
            PASSWORD,
            USER,
            SERIAL,
            "token-secreto",
            "refresh-secreto",
            "127.0.0.1",
            entry.data["certificate_fingerprint"],
            entry.data["iddevice"],
            DEPLOY_ID,
        )
        if s in diag
    ]
    check("diagnóstico sem segredos", not leaks, leaks)
    check(
        "diagnóstico traz as leituras",
        '"tensao_de_entrada_0"' in diag and "Tensao de Entrada" in diag,
    )

    # ---------- reconfigurar (entrada carregada) ----------
    result = await flows.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_RECONFIGURE, "entry_id": entry.entry_id}
    )
    check(
        "reconfigurar abre formulário",
        result["type"] is FlowResultType.FORM and result["step_id"] == "reconfigure",
        result,
    )
    old_device_id = entry.data["iddevice"]
    result = await flows.async_configure(
        result["flow_id"],
        {CONF_URL: URL, CONF_USERNAME: USER, CONF_PASSWORD: PASSWORD, "iddevice": old_device_id},
    )
    await settle(hass)
    check(
        "reconfigurar conclui",
        result["type"] is FlowResultType.ABORT and result["reason"] == "reconfigure_successful",
        result,
    )
    check(
        "entrada recarregada depois de reconfigurar",
        entry.state is ConfigEntryState.LOADED and entry.runtime_data is not coordinator,
        entry.state,
    )
    check("iddevice mantido", entry.data["iddevice"] == old_device_id)
    coordinator = entry.runtime_data

    # ---------- senha trocada no nobreak -> reautenticação ----------
    ups.password = NEW_PASSWORD
    ups.token = None
    before = len(ups.logins)
    await coordinator.async_refresh()
    await settle(hass)
    progress = [
        f
        for f in flows.async_progress()
        if f["handler"] == DOMAIN and f["context"].get("source") == config_entries.SOURCE_REAUTH
    ]
    check(
        "senha recusada abre reautenticação",
        len(progress) == 1 and not coordinator.last_update_success,
        progress,
    )
    check("senha recusada: um único login", len(ups.logins) == before + 1, len(ups.logins) - before)
    await coordinator.async_refresh()
    await settle(hass)
    if progress:
        result = await flows.async_configure(
            progress[0]["flow_id"], {CONF_USERNAME: USER, CONF_PASSWORD: "ainda errada"}
        )
        check(
            "reautenticação com senha errada mostra erro",
            result.get("errors") == {"base": "invalid_auth"},
            result,
        )
        result = await flows.async_configure(
            progress[0]["flow_id"], {CONF_USERNAME: USER, CONF_PASSWORD: NEW_PASSWORD}
        )
        await settle(hass)
        check(
            "reautenticação conclui",
            result["type"] is FlowResultType.ABORT and result["reason"] == "reauth_successful",
            result,
        )
        check(
            "entrada carregada com a senha nova",
            entry.state is ConfigEntryState.LOADED and entry.data[CONF_PASSWORD] == NEW_PASSWORD,
            entry.state,
        )
        coordinator = entry.runtime_data
        tensao = state_of("medidor_tensao_de_entrada_0")
        check("leituras de volta", tensao is not None and tensao.state == "123.4", tensao)

    # ---------- outro número de série ----------
    ups.serial = "999999999999"
    result = await flows.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_RECONFIGURE, "entry_id": entry.entry_id}
    )
    result = await flows.async_configure(
        result["flow_id"], {CONF_URL: URL, CONF_USERNAME: USER, CONF_PASSWORD: NEW_PASSWORD}
    )
    check(
        "outro nobreak no endereço é recusado",
        result["type"] is FlowResultType.ABORT and result["reason"] == "wrong_device",
        result,
    )
    ups.serial = SERIAL

    # ---------- certificado trocado ----------
    await ups.stop()
    await ups.start()  # certificado novo
    ups.token = None
    before = len(ups.logins)
    await coordinator.async_refresh()
    await settle(hass)
    progress = [
        f
        for f in flows.async_progress()
        if f["handler"] == DOMAIN and f["context"].get("source") == config_entries.SOURCE_REAUTH
    ]
    check(
        "certificado diferente: nada é enviado e pede reautenticação",
        len(ups.logins) == before and len(progress) == 1 and not coordinator.last_update_success,
        (len(ups.logins) - before, len(progress)),
    )
    old_fingerprint = entry.data["certificate_fingerprint"]
    if progress:
        result = await flows.async_configure(
            progress[0]["flow_id"], {CONF_USERNAME: USER, CONF_PASSWORD: NEW_PASSWORD}
        )
        await settle(hass)
        check(
            "reautenticar aceita o certificado novo",
            result["type"] is FlowResultType.ABORT
            and entry.data["certificate_fingerprint"] != old_fingerprint
            and entry.state is ConfigEntryState.LOADED,
            result,
        )

    # ---------- nobreak fora do ar ----------
    coordinator = entry.runtime_data
    await ups.stop()
    await coordinator.async_refresh()
    await settle(hass)
    tensao = state_of("medidor_tensao_de_entrada_0")
    check(
        "nobreak fora do ar: entidades indisponíveis, sem reautenticação",
        tensao is not None
        and tensao.state == "unavailable"
        and not [f for f in flows.async_progress() if f["handler"] == DOMAIN],
        tensao,
    )
    await ups.start()

    # ---------- descarregar e remover ----------
    check(
        "descarrega",
        await hass.config_entries.async_unload(entry.entry_id)
        and entry.state is ConfigEntryState.NOT_LOADED,
        entry.state,
    )
    await hass.config_entries.async_remove(entry.entry_id)
    await settle(hass)
    check("remove", not hass.config_entries.async_entries(DOMAIN))

    # ---------- o que foi para o fio e para o registro ----------
    check("nenhuma rota além de login/, medidores/ e disparo", not ups.other_calls, ups.other_calls)
    check(
        "opções, reconfiguração, reautenticação e descarga não enviaram comandos",
        len(ups.command_attempts) == commands_so_far,
        len(ups.command_attempts) - commands_so_far,
    )
    check(
        "só os comandos 1, 4 e 5 foram ao fio",
        {q.get("tipoEvento") for q, _s in ups.command_attempts} == {"1", "4", "5"}
        and all(set(q) == {"tipoEvento"} for q, _s in ups.command_attempts),
        ups.command_attempts,
    )
    text = "\n".join(RECORDS)
    leaks = [
        s for s in (PASSWORD, NEW_PASSWORD, "password=", "token-secreto", "Senha%26") if s in text
    ]
    check("registro (nível DEBUG) sem senha, token ou URL de login", not leaks, leaks)
    ours = [r for r in RECORDS if "sms_powerview" in r]
    errors = [r for r in ours if r.startswith(("ERROR", "CRITICAL"))]
    print(f"  registros da integração: {len(ours)}; erros: {len(errors)}")
    for line in ours[:40]:
        print("    |", line[:220])
    check(
        "sem avisos de API obsoleta",
        not [
            r
            for r in RECORDS
            if "sms_powerview" in r and ("stop working" in r or "deprecated" in r.lower())
        ],
        [r[:300] for r in RECORDS if "stop working" in r],
    )
    unexpected = [
        r
        for r in RECORDS
        if r.startswith(("ERROR", "CRITICAL"))
        and "sms_powerview" in r
        and "Error fetching" not in r
        and "Authentication failed" not in r
    ]
    check("sem erros inesperados da integração no registro", not unexpected, unexpected[:3])

    await ups.stop()
    await hass.async_stop(force=True)
    failed = [r for r in RESULTS if not r[1]]
    print(f"\nRESULTADO: {len(RESULTS) - len(failed)}/{len(RESULTS)} verificações passaram")
    for name, _ok, detail in failed:
        print(f"  FALHOU: {name} -> {detail[:600]}")
    return 1 if failed else 0


if __name__ == "__main__":
    try:
        code = asyncio.run(main())
    except Exception:
        traceback.print_exc()
        code = 2
    sys.exit(code)
