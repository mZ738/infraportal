"""Jede Route der App gegen Anmeldung, Rolle und CSRF-Token.

Anlass: Eine Code-Prüfung fand Routen, an denen die Rolle in der Anwendung nicht
geprüft wurde (Vorschlagslisten). Solche Lücken fallen in handgeschriebenen Tests nicht auf, weil
dort nur steht, woran jemand gedacht hat. Hier werden die Routen aus der App gelesen: Eine neue
Route ohne Prüfung macht den Test rot, ohne dass ihn jemand anfassen muss.

Ausnahmen stehen unten mit Begründung. Wer eine ergänzt, begründet sie dort.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.routing import Mount, Route

from infraportal.config import KNOWN_APPS
from infraportal.db import Database
from infraportal.host import PortalHost
from infraportal.repository import ROLE_USER, ROLE_VIEWER, Repository

from ..conftest import TEST_PASSWORD, add_api_token, base_env, csrf_from, login

BASE = "https://portal.example.test"
APPS = tuple(f"/{app.id}/" for app in KNOWN_APPS)

# Ohne Anmeldung erreichbar, mit Absicht.
PUBLIC = {
    ("GET", "/healthz"),
    # Seit 3.1.0: offene Seite „Hinweise“, zeigt nur, was ein Admin dafür hinterlegt hat.
    ("GET", "/about"),
    ("GET", "/login"),
    ("POST", "/login"),
    ("GET", "/setup"),
    ("POST", "/setup"),
    ("GET", "/favicon.ico"),
    # Seit 3.68.0: Kalender-Abo. Statt der Sitzung trägt der Link einen geheimen Schlüssel
    # (web/calendar_feed.py); ohne gültigen Schlüssel 404.
    ("GET", "/kalender/{feed}/{key}.ics"),
}

# Schreibende Routen der API für Skripte: Statt Sitzung und CSRF-Token ein Bearer-Token
# (API-Token eines Clients), ohne das sie 401 liefern (test_every_route_needs_a_session).
# Jede
# neue schreibende API-Route muss hier eingetragen werden, sonst wird der Test rot.
TOKEN_WRITES = {
    ("POST", "/api/v1/certmanager/tickets/run"),
    ("POST", "/api/v1/firewall/servers/{server_id}/rules/{rule_id}/ticket"),
    ("POST", "/api/v1/licenses/report"),
    ("POST", "/api/v1/monitoring/checks"),
    ("POST", "/api/v1/sap/report"),
    ("POST", "/api/v1/suggestions/{name}"),
    ("POST", "/api/v1/systems/heartbeat"),
    ("POST", "/api/v1/systems/report"),
    ("POST", "/api/v1/systems/state"),
}
WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}

# POST ohne CSRF-Token, das nicht mit 403 endet: Status und Grund.
CSRF_OTHER = {
    # Leitet mit 307 auf das Formular in Server / Systeme weiter; das prüft das Token.
    "/firewall/servers/new": 307,
    # Sucht zuerst den Server (hier gibt es keinen) und leitet dann genauso weiter.
    "/firewall/servers/{server_id}/edit": 404,
    # Ohne Azure DevOps gibt es die Funktion nicht; mit ihr folgt die Prüfung als Nächstes.
    "/firewall/servers/{server_id}/tickets/{ticket_id}/retry": 404,
    "/certmanager/tickets/run": 404,
}

# POST in einer Anwendung, das „Nur-Lesen“ darf: Es ändert nichts.
VIEWER_MAY_POST = {
    # Löst Namen im AD auf und zeigt die Vorschau; gesendet wird erst mit /adperm/send.
    "/adperm/resolve",
    # Lesen viele Personen im AD; die Konten sollen nicht in der Adresse stehen.
    "/adcompare/personen",
    "/adcompare/personen/export.csv",
    # Seit 3.51.0: Dienst starten und Server neu starten. Ob jemand darf, entscheidet der Server
    # am eingegebenen Administratorkonto (systems/web/control.py).
    "/systems/systems/{system_id}/control/service",
    "/systems/systems/{system_id}/control/restart",
    # Dokumentation: „Fehler melden“, „War das hilfreich?“ und Beobachten stehen jedem Leser zu
    # (docs/web/care.py); ohne das Dokument 404.
    "/docs/report/{doc_id:int}",
    "/docs/vote/{doc_id:int}",
    "/docs/watch/{doc_id:int}",
    # Git: Beobachten gilt nur dem eigenen Konto, ebenso die persönlichen Zugriffstoken. Ein
    # Token, das schreibt, bekommt nur die Rolle „Benutzer“ (git/web/tokens.py).
    "/git/r/{name}/watch",
    "/git/tokens/new",
    "/git/tokens/{token_id:int}/revoke",
    # Aufgaben: die eigene Wahl, ob das Board eigene Tickets zeigt (tasks/web/own_tickets.py).
    "/tasks/content",
    # Aufgaben: Wer darf, entscheidet die Aufgabe (verantwortlich, mitwirkend, Leitung des
    # Sachgebiets; tasks/web/context.py), nicht die Rolle allein. Hier gibt es keine Aufgabe,
    # also 404; die Rechte je Aufgabe prüft tests/tasks/test_mitwirkende.py.
    "/tasks/{task_id}/blocked",
    "/tasks/{task_id}/checklist/{item_id}/toggle",
    "/tasks/{task_id}/comments",
    "/tasks/{task_id}/comments/{comment_id}/delete",
    "/tasks/{task_id}/progress",
    "/tasks/{task_id}/status",
    "/tasks/{task_id}/tickets",
    "/tasks/{task_id}/tickets/{number}/delete",
}


def routes_of(app: object, prefix: str = "") -> Iterator[tuple[str, str, str]]:
    """(Methode, Pfad, Name der Funktion) für jede Route, auch in eingehängten Anwendungen."""
    for route in app.routes:  # type: ignore[attr-defined]
        if hasattr(route, "original_router"):
            inner_prefix = prefix + (route.include_context.prefix or "")
            yield from routes_of(route.original_router, inner_prefix)
        elif isinstance(route, Mount):
            inner = route.app
            while not hasattr(inner, "routes") and hasattr(inner, "_app"):
                inner = inner._app
            if hasattr(inner, "routes"):
                yield from routes_of(inner, prefix + route.path)
        elif isinstance(route, Route):
            for method in sorted((route.methods or set()) - {"HEAD", "OPTIONS"}):
                yield method, prefix + route.path, route.endpoint.__name__


def url_for(path: str) -> str:
    path = path.replace("{name}", "team").replace("{kind}", "group")
    return re.sub(r"\{[^}]+\}", "1", path)


@pytest.fixture
def portal(tmp_path: Path) -> Iterator[tuple[PortalHost, list[tuple[str, str, str]]]]:
    env = base_env(tmp_path)
    add_api_token(Path(env["DATABASE_PATH"]), "t" * 40, client="test-voll")
    host = PortalHost(env, start_scheduler=False)
    with TestClient(host, base_url=BASE):
        repository = Repository(Database(Path(env["DATABASE_PATH"])))
        repository.create_user("ohne", TEST_PASSWORD, ROLE_USER, apps=[])
        repository.create_user("liest", TEST_PASSWORD, ROLE_VIEWER)
        repository.create_user("eng", TEST_PASSWORD, ROLE_USER)
        repository.set_teams("eng", ("Team A",), restricted=True)
        routes = sorted(set(routes_of(host._app)))
        yield host, routes


def signed_in(host: PortalHost, username: str) -> TestClient:
    client = TestClient(host, base_url=BASE)
    assert login(client, username).status_code == 303
    return client


def test_the_walk_finds_the_routes(portal) -> None:
    """Schutz gegen einen stillen Leerlauf, etwa nach einem Update von FastAPI."""
    _, routes = portal
    paths = {path for _, path, _ in routes}
    assert len(routes) > 140
    assert {"/admin/settings", "/firewall/servers/{server_id}/rules/edit", "/suggestions"} <= paths
    assert {"/api/v1/systems/report", "/software/products/{product_id}/install"} <= paths
    assert len(APPS) >= 19
    assert all(any(path.startswith(app) for _, path, _ in routes) for app in APPS)


def test_every_route_needs_a_session(portal) -> None:
    host, routes = portal
    client = TestClient(host, base_url=BASE)
    wrong = []
    for method, path, name in routes:
        if (method, path) in PUBLIC or name == "to_slash":
            continue
        response = client.request(method, url_for(path), follow_redirects=False)
        if path.startswith("/api/v1/"):
            ok = response.status_code in (401, 429)
        else:
            ok = response.status_code == 303 and response.headers["location"].startswith("/login")
        if not ok:
            wrong.append((method, path, response.status_code))
    assert wrong == []


def test_no_app_role_means_no_page_of_an_app(portal) -> None:
    """Wer in keiner Anwendung eine Rolle hat, sieht weder sie noch Verwaltung und Listen."""
    host, routes = portal
    client = signed_in(host, "ohne")
    wrong = []
    for method, path, name in routes:
        guarded = path.startswith((*APPS, "/admin/", "/suggestions"))
        if not guarded or name == "to_slash" or "/static" in path:
            continue
        response = client.request(method, url_for(path), follow_redirects=False)
        if response.status_code != 403:
            wrong.append((method, path, response.status_code))
    assert wrong == []


def test_viewer_changes_nothing(portal) -> None:
    """„Nur-Lesen“ bekommt auf jedes POST einer Anwendung 403, auch mit gültigem Token.

    Für alle Anwendungen (``KNOWN_APPS``); bis 4.11.0 nur für fünf.
    """
    host, routes = portal
    client = signed_in(host, "liest")
    token = csrf_from(client.get("/account").text)
    wrong = []
    for method, path, _ in routes:
        if method != "POST" or not path.startswith((*APPS, "/admin/", "/suggestions/")):
            continue
        if path in VIEWER_MAY_POST:
            continue
        response = client.post(url_for(path), data={"csrf_token": token}, follow_redirects=False)
        if response.status_code != 403:
            wrong.append((path, response.status_code))
    assert wrong == []


def test_every_write_needs_the_csrf_token(portal) -> None:
    """Jede schreibende Route (POST, PUT, PATCH, DELETE) außer der API weist ohne Token ab.

    Einen zentralen Riegel gibt es nicht, jede Route prüft selbst (``posted``,
    ``read_form``). Dieser Test ist der Riegel: Eine neue Route ohne Prüfung macht ihn rot.
    """
    host, routes = portal
    client = signed_in(host, "admin")
    wrong = []
    for method, path, _ in routes:
        if method not in WRITE_METHODS or (method, path) in TOKEN_WRITES:
            continue
        response = client.request(method, url_for(path), follow_redirects=False)
        expected = CSRF_OTHER.get(path, 403)
        if response.status_code != expected:
            wrong.append((method, path, response.status_code, expected))
    assert wrong == []


def test_writes_without_csrf_are_only_the_listed_api_routes(portal) -> None:
    """Die Ausnahme oben gilt genau für diese API-Routen, nicht für alles unter /api/v1/."""
    _, routes = portal
    api_writes = {
        (method, path)
        for method, path, _ in routes
        if method in WRITE_METHODS and path.startswith("/api/")
    }
    assert api_writes == TOKEN_WRITES


def test_the_exceptions_still_exist(portal) -> None:
    """Eine Ausnahme für eine Route, die es nicht mehr gibt, wird gestrichen."""
    _, routes = portal
    paths = {path for _, path, _ in routes}
    assert set(CSRF_OTHER) | VIEWER_MAY_POST | {path for _, path in PUBLIC} <= paths


def test_no_number_in_an_address_breaks_a_page(portal) -> None:
    """Jede Adresse mit einer Nummer: zu groß, negativ oder keine ASCII-Ziffer ergibt nie 500.

    Fund des Fuzzers: Eine Nummer jenseits von 2^63 endete in Server / Systeme
    und Software mit ``OverflowError``.
    """
    host, routes = portal
    client = TestClient(host, base_url=BASE, raise_server_exceptions=False)
    assert login(client, "admin").status_code == 303
    wrong = []
    for method, path, _ in routes:
        if method != "GET" or "{" not in path:
            continue
        for value in ("9" * 30, "-1", "0", chr(0x663), chr(0xB2), "1e9", "abc"):
            url = re.sub(r"\{[^}]+\}", value, path)
            status = client.get(url, follow_redirects=False).status_code
            if status >= 500:
                wrong.append((url, status))
    assert wrong == []


def test_a_restricted_user_breaks_no_page(portal) -> None:
    """Seit 3.45.0: Mit Temp-Views vor den Tabellen läuft jede Seite und jedes Formular.

    Ein auf Sachgebiete eingeschränkter Benutzer liest über Views und schreibt gegen Trigger
    (teamscope.py). Eine Abfrage, die an den Views scheitert, ergäbe hier 500.
    """
    host, routes = portal
    client = TestClient(host, base_url=BASE, raise_server_exceptions=False)
    assert login(client, "eng").status_code == 303
    token = csrf_from(client.get("/account").text)
    wrong = []
    for method, path, name in routes:
        if path.startswith("/api/v1/") or name == "to_slash" or "/static" in path:
            continue
        if path in {"/logout", "/account/password"}:
            continue
        url = url_for(path)
        if method == "GET":
            response = client.get(url, follow_redirects=False)
        else:
            response = client.post(url, data={"csrf_token": token}, follow_redirects=False)
        # 502/503: Gegenstelle fehlt im Test (etwa Azure DevOps), nicht die Einschränkung.
        if response.status_code == 500:
            wrong.append((method, path, response.status_code))
    assert wrong == []
