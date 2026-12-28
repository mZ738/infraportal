"""Seit 3.64.0: Bedingungen der HTTP(S)-Prüfung und der Knopf „Testen“."""

from __future__ import annotations

import datetime as dt
import ssl
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from infraportal.db import Database
from infraportal.monitoring.httptest import TrialResult, run_test
from infraportal.monitoring.probes import (
    Check,
    CheckError,
    HttpOptions,
    ProbeRepository,
    blackbox_modules,
    clean_options,
    clean_status_codes,
    expand_status_codes,
    module_name,
    status_matches,
)
from infraportal.monitoring.web import probes as probes_web
from infraportal.repository import ROLE_VIEWER, Repository

from ..conftest import csrf_from, login
from .test_erreichbarkeit import OTHER, _system
from .test_erreichbarkeit import database as database
from .test_erreichbarkeit import portal as portal

LOCAL = ("127.0.0.0/8",)

# --- Eingaben -----------------------------------------------------------------------------------


def test_status_codes_are_cleaned_expanded_and_matched() -> None:
    assert clean_status_codes("") == ""
    assert clean_status_codes(" 2XX ") == ""
    assert clean_status_codes("200; 401  200,3xx") == "200,401,3xx"
    for wrong in ("20", "600", "2x", "abc", "1000", ",".join(["200"] * 11)):
        with pytest.raises(CheckError):
            clean_status_codes(wrong)
    assert expand_status_codes("") == list(range(200, 300))
    assert expand_status_codes("401,3xx")[:2] == [300, 301]
    assert 401 in expand_status_codes("401,3xx")
    assert status_matches(204, "")
    assert not status_matches(301, "")
    assert status_matches(301, "200,3xx")
    assert not status_matches(500, "200,3xx")


def test_options_belong_to_http_only_and_refuse_contradictions() -> None:
    assert clean_options("tcp", "", HttpOptions("200", "x", False, False)) == HttpOptions()
    cleaned = clean_options("http", "ok", HttpOptions(" 200 ", "  Fehler   da ", False, True))
    assert cleaned == HttpOptions("200", "Fehler da", False, True)
    with pytest.raises(CheckError):
        clean_options("http", "ok", HttpOptions(absent=" ok "))
    with pytest.raises(CheckError):
        clean_options("http", "", HttpOptions(absent="x" * 101))


def test_conditions_and_title_describe_the_check() -> None:
    plain = Check(1, 1, "http", "https://a.example.test")
    assert not plain.custom
    assert plain.conditions == ["Status 2xx"]
    assert plain.title == "https://a.example.test"
    full = Check(
        2, 1, "http", "https://a.example.test", "OK", HttpOptions("200,401", "Fehler", False, False)
    )
    assert full.custom
    assert full.conditions == [
        "Status 200, 401",
        "enthält „OK“",
        "ohne „Fehler“",
        "folgt keiner Weiterleitung",
        "Zertifikat ungeprüft",
    ]
    assert full.title.startswith("https://a.example.test (Status 200, 401; ")
    assert Check(3, 1, "tcp", "443").conditions == []


def test_blackbox_modules_carry_the_conditions() -> None:
    checks = [
        Check(5, 1, "http", "https://a.example.test", "OK (v1)"),
        Check(
            6, 1, "http", "https://b.example.test", "", HttpOptions("302", "Fehler.", False, False)
        ),
        Check(7, 1, "http", "https://c.example.test"),
    ]
    modules = blackbox_modules(checks)["modules"]
    assert set(modules) == {"tcp_connect", "icmp", "http_2xx", "http_keyword_5", "http_keyword_6"}
    assert module_name(checks[2]) == "http_2xx"
    keyword = modules["http_keyword_5"]["http"]
    assert keyword["fail_if_body_not_matches_regexp"] == ["OK \\(v1\\)"]
    assert "valid_status_codes" not in keyword
    assert "follow_redirects" not in keyword
    other = modules["http_keyword_6"]["http"]
    assert other["valid_status_codes"] == [302]
    assert other["fail_if_body_matches_regexp"] == ["Fehler\\."]
    assert other["follow_redirects"] is False
    assert other["tls_config"] == {"insecure_skip_verify": True}
    assert other["preferred_ip_protocol"] == "ip4"


def test_options_are_stored_and_old_rows_keep_the_old_behaviour(database: Database) -> None:
    system_id = _system(database, "web01.example.test")
    probes = ProbeRepository(database)
    plain = probes.add(system_id, "http", "https://a.example.test/")
    full = probes.add(
        system_id,
        "http",
        "https://b.example.test/",
        "OK",
        HttpOptions("2xx,401", "Fehler", False, False),
    )
    tcp = probes.add(system_id, "tcp", "443", options=HttpOptions("200"))
    assert probes.get(system_id, plain.id) == plain
    assert plain.options == HttpOptions()
    stored = probes.get(system_id, full.id)
    assert stored is not None
    assert stored.options == HttpOptions("2xx,401", "Fehler", False, False)
    assert stored.keyword == "OK"
    assert tcp.options == HttpOptions()
    assert probes.get(system_id + 1, full.id) is None


# --- Abruf vom Portal aus -----------------------------------------------------------------------


class Site:
    """Kleiner Webserver auf 127.0.0.1, wahlweise mit TLS."""

    def __init__(self, context: ssl.SSLContext | None = None) -> None:
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                routes = {
                    "/ok": (200, b"Status: alles gut", {}),
                    "/fehler": (503, b"Fehler 42", {}),
                    "/weiter": (302, b"", {"Location": "/ok"}),
                    "/raus": (302, b"", {"Location": "http://fremd.example.test/"}),
                }
                status, body, headers = routes.get(self.path, (404, b"weg", {}))
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args: object) -> None:
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        if context is not None:
            self.server.socket = context.wrap_socket(self.server.socket, server_side=True)
        scheme = "https" if context is not None else "http"
        self.url = f"{scheme}://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def site() -> Iterator[Site]:
    server = Site()
    yield server
    server.close()


def resolve(name: str) -> list[str]:
    return ["127.0.0.1"] if name == "127.0.0.1" else ["8.8.8.8"]


def test_a_matching_answer_would_not_alarm(site: Site) -> None:
    result = run_test(
        f"{site.url}/ok", "alles gut", HttpOptions(absent="Fehler"), networks=LOCAL, resolve=resolve
    )
    assert result.status == 200
    assert result.keyword_found is True
    assert result.absent_found is False
    assert not result.alarms
    assert result.cert is None


def test_wrong_status_and_texts_are_named(site: Site) -> None:
    result = run_test(
        f"{site.url}/fehler",
        "alles gut",
        HttpOptions(absent="Fehler"),
        networks=LOCAL,
        resolve=resolve,
    )
    assert result.status == 503
    assert result.reasons == [
        "Status 503, erwartet 2xx",
        "„alles gut“ steht nicht in der Antwort",
        "„Fehler“ steht in der Antwort",
    ]
    expected = run_test(
        f"{site.url}/fehler", "Fehler", HttpOptions("5xx"), networks=LOCAL, resolve=resolve
    )
    assert not expected.alarms


def test_redirects_are_followed_or_not_and_stay_inside_the_networks(site: Site) -> None:
    followed = run_test(
        f"{site.url}/weiter", "alles gut", HttpOptions(), networks=LOCAL, resolve=resolve
    )
    assert followed.status == 200
    assert followed.final_url.endswith("/ok")
    assert not followed.alarms
    stopped = run_test(
        f"{site.url}/weiter",
        "",
        HttpOptions("302", follow_redirects=False),
        networks=LOCAL,
        resolve=resolve,
    )
    assert stopped.status == 302
    assert stopped.location.endswith("/ok")
    assert not stopped.alarms
    unexpected = run_test(
        f"{site.url}/weiter",
        "",
        HttpOptions(follow_redirects=False),
        networks=LOCAL,
        resolve=resolve,
    )
    assert unexpected.reasons == ["Status 302, erwartet 2xx"]
    outside = run_test(f"{site.url}/raus", "", HttpOptions(), networks=LOCAL, resolve=resolve)
    assert outside.status is None
    assert "außerhalb der erlaubten Netze" in outside.error
    assert outside.alarms


def test_addresses_outside_the_networks_are_not_fetched() -> None:
    result = run_test(
        "https://fremd.example.test/", "", HttpOptions(), networks=LOCAL, resolve=resolve
    )
    assert result.status is None
    assert result.alarms
    assert "erlaubten Netze" in result.error


def test_closed_port_is_no_answer() -> None:
    import socket

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    result = run_test(
        f"http://127.0.0.1:{port}/", "", HttpOptions(), networks=LOCAL, resolve=resolve
    )
    assert result.error.startswith("Keine Antwort")
    assert result.alarms


def _self_signed(tmp_path: Path) -> ssl.SSLContext:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "test.example.test")])
    now = dt.datetime.now(dt.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(7)
        .not_valid_before(now - dt.timedelta(days=1))
        .not_valid_after(now + dt.timedelta(days=10))
        .sign(key, hashes.SHA256())
    )
    cert_file, key_file = tmp_path / "cert.pem", tmp_path / "key.pem"
    cert_file.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_file.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert_file, key_file)
    return context


def test_untrusted_certificate_alarms_unless_unchecked(tmp_path: Path) -> None:
    server = Site(_self_signed(tmp_path))
    try:
        checked = run_test(f"{server.url}/ok", "", HttpOptions(), networks=LOCAL, resolve=resolve)
        unchecked = run_test(
            f"{server.url}/ok", "", HttpOptions(verify_tls=False), networks=LOCAL, resolve=resolve
        )
    finally:
        server.close()
    assert checked.status is None
    assert checked.error.startswith("Zertifikat ungültig")
    assert checked.alarms
    assert checked.cert is not None
    assert checked.cert.valid is False
    assert checked.cert.subject == "CN=test.example.test"
    assert unchecked.status == 200
    assert not unchecked.alarms
    assert unchecked.cert is not None
    assert unchecked.cert.days_left in (9, 10)
    assert any("läuft in" in note for note in unchecked.notes)
    assert any("nicht vertrauenswürdig" in note for note in unchecked.notes)


# --- Seiten -------------------------------------------------------------------------------------


def _fake(calls: list) -> object:
    def fake(target: str, keyword: str, options: HttpOptions, *, networks) -> TrialResult:
        calls.append((target, keyword, options))
        result = TrialResult(target, status=500, seconds=0.12)
        result.reasons.append("Status 500, erwartet 2xx")
        return result

    return fake


def test_form_stores_conditions_and_tests_before_saving(portal, monkeypatch) -> None:
    client, _settings, database, system_id = portal
    calls: list = []
    monkeypatch.setattr(probes_web, "run_test", _fake(calls))
    assert login(client).status_code == 303
    token = csrf_from(client.get("/account").text)
    page = client.get(f"/systems/systems/{system_id}").text
    assert f'formaction="/monitoring/checks/{system_id}/test"' in page
    assert 'name="status_codes"' in page
    data = {
        "kind": "http",
        "target": "https://app.example.test/health",
        "keyword": "ok",
        "status_codes": "200,401",
        "absent": "Fehler",
        "no_redirects": "1",
        "skip_tls": "1",
        "csrf_token": token,
    }
    answer = client.post(f"/monitoring/checks/{system_id}/test", data=data)
    assert answer.status_code == 200
    assert "Würde alarmieren" in answer.text
    assert "Status 500, erwartet 2xx" in answer.text
    assert "So anlegen" in answer.text
    assert calls == [
        ("https://app.example.test/health", "ok", HttpOptions("200,401", "Fehler", False, False))
    ]
    assert ProbeRepository(database).for_system(system_id) == []
    added = client.post(f"/monitoring/checks/{system_id}/add", data=data, follow_redirects=False)
    assert "msg=check_added" in added.headers["location"]
    (check,) = ProbeRepository(database).for_system(system_id)
    assert check.options == HttpOptions("200,401", "Fehler", False, False)
    page = client.get(f"/systems/systems/{system_id}").text
    assert "Status 200, 401 · enthält „ok“ · ohne „Fehler“" in page
    saved = client.post(
        f"/monitoring/checks/{system_id}/{check.id}/test", data={"csrf_token": token}
    )
    assert saved.status_code == 200
    assert "So anlegen" not in saved.text
    assert len(calls) == 2


def test_test_refuses_bad_input_and_other_kinds(portal, monkeypatch) -> None:
    client, _settings, database, system_id = portal
    calls: list = []
    monkeypatch.setattr(probes_web, "run_test", _fake(calls))
    assert login(client).status_code == 303
    token = csrf_from(client.get("/account").text)
    for data in (
        {"kind": "http", "target": "https://app.example.test/", "status_codes": "abc"},
        {"kind": "tcp", "target": "443"},
        {"kind": "http", "target": "ftp://app.example.test/"},
    ):
        answer = client.post(
            f"/monitoring/checks/{system_id}/test", data={**data, "csrf_token": token}
        )
        assert answer.status_code == 200, data
        assert "Nicht getestet" in answer.text, data
        assert "So anlegen" not in answer.text, data
    assert calls == []
    tcp = ProbeRepository(database).add(system_id, "tcp", "443")
    assert (
        client.post(
            f"/monitoring/checks/{system_id}/{tcp.id}/test", data={"csrf_token": token}
        ).status_code
        == 404
    )


def test_read_only_users_cannot_test(portal, monkeypatch) -> None:
    client, _settings, database, system_id = portal
    calls: list = []
    monkeypatch.setattr(probes_web, "run_test", _fake(calls))
    check = ProbeRepository(database).add(system_id, "http", "https://app.example.test/")
    Repository(database).create_user("liest", OTHER, ROLE_VIEWER, apps=["monitoring", "systems"])
    assert login(client, "liest", OTHER).status_code == 303
    token = csrf_from(client.get("/account").text)
    assert "/test" not in client.get(f"/systems/systems/{system_id}").text
    for path in (
        f"/monitoring/checks/{system_id}/test",
        f"/monitoring/checks/{system_id}/{check.id}/test",
    ):
        answer = client.post(
            path, data={"kind": "http", "target": check.target, "csrf_token": token}
        )
        assert answer.status_code == 403, path
    assert calls == []
