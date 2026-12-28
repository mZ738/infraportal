"""Git Smart-HTTP: Der Body wird im Loop gesammelt, aber im Threadpool geschrieben und entpackt.

Prüft das Ergebnis, nicht den Weg: Auch ein Body über der Spool-Grenze (also mit mehreren
Schreibschüben) und ein gzip-Body kommen vollständig und zurückgespult an; die Grenze
``max_bytes`` gilt roh wie entpackt.
"""

from __future__ import annotations

import asyncio
import gzip
import tempfile
from collections.abc import Iterator
from typing import Any, cast

import pytest
from starlette.types import Message

from infraportal.git import smarthttp
from infraportal.git.smarthttp import GitHttp


def _app(max_bytes: int) -> GitHttp:
    dummy = cast(Any, None)
    return GitHttp(
        prefix="/git",
        store=dummy,
        repos=dummy,
        authenticate=dummy,
        on_push=dummy,
        max_bytes=max_bytes,
        throttle=dummy,
        client_ip=dummy,
    )


def _chunks(data: bytes, size: int) -> Iterator[bytes]:
    for start in range(0, len(data), size):
        yield data[start : start + size]


def _read(app: GitHttp, data: bytes, headers: dict[bytes, bytes]) -> bytes:
    parts = list(_chunks(data, 64 * 1024)) or [b""]

    async def run() -> bytes:
        queue = iter(parts)
        remaining = len(parts)

        async def receive() -> Message:
            nonlocal remaining
            remaining -= 1
            return {"type": "http.request", "body": next(queue), "more_body": remaining > 0}

        with tempfile.SpooledTemporaryFile(max_size=smarthttp._SPOOL_BYTES) as target:
            await app._read_body(receive, target, headers)
            assert target.tell() == 0
            return target.read()

    return asyncio.run(run())


def test_body_ueber_der_spool_grenze_kommt_vollstaendig_an() -> None:
    data = bytes(range(256)) * (3 * smarthttp._SPOOL_BYTES // 256 + 7)
    assert _read(_app(16 * 1024 * 1024), data, {}) == data


def test_gzip_body_wird_entpackt() -> None:
    data = b"0032want " + b"x" * (3 * smarthttp._SPOOL_BYTES)
    packed = gzip.compress(data)
    headers = {b"content-encoding": b"gzip"}
    assert _read(_app(16 * 1024 * 1024), packed, headers) == data


def test_grenze_gilt_roh_und_entpackt() -> None:
    limit = 2 * smarthttp._SPOOL_BYTES
    with pytest.raises(smarthttp._TooLargeError):
        _read(_app(limit), b"a" * (limit + 1), {})
    packed = gzip.compress(b"b" * (limit + 1))
    assert len(packed) < limit
    with pytest.raises(smarthttp._TooLargeError):
        _read(_app(limit), packed, {b"content-encoding": b"gzip"})


def test_kaputtes_gzip_ist_unlesbar() -> None:
    with pytest.raises(gzip.BadGzipFile):
        _read(_app(1024 * 1024), b"kein gzip", {b"content-encoding": b"gzip"})
