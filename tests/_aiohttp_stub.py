"""Substituto mínimo do aiohttp para rodar os testes sem instalar nada.

Só entra em cena quando o aiohttp de verdade não está instalado. Os testes
usam uma sessão falsa, então do aiohttp só são necessários os nomes das
exceções, o ``ClientTimeout`` e o ``Fingerprint``.
"""

from __future__ import annotations

import ssl


class ClientError(Exception):
    """Base das exceções do cliente."""


class ClientConnectionError(ClientError):
    """Falha de conexão."""


class ClientOSError(ClientConnectionError, OSError):
    """Erro do sistema operacional."""


class ClientConnectorError(ClientOSError):
    """Não foi possível conectar."""


class ClientSSLError(ClientConnectorError):
    """Base dos erros de TLS."""


class ClientConnectorSSLError(ClientSSLError, ssl.SSLError):
    """Falha no handshake TLS."""


class ClientConnectorCertificateError(ClientSSLError, ssl.CertificateError):
    """Certificado recusado."""


class ServerConnectionError(ClientConnectionError):
    """Erro vindo do servidor."""


class ServerFingerprintMismatch(ServerConnectionError):
    """A impressão digital do certificado não confere."""


class ClientTimeout:
    """Guarda o tempo limite total."""

    def __init__(self, total: float | None = None) -> None:
        self.total = total


class Fingerprint:
    """Impressão digital SHA-256 esperada."""

    def __init__(self, fingerprint: bytes) -> None:
        if len(fingerprint) != 32:
            raise ValueError("fingerprint has invalid length")
        self.fingerprint = fingerprint


class ClientSession:
    """Só para anotações de tipo."""
