"""HTTP mínimo sobre urllib (sin requests): usa los certificados raíz de Windows."""
from __future__ import annotations

import json
import ssl
import urllib.request
from typing import Callable, Optional

from version import __version__

_CTX = ssl.create_default_context()
USER_AGENT = f"ResetX/{__version__}"


def _open(url: str, timeout: float, headers: Optional[dict] = None):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, **(headers or {})})
    return urllib.request.urlopen(req, timeout=timeout, context=_CTX)


def get(url: str, timeout: float = 30, headers: Optional[dict] = None) -> bytes:
    with _open(url, timeout, headers) as resp:
        return resp.read()


def get_json(url: str, timeout: float = 15, headers: Optional[dict] = None):
    return json.loads(get(url, timeout, headers).decode("utf-8"))


def download(
    url: str,
    path: str,
    timeout: float = 120,
    cancel: Optional[Callable[[], bool]] = None,
    headers: Optional[dict] = None,
) -> int:
    """Descarga a ``path`` y devuelve los bytes escritos (-1 si se canceló)."""
    total = 0
    with _open(url, timeout, headers) as resp, open(path, "wb") as f:
        while True:
            if cancel and cancel():
                return -1
            chunk = resp.read(262144)
            if not chunk:
                break
            f.write(chunk)
            total += len(chunk)
    return total
