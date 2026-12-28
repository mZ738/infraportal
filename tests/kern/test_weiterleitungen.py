"""Weiterleitungen: Kein HTTP-Client des Portals folgt ihnen.

``urllib`` reicht bei einer Weiterleitung alle Kopfzeilen außer ``Content-*`` an die neue Adresse
weiter, auch ``Authorization``, und macht aus einem POST bei 301, 302 und 303 ein GET. Zwei
Server auf 127.0.0.1: Der erste leitet weiter, der zweite schreibt mit, was bei ihm ankommt.
"""

from __future__ import annotations

import threading
import urllib.request
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from typing import Any, ClassVar

import pytest

from infraportal.automic import client as automic_client
from infraportal.integrations.azuredevops import licensing as licenses_azdo
from infraportal.integrations.http import NoRedirect, open_without_redirect
from infraportal.monitoring import alertmanager, availability, generate, grafana
from infraportal.monitoring.alertmanager import BundleError
from infraportal.notifications.delivery import DeliveryError, post_json
from infraportal.vulnerabilities import client as vulnerabilities_client

TOKEN = "t" * 20
BEARER = {"Authorization": f"Bearer {TOKEN}"}
SIGNATURE = "s" * 20
"""Steht nur in der Zieladresse der Weiterleitung; keine Meldung darf sie nennen."""


class _Target(BaseHTTPRequestHandler):
    """Ziel der Weiterleitung: antwortet auf alles mit 200 und merkt sich die Anfrage."""

    seen: ClassVar[list[tuple[str, str, str]]] = []

    def _answer(self) -> None:
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        credentials = self.headers.get("Authorization") or self.headers.get("x-apikey") or ""
        _Target.seen.append((self.command, self.path.split("?")[0], credentials))
        body = b'{"status": "success", "data": {"result": []}}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        self._answer()

    def do_POST(self) -> None:
        self._answer()

    def do_PUT(self) -> None:
        self._answer()

    def log_message(self, format: str, *args: object) -> None:
        pass


class _Redirect(BaseHTTPRequestHandler):
    status: ClassVar[int] = 302
    location: ClassVar[str] = ""

    def _answer(self) -> None:
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.send_response(_Redirect.status)
        self.send_header("Location", _Redirect.location)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:
        self._answer()

    def do_POST(self) -> None:
        self._answer()

    def do_PUT(self) -> None:
        self._answer()

    def log_message(self, format: str, *args: object) -> None:
        pass


@pytest.fixture
def source() -> Iterator[str]:
    """Adresse eines Servers, der jede Anfrage auf den mitschreibenden Server weiterleitet."""
    target = ThreadingHTTPServer(("127.0.0.1", 0), _Target)
    redirect = ThreadingHTTPServer(("127.0.0.1", 0), _Redirect)
    _Target.seen = []
    _Redirect.status = 302
    _Redirect.location = f"http://127.0.0.1:{target.server_port}/ziel?sig={SIGNATURE}"
    for server in (target, redirect):
        threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{redirect.server_port}"
    finally:
        for server in (target, redirect):
            server.shutdown()
            server.server_close()


def _grafana(url: str, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr(grafana, "_admin_headers", lambda *_args, **_kwargs: dict(BEARER))
    return SimpleNamespace(grafana_local_url=url)


def _raises(error: type[Exception], call: Callable[[], object]) -> object:
    """Meldung der Ausnahme; ohne Ausnahme das Ergebnis, damit der Test sagt, was ankam."""
    try:
        return ("kein Fehler", call())
    except error as exc:
        return str(exc)


# Je Fundstelle: Aufruf gegen die Adresse des weiterleitenden Servers -> Ergebnis als Text.
CALLS: dict[str, Callable[[str, pytest.MonkeyPatch], object]] = {
    "notifications.delivery.post_json": lambda url, _: _raises(
        DeliveryError, lambda: post_json(f"{url}/hook", {"a": 1}, TOKEN)
    ),
    "vulnerabilities.client._send": lambda url, _: vulnerabilities_client._send(
        f"{url}/rest/analysis", {"x-apikey": TOKEN}, b"{}", 5, True
    ),
    "monitoring.grafana._api (GET)": lambda url, patch: grafana._api(
        _grafana(url, patch), "GET", "/api/user"
    ),
    # PUT leitet ``urllib`` von sich aus nicht weiter; der Fall hält das fest.
    "monitoring.grafana._api (PUT)": lambda url, patch: grafana._api(
        _grafana(url, patch), "PUT", "/api/users/1", body={"login": "a"}
    ),
    "monitoring.grafana.reload_datasources": lambda url, patch: grafana.reload_datasources(
        _grafana(url, patch)
    ),
    "monitoring.grafana._started_at": lambda url, patch: grafana._started_at(
        _grafana(url, patch), 5
    ),
    "monitoring.grafana.health": lambda url, patch: grafana.health(_grafana(url, patch)).error,
    "monitoring.availability.prometheus_range": lambda url, _: _raises(
        BundleError, lambda: availability.prometheus_range(url, BEARER, 5)("up", 0, 60)
    ),
    "monitoring.generate.reload": lambda url, _: generate.reload(url, 5, BEARER),
    "monitoring.alertmanager.AlertmanagerClient._call": lambda url, _: _raises(
        BundleError,
        lambda: alertmanager.AlertmanagerClient(url, 5)._call("POST", "/api/v2/silences", {}),
    ),
    "monitoring.alertmanager.probe_results": lambda url, _: _raises(
        BundleError, lambda: alertmanager.probe_results(url, 5, BEARER)
    ),
    "monitoring.alertmanager.prometheus_state": lambda url, _: _raises(
        BundleError, lambda: alertmanager.prometheus_state(url, 5, BEARER)
    ),
    # Schon vor 3.71.0 ohne Weiterleitung; hier, damit die gemeinsame Klasse sie weiter deckt.
    "automic.client._send": lambda url, _: automic_client._send(
        "POST", f"{url}/ae/api/v1/1/executions", BEARER, b"{}", 5, True
    ),
    "integrations.azuredevops.licensing._send": lambda url, _: licenses_azdo._send(
        f"{url}/_apis/tokens/pats", BEARER, 5, None
    ),
}

EXPECTED: dict[str, object] = {
    "notifications.delivery.post_json": "Gegenstelle antwortet mit HTTP 302",
    "vulnerabilities.client._send": (302, b""),
    "monitoring.grafana._api (GET)": (302, None),
    "monitoring.grafana._api (PUT)": (302, None),
    "monitoring.grafana.reload_datasources": "HTTP 302",
    "monitoring.grafana._started_at": None,
    "monitoring.grafana.health": "HTTP 302",
    "monitoring.availability.prometheus_range": "Prometheus antwortet mit HTTP 302",
    "monitoring.generate.reload": "HTTP 302, Einzelheiten im Protokoll des Dienstes",
    "monitoring.alertmanager.AlertmanagerClient._call": "Alertmanager antwortet mit HTTP 302",
    "monitoring.alertmanager.probe_results": "Prometheus antwortet mit HTTP 302",
    "monitoring.alertmanager.prometheus_state": "Prometheus antwortet mit HTTP 302",
    "automic.client._send": (302, b""),
    "integrations.azuredevops.licensing._send": (302, b""),
}


@pytest.mark.parametrize("name", list(CALLS))
def test_a_redirect_is_not_followed(
    name: str, source: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    result = CALLS[name](source, monkeypatch)
    # Bis 3.70.2 kam hier eine Anfrage an: als GET statt POST und mit den Zugangsdaten im Kopf.
    assert _Target.seen == []
    assert result == EXPECTED[name]
    for text in (repr(result), caplog.text):
        assert SIGNATURE not in text
        assert TOKEN not in text
        assert "/ziel" not in text


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_every_redirect_status_is_an_error_of_the_remote_side(status: int, source: str) -> None:
    _Redirect.status = status
    result = _raises(DeliveryError, lambda: post_json(f"{source}/hook", {"a": 1}, TOKEN))
    assert _Target.seen == []
    assert result == f"Gegenstelle antwortet mit HTTP {status}"


def test_the_shared_opener_keeps_headers_method_and_body(source: str) -> None:
    """Ohne Weiterleitung ändert sich nichts: Methode, Kopf und Inhalt kommen an wie zuvor."""
    url = _Redirect.location
    request = urllib.request.Request(url, data=b"{}", headers=BEARER, method="POST")  # noqa: S310
    with open_without_redirect(request, timeout=5) as answer:
        assert answer.status == 200
        answer.read()
    assert _Target.seen == [("POST", "/ziel", f"Bearer {TOKEN}")]
    assert issubclass(NoRedirect, urllib.request.HTTPRedirectHandler)
