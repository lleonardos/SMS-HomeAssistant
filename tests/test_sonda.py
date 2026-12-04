"""Testes da sonda: fluxo, parada no login recusado e mascaramento do arquivo."""

from __future__ import annotations

import argparse
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import tempfile
from typing import ClassVar
import unittest
from unittest import mock

_PATH = Path(__file__).resolve().parents[1] / "tools" / "sonda_powerview.py"
_SPEC = importlib.util.spec_from_file_location("sonda_powerview", _PATH)
sonda = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(sonda)

PASSWORD = r'se"nha\Secreta#1'
USERNAME = "usuario.ha"
TOKEN = "tok-0123456789abcdef"
SERIAL = "000000000001"
S003 = b'{\n"responseStatus":"S003"\n}'
LOGIN_OK = json.dumps(
    {
        "responseStatus": "S001",
        "token": TOKEN,
        "refreshToken": "refresh-abcdef",
        "deployId": "null",
        "deployName": f"Nobreak de {USERNAME}",
        "perfil": "1",
        "serie": SERIAL,
        "usuario": USERNAME,
        "code": "null",
        "features": {"deviceType": "2", "ledRGB": "null"},
    }
).encode()
LOGIN_REFUSED = b'{"responseStatus":"S002","token":"null","usuario":"null"}'
METERS = json.dumps(
    {
        "responseStatus": "S001",
        "tipoUPS": "1",
        "medidores": [
            {
                "nome": "Tensão de entrada",
                "unidade": "VAC",
                "tipo": "m",
                "fases": [{"valor": "127"}],
            }
        ],
        "estados": [{"nome": "Rede", "valor": "1"}, {"nome": "Série", "valor": SERIAL}],
    },
    ensure_ascii=False,
).encode("latin-1")


class FakeDevice:
    """Responde como o nobreak, sem rede, e registra os pedidos."""

    replies: ClassVar[list[bytes]] = []
    calls: ClassVar[list[tuple]] = []

    def __init__(self, host: str, port: int, timeout: float) -> None:
        self.fingerprint = "ab" * 32

    def request(self, method, route, *, query=None, headers=None, body=None):
        type(self).calls.append((method, route, query, headers, body))
        return {"http": 200, "content_type": "application/json", "raw": type(self).replies.pop(0)}


def run(replies: list[bytes], folder: str, formato: str = "query") -> tuple[int, str, list[tuple]]:
    FakeDevice.replies = list(replies)
    FakeDevice.calls = []
    args = argparse.Namespace(
        endereco="192.0.2.10",
        usuario=USERNAME,
        iddevice=None,
        code=None,
        formato=formato,
        saida=folder,
        timeout=5.0,
    )
    output = io.StringIO()
    with (
        mock.patch.object(sonda, "Device", FakeDevice),
        mock.patch.object(sonda, "passes_common_validation", return_value=False),
        mock.patch.object(sonda.getpass, "getpass", return_value=PASSWORD),
        contextlib.redirect_stdout(output),
    ):
        code = sonda.run(args)
    return code, output.getvalue(), FakeDevice.calls


def saved(folder: str) -> str:
    files = list(Path(folder).glob("sonda-*.json"))
    assert len(files) == 1, files
    return files[0].read_text(encoding="utf-8")


class SondaTest(unittest.TestCase):
    def test_full_run_saves_redacted_sample(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            code, output, calls = run([S003, LOGIN_OK, METERS], folder)
            text = saved(folder)
        self.assertEqual(code, 0)
        self.assertEqual(
            [(c[0], c[1]) for c in calls],
            [("GET", "medidores/"), ("POST", "login/"), ("GET", "medidores/")],
        )
        self.assertEqual(calls[1][2]["password"], PASSWORD)
        self.assertEqual(calls[1][2]["iddevice"], sonda.default_device_id("ab" * 32))
        self.assertEqual(calls[2][3], {"token": TOKEN})
        for secret in (
            PASSWORD,
            json.dumps(PASSWORD)[1:-1],
            USERNAME,
            TOKEN,
            SERIAL,
            "refresh-abcdef",
        ):
            self.assertNotIn(secret, text)
            self.assertNotIn(secret, output)
        report = json.loads(text)
        self.assertEqual(report["login"]["json"]["responseStatus"], "S001")
        self.assertEqual(report["login"]["json"]["deployId"], "null")
        self.assertEqual(report["login"]["json"]["features"], {"deviceType": "2", "ledRGB": "null"})
        self.assertEqual(report["medidores"]["codificacao"], "latin-1")
        self.assertEqual(report["medidores"]["json"]["medidores"][0]["nome"], "Tensão de entrada")
        self.assertIn("'Tensão de entrada' unidade='VAC'", output)

    def test_refused_login_stops_after_one_attempt(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            code, output, calls = run([S003, LOGIN_REFUSED], folder)
            text = saved(folder)
        self.assertEqual(code, 3)
        self.assertEqual([c[1] for c in calls], ["medidores/", "login/"])
        self.assertIn("S002", output)
        self.assertNotIn(PASSWORD, text)
        self.assertNotIn(USERNAME, text)

    def test_not_powerview_sends_no_login(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            code, _output, calls = run([b"<html>404</html>"], folder)
        self.assertEqual(code, 2)
        self.assertEqual(len(calls), 1)

    def test_form_and_json_send_no_query(self) -> None:
        for formato in ("form", "json"):
            with self.subTest(formato=formato), tempfile.TemporaryDirectory() as folder:
                code, _output, calls = run([S003, LOGIN_OK, METERS], folder, formato)
                self.assertEqual(code, 0)
                self.assertIsNone(calls[1][2])
                self.assertIn(b"password", calls[1][4])


if __name__ == "__main__":
    unittest.main()
