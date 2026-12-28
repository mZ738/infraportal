"""Seit 3.10.0: Heartbeat-Lauf des Linux-Sammelskripts gegen einen Nachbau des Portals."""

from __future__ import annotations

import argparse
import importlib.util
import json
import socket
import ssl
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parent.parent.parent / "deploy" / "skripte" / "linux-abfrage.py"
TOKEN = "t" * 40


def load():
    spec = importlib.util.spec_from_file_location("linux_abfrage_skript", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Portal:
    """Nimmt die beiden Aufrufe des Heartbeat-Laufs an und merkt sich, was kam."""

    def __init__(self, jobs: dict, status: int = 200) -> None:
        self.jobs = jobs
        self.status = status
        self.seen: list[tuple[str, str, dict | None]] = []
        portal = self

        class Handler(BaseHTTPRequestHandler):
            def reply(self, body: dict) -> None:
                if portal.status >= 400:
                    # Wie das Portal seit 4.0.0 (RFC 9457); ein Wert, der keine Kennung ist,
                    # erscheint nicht in der Meldung des Skripts.
                    code = "token_kind" if portal.status == 403 else "Bearer geheim"
                    body = {"status": portal.status, "code": code, "detail": "x"}
                raw = json.dumps(body).encode()
                self.send_response(portal.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:
                if self.path == "/ok":
                    return self.reply({"text": "alles gut"})
                if self.path == "/weiter":
                    self.send_response(302)
                    self.send_header("Location", "/ok")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return None
                if self.path == "/kaputt":
                    raw = b"Fehler 42"
                    self.send_response(503)
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return None
                portal.seen.append(("GET", self.path, None))
                assert self.headers["Authorization"] == f"Bearer {TOKEN}"
                self.reply(portal.jobs)

            def do_POST(self) -> None:
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                portal.seen.append(("POST", self.path, body))
                self.reply({"stored": len(body["results"]), "unknown": 0})

            def log_message(self, *args: object) -> None:
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def args_for(portal_url: str, out: Path) -> argparse.Namespace:
    return argparse.Namespace(
        portal_url=portal_url,
        ca_file=None,
        collector="MGMT01.example.test",
        output_directory=out,
        parallel=4,
        ping="ping",
    )


@pytest.fixture
def plain_http(monkeypatch: pytest.MonkeyPatch) -> None:
    # Der Nachbau spricht HTTP; das Skript selbst lässt für das Portal nur https:// zu (main).
    monkeypatch.setattr(ssl, "create_default_context", lambda cafile=None: None)


def test_heartbeat_fetches_jobs_probes_and_reports(tmp_path: Path, plain_http: None) -> None:
    module = load()
    closed = free_port()
    portal = Portal({"servers": []})
    portal.jobs = {
        "collector": "mgmt01.example.test",
        "interval_seconds": 60,
        "servers": [
            {
                "server": "web01.example.test",
                "jobs": [
                    {
                        "check": "heartbeat",
                        "kind": "tcp",
                        "target": f"127.0.0.1:{portal.port}",
                        "probe": "Port 5986",
                        "keyword": "",
                    },
                    {
                        "check": "port",
                        "kind": "tcp",
                        "target": f"127.0.0.1:{closed}",
                        "probe": "Port 443",
                        "keyword": "",
                    },
                    {
                        "check": "http",
                        "kind": "http",
                        "target": f"{portal.url}/ok",
                        "probe": "Startseite",
                        "keyword": "alles gut",
                    },
                    {
                        "check": "http",
                        "kind": "http",
                        "target": f"{portal.url}/ok",
                        "probe": "Suchwort fehlt",
                        "keyword": "gibt es nicht",
                    },
                    # Seit Portal 3.64.0: weitere Bedingungen.
                    {
                        "check": "http",
                        "kind": "http",
                        "target": f"{portal.url}/ok",
                        "probe": "Text darf nicht",
                        "keyword": "",
                        "absent": "alles gut",
                    },
                    {
                        "check": "http",
                        "kind": "http",
                        "target": f"{portal.url}/weiter",
                        "probe": "Weiterleitung erwartet",
                        "keyword": "",
                        "status_codes": "302",
                        "follow_redirects": False,
                    },
                    {
                        "check": "http",
                        "kind": "http",
                        "target": f"{portal.url}/weiter",
                        "probe": "Weiterleitung gefolgt",
                        "keyword": "alles gut",
                    },
                    {
                        "check": "http",
                        "kind": "http",
                        "target": f"{portal.url}/kaputt",
                        "probe": "503 erwartet",
                        "keyword": "Fehler",
                        "status_codes": "5xx",
                    },
                    {
                        "check": "http",
                        "kind": "http",
                        "target": f"{portal.url}/kaputt",
                        "probe": "503 nicht erwartet",
                        "keyword": "",
                    },
                ],
            }
        ],
    }
    try:
        (tmp_path / "heartbeat-fehler.txt").write_text("alt", encoding="utf-8")
        assert module.heartbeat(args_for(portal.url, tmp_path), TOKEN) == 0
    finally:
        portal.close()
    method, path, _ = portal.seen[0]
    assert (method, path) == ("GET", "/api/v1/systems/checks?collector=mgmt01.example.test")
    method, path, body = portal.seen[-1]
    assert (method, path) == ("POST", "/api/v1/systems/heartbeat")
    assert body["collector"] == "mgmt01.example.test"
    results = {item["probe"]: item for item in body["results"]}
    assert results["Port 5986"]["success"] is True
    assert results["Port 443"]["success"] is False
    assert results["Startseite"]["success"] is True
    assert results["Suchwort fehlt"]["success"] is False
    assert results["Text darf nicht"]["success"] is False
    assert results["Weiterleitung erwartet"]["success"] is True
    assert results["Weiterleitung gefolgt"]["success"] is True
    assert results["503 erwartet"]["success"] is True
    assert results["503 nicht erwartet"]["success"] is False
    assert {item["server"] for item in body["results"]} == {"web01.example.test"}
    assert all(0 <= item["duration_seconds"] < 30 for item in body["results"])
    # Nach einem gelungenen Lauf ist die Rückfall-Datei weg.
    assert not (tmp_path / "heartbeat-fehler.txt").exists()


def test_heartbeat_falls_back_when_the_portal_does_not_answer(
    tmp_path: Path, plain_http: None, capsys: pytest.CaptureFixture[str]
) -> None:
    module = load()
    out = tmp_path / "aus"
    assert module.heartbeat(args_for(f"http://127.0.0.1:{free_port()}", out), TOKEN) == 3
    note = (out / "heartbeat-fehler.txt").read_text(encoding="utf-8")
    assert "Prüfaufträge: nicht erreichbar" in note
    assert TOKEN not in note
    assert TOKEN not in capsys.readouterr().out
    refused = Portal({}, status=403)
    try:
        assert module.heartbeat(args_for(refused.url, out), TOKEN) == 3
    finally:
        refused.close()
    assert "Prüfaufträge: HTTP 403 (token_kind)" in (out / "heartbeat-fehler.txt").read_text(
        encoding="utf-8"
    )
    # Nur eine Kennung aus Kleinbuchstaben und _ wird übernommen, nie ein anderer Text.
    odd = Portal({}, status=401)
    try:
        assert module.heartbeat(args_for(odd.url, out), TOKEN) == 3
    finally:
        odd.close()
    note = (out / "heartbeat-fehler.txt").read_text(encoding="utf-8")
    assert "Prüfaufträge: HTTP 401" in note
    assert "geheim" not in note


def test_heartbeat_needs_portal_and_token(tmp_path: Path) -> None:
    module = load()
    with pytest.raises(SystemExit):
        module.main(["--heartbeat"])
    token = tmp_path / "token.txt"
    token.write_text("zwei worte", encoding="utf-8")
    with pytest.raises(SystemExit):
        module.main(
            [
                "--heartbeat",
                "--portal-url",
                "https://portal.example.test",
                "--token-file",
                str(token),
            ]
        )
    with pytest.raises(SystemExit):
        module.main(
            [
                "--heartbeat",
                "--portal-url",
                "http://portal.example.test",
                "--token-file",
                str(token),
            ]
        )


def test_targets_split_host_and_port() -> None:
    module = load()
    assert module.split_target("web01.example.test:5986") == ("web01.example.test", 5986)
    assert module.split_target("[2001:db8::1]:22") == ("2001:db8::1", 22)
