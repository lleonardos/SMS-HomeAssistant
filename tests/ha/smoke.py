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
from homeassistant.helpers import device_registry as dr, entity_registry as er, translation

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mock_ups import SERIAL, MockUps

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
    check("título genérico, sem endereço", entry.title == "Nobreak SMS", entry.title)
    check("entrada carregada", entry.state is ConfigEntryState.LOADED, entry.state)
    check("logins até aqui: 1 errado + validação + setup", len(ups.logins) == 3, len(ups.logins))

    # ---------- entidades ----------
    registry = er.async_get(hass)
    entities = {e.unique_id: e for e in er.async_entries_for_config_entry(registry, entry.entry_id)}
    print("  entidades:", sorted(e.entity_id for e in entities.values()))
    check("10 entidades (7 medidores, 2 estados, tipo)", len(entities) == 10, len(entities))

    def state_of(suffix: str):
        item = entities.get(f"{SERIAL}_{suffix}")
        return hass.states.get(item.entity_id) if item else None

    tensao = state_of("medidor_tensao_de_entrada_0")
    check(
        "tensão de entrada 127 V",
        tensao is not None
        and tensao.state == "127"
        and tensao.attributes.get("unit_of_measurement") == "V"
        and tensao.attributes.get("device_class") == "voltage",
        tensao,
    )
    saida = state_of("medidor_tensao_de_saida_0")
    check("vírgula decimal vira 115.5", saida is not None and saida.state == "115.5", saida)
    bateria = state_of("medidor_bateria_0")
    check(
        "bateria 100 % com classe battery",
        bateria is not None
        and bateria.state == "100"
        and bateria.attributes.get("device_class") == "battery",
        bateria,
    )
    carga = state_of("medidor_potencia_de_saida_0")
    check(
        "percentual que não é bateria fica sem classe",
        carga is not None
        and carga.attributes.get("device_class") is None
        and carga.attributes.get("unit_of_measurement") == "%",
        carga,
    )
    temp = state_of("medidor_temperatura_0")
    check(
        "temperatura em °C",
        temp is not None and temp.attributes.get("device_class") == "temperature",
        temp,
    )
    modo = state_of("medidor_modo_0")
    check(
        "medidor de texto",
        modo is not None and modo.state == "Rede" and "unit_of_measurement" not in modo.attributes,
        modo,
    )
    rede = state_of("estado_rede_eletrica")
    check("estado bruto", rede is not None and rede.state == "1", rede)
    tipo = state_of("tipo_ups")
    check("tipo de UPS", tipo is not None and tipo.state == "1", tipo)
    check(
        "nomes com acento preservados (latin-1)",
        tensao is not None and "Tensão de entrada" in tensao.attributes.get("friendly_name", ""),
        tensao and tensao.attributes.get("friendly_name"),
    )

    devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    check(
        "um dispositivo com número de série",
        len(devices) == 1
        and devices[0].serial_number == SERIAL
        and devices[0].manufacturer == "SMS (Legrand)",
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
    bateria = state_of("medidor_bateria_0")
    check(
        "medidor que some fica indisponível",
        bateria is not None and bateria.state == "unavailable",
        bateria,
    )
    ups.drop_battery = False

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
        )
        if s in diag
    ]
    check("diagnóstico sem segredos", not leaks, leaks)
    check(
        "diagnóstico traz as leituras",
        '"tensao_de_entrada_0"' in diag and "Tensão de entrada" in diag,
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
        check("leituras de volta", tensao is not None and tensao.state == "127", tensao)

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
    check("nenhuma rota além de login/ e medidores/", not ups.other_calls, ups.other_calls)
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
