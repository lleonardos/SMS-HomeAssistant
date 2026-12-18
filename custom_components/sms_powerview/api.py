"""Cliente da API local "PowerView Mobile" dos nobreaks SMS (Legrand).

Este módulo não depende do Home Assistant. Ele só faz duas chamadas ao
equipamento: ``POST login/`` e ``GET medidores/``. Nenhum comando (teste de
bateria, desligamento, LED) é enviado daqui.

O que foi observado num módulo "UPS Wi-Fi" real:

* a base fica em ``https://HOST/sms/mobile/`` e a barra final é obrigatória;
* erros chegam com HTTP 200 e um ``responseStatus`` (S002 = credenciais
  recusadas, S003 = token inválido);
* o token vale 24 horas a partir do login; depois disso ``medidores/``
  responde S010 até um novo login;
* valores nulos vêm como o texto ``"null"``;
* ``DELETE login/`` responde 405, então não existe logout;
* o certificado TLS é emitido por uma CA própria do fabricante e não traz o
  endereço do equipamento, por isso a validação comum sempre falha e a
  integração fixa a impressão digital do certificado.

A senha viaja na query string do login. Por isso nenhuma mensagem de erro ou
de log deste módulo inclui a URL da requisição.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import hashlib
import json
import re
import ssl
import time
from typing import Any
import unicodedata
from urllib.parse import urlsplit

import aiohttp

API_PATH = "sms/mobile/"
ROUTE_LOGIN = "login/"
ROUTE_METERS = "medidores/"
# Sem barra no fim: é assim que o aplicativo chama e o equipamento responde.
ROUTE_COMMAND = "disparo"

# Valores de ``tipoEvento`` (enum Disparos do aplicativo). Só entram aqui os
# comandos que não cortam a energia da saída; os de desligamento (6, 7 e 8)
# ficam de fora de propósito.
COMMAND_TEST_10_SECONDS = "1"
COMMAND_TEST_UNTIL_LOW_BATTERY = "3"
COMMAND_CANCEL_TEST = "4"
COMMAND_BEEP = "5"
ALLOWED_COMMANDS = frozenset(
    {COMMAND_TEST_10_SECONDS, COMMAND_TEST_UNTIL_LOW_BATTERY, COMMAND_CANCEL_TEST, COMMAND_BEEP}
)
OS_DEVICE = "android"
REQUEST_TIMEOUT = 15
PROBE_TIMEOUT = 10
# Intervalo mínimo entre logins feitos por causa de uma resposta desconhecida.
RELOGIN_MIN_INTERVAL = 600

STATUS_OK = "S001"
STATUS_INVALID_AUTH = "S002"
STATUS_INVALID_TOKEN = "S003"
# Não está na tabela do painel web. Foi o que um SMS Premium 1800 passou a
# responder em ``medidores/`` exatas 24 horas depois de cada login.
STATUS_EXPIRED_TOKEN = "S010"
STATUS_NOT_AUTHENTICATED = "S016"
STATUS_FORBIDDEN = "S017"
# Respostas que pedem um novo login.
SESSION_REJECTED_STATUSES = frozenset(
    {STATUS_INVALID_TOKEN, STATUS_EXPIRED_TOKEN, STATUS_NOT_AUTHENTICATED}
)

# Mesmos códigos usados pelo painel web do módulo.
STATUS_MESSAGES = {
    "S001": "sucesso",
    "S002": "usuário ou senha inválidos",
    "S003": "token de acesso inválido",
    "S005": "comando inválido",
    "S010": "token de acesso expirado",
    "S016": "usuário não está autenticado",
    "S017": "usuário não tem permissão",
    "S048": "não foi possível decifrar os dados",
    "S255": "erro desconhecido",
}

_NULL_TEXTS = frozenset({"", "null", "none"})
_NUMBER = re.compile(r"^[+-]?\d+(?:[.,]\d+)?$")
_UNITS = {
    "vac": "V",
    "vca": "V",
    "vdc": "V",
    "vcc": "V",
    "v": "V",
    "a": "A",
    "hz": "Hz",
    "%": "%",
    "°c": "°C",
    "ºc": "°C",
    "c": "°C",
    "w": "W",
    "va": "VA",
    "min": "min",
}


class PowerViewError(Exception):
    """Erro base da API PowerView."""


class InvalidUrl(PowerViewError):
    """O endereço informado não serve como base HTTPS."""


class PowerViewConnectionError(PowerViewError):
    """Não foi possível falar com o equipamento."""


class PowerViewCertificateError(PowerViewConnectionError):
    """O certificado TLS foi recusado (validação ou impressão digital)."""


class PowerViewAuthError(PowerViewError):
    """O equipamento recusou as credenciais."""


class PowerViewResponseError(PowerViewError):
    """O equipamento respondeu algo que não era esperado."""

    def __init__(self, message: str, status: str | None = None) -> None:
        """Guarda o ``responseStatus`` quando existir."""
        super().__init__(message)
        self.status = status


class PowerViewCommandError(PowerViewError):
    """O equipamento respondeu, mas não aceitou o comando."""

    def __init__(self, message: str, status: str | None = None) -> None:
        super().__init__(message)
        self.status = status


class _SessionRejected(Exception):
    """A sessão atual não vale mais; cabe um novo login."""


@dataclass(frozen=True, slots=True)
class Meter:
    """Uma leitura: um medidor em uma fase."""

    key: str
    name: str
    phase_index: int
    phase_count: int
    phase_name: str | None
    value: Any
    unit: str | None
    raw_unit: str | None
    kind: str | None
    minimum: Any = None
    maximum: Any = None


@dataclass(frozen=True, slots=True)
class State:
    """Um estado informado pelo equipamento, com o valor original."""

    key: str
    name: str
    value: Any


@dataclass(frozen=True, slots=True)
class PowerViewData:
    """Resultado de uma leitura de ``medidores/``."""

    meters: dict[str, Meter]
    states: dict[str, State]
    ups_type: str | None
    raw: dict[str, Any]


@dataclass(slots=True)
class SessionInfo:
    """O que o login devolve."""

    token: str
    refresh_token: str | None = None
    deploy_id: str | None = None
    deploy_name: str | None = None
    profile: str | None = None
    serial: str | None = None
    user: str | None = None
    features: dict[str, Any] = field(default_factory=dict)


def clean(value: Any) -> Any:
    """Troca o ``"null"`` textual do firmware (e textos vazios) por None."""
    if isinstance(value, str):
        text = value.strip()
        return None if text.lower() in _NULL_TEXTS else text
    return value


def unpack(value: Any) -> Any:
    """Abre um JSON que veio serializado dentro de um texto."""
    if isinstance(value, str):
        text = value.strip()
        if text[:1] in ("{", "["):
            try:
                return json.loads(text, strict=False)
            except ValueError:
                return value
    return value


def payload(reply: Any) -> Any:
    """Tira o envelope ``content`` usado pelo formato antigo."""
    if isinstance(reply, dict) and "content" in reply:
        return unpack(reply["content"])
    return reply


def response_status(reply: Any, body: Any) -> str | None:
    """Procura o ``responseStatus`` no corpo e depois no envelope."""
    for source in (body, reply):
        if isinstance(source, dict):
            status = clean(source.get("responseStatus"))
            if status is not None:
                return str(status)
    return None


def describe_status(status: str | None) -> str:
    """Texto curto para um ``responseStatus``."""
    if status is None:
        return "sem código de status"
    return f"{status} ({STATUS_MESSAGES.get(status, 'código desconhecido')})"


def decode_body(raw: bytes) -> str:
    """Decodifica como UTF-8 e, se não der, como Latin-1."""
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("latin-1")


def parse_value(value: Any) -> Any:
    """Converte textos numéricos ("127.5", "127,5", "60") em números."""
    value = clean(value)
    if isinstance(value, str) and _NUMBER.match(value):
        text = value.replace(",", ".")
        return float(text) if "." in text else int(text)
    return value


def normalize_unit(unit: Any) -> str | None:
    """Leva a unidade do equipamento para a escrita do Home Assistant."""
    unit = clean(unit)
    if unit is None:
        return None
    text = str(unit)
    if text == "0":
        return None
    return _UNITS.get(text.lower(), text)


def slugify(text: str) -> str:
    """Gera um identificador estável (sem acentos) a partir de um nome."""
    plain = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^a-z0-9]+", "_", plain.lower()).strip("_")
    return slug or hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def _free_key(used: dict[str, Any], key: str) -> str:
    """Evita colisão quando dois nomes geram o mesmo identificador."""
    candidate = key
    suffix = 2
    while candidate in used:
        candidate = f"{key}_{suffix}"
        suffix += 1
    return candidate


def parse_data(body: Any) -> PowerViewData:
    """Interpreta a resposta de ``medidores/``."""
    if not isinstance(body, dict):
        raise PowerViewResponseError("Resposta de medidores em formato inesperado")
    raw_meters = unpack(body.get("medidores"))
    if not isinstance(raw_meters, list):
        raise PowerViewResponseError("Resposta sem a lista de medidores")

    meters: dict[str, Meter] = {}
    for raw_meter in raw_meters:
        if not isinstance(raw_meter, dict):
            continue
        name = clean(raw_meter.get("nome"))
        if name is None:
            continue
        name = str(name)
        phases = unpack(raw_meter.get("fases"))
        if isinstance(phases, dict):
            phases = [phases]
        if not isinstance(phases, list):
            if "valor" not in raw_meter:
                continue
            phases = [{"valor": raw_meter["valor"]}]
        raw_unit = clean(raw_meter.get("unidade"))
        kind = clean(raw_meter.get("tipo"))
        for index, phase in enumerate(phases):
            if isinstance(phase, dict):
                value = parse_value(phase.get("valor"))
                phase_name = clean(phase.get("nome"))
                minimum = parse_value(phase.get("min"))
                maximum = parse_value(phase.get("max"))
            else:
                value = parse_value(phase)
                phase_name = minimum = maximum = None
            key = _free_key(meters, f"{slugify(name)}_{index}")
            meters[key] = Meter(
                key=key,
                name=name,
                phase_index=index,
                phase_count=len(phases),
                phase_name=None if phase_name is None else str(phase_name),
                value=value,
                unit=normalize_unit(raw_unit),
                raw_unit=None if raw_unit is None else str(raw_unit),
                kind=None if kind is None else str(kind),
                minimum=minimum,
                maximum=maximum,
            )

    states: dict[str, State] = {}
    raw_states = unpack(body.get("estados"))
    if isinstance(raw_states, list):
        for raw_state in raw_states:
            if not isinstance(raw_state, dict):
                continue
            name = clean(raw_state.get("nome"))
            if name is None:
                continue
            key = _free_key(states, slugify(str(name)))
            states[key] = State(key=key, name=str(name), value=clean(raw_state.get("valor")))

    ups_type = clean(body.get("tipoUPS"))
    return PowerViewData(
        meters=meters,
        states=states,
        ups_type=None if ups_type is None else str(ups_type),
        raw=body,
    )


def normalize_base_url(value: str) -> str:
    """Aceita "192.168.1.50", "host:8443" ou uma URL https e devolve a base.

    O resultado sempre termina em "/" e nunca inclui ``sms/mobile``, usuário,
    senha, query ou fragmento.
    """
    text = (value or "").strip()
    if not text:
        raise InvalidUrl("Endereço vazio")
    if "://" not in text:
        text = f"https://{text}"
    try:
        parts = urlsplit(text)
        host = parts.hostname
        port = parts.port
    except ValueError:
        raise InvalidUrl("Endereço inválido") from None
    if parts.scheme.lower() != "https" or not host:
        raise InvalidUrl("Use um endereço HTTPS")
    path = parts.path.rstrip("/")
    if path.lower().endswith("/sms/mobile"):
        path = path[: -len("/sms/mobile")]
    netloc = f"[{host}]" if ":" in host else host
    if port not in (None, 443):
        netloc = f"{netloc}:{port}"
    return f"https://{netloc}{path}/"


def host_and_port(base_url: str) -> tuple[str, int]:
    """Extrai host e porta de uma base já normalizada."""
    parts = urlsplit(base_url)
    if not parts.hostname:
        raise InvalidUrl("Endereço inválido")
    return parts.hostname, parts.port or 443


def default_device_id(seed: str) -> str:
    """Identificador estável do Home Assistant perante o equipamento.

    O aplicativo manda o identificador do celular em ``iddevice``. Derivar o
    valor de algo fixo evita registrar um cliente novo a cada configuração.
    """
    return hashlib.sha256(f"home-assistant:{seed}".encode()).hexdigest()[:16]


def create_no_verify_context() -> ssl.SSLContext:
    """Contexto TLS sem validação, usado só para ler o certificado.

    Chame fora do loop de eventos (no Home Assistant, num executor).
    """
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    return context


async def async_fetch_certificate_fingerprint(
    base_url: str, no_verify_context: ssl.SSLContext, timeout: float = PROBE_TIMEOUT
) -> str:
    """Devolve o SHA-256 (hexadecimal) do certificado que o equipamento apresenta."""
    host, port = host_and_port(base_url)
    try:
        async with asyncio.timeout(timeout):
            _reader, writer = await asyncio.open_connection(host, port, ssl=no_verify_context)
    except (OSError, TimeoutError) as err:
        raise PowerViewConnectionError(
            f"Não foi possível abrir a conexão TLS ({type(err).__name__})"
        ) from None
    try:
        ssl_object = writer.get_extra_info("ssl_object")
        certificate = ssl_object.getpeercert(binary_form=True) if ssl_object else None
    finally:
        writer.close()
        try:
            async with asyncio.timeout(5):
                await writer.wait_closed()
        except (OSError, TimeoutError):
            pass
    if not certificate:
        raise PowerViewCertificateError("O equipamento não apresentou um certificado")
    return hashlib.sha256(certificate).hexdigest()


async def async_check_verified_tls(
    session: aiohttp.ClientSession, base_url: str, timeout: float = PROBE_TIMEOUT
) -> bool:
    """Diz se o certificado passa na validação comum.

    Faz um ``GET medidores/`` sem token (o equipamento responde S003). Devolve
    False quando só o TLS falhou, que é o caso do módulo Wi-Fi.
    """
    url = f"{base_url}{API_PATH}{ROUTE_METERS}"
    try:
        async with session.get(
            url,
            ssl=True,
            timeout=aiohttp.ClientTimeout(total=timeout),
            allow_redirects=False,
        ) as response:
            await response.read()
    except aiohttp.ClientSSLError:
        return False
    except (aiohttp.ClientError, TimeoutError, OSError) as err:
        raise PowerViewConnectionError(
            f"Sem resposta do equipamento ({type(err).__name__})"
        ) from None
    return True


class PowerViewClient:
    """Sessão com um equipamento que fala a API do PowerView Mobile."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        base_url: str,
        username: str,
        password: str,
        device_id: str,
        *,
        code: str | None = None,
        fingerprint: str | None = None,
        timeout: float = REQUEST_TIMEOUT,
    ) -> None:
        """Prepara o cliente; nada é enviado até a primeira leitura.

        ``fingerprint`` é o SHA-256 hexadecimal do certificado esperado. Sem
        ele vale a validação TLS comum.
        """
        self._session = session
        self._base_url = base_url
        self._username = username
        self._password = password
        self._device_id = device_id
        self._code = code or None
        self._ssl: Any = aiohttp.Fingerprint(bytes.fromhex(fingerprint)) if fingerprint else True
        self._timeout = aiohttp.ClientTimeout(total=timeout)
        self._lock = asyncio.Lock()
        self._last_login: float | None = None
        self.session_info: SessionInfo | None = None

    async def _request(
        self,
        method: str,
        route: str,
        *,
        params: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
    ) -> Any:
        """Faz uma chamada e devolve o JSON; as mensagens nunca citam a URL."""
        url = f"{self._base_url}{API_PATH}{route}"
        try:
            async with self._session.request(
                method,
                url,
                params=params,
                headers=headers,
                ssl=self._ssl,
                timeout=self._timeout,
                allow_redirects=False,
            ) as response:
                http_status = response.status
                raw = await response.read()
        except aiohttp.ServerFingerprintMismatch:
            raise PowerViewCertificateError(
                "O certificado do equipamento não é o mesmo da configuração"
            ) from None
        except aiohttp.ClientConnectorCertificateError:
            raise PowerViewCertificateError(
                "O certificado do equipamento não passou na validação"
            ) from None
        except (aiohttp.ClientError, TimeoutError, OSError) as err:
            raise PowerViewConnectionError(
                f"Sem resposta do equipamento em {route} ({type(err).__name__})"
            ) from None
        if http_status in (401, 403):
            raise _SessionRejected
        if http_status != 200:
            raise PowerViewResponseError(f"HTTP {http_status} em {route}")
        try:
            return json.loads(decode_body(raw), strict=False)
        except ValueError:
            raise PowerViewResponseError(f"A resposta de {route} não é JSON") from None

    async def async_login(self) -> SessionInfo:
        """Faz um login (um único pedido) e guarda o token."""
        params = {
            "username": self._username,
            "password": self._password,
            "iddevice": self._device_id,
            "sodevice": OS_DEVICE,
        }
        if self._code:
            params["code"] = self._code
        try:
            reply = await self._request("POST", ROUTE_LOGIN, params=params)
        except _SessionRejected:
            raise PowerViewAuthError("O equipamento recusou o login (HTTP 401/403)") from None
        body = payload(reply)
        if not isinstance(body, dict):
            raise PowerViewResponseError("Resposta de login em formato inesperado")
        status = response_status(reply, body)
        if status == STATUS_INVALID_AUTH:
            raise PowerViewAuthError(f"Login recusado: {describe_status(status)}")
        if status not in (None, STATUS_OK):
            raise PowerViewResponseError(f"Login recusado: {describe_status(status)}", status)
        token = clean(body.get("token"))
        if token is None:
            raise PowerViewAuthError(
                "Login sem token. Confira a conta, o ID do dispositivo e o modo de login."
            )
        deploy_id = clean(body.get("deployId"))
        if deploy_id is None and isinstance(reply, dict):
            deploy_id = clean(reply.get("deployId"))
        features = unpack(body.get("features"))
        self._last_login = time.monotonic()
        self.session_info = SessionInfo(
            token=str(token),
            refresh_token=_text(body.get("refreshToken")),
            deploy_id=None if deploy_id is None else str(deploy_id),
            deploy_name=_text(body.get("deployName")),
            profile=_text(body.get("perfil")),
            serial=_text(body.get("serie")),
            user=_text(body.get("usuario")),
            features=(
                {str(key): clean(value) for key, value in features.items()}
                if isinstance(features, dict)
                else {}
            ),
        )
        return self.session_info

    def _session_headers(self) -> dict[str, str]:
        """Cabeçalhos da sessão atual; sem sessão, pede um novo login."""
        info = self.session_info
        if info is None:
            raise _SessionRejected
        headers = {"token": info.token}
        if info.deploy_id:
            headers["deployid"] = info.deploy_id
        return headers

    async def _async_fetch_meters(self) -> dict[str, Any]:
        """Lê ``medidores/`` com a sessão atual."""
        reply = await self._request("GET", ROUTE_METERS, headers=self._session_headers())
        body = payload(reply)
        status = response_status(reply, body)
        if status in SESSION_REJECTED_STATUSES:
            raise _SessionRejected
        if status == STATUS_FORBIDDEN:
            raise PowerViewAuthError(f"Leitura recusada: {describe_status(status)}")
        if status not in (None, STATUS_OK):
            raise PowerViewResponseError(f"Leitura recusada: {describe_status(status)}", status)
        if not isinstance(body, dict) or "medidores" not in body:
            if status is None:
                # O formato antigo não manda status: sem medidores, sessão recusada.
                raise _SessionRejected
            raise PowerViewResponseError("Resposta sem a lista de medidores", status)
        return body

    def _login_is_recent(self) -> bool:
        """Diz se o último login foi há menos de ``RELOGIN_MIN_INTERVAL`` segundos."""
        return (
            self._last_login is not None
            and time.monotonic() - self._last_login < RELOGIN_MIN_INTERVAL
        )

    async def async_get_data(self) -> PowerViewData:
        """Devolve as leituras atuais, com no máximo um login por chamada.

        Uma sessão recusada (S003, S010 ou S016) é trocada por um novo login.
        Uma resposta desconhecida também, porque o equipamento usa códigos que
        não estão documentados e uma sessão vencida deixaria todas as leituras
        seguintes falhando. Nesse segundo caso o login só é refeito se o último
        não for recente, para um defeito de outra origem não virar um login a
        cada leitura.
        """
        async with self._lock:
            if self.session_info is not None:
                try:
                    return parse_data(await self._async_fetch_meters())
                except _SessionRejected:
                    self.session_info = None
                except PowerViewConnectionError:
                    # Não houve resposta: a sessão pode continuar valendo.
                    raise
                except (PowerViewResponseError, PowerViewAuthError):
                    if self._login_is_recent():
                        raise
                    self.session_info = None
            await self.async_login()
            try:
                return parse_data(await self._async_fetch_meters())
            except _SessionRejected:
                self.session_info = None
                raise PowerViewResponseError(
                    "O equipamento recusou a sessão logo depois do login",
                    STATUS_INVALID_TOKEN,
                ) from None

    async def async_send_command(self, event: str) -> None:
        """Envia um comando (``POST disparo``) e confere que foi aceito.

        O pedido só é repetido quando o equipamento recusa a sessão, caso em
        que o comando não foi executado. Depois de um erro de conexão nada é
        reenviado: o comando pode ter chegado.
        """
        if event not in ALLOWED_COMMANDS:
            raise ValueError(f"Comando não permitido: {event!r}")
        async with self._lock:
            fresh_login = self.session_info is None
            if fresh_login:
                await self.async_login()
            try:
                await self._async_post_command(event)
            except _SessionRejected:
                self.session_info = None
                if fresh_login:
                    raise PowerViewResponseError(
                        "O equipamento recusou a sessão logo depois do login",
                        STATUS_INVALID_TOKEN,
                    ) from None
                await self.async_login()
                try:
                    await self._async_post_command(event)
                except _SessionRejected:
                    self.session_info = None
                    raise PowerViewResponseError(
                        "O equipamento recusou a sessão logo depois do login",
                        STATUS_INVALID_TOKEN,
                    ) from None

    async def _async_post_command(self, event: str) -> None:
        """Um único ``POST disparo`` com a sessão atual."""
        reply = await self._request(
            "POST", ROUTE_COMMAND, params={"tipoEvento": event}, headers=self._session_headers()
        )
        status = response_status(reply, payload(reply))
        if status in SESSION_REJECTED_STATUSES:
            raise _SessionRejected
        if status == STATUS_FORBIDDEN:
            raise PowerViewCommandError(
                "Este usuário não tem permissão para enviar comandos "
                "(use uma conta de perfil Administrador)",
                status,
            )
        if status != STATUS_OK:
            raise PowerViewCommandError(
                f"O nobreak não aceitou o comando: {describe_status(status)}", status
            )


def _text(value: Any) -> str | None:
    """Campo opcional do login como texto, ou None."""
    value = clean(value)
    return None if value is None else str(value)
