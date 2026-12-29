"""Zentrale API für Skripte (/api/v1) und ihre Übersicht (/api)."""

from __future__ import annotations

import codecs
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.certificates.certparse import parse_certificate_file
from infraportal.certificates.repository import CertificateMetadata
from infraportal.certificates.repository import Repository as CertificateRepository
from infraportal.config import Settings
from infraportal.db import Database
from infraportal.repository import Repository
from infraportal.suggestions import SuggestionStore
from infraportal.web import create_app

from ..certificates.conftest import make_bundle
from ..conftest import (
    FakeWorkItems,
    base_env,
    load_settings_api,
    login,
    only_apps,
    system_suggestion_store,
)

TOKEN = "t" * 40
AUTH = {"Authorization": f"Bearer {TOKEN}"}
RUN = "/api/v1/certmanager/tickets/run"
AZDO_ENV = {
    "AZDO_URL": "https://devops.example.test/Sammlung",
    "CERT_TICKETS_PROJECT": "Projekt B",
    "AZDO_PAT": "pat-geheim",
}


def _settings(tmp_path: Path, **extra: str) -> Settings:
    return load_settings_api({**base_env(tmp_path), **extra})


def _client(settings: Settings, fake: FakeWorkItems | None = None) -> TestClient:
    app = create_app(settings, start_scheduler=False, work_items=fake)
    return TestClient(app, base_url="https://portal.example.test")


def _add_certificate(settings: Settings, cn: str = "bald.example.test", days: int = 10) -> int:
    database = Database(settings.database_path)
    user = Repository(database).create_user(f"u-{cn}", "ein-langes-passwort")
    parsed = parse_certificate_file(
        make_bundle(cn, not_after=datetime.now(UTC) + timedelta(days=days)).leaf_pem
    ).certificate
    return CertificateRepository(database).add_certificate(
        parsed, metadata=CertificateMetadata(), source_filename=None, created_by=user
    )


def test_api_is_off_without_token(tmp_path: Path) -> None:
    with _client(_settings(tmp_path, **AZDO_ENV), FakeWorkItems()) as client:
        response = client.post(RUN, headers=AUTH)
        assert response.status_code == 404
        # Seit 4.0.0 ein Objekt nach RFC 9457 mit fester Kennung (apiformat.py).
        assert response.headers["content-type"] == "application/problem+json"
        assert response.json()["code"] == "api_disabled"
        assert "kein API-Token" in response.json()["detail"]


def test_token_is_required(tmp_path: Path) -> None:
    fake = FakeWorkItems()
    settings = _settings(tmp_path, API_TOKEN=TOKEN, **AZDO_ENV)
    with _client(settings, fake) as client:
        _add_certificate(settings)
        missing = client.post(RUN)
        assert missing.status_code == 401
        assert missing.headers["www-authenticate"] == "Bearer"
        wrong = client.post(RUN, headers={"Authorization": "Bearer " + "x" * 40})
        assert wrong.status_code == 401
        # Eine Sitzung ersetzt das Token nicht.
        assert login(client).status_code == 303
        assert client.post(RUN).status_code == 401
        assert fake.drafts == []


def test_run_tickets(tmp_path: Path) -> None:
    fake = FakeWorkItems()
    settings = _settings(tmp_path, API_TOKEN=TOKEN, **AZDO_ENV)
    with _client(settings, fake) as client:
        cert_id = _add_certificate(settings)

        dry = client.post(RUN + "?dry_run=true", headers=AUTH)
        assert dry.status_code == 200
        assert dry.json()["dry_run"] is True
        assert [item["name"] for item in dry.json()["created"]] == ["bald.example.test"]
        assert fake.drafts == []

        run = client.post(RUN, headers=AUTH)
        assert run.status_code == 200
        body = run.json()
        assert body["created"][0]["certificate_id"] == cert_id
        assert body["created"][0]["work_item_id"] == 5001
        assert body["created"][0]["url"].endswith("/Projekt%20B/_workitems/edit/5001/")
        assert body["failed"] == []
        assert body["not_attempted"] == 0
        assert TOKEN not in run.text
        assert "pat-geheim" not in run.text

        # Ein zweiter Aufruf legt nichts doppelt an.
        assert client.post(RUN, headers=AUTH).json()["created"] == []
        assert len(fake.drafts) == 1


def test_run_tickets_failure_and_throttle(tmp_path: Path) -> None:
    fake = FakeWorkItems(fail_on="bald.example.test")
    settings = _settings(tmp_path, API_TOKEN=TOKEN, **AZDO_ENV)
    with _client(settings, fake) as client:
        _add_certificate(settings)
        failed = client.post(RUN, headers=AUTH)
        assert failed.status_code == 502
        assert failed.json()["failed"][0]["error"].startswith("Azure DevOps antwortete")
        # Seit 4.0.0: auch dieser Fehler im einheitlichen Format, das
        # Ergebnis des Laufs steht daneben (Erweiterungsfelder nach RFC 9457).
        assert failed.headers["content-type"] == "application/problem+json"
        problem = failed.json()
        assert problem["code"] == "upstream_failed"
        assert problem["status"] == 502
        assert problem["type"] == "about:blank"
        assert problem["title"] == "Bad Gateway"
        assert problem["detail"] == "Azure DevOps hat 1 Ticket(s) nicht angelegt"
        assert problem["dry_run"] is False
        assert problem["not_attempted"] == 0

        for _ in range(10):
            assert client.post(RUN).status_code == 401
        assert client.post(RUN, headers=AUTH).status_code == 429


def test_run_tickets_without_azure_devops(tmp_path: Path) -> None:
    with _client(_settings(tmp_path, API_TOKEN=TOKEN)) as client:
        response = client.post(RUN, headers=AUTH)
        assert response.status_code == 404
        assert "AZDO_URL" in response.json()["detail"]


def test_disabled_app_has_no_endpoints(tmp_path: Path) -> None:
    settings = _settings(tmp_path, API_TOKEN=TOKEN, **only_apps("firewall"), **AZDO_ENV)
    with _client(settings, FakeWorkItems()) as client:
        assert client.post(RUN, headers=AUTH).status_code == 404
        assert login(client).status_code == 303
        page = client.get("/api").text
        assert RUN not in page
        assert "/api/v1/firewall/" in page


def test_overview_lists_endpoints(tmp_path: Path) -> None:
    settings = _settings(tmp_path, API_TOKEN=TOKEN, BASE_URL="https://portal.example.test")
    with _client(settings) as client:
        redirect = client.get("/api", follow_redirects=False)
        assert redirect.status_code == 303
        assert redirect.headers["location"] == "/login?next=%2Fapi"
        assert client.get("/api/openapi.json", follow_redirects=False).status_code == 303

        assert login(client).status_code == 303
        page = client.get("/api")
        assert page.status_code == 200
        assert 'href="/api" aria-current="page"' in page.text
        assert "POST" in page.text
        assert RUN in page.text
        assert "Tickets für bald ablaufende Zertifikate anlegen" in page.text
        assert "dry_run" in page.text
        assert "Authorization: Bearer" in page.text
        assert f'"https://portal.example.test{RUN}"' in page.text
        # Ein Kasten, je Anwendung eine Zeile, darin je Endpunkt eine Zeile.
        assert page.text.count('class="card') == 1
        assert '<section class="api-app" id="api-certmanager">' in page.text
        assert '<details class="api-app-fold" data-fold="api-certmanager">' in page.text
        assert '<details class="endpoint">' in page.text
        assert '<details class="endpoint" open>' not in page.text
        opened = client.get("/api?open=all").text
        assert '<details class="api-app-fold" open>' in opened
        assert '<details class="endpoint" open>' in opened
        assert 'data-fold="' not in opened, "sonst öffnet fold.js nach „Alle zuklappen“ wieder"
        # Anmeldung und Fehler stehen in einem eigenen Reiter.
        assert "Kennungen der Fehler" not in page.text
        start = client.get("/api?tab=anmeldung")
        assert start.status_code == 200
        assert 'href="/api?tab=anmeldung" aria-current="page"' in start.text
        assert "Authorization: Bearer &lt;Token&gt;" in start.text
        assert "Kennungen der Fehler" in start.text
        assert "token_expired" in start.text
        assert 'class="api-app"' not in start.text
        # „Die API ist aus“ steht seit 4.0.0 auch in der Tabelle der Fehlerkennungen.
        assert "Es gibt noch kein API-Token" not in page.text
        assert TOKEN not in page.text

        schema = client.get("/api/openapi.json").json()
        assert schema["servers"] == [{"url": "/api/v1"}]
        operation = schema["paths"]["/certmanager/tickets/run"]["post"]
        assert operation["security"] == [{"HTTPBearer": []}]
        assert set(operation["responses"]) >= {"200", "401", "404", "429", "502"}


def test_overview_says_when_api_is_off(tmp_path: Path) -> None:
    with _client(_settings(tmp_path)) as client:
        assert login(client).status_code == 303
        assert "Die API ist aus: Es gibt noch kein API-Token" in client.get("/api").text


# --- Vorschlagslisten ------------------------------------------------------------------------

IMPORT = "/api/v1/suggestions/system"
# Seit 1.34.0 ist die Liste „Server / System“ die Liste der Systeme und nimmt nur FQDN an.
# Duplikate mit Umlauten und Kodierungen prüft deshalb eine gewöhnliche Liste.
TEAM_IMPORT = "/api/v1/suggestions/team"


def _values(settings: Settings, field: str = "system") -> list[str]:
    store = SuggestionStore(Database(settings.database_path), settings.enabled_apps)
    return store.for_forms()[field]


def test_import_never_creates_duplicates(tmp_path: Path) -> None:
    settings = _settings(tmp_path, API_TOKEN=TOKEN)
    with _client(settings) as client:
        first = client.post(
            TEAM_IMPORT,
            headers=AUTH,
            content="web01\nWEB01\n  web02  \n\ndb  01\nMÜNCHEN01\nmünchen01\n".encode(),
        )
        assert first.status_code == 200
        assert first.json() == {"received": 6, "added": 4, "already_present": 2}
        assert _values(settings, "team") == ["db 01", "MÜNCHEN01", "web01", "web02"] or set(
            _values(settings, "team")
        ) == {"db 01", "MÜNCHEN01", "web01", "web02"}

        # Beliebig oft wiederholbar, vorhandene Schreibweise bleibt.
        again = client.post(TEAM_IMPORT, headers=AUTH, content="WEB01\nweb03\nmünchen01\n".encode())
        assert again.json() == {"received": 3, "added": 1, "already_present": 2}
        values = _values(settings, "team")
        assert "web01" in values
        assert "WEB01" not in values
        assert "münchen01" not in values
        assert len(values) == 5

        # Server / System: dieselbe Duplikatprüfung, gespeichert wird klein geschrieben.
        systems = client.post(
            IMPORT,
            headers=AUTH,
            content=b"web01.example.org\nWEB01.Example.Org\n  web02.example.org  \n",
        )
        assert systems.status_code == 200
        assert systems.json() == {"received": 3, "added": 2, "already_present": 1}
        assert sorted(_values(settings)) == ["web01.example.org", "web02.example.org"]
        again = client.post(IMPORT, headers=AUTH, content=b"WEB01.EXAMPLE.ORG\nweb03.example.org\n")
        assert again.json() == {"received": 2, "added": 1, "already_present": 1}
        assert sorted(_values(settings)) == [
            "web01.example.org",
            "web02.example.org",
            "web03.example.org",
        ]
        # Ein Kurzname ist kein System: Der ganze Import wird abgelehnt.
        short = client.post(IMPORT, headers=AUTH, content=b"web04.example.org\nweb05\n")
        assert short.status_code == 400
        assert "„web05“ ist kein vollständiger Name (FQDN)" in short.json()["detail"]
        assert len(_values(settings)) == 3


def test_import_and_portal_share_the_duplicate_check(tmp_path: Path) -> None:
    settings = _settings(tmp_path, API_TOKEN=TOKEN)
    with _client(settings) as client:
        assert client.post(IMPORT, headers=AUTH, content=b"WEB01.Example.Org\n").status_code == 200
        store = system_suggestion_store(Database(settings.database_path), settings.enabled_apps)
        assert store.add("system", ["web01.example.org"]) == 0
        assert store.add("system", ["SRV01.Example.Org"]) == 1
        # Seit 1.34.0 nimmt die Liste der Systeme nur FQDN an, auch beim Umbenennen.
        with pytest.raises(ValueError, match=r"kein vollständiger Name \(FQDN\)"):
            store.add("system", ["Köln"])
        with pytest.raises(ValueError, match=r"kein vollständiger Name \(FQDN\)"):
            store.rename("system", "srv01.example.org", "münchen", apply_to_records=False)
        # Ein vorhandener neuer Name führt keinen zweiten Eintrag ein.
        store.rename("system", "fehlt", "SRV01.EXAMPLE.ORG", apply_to_records=False)
        assert sorted(store.for_forms()["system"]) == ["srv01.example.org", "web01.example.org"]
        # Umbenennen auf einen vorhandenen Namen führt beide Systeme zusammen.
        assert (
            store.rename("system", "web01.example.org", "SRV01.EXAMPLE.ORG", apply_to_records=True)
            == 0
        )
        assert store.for_forms()["system"] == ["srv01.example.org"]

        assert store.add("team", ["MÜNCHEN", "Köln"]) == 2
        store.rename("team", "Köln", "münchen", apply_to_records=False)
        assert sorted(v.casefold() for v in store.for_forms()["team"]) == ["münchen"]
        store.rename("team", "fehlt", "MÜNCHEN", apply_to_records=False)
        assert len(store.for_forms()["team"]) == 1


def test_import_is_all_or_nothing(tmp_path: Path) -> None:
    settings = _settings(tmp_path, API_TOKEN=TOKEN)
    with _client(settings) as client:
        bad = client.post(
            IMPORT, headers=AUTH, content=b"web01.example.org\n\nweb,02.example.org\n"
        )
        assert bad.status_code == 400
        assert bad.json()["detail"].startswith("Zeile 3:")
        assert _values(settings) == []
        long_line = client.post(IMPORT, headers=AUTH, content=b"x" * 254)
        assert long_line.json()["detail"].startswith("Zeile 1:")
        assert client.post(IMPORT, headers=AUTH, content=b" \n\n").status_code == 400


def test_import_encodings_and_limits(tmp_path: Path) -> None:
    settings = _settings(tmp_path, API_TOKEN=TOKEN)
    with _client(settings) as client:
        for content, expected in (
            ("\ufeffa-utf8\r\n".encode(), "a-utf8"),
            ("b-ümlaut\r\n".encode("utf-16"), "b-ümlaut"),
        ):
            assert client.post(TEAM_IMPORT, headers=AUTH, content=content).json()["added"] == 1
            assert expected in _values(settings, "team")
        bom = codecs.BOM_UTF8 + b"A-UTF8.Example.Org" + bytes((13, 10))
        assert client.post(IMPORT, headers=AUTH, content=bom).json()["added"] == 1
        assert _values(settings) == ["a-utf8.example.org"]
        latin = client.post(TEAM_IMPORT, headers=AUTH, content="Köln".encode("latin-1"))
        assert latin.status_code == 400
        big = client.post(IMPORT, headers=AUTH, content=b"a\n" * (600 * 1024))
        assert big.status_code == 413


def test_import_needs_token_and_known_list(tmp_path: Path) -> None:
    settings = _settings(tmp_path, API_TOKEN=TOKEN, **only_apps("firewall"))
    with _client(settings) as client:
        assert client.post(IMPORT, content=b"web01").status_code == 401
        # Art gehört zum Zertifikatsinventar, das hier abgewählt ist.
        kind = client.post("/api/v1/suggestions/kind", headers=AUTH, content=b"Intern\n")
        assert kind.status_code == 404
        # Server / System nutzen beide Anwendungen.
        assert (
            client.post(IMPORT, headers=AUTH, content=b"web01.example.org\n").json()["added"] == 1
        )
        assert login(client).status_code == 303
        page = client.get("/api").text
        assert "/api/v1/suggestions/{name}" in page
        assert "Vorschlagsliste aus einer Textdatei" in page


# --- Lesen, z. B. für Grafana ----------------------------------------------------------------

READ_TOKEN = "r" * 40
READ_AUTH = {"Authorization": f"Bearer {READ_TOKEN}"}
LIST = "/api/v1/certmanager/certificates"


def _read_settings(tmp_path: Path, **extra: str) -> Settings:
    return _settings(tmp_path, API_TOKEN=TOKEN, API_READ_TOKEN=READ_TOKEN, **extra)


def test_read_token_may_only_read(tmp_path: Path) -> None:
    fake = FakeWorkItems()
    settings = _read_settings(tmp_path, **AZDO_ENV)
    with _client(settings, fake) as client:
        _add_certificate(settings)
        assert client.get(LIST, headers=READ_AUTH).status_code == 200
        assert client.get(LIST, headers=AUTH).status_code == 200
        assert client.get(LIST).status_code == 401
        assert client.post(RUN, headers=READ_AUTH).status_code == 403
        assert client.post(IMPORT, headers=READ_AUTH, content=b"web01").status_code == 403
        assert fake.drafts == []
        assert _values(settings) == []
        # Das Lese-Token öffnet keine Seite des Portals.
        page = client.get("/certmanager/", headers=READ_AUTH, follow_redirects=False)
        assert page.status_code == 303


def test_read_token_alone_turns_on_only_reading(tmp_path: Path) -> None:
    settings = _settings(tmp_path, API_READ_TOKEN=READ_TOKEN)
    with _client(settings) as client:
        assert client.get(LIST, headers=READ_AUTH).status_code == 200
        assert client.post(RUN, headers=READ_AUTH).status_code == 403


def test_api_off_without_any_token(tmp_path: Path) -> None:
    with _client(_settings(tmp_path)) as client:
        assert client.get(LIST, headers=READ_AUTH).status_code == 404


def test_certificate_list(tmp_path: Path) -> None:
    settings = _read_settings(tmp_path, BASE_URL="https://portal.example.test", **AZDO_ENV)
    fake = FakeWorkItems()
    with _client(settings, fake) as client:
        soon = _add_certificate(settings, "bald.example.test", days=5)
        later = _add_certificate(settings, "spaeter.example.test", days=200)
        middle = _add_certificate(settings, "mitte.example.test", days=20)
        client.post(RUN, headers=AUTH)

        all_items = client.get(LIST, headers=READ_AUTH).json()
        assert [item["id"] for item in all_items] == [soon, middle, later]
        first = all_items[0]
        assert first["name"] == "bald.example.test"
        assert first["state"] == "critical"
        assert first["days_remaining"] in (4, 5)
        assert first["ticket_id"] == 5001
        assert first["ticket_url"].endswith("/Projekt%20B/_workitems/edit/5001/")
        assert first["url"] == f"https://portal.example.test/certmanager/certificates/{soon}"
        assert all_items[1]["state"] == "warning"
        assert all_items[2]["state"] == "ok"
        assert all_items[2]["ticket_id"] is None
        for forbidden in ("pem", "notes", "workflow"):
            assert forbidden not in first

        near = client.get(LIST + "?expiring_within_days=45", headers=READ_AUTH).json()
        assert [item["id"] for item in near] == [soon, middle]
        assert client.get(LIST + "?expiring_within_days=-1", headers=READ_AUTH).status_code == 422


def _states(tmp_path: Path, **env: str) -> dict[str, tuple[str, str]]:
    settings = _read_settings(tmp_path, **env)
    with _client(settings) as client:
        for name, days in (("woche", 5), ("monat", 20), ("quartal", 45), ("jahr", 200)):
            _add_certificate(settings, f"{name}.example.test", days=days)
        items = client.get(LIST, headers=READ_AUTH).json()
        page = client.get("/login")  # die Oberfläche läuft mit denselben Einstellungen
        assert page.status_code == 200
    return {item["name"].split(".")[0]: (item["state"], item["state_title"]) for item in items}


def test_certificate_state_with_the_default_thresholds(tmp_path: Path) -> None:
    """Mit der Vorgabe (30, 14, 7, 1) bleibt die Ausgabe, wie sie bis 4.11.0 war."""
    assert _states(tmp_path) == {
        "woche": ("critical", "Ablauf in 7 Tagen"),
        "monat": ("warning", "Ablauf in 30 Tagen"),
        "quartal": ("ok", "in Ordnung"),
        "jahr": ("ok", "in Ordnung"),
    }


def test_certificate_state_follows_the_largest_threshold(tmp_path: Path) -> None:
    """Bis 4.11.0 rechnete die API fest mit 30 Tagen, die Oberfläche mit der größten
    Warnschwelle: 45 Tage Rest waren dort „Warnung“ und hier „ok“."""
    assert _states(tmp_path, NOTIFY_THRESHOLDS_DAYS="60,14") == {
        "woche": ("critical", "Ablauf in 7 Tagen"),
        "monat": ("warning", "Ablauf in 60 Tagen"),
        "quartal": ("warning", "Ablauf in 60 Tagen"),
        "jahr": ("ok", "in Ordnung"),
    }
    (tmp_path / "kurz").mkdir()
    short = _states(tmp_path / "kurz", NOTIFY_THRESHOLDS_DAYS="10")
    assert short["monat"] == ("ok", "in Ordnung")


def test_certificate_list_hides_inactive_unless_asked(tmp_path: Path) -> None:
    settings = _read_settings(tmp_path)
    with _client(settings) as client:
        cert = _add_certificate(settings, "alt.example.test", days=5)
        repository = CertificateRepository(Database(settings.database_path))
        repository.set_archived(cert, True)
        assert client.get(LIST, headers=READ_AUTH).json() == []
        items = client.get(LIST + "?include_inactive=true", headers=READ_AUTH).json()
        assert [item["id"] for item in items] == [cert]
        assert items[0]["archived"] is True


def test_certificate_list_carries_applications(tmp_path: Path) -> None:
    """Seit 1.29.0: Feld Anwendung in der Liste für Dashboards."""
    settings = _settings(tmp_path, API_READ_TOKEN=READ_TOKEN)
    with _client(settings) as client:
        cert_id = _add_certificate(settings)
        repository = CertificateRepository(Database(settings.database_path))
        repository.update_metadata(cert_id, CertificateMetadata(applications="P01, Q01"))
        body = client.get(LIST, headers=READ_AUTH).json()
        entry = next(item for item in _entries(body) if item["id"] == cert_id)
        assert entry["applications"] == "P01, Q01"


def _entries(body: object) -> list[dict]:
    """Die Liste der Zertifikate, egal ob die Antwort eine Liste oder ein Objekt damit ist."""
    if isinstance(body, list):
        return body
    assert isinstance(body, dict)
    return next(value for value in body.values() if isinstance(value, list))


def test_busy_database_is_503_json_with_retry_after(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Bis 3.70.2: 500, ``text/plain``, „Internal Server Error“, kein
    ``Retry-After``. Die API ist eine eigene Anwendung; die 503-Behandlung der Oberfläche greift
    in ihr nicht."""
    import sqlite3

    from infraportal.software.repository import SoftwareRepository
    from infraportal.ui.kit import BUSY_MESSAGE, RETRY_AFTER_SECONDS

    path = tmp_path / "sperre.sqlite3"
    holder = sqlite3.connect(path, isolation_level=None)
    other = sqlite3.connect(path, timeout=0, isolation_level=None)
    try:
        holder.execute("CREATE TABLE t (x)")
        holder.execute("BEGIN EXCLUSIVE")
        with pytest.raises(sqlite3.OperationalError) as caught:
            other.execute("INSERT INTO t VALUES (1)")
    finally:
        holder.close()
        other.close()
    locked = caught.value
    token = "r" * 40
    settings = load_settings_api({**base_env(tmp_path), "API_READ_TOKEN": token})
    app = create_app(settings, start_scheduler=False)
    auth = {"Authorization": f"Bearer {token}"}

    def busy(self: object) -> list[object]:
        raise locked

    def broken(self: object) -> list[object]:
        raise sqlite3.OperationalError("no such table: fehlt")

    with TestClient(
        app, base_url="https://portal.example.test", raise_server_exceptions=False
    ) as api:
        monkeypatch.setattr(SoftwareRepository, "list_products", busy)
        response = api.get("/api/v1/software/products", headers=auth)
        assert response.status_code == 503
        assert response.headers["retry-after"] == str(RETRY_AFTER_SECONDS)
        assert response.json() == {
            "type": "about:blank",
            "title": "Service Unavailable",
            "status": 503,
            "code": "database_busy",
            "detail": BUSY_MESSAGE,
        }
        # Jeder andere Datenbankfehler bleibt ein Fehler des Portals.
        monkeypatch.setattr(SoftwareRepository, "list_products", broken)
        assert api.get("/api/v1/software/products", headers=auth).status_code == 500
