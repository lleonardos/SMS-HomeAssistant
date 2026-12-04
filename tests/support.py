"""Apoio aos testes: carrega ``api.py`` sem o Home Assistant e simula a sessão HTTP."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import sys
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
API_FILE = ROOT / "custom_components" / "sms_powerview" / "api.py"

try:
    import aiohttp
except ModuleNotFoundError:  # roda sem dependências: usa o substituto local
    from tests import _aiohttp_stub as aiohttp

    sys.modules["aiohttp"] = aiohttp


def load_api():
    """Importa ``api.py`` pelo caminho, sem passar pelo pacote da integração."""
    name = "sms_powerview_api_under_test"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, API_FILE)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def make_error(cls: type[BaseException]) -> BaseException:
    """Cria a exceção sem passar pelo construtor (os do aiohttp pedem objetos internos)."""
    return cls.__new__(cls)


class FakeResponse:
    """Resposta HTTP com status e corpo em bytes."""

    def __init__(self, body: bytes | str = b"", status: int = 200) -> None:
        self.status = status
        self._body = body.encode("utf-8") if isinstance(body, str) else body

    async def read(self) -> bytes:
        return self._body

    async def __aenter__(self) -> FakeResponse:
        return self

    async def __aexit__(self, *exc: object) -> bool:
        return False


class _Raiser:
    """Contexto que falha ao entrar, como uma conexão que não abre."""

    def __init__(self, error: BaseException) -> None:
        self._error = error

    async def __aenter__(self) -> Any:
        raise self._error

    async def __aexit__(self, *exc: object) -> bool:
        return False


class FakeSession:
    """Entrega as respostas da fila, em ordem, e anota cada chamada."""

    def __init__(self, *replies: FakeResponse | BaseException) -> None:
        self._replies = list(replies)
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    def request(self, method: str, url: str, **kwargs: Any) -> Any:
        self.calls.append((method, url, kwargs))
        if not self._replies:
            raise AssertionError(f"chamada inesperada: {method} {url}")
        reply = self._replies.pop(0)
        if isinstance(reply, BaseException):
            return _Raiser(reply)
        return reply

    def get(self, url: str, **kwargs: Any) -> Any:
        return self.request("GET", url, **kwargs)

    @property
    def methods(self) -> list[str]:
        return [f"{method} {url.rsplit('/sms/mobile/', 1)[-1]}" for method, url, _ in self.calls]
