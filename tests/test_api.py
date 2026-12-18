"""Testes do cliente da API PowerView (rodam sem Home Assistant).

    python -m unittest discover -s tests -t .

Os corpos S002 e S003 são cópias fiéis do que um módulo UPS Wi-Fi devolveu.
``fixtures/medidores_premium_1800.json`` é a resposta de ``medidores/`` de um
SMS Premium 1800 (só o deployId foi trocado). As demais respostas de sucesso
são sintéticas e cobrem variações de formato vistas no aplicativo.
"""

from __future__ import annotations

import json
from pathlib import Path
import unittest

from tests.support import FakeResponse, FakeSession, aiohttp, load_api, make_error

api = load_api()

BASE = "https://192.0.2.10/"
PASSWORD = "s3nh@ muito-secreta"
FINGERPRINT = "ab" * 32

# Capturado do equipamento: GET medidores/ sem token.
REAL_S003 = b'{\n"responseStatus":"S003"\n}'

# O que o equipamento passou a responder em medidores/ 24 horas depois do login.
REAL_S010 = b'{\n"responseStatus":"S010"\n}'

# Capturado do equipamento: POST login/ sem credenciais.
REAL_S002_LOGIN = (
    b'{\n"responseStatus":"S002",\n"token":"null",\n"refreshToken":"null",\n'
    b'"deployId":"null",\n"deployName":"null",\n"perfil":"null",\n"serie":"null",\n'
    b'"usuario":"null",\n"code":"null",\n"features": {\n"deviceType":"0",\n"ledRGB":"null"\n}\n}'
)

# Sintético, no estilo do firmware (tudo em texto, nulos como "null").
LOGIN_OK = json.dumps(
    {
        "responseStatus": "S001",
        "token": "tok-1",
        "refreshToken": "ref-1",
        "deployId": "null",
        "deployName": "Nobreak",
        "perfil": "1",
        "serie": "000000000001",
        "usuario": "ha",
        "code": "null",
        "features": {"deviceType": "2", "ledRGB": "null"},
    }
)
LOGIN_OK_2 = LOGIN_OK.replace("tok-1", "tok-2")

# Sintético e em Latin-1, como as páginas do painel do módulo.
METERS_FIRMWARE = (
    '{"responseStatus":"S001","tipoUPS":"2",'
    '"medidores":['
    '{"nome":"Tensão de Entrada","unidade":"VAC","tipo":"m","fases":[{"valor":"127.5"}]},'
    '{"nome":"Bateria","unidade":"%","tipo":"m","fases":[{"valor":"100"}]},'
    '{"nome":"Frequência de Saída","unidade":"Hz","tipo":"m","fases":[{"valor":"60,0"}]},'
    '{"nome":"Modo","unidade":"0","tipo":"t","fases":[{"valor":"Rede"}]}],'
    '"estados":[{"nome":"Entrada OK","valor":"1"},{"nome":"Falha","valor":"null"}]}'
).encode("latin-1")

# Sintético, no formato antigo: envelope "content" e fases como texto JSON.
METERS_LEGACY = json.dumps(
    {
        "content": json.dumps(
            {
                "medidores": [
                    {
                        "nome": "tensaoSaida",
                        "unidade": "VAC",
                        "tipo": "m",
                        "fases": json.dumps(
                            [{"nome": "R", "valor": 220.1}, {"nome": "S", "valor": 219.8}]
                        ),
                    },
                    {"nome": "potenciaSaida", "unidade": "", "fases": {"valor": 35}},
                ],
                "estados": [{"nome": "boost", "valor": False}],
                "tipoUPS": 3,
            }
        )
    }
)


def make_client(session: FakeSession, **kwargs):
    return api.PowerViewClient(session, BASE, "ha", PASSWORD, "0123456789abcdef", **kwargs)


class NormalizeUrlTest(unittest.TestCase):
    def test_accepts_bare_host_and_urls(self) -> None:
        cases = {
            "192.168.1.50": "https://192.168.1.50/",
            " 192.168.1.50/ ": "https://192.168.1.50/",
            "nobreak.lan:8443": "https://nobreak.lan:8443/",
            "https://192.168.1.50:443/sms/mobile/": "https://192.168.1.50/",
            "HTTPS://Host.Example/gtw-rest/sms/mobile": "https://host.example/gtw-rest/",
            "https://user:pw@host.example/gtw-rest/?a=1#x": "https://host.example/gtw-rest/",
            "[fe80::1]:8443": "https://[fe80::1]:8443/",
        }
        for value, expected in cases.items():
            with self.subTest(value=value):
                self.assertEqual(api.normalize_base_url(value), expected)

    def test_rejects_http_and_garbage(self) -> None:
        for value in ("", "   ", "http://192.168.1.50", "ftp://host", "https://", "host:porta"):
            with self.subTest(value=value), self.assertRaises(api.InvalidUrl):
                api.normalize_base_url(value)

    def test_host_and_port(self) -> None:
        self.assertEqual(api.host_and_port("https://192.168.1.50/"), ("192.168.1.50", 443))
        self.assertEqual(api.host_and_port("https://h.example:8443/x/"), ("h.example", 8443))


class HelpersTest(unittest.TestCase):
    def test_clean_turns_textual_null_into_none(self) -> None:
        for value in ("null", " NULL ", "", "none"):
            self.assertIsNone(api.clean(value))
        self.assertEqual(api.clean(" ok "), "ok")
        self.assertEqual(api.clean(0), 0)
        self.assertIs(api.clean(False), False)

    def test_parse_value(self) -> None:
        self.assertEqual(api.parse_value("127.5"), 127.5)
        self.assertEqual(api.parse_value("127,5"), 127.5)
        self.assertEqual(api.parse_value("-3"), -3)
        self.assertIsInstance(api.parse_value("60"), int)
        self.assertEqual(api.parse_value("Rede"), "Rede")
        self.assertIsNone(api.parse_value("null"))
        self.assertEqual(api.parse_value(12.5), 12.5)

    def test_normalize_unit(self) -> None:
        self.assertEqual(api.normalize_unit("VAC"), "V")
        self.assertEqual(api.normalize_unit("hz"), "Hz")
        self.assertEqual(api.normalize_unit("ºC"), "°C")
        self.assertEqual(api.normalize_unit("%"), "%")
        self.assertIsNone(api.normalize_unit(""))
        self.assertIsNone(api.normalize_unit("0"))
        self.assertIsNone(api.normalize_unit("null"))
        self.assertEqual(api.normalize_unit("rpm"), "rpm")

    def test_slugify_is_stable_and_never_empty(self) -> None:
        self.assertEqual(api.slugify("Tensão de Entrada"), "tensao_de_entrada")
        self.assertEqual(api.slugify("tensaoSaida"), "tensaosaida")
        self.assertEqual(len(api.slugify("###")), 12)
        self.assertEqual(api.slugify("###"), api.slugify("###"))

    def test_default_device_id(self) -> None:
        first = api.default_device_id(FINGERPRINT)
        self.assertEqual(first, api.default_device_id(FINGERPRINT))
        self.assertRegex(first, r"^[0-9a-f]{16}$")
        self.assertNotEqual(first, api.default_device_id("outro"))

    def test_decode_body_falls_back_to_latin1(self) -> None:
        self.assertEqual(api.decode_body("ação".encode()), "ação")
        self.assertEqual(api.decode_body("ação".encode("latin-1")), "ação")
        self.assertEqual(api.decode_body(b"\xef\xbb\xbf{}"), "{}")


class ParseDataTest(unittest.TestCase):
    def test_real_premium_1800_sample(self) -> None:
        path = Path(__file__).parent / "fixtures" / "medidores_premium_1800.json"
        data = api.parse_data(json.loads(path.read_text(encoding="utf-8")))
        self.assertEqual(
            list(data.meters),
            [
                "tensao_de_entrada_0",
                "tensao_de_saida_0",
                "nivel_da_bateria_0",
                "potencia_de_saida_0",
                "temperatura_0",
                "frequencia_de_saida_0",
                "tipo_0",
            ],
        )
        voltage = data.meters["tensao_de_entrada_0"]
        self.assertEqual((voltage.value, voltage.unit, voltage.raw_unit), (123.4, "V", "VAC"))
        self.assertEqual((voltage.minimum, voltage.maximum), (117.6, 123.7))
        self.assertEqual((voltage.phase_count, voltage.phase_name), (1, None))
        self.assertEqual(data.meters["temperatura_0"].unit, "°C")
        self.assertEqual(data.meters["nivel_da_bateria_0"].value, 100.0)
        kind = data.meters["tipo_0"]
        self.assertEqual((kind.value, kind.unit), ("UPS Line Interative", None))
        self.assertEqual((kind.minimum, kind.maximum), (None, None))
        self.assertEqual(
            {key: state.value for key, state in data.states.items()},
            {
                "nobreak": False,
                "carga_da_bateria": True,
                "rede_eletrica": True,
                "teste": False,
                "alerta_24h": False,
                "boost": False,
                "bypass": False,
                "potencia_elevada": False,
                "ups_wifi": True,
                "led_rgb": False,
            },
        )
        self.assertEqual(data.ups_type, "m")

    def test_firmware_style(self) -> None:
        data = api.parse_data(json.loads(api.decode_body(METERS_FIRMWARE)))
        self.assertEqual(
            list(data.meters),
            ["tensao_de_entrada_0", "bateria_0", "frequencia_de_saida_0", "modo_0"],
        )
        voltage = data.meters["tensao_de_entrada_0"]
        self.assertEqual(
            (voltage.name, voltage.value, voltage.unit), ("Tensão de Entrada", 127.5, "V")
        )
        self.assertEqual((voltage.raw_unit, voltage.kind, voltage.phase_count), ("VAC", "m", 1))
        self.assertEqual(data.meters["frequencia_de_saida_0"].value, 60.0)
        mode = data.meters["modo_0"]
        self.assertEqual((mode.value, mode.unit, mode.kind), ("Rede", None, "t"))
        self.assertEqual(data.states["entrada_ok"].value, "1")
        self.assertIsNone(data.states["falha"].value)
        self.assertEqual(data.ups_type, "2")

    def test_legacy_style(self) -> None:
        body = api.payload(json.loads(METERS_LEGACY))
        data = api.parse_data(body)
        self.assertEqual(list(data.meters), ["tensaosaida_0", "tensaosaida_1", "potenciasaida_0"])
        second = data.meters["tensaosaida_1"]
        self.assertEqual((second.phase_name, second.phase_index, second.phase_count), ("S", 1, 2))
        self.assertEqual(second.value, 219.8)
        self.assertIsNone(data.meters["potenciasaida_0"].unit)
        self.assertIs(data.states["boost"].value, False)
        self.assertEqual(data.ups_type, "3")

    def test_bad_entries_are_skipped_not_fatal(self) -> None:
        data = api.parse_data(
            {
                "medidores": [
                    "lixo",
                    {"unidade": "V"},
                    {"nome": "Sem fases"},
                    {"nome": "Direto", "valor": "5"},
                    {"nome": "Lista simples", "fases": ["1", "2"]},
                    {"nome": "Direto", "valor": "6"},
                ],
                "estados": "lixo",
            }
        )
        self.assertEqual(
            list(data.meters), ["direto_0", "lista_simples_0", "lista_simples_1", "direto_0_2"]
        )
        self.assertEqual(data.meters["direto_0_2"].value, 6)
        self.assertEqual(data.states, {})
        self.assertIsNone(data.ups_type)

    def test_missing_meters_is_an_error(self) -> None:
        for body in ({}, {"medidores": "x"}, [], None):
            with self.subTest(body=body), self.assertRaises(api.PowerViewResponseError):
                api.parse_data(body)


class ClientTest(unittest.IsolatedAsyncioTestCase):
    async def test_first_read_logs_in_once_then_reads(self) -> None:
        session = FakeSession(FakeResponse(LOGIN_OK), FakeResponse(METERS_FIRMWARE))
        client = make_client(session, fingerprint=FINGERPRINT)

        data = await client.async_get_data()

        self.assertEqual(session.methods, ["POST login/", "GET medidores/"])
        _, url, kwargs = session.calls[0]
        self.assertEqual(url, "https://192.0.2.10/sms/mobile/login/")
        self.assertEqual(
            kwargs["params"],
            {
                "username": "ha",
                "password": PASSWORD,
                "iddevice": "0123456789abcdef",
                "sodevice": "android",
            },
        )
        self.assertFalse(kwargs["allow_redirects"])
        _, url, kwargs = session.calls[1]
        self.assertEqual(url, "https://192.0.2.10/sms/mobile/medidores/")
        self.assertEqual(kwargs["headers"], {"token": "tok-1"})
        self.assertIsNone(kwargs["params"])
        self.assertEqual(data.meters["bateria_0"].value, 100)
        info = client.session_info
        self.assertEqual(
            (info.serial, info.deploy_name, info.deploy_id), ("000000000001", "Nobreak", None)
        )
        self.assertEqual(info.features, {"deviceType": "2", "ledRGB": None})

    async def test_pinned_fingerprint_object_is_reused(self) -> None:
        session = FakeSession(
            FakeResponse(LOGIN_OK), FakeResponse(METERS_FIRMWARE), FakeResponse(METERS_FIRMWARE)
        )
        client = make_client(session, fingerprint=FINGERPRINT)
        await client.async_get_data()
        await client.async_get_data()

        ssl_values = [kwargs["ssl"] for _, _, kwargs in session.calls]
        self.assertIsInstance(ssl_values[0], aiohttp.Fingerprint)
        self.assertEqual(ssl_values[0].fingerprint, bytes.fromhex(FINGERPRINT))
        self.assertTrue(all(value is ssl_values[0] for value in ssl_values))
        self.assertEqual(session.methods, ["POST login/", "GET medidores/", "GET medidores/"])

    async def test_without_fingerprint_uses_normal_verification(self) -> None:
        session = FakeSession(FakeResponse(LOGIN_OK), FakeResponse(METERS_LEGACY))
        await make_client(session).async_get_data()
        self.assertTrue(all(kwargs["ssl"] is True for _, _, kwargs in session.calls))

    async def test_optional_code_and_deployid_header(self) -> None:
        login = LOGIN_OK.replace('"deployId": "null"', '"deployId": "77"')
        session = FakeSession(FakeResponse(login), FakeResponse(METERS_FIRMWARE))
        await make_client(session, code="4321").async_get_data()
        self.assertEqual(session.calls[0][2]["params"]["code"], "4321")
        self.assertEqual(session.calls[1][2]["headers"], {"token": "tok-1", "deployid": "77"})

    async def test_real_s002_is_auth_error_and_single_request(self) -> None:
        session = FakeSession(FakeResponse(REAL_S002_LOGIN))
        client = make_client(session)
        with self.assertRaises(api.PowerViewAuthError) as caught:
            await client.async_get_data()
        self.assertEqual(session.methods, ["POST login/"])
        self.assertIsNone(client.session_info)
        self.assertIn("S002", str(caught.exception))

    async def test_textual_null_token_is_not_a_session(self) -> None:
        body = REAL_S002_LOGIN.replace(b"S002", b"S001")
        session = FakeSession(FakeResponse(body))
        with self.assertRaises(api.PowerViewAuthError):
            await make_client(session).async_get_data()
        self.assertEqual(session.methods, ["POST login/"])

    async def test_other_login_status_is_response_error(self) -> None:
        session = FakeSession(FakeResponse(REAL_S002_LOGIN.replace(b"S002", b"S005")))
        with self.assertRaises(api.PowerViewResponseError) as caught:
            await make_client(session).async_get_data()
        self.assertEqual(caught.exception.status, "S005")

    async def test_expired_token_gets_exactly_one_relogin(self) -> None:
        session = FakeSession(
            FakeResponse(LOGIN_OK),
            FakeResponse(METERS_FIRMWARE),
            FakeResponse(REAL_S003),
            FakeResponse(LOGIN_OK_2),
            FakeResponse(METERS_FIRMWARE),
        )
        client = make_client(session)
        await client.async_get_data()
        await client.async_get_data()
        self.assertEqual(
            session.methods,
            ["POST login/", "GET medidores/", "GET medidores/", "POST login/", "GET medidores/"],
        )
        self.assertEqual(session.calls[4][2]["headers"], {"token": "tok-2"})

    async def test_token_expired_after_24h_gets_a_new_login(self) -> None:
        session = FakeSession(
            FakeResponse(LOGIN_OK),
            FakeResponse(METERS_FIRMWARE),
            FakeResponse(REAL_S010),
            FakeResponse(LOGIN_OK_2),
            FakeResponse(METERS_FIRMWARE),
        )
        client = make_client(session)
        await client.async_get_data()
        data = await client.async_get_data()
        self.assertEqual(
            session.methods,
            ["POST login/", "GET medidores/", "GET medidores/", "POST login/", "GET medidores/"],
        )
        self.assertEqual(session.calls[4][2]["headers"], {"token": "tok-2"})
        self.assertEqual(data.meters["bateria_0"].value, 100)
        self.assertEqual(client.session_info.token, "tok-2")

    async def test_unknown_refusal_of_an_old_session_gets_a_new_login(self) -> None:
        refusals = [
            FakeResponse('{"responseStatus":"S255"}'),
            FakeResponse('{"responseStatus":"S017"}'),
            FakeResponse('{"responseStatus":"S001"}'),
            FakeResponse(b"oops", status=500),
            FakeResponse(b"<html>nao e json</html>"),
            FakeResponse('{"responseStatus":"S001","medidores":"null"}'),
        ]
        for refusal in refusals:
            with self.subTest(body=refusal._body, status=refusal.status):
                session = FakeSession(
                    refusal, FakeResponse(LOGIN_OK_2), FakeResponse(METERS_FIRMWARE)
                )
                client = make_client(session)
                client.session_info = api.SessionInfo(token="velho")
                data = await client.async_get_data()
                self.assertEqual(
                    session.methods, ["GET medidores/", "POST login/", "GET medidores/"]
                )
                self.assertEqual(session.calls[0][2]["headers"], {"token": "velho"})
                self.assertEqual(session.calls[2][2]["headers"], {"token": "tok-2"})
                self.assertIn("bateria_0", data.meters)

    async def test_unknown_refusal_costs_one_login_per_interval(self) -> None:
        unknown = '{"responseStatus":"S255"}'
        session = FakeSession(
            FakeResponse(unknown),
            FakeResponse(LOGIN_OK),
            FakeResponse(unknown),
            # leituras seguintes, ainda dentro do intervalo: nenhum login
            FakeResponse(unknown),
            FakeResponse(b"oops", status=500),
            # passado o intervalo: mais um login, e dessa vez resolve
            FakeResponse(unknown),
            FakeResponse(LOGIN_OK_2),
            FakeResponse(METERS_FIRMWARE),
        )
        client = make_client(session)
        client.session_info = api.SessionInfo(token="velho")
        with self.assertRaises(api.PowerViewResponseError) as caught:
            await client.async_get_data()
        self.assertEqual(caught.exception.status, "S255")
        self.assertEqual(session.methods, ["GET medidores/", "POST login/", "GET medidores/"])

        for _ in range(2):
            with self.assertRaises(api.PowerViewResponseError):
                await client.async_get_data()
        self.assertEqual(session.methods[3:], ["GET medidores/", "GET medidores/"])
        self.assertEqual(client.session_info.token, "tok-1")

        client._last_login -= api.RELOGIN_MIN_INTERVAL + 1
        await client.async_get_data()
        self.assertEqual(session.methods[5:], ["GET medidores/", "POST login/", "GET medidores/"])
        self.assertEqual(client.session_info.token, "tok-2")

    async def test_expired_token_is_renewed_even_right_after_a_login(self) -> None:
        session = FakeSession(
            FakeResponse(LOGIN_OK),
            FakeResponse(METERS_FIRMWARE),
            FakeResponse(REAL_S010),
            FakeResponse(LOGIN_OK_2),
            FakeResponse(METERS_FIRMWARE),
        )
        client = make_client(session)
        await client.async_get_data()
        self.assertTrue(client._login_is_recent())
        await client.async_get_data()
        self.assertEqual(session.methods[2:], ["GET medidores/", "POST login/", "GET medidores/"])

    async def test_s010_right_after_login_does_not_loop(self) -> None:
        session = FakeSession(FakeResponse(LOGIN_OK), FakeResponse(REAL_S010))
        client = make_client(session)
        with self.assertRaises(api.PowerViewResponseError):
            await client.async_get_data()
        self.assertEqual(session.methods, ["POST login/", "GET medidores/"])
        self.assertIsNone(client.session_info)

    async def test_no_answer_keeps_the_session_and_sends_no_login(self) -> None:
        errors = [
            make_error(aiohttp.ClientConnectorError),
            TimeoutError(),
            make_error(aiohttp.ServerFingerprintMismatch),
        ]
        for error in errors:
            with self.subTest(error=type(error).__name__):
                session = FakeSession(error, FakeResponse(METERS_FIRMWARE))
                client = make_client(session, fingerprint=FINGERPRINT)
                client.session_info = api.SessionInfo(token="velho")
                with self.assertRaises(api.PowerViewConnectionError):
                    await client.async_get_data()
                self.assertEqual(session.methods, ["GET medidores/"])
                self.assertEqual(client.session_info.token, "velho")
                # volta sozinho na leitura seguinte, com a mesma sessão
                await client.async_get_data()
                self.assertEqual(session.methods, ["GET medidores/", "GET medidores/"])

    async def test_rejection_right_after_login_does_not_loop(self) -> None:
        session = FakeSession(FakeResponse(LOGIN_OK), FakeResponse(REAL_S003))
        client = make_client(session)
        with self.assertRaises(api.PowerViewResponseError):
            await client.async_get_data()
        self.assertEqual(session.methods, ["POST login/", "GET medidores/"])
        self.assertIsNone(client.session_info)

    async def test_relogin_refused_stops_there(self) -> None:
        session = FakeSession(
            FakeResponse(LOGIN_OK),
            FakeResponse(METERS_FIRMWARE),
            FakeResponse(REAL_S003),
            FakeResponse(REAL_S002_LOGIN),
        )
        client = make_client(session)
        await client.async_get_data()
        with self.assertRaises(api.PowerViewAuthError):
            await client.async_get_data()
        self.assertEqual(len(session.calls), 4)

    async def test_relogin_then_rejected_again(self) -> None:
        session = FakeSession(
            FakeResponse(LOGIN_OK),
            FakeResponse(METERS_FIRMWARE),
            FakeResponse(REAL_S003),
            FakeResponse(LOGIN_OK_2),
            FakeResponse(REAL_S003),
        )
        client = make_client(session)
        await client.async_get_data()
        with self.assertRaises(api.PowerViewResponseError):
            await client.async_get_data()
        self.assertEqual(len(session.calls), 5)

    async def test_http_401_on_read_also_triggers_relogin(self) -> None:
        session = FakeSession(
            FakeResponse(LOGIN_OK),
            FakeResponse(b"", status=401),
            FakeResponse(LOGIN_OK_2),
            FakeResponse(METERS_FIRMWARE),
        )
        client = make_client(session)
        client.session_info = api.SessionInfo(token="velho")
        session._replies.pop(0)  # já existe sessão: não há login inicial
        await client.async_get_data()
        self.assertEqual(session.methods, ["GET medidores/", "POST login/", "GET medidores/"])

    async def test_legacy_reply_without_meters_means_relogin(self) -> None:
        session = FakeSession(
            FakeResponse("{}"), FakeResponse(LOGIN_OK), FakeResponse(METERS_LEGACY)
        )
        client = make_client(session)
        client.session_info = api.SessionInfo(token="velho")
        data = await client.async_get_data()
        self.assertEqual(session.methods, ["GET medidores/", "POST login/", "GET medidores/"])
        self.assertIn("tensaosaida_0", data.meters)

    async def test_forbidden_is_auth_error(self) -> None:
        session = FakeSession(FakeResponse(LOGIN_OK), FakeResponse('{"responseStatus":"S017"}'))
        with self.assertRaises(api.PowerViewAuthError):
            await make_client(session).async_get_data()

    async def test_unknown_status_and_http_errors(self) -> None:
        session = FakeSession(FakeResponse(LOGIN_OK), FakeResponse('{"responseStatus":"S255"}'))
        with self.assertRaises(api.PowerViewResponseError) as caught:
            await make_client(session).async_get_data()
        self.assertEqual(caught.exception.status, "S255")

        session = FakeSession(FakeResponse(b"oops", status=500))
        with self.assertRaises(api.PowerViewResponseError):
            await make_client(session).async_get_data()

        session = FakeSession(FakeResponse(b"<html>nao e json</html>"))
        with self.assertRaises(api.PowerViewResponseError):
            await make_client(session).async_get_data()

    async def test_connection_errors_never_leak_url_or_password(self) -> None:
        errors = [
            make_error(aiohttp.ClientConnectionError),
            make_error(aiohttp.ClientConnectorError),
            TimeoutError(),
            OSError("https://192.0.2.10/sms/mobile/login/?password=" + PASSWORD),
        ]
        for error in errors:
            with self.subTest(error=type(error).__name__):
                session = FakeSession(error)
                with self.assertRaises(api.PowerViewConnectionError) as caught:
                    await make_client(session).async_get_data()
                text = str(caught.exception)
                self.assertNotIn(PASSWORD, text)
                self.assertNotIn("password", text)
                self.assertNotIn("192.0.2.10", text)
                self.assertIsNone(caught.exception.__cause__)
                self.assertTrue(caught.exception.__suppress_context__)

    async def test_certificate_problems(self) -> None:
        for error_class in (
            aiohttp.ServerFingerprintMismatch,
            aiohttp.ClientConnectorCertificateError,
        ):
            with self.subTest(error=error_class.__name__):
                session = FakeSession(make_error(error_class))
                with self.assertRaises(api.PowerViewCertificateError):
                    await make_client(session, fingerprint=FINGERPRINT).async_get_data()

    async def test_no_error_message_contains_the_password(self) -> None:
        scripts = [
            [FakeResponse(REAL_S002_LOGIN)],
            [FakeResponse(b"", status=403)],
            [FakeResponse(b"x", status=502)],
            [FakeResponse(LOGIN_OK), FakeResponse(REAL_S003)],
        ]
        for script in scripts:
            session = FakeSession(*script)
            with self.assertRaises(api.PowerViewError) as caught:
                await make_client(session).async_get_data()
            self.assertNotIn(PASSWORD, str(caught.exception))
            self.assertNotIn("192.0.2.10", str(caught.exception))


class CommandTest(unittest.IsolatedAsyncioTestCase):
    OK = b'{\n"responseStatus":"S001"\n}'

    async def test_command_is_one_post_without_trailing_slash(self) -> None:
        session = FakeSession(FakeResponse(LOGIN_OK), FakeResponse(self.OK))
        client = make_client(session)
        await client.async_send_command(api.COMMAND_BEEP)
        self.assertEqual(session.methods, ["POST login/", "POST disparo"])
        _method, url, kwargs = session.calls[1]
        self.assertTrue(url.endswith("/sms/mobile/disparo"))
        self.assertEqual(kwargs["params"], {"tipoEvento": "5"})
        self.assertEqual(kwargs["headers"], {"token": "tok-1"})

    async def test_shutdown_and_unknown_commands_are_refused_before_any_request(self) -> None:
        session = FakeSession()
        client = make_client(session)
        for event in ("6", "7", "8", "2", "0", "", "9", 5):
            with self.subTest(event=event), self.assertRaises(ValueError):
                await client.async_send_command(event)
        self.assertEqual(session.calls, [])

    async def test_expired_session_relogs_once_and_resends(self) -> None:
        session = FakeSession(
            FakeResponse(LOGIN_OK),
            FakeResponse(METERS_FIRMWARE),
            FakeResponse(REAL_S003),
            FakeResponse(LOGIN_OK_2),
            FakeResponse(self.OK),
        )
        client = make_client(session)
        await client.async_get_data()
        await client.async_send_command(api.COMMAND_CANCEL_TEST)
        self.assertEqual(
            session.methods,
            ["POST login/", "GET medidores/", "POST disparo", "POST login/", "POST disparo"],
        )
        self.assertEqual(session.calls[4][2]["headers"], {"token": "tok-2"})

    async def test_token_expired_after_24h_relogs_once_and_resends(self) -> None:
        session = FakeSession(
            FakeResponse(REAL_S010), FakeResponse(LOGIN_OK_2), FakeResponse(self.OK)
        )
        client = make_client(session)
        client.session_info = api.SessionInfo(token="velho")
        await client.async_send_command(api.COMMAND_BEEP)
        self.assertEqual(session.methods, ["POST disparo", "POST login/", "POST disparo"])
        self.assertEqual(session.calls[2][2]["headers"], {"token": "tok-2"})

    async def test_connection_error_is_never_retried(self) -> None:
        for error in (make_error(aiohttp.ClientConnectorError), TimeoutError()):
            with self.subTest(error=type(error).__name__):
                session = FakeSession(FakeResponse(LOGIN_OK), error)
                client = make_client(session)
                with self.assertRaises(api.PowerViewConnectionError):
                    await client.async_send_command(api.COMMAND_TEST_10_SECONDS)
                self.assertEqual(session.methods, ["POST login/", "POST disparo"])

    async def test_forbidden_is_a_command_error_not_an_auth_error(self) -> None:
        session = FakeSession(FakeResponse(LOGIN_OK), FakeResponse(b'{"responseStatus":"S017"}'))
        client = make_client(session)
        with self.assertRaises(api.PowerViewCommandError) as raised:
            await client.async_send_command(api.COMMAND_BEEP)
        self.assertEqual(raised.exception.status, "S017")
        self.assertNotIsInstance(raised.exception, api.PowerViewAuthError)
        self.assertIsNotNone(client.session_info)

    async def test_refused_or_statusless_reply_is_an_error_and_single_request(self) -> None:
        for body in (b'{"responseStatus":"S005"}', b'{"responseStatus":"S006"}', b"{}"):
            with self.subTest(body=body):
                session = FakeSession(FakeResponse(LOGIN_OK), FakeResponse(body))
                client = make_client(session)
                with self.assertRaises(api.PowerViewCommandError):
                    await client.async_send_command(api.COMMAND_TEST_10_SECONDS)
                self.assertEqual(len(session.calls), 2)

    async def test_refused_login_sends_no_command(self) -> None:
        session = FakeSession(FakeResponse(REAL_S002_LOGIN))
        client = make_client(session)
        with self.assertRaises(api.PowerViewAuthError):
            await client.async_send_command(api.COMMAND_BEEP)
        self.assertEqual(session.methods, ["POST login/"])


class TlsProbeTest(unittest.IsolatedAsyncioTestCase):
    async def test_verified_ok(self) -> None:
        session = FakeSession(FakeResponse(REAL_S003))
        self.assertTrue(await api.async_check_verified_tls(session, BASE))
        method, url, kwargs = session.calls[0]
        self.assertEqual((method, url), ("GET", "https://192.0.2.10/sms/mobile/medidores/"))
        self.assertIs(kwargs["ssl"], True)
        self.assertNotIn("headers", kwargs)

    async def test_tls_failure_means_pinning(self) -> None:
        for error_class in (
            aiohttp.ClientConnectorCertificateError,
            aiohttp.ClientConnectorSSLError,
        ):
            with self.subTest(error=error_class.__name__):
                session = FakeSession(make_error(error_class))
                self.assertFalse(await api.async_check_verified_tls(session, BASE))

    async def test_unreachable(self) -> None:
        for error in (make_error(aiohttp.ClientConnectorError), TimeoutError()):
            session = FakeSession(error)
            with self.assertRaises(api.PowerViewConnectionError):
                await api.async_check_verified_tls(session, BASE)


if __name__ == "__main__":
    unittest.main()
