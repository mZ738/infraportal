"""Seit 4.0.0: ein Fehlerformat für jede Antwort der API.

Jeder Fehler unter ``/api/v1`` ist ein Objekt nach RFC 9457 (``application/problem+json``) mit
``type``, ``title``, ``status``, ``code`` und ``detail``; ``detail`` ist immer ein Text. Bis 3.x
war ``detail`` bei Fehlern der Parameterprüfung eine Liste, und ein unbekannter Pfad oder ein
Fehler des Portals kam in anderer Form.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from fastapi import APIRouter, FastAPI, HTTPException, Request
from fastapi.testclient import TestClient

from infraportal.apiformat import ApiError, install_error_format, read_json_body
from infraportal.config import Settings
from infraportal.web import create_app

from ..conftest import base_env, load_settings_api

TOKEN = "testwert-" + "t" * 40
AUTH = {"Authorization": f"Bearer {TOKEN}"}
PROBLEM = "application/problem+json"
KEYS = {"type", "title", "status", "code", "detail"}


def _settings(tmp_path: Path) -> Settings:
    return load_settings_api({**base_env(tmp_path), "API_TOKEN": TOKEN})


def _client(settings: Settings) -> TestClient:
    return TestClient(
        create_app(settings, start_scheduler=False), base_url="https://portal.example.test"
    )


def _problem(response: Any, status: int, code: str) -> dict[str, Any]:
    assert response.status_code == status
    assert response.headers["content-type"] == PROBLEM
    body = response.json()
    assert set(body) >= KEYS
    assert set(body) <= KEYS | {"errors"}
    assert body["type"] == "about:blank"
    assert body["status"] == status
    assert body["code"] == code
    assert isinstance(body["title"], str)
    assert body["title"]
    assert isinstance(body["detail"], str)
    assert body["detail"]
    return body


def test_every_kind_of_error_has_the_same_shape(tmp_path: Path) -> None:
    with _client(_settings(tmp_path)) as client:
        _problem(client.get("/api/v1/overview"), 401, "token_invalid")
        _problem(client.get("/api/v1/gibt-es-nicht", headers=AUTH), 404, "not_found")
        _problem(client.delete("/api/v1/overview", headers=AUTH), 405, "method_not_allowed")
        unknown = client.post("/api/v1/suggestions/gibtesnicht", content=b"a\n", headers=AUTH)
        assert _problem(unknown, 404, "not_found")["detail"] == "Liste unbekannt"
        too_long = client.post(
            "/api/v1/suggestions/team", content=("x" * 300 + "\n").encode(), headers=AUTH
        )
        assert "Zeile 1" in _problem(too_long, 400, "bad_request")["detail"]
        big = client.post("/api/v1/suggestions/team", content=b"a\n" * (600 * 1024), headers=AUTH)
        _problem(big, 413, "too_large")
        no_json = client.post("/api/v1/systems/report", content=b"{kein json", headers=AUTH)
        body = _problem(no_json, 422, "validation_error")
        assert "errors" not in body


def test_parameter_errors_name_the_fields(tmp_path: Path) -> None:
    """Bis 3.x war ``detail`` hier eine Liste von FastAPI."""
    with _client(_settings(tmp_path)) as client:
        response = client.get("/api/v1/adperm/orders?limit=viele", headers=AUTH)
        body = _problem(response, 422, "validation_error")
        assert body["detail"] == "Die Anfrage ist ungültig: query.limit"
        assert [error["field"] for error in body["errors"]] == ["query.limit"]
        assert all(set(error) == {"field", "message"} for error in body["errors"])
        assert all(isinstance(error["message"], str) for error in body["errors"])


def test_throttle_answers_in_the_same_shape(tmp_path: Path) -> None:
    with _client(_settings(tmp_path)) as client:
        wrong = {"Authorization": "Bearer " + "f" * 40}
        for _ in range(10):
            client.get("/api/v1/overview", headers=wrong)
        _problem(client.get("/api/v1/overview", headers=wrong), 429, "rate_limited")


def _bare_api() -> FastAPI:
    api = FastAPI()
    install_error_format(api)
    router = APIRouter()

    @router.get("/busy")
    def busy() -> None:
        raise sqlite3.OperationalError("database is locked")

    @router.get("/broken")
    def broken() -> None:
        raise RuntimeError("geheime Einzelheit")

    @router.get("/plain")
    def plain() -> None:
        raise HTTPException(status_code=409, detail="Die Regel hat schon ein Ticket")

    @router.get("/coded")
    def coded() -> None:
        raise ApiError(403, "Dieses Token darf nur lesen", code="token_kind")

    @router.get("/structured")
    def structured() -> None:
        raise HTTPException(status_code=400, detail={"grund": "x"})

    @router.post("/body")
    async def body(request: Request) -> dict[str, Any]:
        return {"got": await read_json_body(request, 64)}

    api.include_router(router)
    return api


def test_busy_database_broken_portal_and_plain_errors() -> None:
    client = TestClient(_bare_api(), raise_server_exceptions=False)
    busy = client.get("/busy")
    assert busy.headers["retry-after"] == "5"
    _problem(busy, 503, "database_busy")
    broken = _problem(client.get("/broken"), 500, "internal_error")
    assert "geheime" not in json.dumps(broken)
    assert "RuntimeError" not in json.dumps(broken)
    assert _problem(client.get("/plain"), 409, "conflict")["detail"].startswith("Die Regel")
    _problem(client.get("/coded"), 403, "token_kind")
    # Ein detail, das kein Text ist, erreicht den Client nicht in fremder Form.
    assert isinstance(_problem(client.get("/structured"), 400, "bad_request")["detail"], str)


# --- read_json_body ----------------------------------------------------------------------------


def test_json_body_limit_and_decoding() -> None:
    client = TestClient(_bare_api(), raise_server_exceptions=False)
    ok = client.post("/body", content=b'\xef\xbb\xbf{"a": 1}')
    assert ok.json() == {"got": {"a": 1}}
    exact = b'{"a": "' + b"x" * (64 - 9) + b'"}'
    assert len(exact) == 64
    assert client.post("/body", content=exact).status_code == 200
    _problem(client.post("/body", content=exact + b" "), 413, "too_large")
    _problem(client.post("/body", content=b"{kein json"), 422, "validation_error")
    _problem(client.post("/body", content=b"\xff\xfe"), 422, "validation_error")


def test_json_body_stops_reading_a_chunked_body_at_the_limit() -> None:
    """Bis 3.x las jeder Endpunkt einen Body ohne ``Content-Length`` erst ganz und prüfte dann."""
    sent = 0

    async def receive() -> dict[str, Any]:
        nonlocal sent
        sent += 1
        return {"type": "http.request", "body": b"x" * 40, "more_body": True}

    scope = {
        "type": "http",
        "method": "POST",
        "path": "/",
        "headers": [(b"transfer-encoding", b"chunked")],
        "query_string": b"",
    }
    with pytest.raises(ApiError) as caught:
        asyncio.run(read_json_body(Request(scope, receive), 100))
    assert caught.value.status_code == 413
    assert sent == 3  # 120 Bytes > 100: danach liest niemand weiter


def test_json_body_refuses_a_declared_length_without_reading() -> None:
    read = 0

    async def receive() -> dict[str, Any]:
        nonlocal read
        read += 1
        return {"type": "http.request", "body": b"{}", "more_body": False}

    scope = {
        "type": "http",
        "method": "POST",
        "path": "/",
        "headers": [(b"content-length", b"101")],
        "query_string": b"",
    }
    with pytest.raises(ApiError) as caught:
        asyncio.run(read_json_body(Request(scope, receive), 100, too_large="Bericht zu groß"))
    assert (caught.value.status_code, caught.value.detail) == (413, "Bericht zu groß")
    assert read == 0


@pytest.mark.parametrize(
    ("path", "limit"),
    [
        ("/api/v1/systems/report", 1024 * 1024),
        ("/api/v1/systems/state", 1024 * 1024),
        ("/api/v1/systems/heartbeat", 1024 * 1024),
        ("/api/v1/monitoring/checks", 1024 * 1024),
        ("/api/v1/licenses/report", 1024 * 1024),
        ("/api/v1/sap/report", 2 * 1024 * 1024),
    ],
)
def test_every_json_endpoint_has_its_limit(tmp_path: Path, path: str, limit: int) -> None:
    env = {**base_env(tmp_path), "API_TOKEN": TOKEN}
    with _client(load_settings_api(env)) as client:

        def chunks(size: int):
            yield b'{"a": "'
            yield b"x" * size
            yield b'"}'

        # Als Generator gesendet: ohne Content-Length, wie Transfer-Encoding: chunked.
        over = client.post(path, content=chunks(limit), headers=AUTH)
        _problem(over, 413, "too_large")
        under = client.post(path, content=chunks(1000), headers=AUTH)
        assert under.status_code == 422
