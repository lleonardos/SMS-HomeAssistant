#!/usr/bin/env python3
"""Sonda da API local do SMS PowerView Mobile (só biblioteca padrão).

Serve para conferir, no seu nobreak, o que a integração do Home Assistant
supõe: o formato do login e o formato de ``medidores/``. Faz no máximo:

  1. ``GET  sms/mobile/medidores/`` sem token (confirma que a API existe);
  2. ``POST sms/mobile/login/`` uma única vez, com a senha digitada aqui;
  3. ``GET  sms/mobile/medidores/`` com o token recebido.

Nenhum comando é enviado ao nobreak. A senha é lida sem eco, nunca é impressa
e não vai para o arquivo; token, usuário e número de série são mascarados.

Uso:
    python tools/sonda_powerview.py 192.168.1.50
"""

from __future__ import annotations

import argparse
from datetime import datetime
import getpass
import hashlib
import http.client
import json
from pathlib import Path
import ssl
import sys
from typing import Any
from urllib.parse import urlencode, urlsplit

API_PATH = "/sms/mobile/"
# Sempre a pasta amostras/ do projeto (ignorada pelo git), de onde quer que rode.
DEFAULT_OUTPUT = Path(__file__).resolve().parents[1] / "amostras"
OS_DEVICE = "android"
NULLS = ("", "null", "none")
SENSITIVE_KEYS = frozenset(
    {
        "token",
        "refreshtoken",
        "usuario",
        "username",
        "user",
        "email",
        "serie",
        "serial",
        "deployid",
        "code",
        "password",
        "senha",
        "iddevice",
        "mac",
    }
)
STATUS = {
    "S001": "sucesso",
    "S002": "usuário ou senha inválidos",
    "S003": "token inválido ou sessão expirada",
    "S005": "comando inválido",
    "S016": "não autenticado",
    "S017": "sem permissão",
}


class ProbeError(Exception):
    """Falha que encerra a sonda com uma mensagem simples."""


def default_device_id(seed: str) -> str:
    """Mesma fórmula da integração (api.default_device_id)."""
    return hashlib.sha256(f"home-assistant:{seed}".encode()).hexdigest()[:16]


def split_address(value: str) -> tuple[str, int]:
    text = value.strip()
    if "://" not in text:
        text = f"https://{text}"
    parts = urlsplit(text)
    if parts.scheme.lower() != "https" or not parts.hostname:
        raise ProbeError("Informe o IP ou nome do nobreak (a conexão é sempre HTTPS).")
    return parts.hostname, parts.port or 443


def no_verify_context() -> ssl.SSLContext:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    return context


def passes_common_validation(host: str, port: int, timeout: float) -> bool:
    """Diz se o certificado passaria na validação comum (o do módulo Wi-Fi não passa)."""
    connection = http.client.HTTPSConnection(
        host, port, timeout=timeout, context=ssl.create_default_context()
    )
    try:
        connection.connect()
    except ssl.SSLError:
        return False
    except OSError as err:
        raise ProbeError(f"Sem conexão com o nobreak ({type(err).__name__}).") from None
    finally:
        connection.close()
    return True


class Device:
    """Conexões HTTPS presas ao certificado visto na primeira conexão."""

    def __init__(self, host: str, port: int, timeout: float) -> None:
        self.host = host
        self.port = port
        self.timeout = timeout
        self.fingerprint: str | None = None
        self._context = no_verify_context()

    def request(
        self,
        method: str,
        route: str,
        *,
        query: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
        body: bytes | None = None,
    ) -> dict[str, Any]:
        path = API_PATH + route + (f"?{urlencode(query)}" if query else "")
        send_headers = {
            "Accept": "application/json",
            "Connection": "close",
            "User-Agent": "sonda-powerview",
        }
        send_headers.update(headers or {})
        if method == "POST" and body is None:
            send_headers["Content-Length"] = "0"
        connection = http.client.HTTPSConnection(
            self.host, self.port, timeout=self.timeout, context=self._context
        )
        try:
            connection.connect()
            certificate = connection.sock.getpeercert(binary_form=True)
            if not certificate:
                raise ProbeError("O nobreak não apresentou um certificado.")
            seen = hashlib.sha256(certificate).hexdigest()
            if self.fingerprint is None:
                self.fingerprint = seen
            elif seen != self.fingerprint:
                raise ProbeError("O certificado mudou entre duas conexões. Sonda interrompida.")
            connection.request(method, path, body=body, headers=send_headers)
            response = connection.getresponse()
            raw = response.read()
            return {
                "http": response.status,
                "content_type": response.getheader("Content-Type"),
                "raw": raw,
            }
        except (OSError, http.client.HTTPException) as err:
            # Só o tipo do erro: a rota do login leva a senha na query.
            raise ProbeError(f"Falha em {method} {route} ({type(err).__name__}).") from None
        finally:
            connection.close()


def decode(raw: bytes) -> tuple[str, str]:
    try:
        return raw.decode("utf-8-sig"), "utf-8"
    except UnicodeDecodeError:
        return raw.decode("latin-1"), "latin-1"


def parse(reply: dict[str, Any]) -> dict[str, Any]:
    """Resumo de uma resposta: status HTTP, codificação e o JSON (ou o texto)."""
    text, encoding = decode(reply["raw"])
    summary: dict[str, Any] = {
        "http": reply["http"],
        "content_type": reply["content_type"],
        "codificacao": encoding,
        "tamanho": len(reply["raw"]),
    }
    try:
        summary["json"] = json.loads(text, strict=False)
    except ValueError:
        summary["texto"] = text[:4000]
    return summary


def unwrap(body: Any) -> Any:
    """Tira o envelope ``content`` e abre JSON guardado dentro de texto."""
    for _ in range(3):
        if isinstance(body, str):
            try:
                body = json.loads(body, strict=False)
            except ValueError:
                return body
        elif isinstance(body, dict) and "content" in body and "medidores" not in body:
            body = body["content"]
        else:
            break
    return body


def response_status(body: Any) -> str | None:
    if isinstance(body, dict):
        for source in (body, unwrap(body)):
            if isinstance(source, dict) and isinstance(source.get("responseStatus"), str):
                return source["responseStatus"]
    return None


def is_null(value: Any) -> bool:
    return value is None or (isinstance(value, str) and value.strip().lower() in NULLS)


def redact(value: Any, secrets: set[str]) -> Any:
    """Mascara chaves sensíveis e qualquer texto igual a um segredo conhecido."""
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            if str(key).lower() in SENSITIVE_KEYS and not isinstance(item, (dict, list)):
                result[key] = item if is_null(item) else f"<redigido: {len(str(item))} caracteres>"
            else:
                result[key] = redact(item, secrets)
        return result
    if isinstance(value, list):
        return [redact(item, secrets) for item in value]
    if isinstance(value, str):
        for secret in secrets:
            if secret and secret in value:
                value = value.replace(secret, "<redigido>")
    return value


def collect_secrets(body: Any, secrets: set[str]) -> None:
    """Guarda os valores das chaves sensíveis para mascará-los onde mais aparecerem."""
    if isinstance(body, dict):
        for key, item in body.items():
            if isinstance(item, (dict, list)):
                collect_secrets(item, secrets)
            elif str(key).lower() in SENSITIVE_KEYS and not is_null(item) and len(str(item)) >= 4:
                secrets.add(str(item))
    elif isinstance(body, list):
        for item in body:
            collect_secrets(item, secrets)


def describe(status: str | None) -> str:
    if status is None:
        return "sem responseStatus"
    return f"{status} ({STATUS.get(status, 'código não catalogado')})"


def login(device: Device, args: argparse.Namespace, password: str, device_id: str) -> dict:
    fields = {
        "username": args.usuario,
        "password": password,
        "iddevice": device_id,
        "sodevice": OS_DEVICE,
    }
    if args.code:
        fields["code"] = args.code
    if args.formato == "query":
        return device.request("POST", "login/", query=fields)
    if args.formato == "form":
        return device.request(
            "POST",
            "login/",
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            body=urlencode(fields).encode(),
        )
    return device.request(
        "POST",
        "login/",
        headers={"Content-Type": "application/json"},
        body=json.dumps(fields).encode(),
    )


def print_meters(body: Any) -> None:
    if not isinstance(body, dict):
        return
    meters = unwrap(body.get("medidores"))
    states = unwrap(body.get("estados"))
    if isinstance(meters, list):
        print(f"  medidores: {len(meters)}")
        for meter in meters:
            meter = unwrap(meter)
            if not isinstance(meter, dict):
                continue
            phases = unwrap(meter.get("fases"))
            values = []
            if isinstance(phases, dict):
                phases = [phases]
            for phase in phases if isinstance(phases, list) else []:
                phase = unwrap(phase)
                values.append(phase.get("valor") if isinstance(phase, dict) else phase)
            print(
                f"    - {meter.get('nome')!r} unidade={meter.get('unidade')!r} "
                f"tipo={meter.get('tipo')!r} valores={values!r}"
            )
    if isinstance(states, list):
        print(f"  estados: {len(states)}")
        for state in states:
            state = unwrap(state)
            if isinstance(state, dict):
                print(f"    - {state.get('nome')!r} = {state.get('valor')!r}")
    if "tipoUPS" in body:
        print(f"  tipoUPS: {body.get('tipoUPS')!r}")


def run(args: argparse.Namespace) -> int:
    host, port = split_address(args.endereco)
    device = Device(host, port, args.timeout)
    report: dict[str, Any] = {
        "sonda": 1,
        "quando": datetime.now().isoformat(timespec="seconds"),
        "formato_login": args.formato,
        "validacao_tls_comum": passes_common_validation(host, port, args.timeout),
    }
    secrets: set[str] = set()

    print("1/3  GET medidores/ sem token ...")
    anonymous = parse(device.request("GET", "medidores/"))
    report["sem_token"] = anonymous
    status = response_status(anonymous.get("json"))
    print(f"     HTTP {anonymous['http']}, {describe(status)}")
    if anonymous["http"] != 200 or status is None:
        print("     Este endereço não respondeu como a API do PowerView. Nada mais foi enviado.")
        save(report, secrets, args)
        return 2

    if not args.usuario:
        args.usuario = input("Usuário do painel do nobreak: ").strip()
    if not args.usuario:
        raise ProbeError("Usuário vazio.")
    password = getpass.getpass("Senha (não aparece na tela): ")
    if not password:
        raise ProbeError("Senha vazia.")
    secrets.update({password, args.usuario} if len(args.usuario) >= 4 else {password})
    device_id = args.iddevice or default_device_id(device.fingerprint or host)
    secrets.add(device_id)
    report["iddevice_padrao"] = not args.iddevice

    print(f"2/3  POST login/ (uma tentativa, formato {args.formato}) ...")
    reply = parse(login(device, args, password, device_id))
    body = unwrap(reply.get("json"))
    collect_secrets(body, secrets)
    report["login"] = reply
    status = response_status(reply.get("json"))
    token = body.get("token") if isinstance(body, dict) else None
    print(f"     HTTP {reply['http']}, {describe(status)}")
    if isinstance(body, dict):
        print(f"     campos: {', '.join(sorted(map(str, body)))}")
    if is_null(token):
        print("     Sem token: o login não foi aceito. A sonda parou aqui e NÃO tentou de novo.")
        print("     Confira usuário e senha no painel antes de repetir. Se estiverem certos,")
        print("     o formato do pedido pode ser outro: rode uma vez com --formato form.")
        save(report, secrets, args)
        return 3

    print("3/3  GET medidores/ com o token ...")
    headers = {"token": str(token)}
    deploy_id = body.get("deployId")
    if not is_null(deploy_id):
        headers["deployid"] = str(deploy_id)
    meters = parse(device.request("GET", "medidores/", headers=headers))
    report["medidores"] = meters
    content = unwrap(meters.get("json"))
    print(f"     HTTP {meters['http']}, {describe(response_status(meters.get('json')))}")
    print_meters(redact(content, secrets))
    save(report, secrets, args)
    return 0 if isinstance(content, dict) and "medidores" in content else 4


def save(report: dict[str, Any], secrets: set[str], args: argparse.Namespace) -> None:
    for section in ("sem_token", "login", "medidores"):
        if section in report:
            report[section] = {k: v for k, v in report[section].items() if k != "raw"}
    folder = Path(args.saida)
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"sonda-{datetime.now():%Y%m%d-%H%M%S}.json"
    text = json.dumps(redact(report, secrets), ensure_ascii=False, indent=2)
    for secret in sorted(secrets, key=len, reverse=True):
        if secret:
            text = text.replace(json.dumps(secret, ensure_ascii=False)[1:-1], "<redigido>")
    target.write_text(text + "\n", encoding="utf-8")
    print(f"Resultado (sem senha, token, usuário ou número de série) salvo em: {target}")


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    parser = argparse.ArgumentParser(description="Sonda da API local do SMS PowerView Mobile.")
    parser.add_argument("endereco", help="IP ou nome do nobreak, por exemplo 192.168.1.50")
    parser.add_argument("--usuario", help="usuário do painel (se omitido, a sonda pergunta)")
    parser.add_argument("--iddevice", help="ID do dispositivo (padrão: o mesmo da integração)")
    parser.add_argument("--code", help="código de login, se a conta exigir")
    parser.add_argument(
        "--formato",
        choices=("query", "form", "json"),
        default="query",
        help="como mandar o login (padrão: query, igual ao aplicativo)",
    )
    parser.add_argument(
        "--saida",
        default=str(DEFAULT_OUTPUT),
        help="pasta do resultado (padrão: amostras/ na raiz do projeto)",
    )
    parser.add_argument("--timeout", type=float, default=15.0, help="segundos por pedido")
    args = parser.parse_args()
    try:
        return run(args)
    except ProbeError as err:
        print(f"Erro: {err}", file=sys.stderr)
        return 1
    except EOFError:
        print("Erro: rode a sonda num terminal, para poder digitar a senha.", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nInterrompido.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
