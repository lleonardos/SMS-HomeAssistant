"""Nobreak falso: fala a API /sms/mobile/ por HTTPS com certificado próprio."""

from __future__ import annotations

import datetime
import json
import ssl
import tempfile

from aiohttp import web
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

SERIAL = "000000000001"
DEPLOY_ID = "00000000-0000-4000-8000-000000000000"


def make_ssl_context() -> ssl.SSLContext:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "d:ups_wifi:000000000000")])
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Mock Root CA")]))
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=30))
        .sign(key, hashes.SHA256())
    )
    with tempfile.NamedTemporaryFile(suffix=".pem", delete=False) as handle:
        handle.write(cert.public_bytes(serialization.Encoding.PEM))
        handle.write(
            key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.TraditionalOpenSSL,
                serialization.NoEncryption(),
            )
        )
        path = handle.name
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(path)
    return context


class MockUps:
    def __init__(self, username: str, password: str, port: int = 8443) -> None:
        self.username = username
        self.password = password
        self.port = port
        self.token_counter = 0
        self.token: str | None = None
        # Tokens vencidos: o equipamento real responde S010 para eles, não S003.
        self.expired_tokens: set[str] = set()
        # Código devolvido em toda leitura, mesmo com token bom (None = normal).
        self.refuse_reads: str | None = None
        self.logins: list[dict] = []
        self.meter_calls = 0
        self.other_calls: list[str] = []
        self.last_deploy_header: str | None = None
        self.command_attempts: list[tuple[dict, str]] = []
        self.forbid_commands = False
        self.bypass = False
        self.output_off = False
        self.serial = SERIAL
        self.extra_meter = False
        self.drop_battery = False
        self._runner: web.AppRunner | None = None

    def meters_body(self) -> bytes:
        """Mesmo formato que um SMS Premium 1800 devolveu (fases como objeto, estados booleanos)."""

        def meter(nome: str, valor: str, unidade: str, minimo: str = "", maximo: str = "") -> dict:
            return {
                "nome": nome,
                "fases": {"valor": valor, "max": maximo, "min": minimo},
                "tipo": "m",
                "unidade": unidade,
            }

        meters = [
            meter("Tensao de Entrada", "123.4", "VAC", "117.6", "123.7"),
            meter("Tensao de Saida", "0.0" if self.output_off else "120.1", "VAC", "0.0", "120.4"),
            meter("Potencia de Saida", "23.0", "%", "0.0", "31.0"),
            meter("Temperatura", "40.0", "°C", "25.4", "40.1"),
            meter("Frequencia de Saida", "59.9", "Hz", "59.8", "60.0"),
            meter("Tipo", "UPS Line Interative", ""),
        ]
        if not self.drop_battery:
            meters.append(meter("Nivel da Bateria", "100.0", "%", "99.0", "100.0"))
        if self.extra_meter:
            meters.append(meter("Corrente de Saida", "1.2", "A", "0.0", "1.5"))
        states = {
            "Nobreak": False,
            "Carga da Bateria": True,
            "Rede Eletrica": True,
            "Teste": False,
            "Alerta 24h": False,
            "Boost": False,
            "ByPass": self.bypass,
            "Potencia Elevada": False,
            "UPS_Wifi": True,
            "LED_RGB": False,
            # Dois que o equipamento real não mandou: um liga/desliga e um texto desconhecidos.
            "Beep": True,
            "Modo": "Rede",
        }
        body = {
            "responseStatus": "S001",
            "tipoUPS": "m",
            "medidores": meters,
            "estados": [{"nome": nome, "valor": valor} for nome, valor in states.items()],
            "deployId": DEPLOY_ID,
            "deployName": "Nobreak",
            "alerta24hState": "0",
        }
        return json.dumps(body, ensure_ascii=False).encode("utf-8")

    async def _login(self, request: web.Request) -> web.Response:
        query = dict(request.query)
        self.logins.append(query)
        if query.get("username") != self.username or query.get("password") != self.password:
            return web.Response(
                body=b'{\n"responseStatus":"S002","token":"null","usuario":"null"\n}',
                content_type="application/json",
            )
        self.token_counter += 1
        self.token = f"token-secreto-{self.token_counter:04d}"
        body = {
            "responseStatus": "S001",
            "token": self.token,
            "refreshToken": "refresh-secreto-0001",
            "deployId": DEPLOY_ID,
            "deployName": "Nobreak",
            "perfil": "Administrador",
            "serie": self.serial,
            "usuario": self.username,
            "code": "null",
            "features": {"deviceType": "2", "ledRGB": "false"},
        }
        return web.Response(body=json.dumps(body).encode(), content_type="application/json")

    def expire_token(self) -> None:
        """Vence o token atual, como acontece 24 horas depois do login."""
        if self.token is not None:
            self.expired_tokens.add(self.token)
            self.token = None

    def _session_status(self, request: web.Request) -> str | None:
        """Código de recusa para o token do pedido, ou None se ele vale."""
        token = request.headers.get("token")
        if token in self.expired_tokens:
            return "S010"
        if self.token is None or token != self.token:
            return "S003"
        return None

    async def _meters(self, request: web.Request) -> web.Response:
        self.meter_calls += 1
        self.last_deploy_header = request.headers.get("deployid")
        status = self._session_status(request) or self.refuse_reads
        if status is not None:
            return web.Response(
                body=f'{{\n"responseStatus":"{status}"\n}}'.encode(),
                content_type="application/json",
            )
        return web.Response(body=self.meters_body(), content_type="application/json")

    async def _command(self, request: web.Request) -> web.Response:
        status = self._session_status(request)
        if status is None:
            status = "S017" if self.forbid_commands else "S001"
        self.command_attempts.append((dict(request.query), status))
        return web.Response(
            body=f'{{\n"responseStatus":"{status}"\n}}'.encode(), content_type="application/json"
        )

    @property
    def commands(self) -> list[dict]:
        """Comandos que o nobreak aceitou."""
        return [query for query, status in self.command_attempts if status == "S001"]

    async def _other(self, request: web.Request) -> web.Response:
        self.other_calls.append(f"{request.method} {request.path}")
        return web.Response(status=404)

    async def start(self) -> None:
        app = web.Application()
        app.router.add_post("/sms/mobile/login/", self._login)
        app.router.add_get("/sms/mobile/medidores/", self._meters)
        # Sem barra no fim, como no equipamento: "disparo/" cai no 404.
        app.router.add_post("/sms/mobile/disparo", self._command)
        app.router.add_route("*", "/{tail:.*}", self._other)
        self._runner = web.AppRunner(app, access_log=None)
        await self._runner.setup()
        await web.TCPSite(
            self._runner, "127.0.0.1", self.port, ssl_context=make_ssl_context()
        ).start()

    async def stop(self) -> None:
        if self._runner:
            await self._runner.cleanup()
            self._runner = None
