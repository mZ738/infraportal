"""Seit 3.40.0: Abruf aus der AE REST API von Automic - Anfrage, Blättern, Fehlerwege."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from dataclasses import replace
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import ClassVar

import pytest

from infraportal.automic.client import (
    EXECUTE_OBJECT_FIELD,
    AutomicClient,
    AutomicError,
    _send,
    parse_run,
    parse_time,
)

from .fake import NOW, SETTINGS, TOKEN, FakeAutomic, row


def test_a_run_is_read_with_the_measured_field_names() -> None:
    run = parse_run(row(4711, "JOBS.EINS", status=1800, estimated=120, status_text="ENDED_NOT_OK"))
    assert run.run_id == 4711
    assert run.name == "JOBS.EINS"
    assert run.type == "JOBS"
    assert run.status == 1800
    assert run.estimated_runtime == 120
    assert run.activation_time == NOW - timedelta(hours=1)
    assert run.end_time == NOW - timedelta(minutes=55)
    assert run.agent == "AGENT01"
    assert run.queue == "CLIENT_QUEUE"
    assert run.user == "AUTOMIC/BEISPIEL"


def test_times_are_utc_and_unreadable_ones_are_none() -> None:
    assert parse_time("2026-12-03T01:00:00Z") == NOW.replace(hour=1)
    assert parse_time("2026-12-03T01:00:00.123Z") == NOW.replace(hour=1)
    assert parse_time("") is None
    assert parse_time(None) is None
    assert parse_time("gestern") is None


def test_a_run_without_id_or_activation_is_rejected() -> None:
    broken = row(1)
    broken["run_id"] = None
    with pytest.raises(AutomicError):
        parse_run(broken)
    broken = row(2)
    broken["activation_time"] = ""
    with pytest.raises(AutomicError):
        parse_run(broken)


def test_pages_continue_after_the_last_run_id() -> None:
    fake = FakeAutomic(
        runs=[row(1000 + i, activation=NOW - timedelta(minutes=i)) for i in range(1, 1201)]
    )
    client = AutomicClient(SETTINGS, transport=fake)
    runs = list(client.runs("activation", NOW - timedelta(days=1), NOW))
    assert len(runs) == 1200
    assert len({run.run_id for run in runs}) == 1200
    queries = fake.queries()
    assert len(queries) == 3
    assert "start_at_run_id" not in queries[0]
    assert queries[1]["start_at_run_id"] == str(runs[499].run_id)
    first = queries[0]
    assert first["include_deactivated"] == "true"
    assert first["time_frame_option"] == "activation"
    assert first["max_results"] == "500"
    assert first["time_frame_to"] == "2026-12-03T12:00:00Z"
    method, url, headers, body = fake.requests[0]
    assert method == "GET"
    assert url.startswith("https://automic.example.test/ae/api/v1/100/executions?")
    assert headers["Authorization"] == f"Bearer {TOKEN}"
    assert body is None


@pytest.mark.parametrize("status", [401, 403])
def test_a_rejected_login_is_named_without_the_token(status: int) -> None:
    client = AutomicClient(SETTINGS, transport=FakeAutomic(status=status))
    with pytest.raises(AutomicError) as caught:
        list(client.runs("activation", NOW - timedelta(hours=1), NOW))
    assert caught.value.auth
    assert f"HTTP {status}" in str(caught.value)
    assert TOKEN not in str(caught.value)


@pytest.mark.parametrize(
    ("fake", "message"),
    [
        (FakeAutomic(status=500), "HTTP 500"),
        (FakeAutomic(body=b"<html>kaputt</html>"), "kein JSON"),
        (FakeAutomic(body=json.dumps({"rows": []}).encode()), "Aufbau"),
        (FakeAutomic(body=json.dumps({"data": ["x"]}).encode()), "kein Objekt"),
    ],
)
def test_other_errors_carry_no_raw_text(fake: FakeAutomic, message: str) -> None:
    client = AutomicClient(SETTINGS, transport=fake)
    with pytest.raises(AutomicError) as caught:
        list(client.runs("activation", NOW - timedelta(hours=1), NOW))
    assert message in str(caught.value)
    assert not caught.value.auth
    assert "kaputt" not in str(caught.value)


def test_check_reads_the_total() -> None:
    fake = FakeAutomic(runs=[row(1), row(2)])
    assert AutomicClient(SETTINGS, transport=fake).check() == 2
    assert fake.queries() == [{"max_results": "1"}]


def test_execute_posts_the_object_and_returns_the_run_id() -> None:
    fake = FakeAutomic(started_run_id=5001)
    assert AutomicClient(SETTINGS, transport=fake).execute("JOBS.EINS") == 5001
    method, url, headers, body = fake.requests[0]
    assert (method, url) == ("POST", "https://automic.example.test/ae/api/v1/100/executions")
    assert headers["Content-Type"] == "application/json"
    assert json.loads(body or b"")[EXECUTE_OBJECT_FIELD] == "JOBS.EINS"
    with pytest.raises(AutomicError, match="ohne run_id"):
        AutomicClient(SETTINGS, transport=FakeAutomic(started_run_id=0)).execute("JOBS.EINS")


# --- Über HTTP: Kopfzeile und keine Weiterleitung -----------------------------------------------


class _Handler(BaseHTTPRequestHandler):
    seen: ClassVar[list[str]] = []

    def do_GET(self) -> None:
        _Handler.seen.append(self.headers.get("Authorization", ""))
        if self.path.startswith("/weiter"):
            self.send_response(302)
            self.send_header("Location", "http://127.0.0.1:1/anderswo")
            self.end_headers()
            return
        payload = json.dumps({"total": 0, "data": [], "hasmore": False}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args: object) -> None:
        return None


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NO_PROXY", "*")
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{httpd.server_address[1]}"
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join()


def test_send_carries_the_bearer_token_and_does_not_follow_redirects(server: str) -> None:
    _Handler.seen.clear()
    settings = replace(SETTINGS, url=server)
    client = AutomicClient(settings, transport=_send)
    assert list(client.runs("activation", NOW - timedelta(hours=1), NOW)) == []
    assert _Handler.seen == [f"Bearer {TOKEN}"]
    status, _body = _send("GET", f"{server}/weiter", {}, None, 5.0, True)
    assert status == 302
    assert len(_Handler.seen) == 2


def test_an_unreachable_automic_is_a_clean_error() -> None:
    with pytest.raises(AutomicError, match="nicht erreichbar"):
        _send("GET", "http://127.0.0.1:1/ae/api/v1/100/executions", {}, None, 2.0, True)


def test_reports_are_listed_and_read_from_the_first_page() -> None:
    """Seit 3.50.0: Ausgabe eines Laufs. Die Referenz 24.4 liefert Seiten mit Nummer > start_at."""
    fake = FakeAutomic(
        reports={7: {"REP": ["Zeile 1\r\nZeile 2\n", "Zeile 3\x07\n"], "LOG": None, "b ad": []}}
    )
    client = AutomicClient(SETTINGS, transport=fake)
    kinds = client.reports(7)
    assert [(kind.type, kind.stored) for kind in kinds] == [("REP", True), ("LOG", False)]
    found = client.report(7, "REP")
    assert found.text == "Zeile 1\nZeile 2\nZeile 3\n"
    assert (found.pages, found.truncated) == ((1, 2), False)
    assert fake.queries()[-1] == {"max_results": "50", "start_at": "0"}
    assert fake.requests[-1][1].endswith("/100/executions/7/reports/REP?max_results=50&start_at=0")
    assert client.reports(8) == []


def test_a_long_report_is_cut_and_says_so() -> None:
    fake = FakeAutomic(reports={7: {"REP": ["x" * 300_000, "y" * 300_000]}})
    found = AutomicClient(SETTINGS, transport=fake).report(7, "REP")
    assert (len(found.text), found.truncated) == (400_000, True)
    many = FakeAutomic(reports={7: {"REP": ["a\n"] * 80}})
    found = AutomicClient(SETTINGS, transport=many).report(7, "REP")
    assert (len(found.pages), found.truncated) == (50, True)


@pytest.mark.parametrize("kind", ["", "../x", "REP/ACT", "REP?x=1", "A" * 13, "RÄP"])
def test_a_report_type_never_reaches_the_address_unchecked(kind: str) -> None:
    fake = FakeAutomic(reports={7: {"REP": ["x"]}})
    with pytest.raises(AutomicError, match="Report-Typ"):
        AutomicClient(SETTINGS, transport=fake).report(7, kind)
    assert fake.requests == []


def test_a_broken_report_answer_is_a_clean_error() -> None:
    fake = FakeAutomic(body=b'{"total": 0}')
    with pytest.raises(AutomicError, match="Liste erwartet"):
        AutomicClient(SETTINGS, transport=fake).reports(7)
    with pytest.raises(AutomicError, match="HTTP 404"):
        AutomicClient(SETTINGS, transport=FakeAutomic(reports={7: {"LOG": None}})).report(7, "LOG")


def test_reports_are_read_from_other_shapes_and_a_strange_one_is_named() -> None:
    """Seit 3.61.0: Der Inhalt kommt nicht immer als nackte Liste. Gelesen wird auch
    ein Objekt mit ``data`` und eine einzelne Seite; sonst nennt die Meldung die Feldnamen."""
    wrapped = {"total": 2, "data": [{"page": 1, "content": "a\n"}, {"page": 2, "content": "b\n"}]}
    client = AutomicClient(SETTINGS, transport=FakeAutomic(body=json.dumps(wrapped).encode()))
    assert client.report(7, "REP").text == "a\nb\n"
    single = {"page": 1, "content": "nur eine Seite\n"}
    client = AutomicClient(SETTINGS, transport=FakeAutomic(body=json.dumps(single).encode()))
    assert client.report(7, "REP").text == "nur eine Seite\n"
    kinds = {"data": [{"type": "REP", "is_db": True}]}
    client = AutomicClient(SETTINGS, transport=FakeAutomic(body=json.dumps(kinds).encode()))
    assert [kind.type for kind in client.reports(7)] == ["REP"]
    odd = {"code": 4711, "error": "geheimer Inhalt", "details": "x"}
    client = AutomicClient(SETTINGS, transport=FakeAutomic(body=json.dumps(odd).encode()))
    with pytest.raises(AutomicError) as caught:
        client.report(7, "REP")
    assert "erhalten: Objekt mit den Feldern code, details, error" in str(caught.value)
    assert "geheimer" not in str(caught.value)
    client = AutomicClient(SETTINGS, transport=FakeAutomic(body=b'"text"'))
    with pytest.raises(AutomicError, match="erhalten: str"):
        client.report(7, "REP")
