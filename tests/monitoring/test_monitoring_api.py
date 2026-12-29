"""Monitoring-API für Dashboards (seit 2.14.0): Übersicht, Zustand, Laufwerke, Ordner, Reiter."""

from __future__ import annotations

import importlib.util
import json
import re
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal import __version__
from infraportal.certificates.certparse import parse_certificate_file
from infraportal.certificates.repository import CertificateMetadata
from infraportal.certificates.repository import Repository as CertificateRepository
from infraportal.config import Settings
from infraportal.db import Database
from infraportal.repository import Repository
from infraportal.web import create_app

from ..certificates.conftest import make_bundle
from ..conftest import base_env, load_settings_api, login, only_apps
from ..systems.conftest import report

TOKEN = "t" * 40
READ = "r" * 40
AUTH = {"Authorization": f"Bearer {TOKEN}"}
READ_AUTH = {"Authorization": f"Bearer {READ}"}
GRAFANA = Path(__file__).resolve().parents[2] / "deploy" / "grafana"
DASHBOARDS = Path(__file__).resolve().parents[2] / "src/infraportal/monitoring/dashboards"
NEW_PATHS = (
    "/api/v1/overview",
    "/api/v1/systems/health",
    "/api/v1/systems/disks",
    "/api/v1/systems/disks/history",
    "/api/v1/systems/folders",
)


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return load_settings_api(
        {
            **base_env(tmp_path),
            "API_TOKEN": TOKEN,
            "API_READ_TOKEN": READ,
            "BASE_URL": "https://portal.example.test",
        }
    )


@pytest.fixture
def client(settings: Settings):
    app = create_app(settings, start_scheduler=False)
    with TestClient(app, base_url="https://portal.example.test") as test_client:
        yield test_client


def _disk(name: str, size: int, free: int) -> dict:
    return {"name": name, "size": str(size), "free": str(free)}


def _send(client: TestClient, **changes: object) -> None:
    # Update von heute: Das feste Datum aus ``report`` gilt nach dem nächsten Patchday samt
    # Karenz als „Patchday fehlt“ (sonst werden die Tests rot).
    data = report(**changes)
    if "os" not in changes:
        data["os"] = {**data["os"], "last_update": datetime.now(UTC).date().isoformat()}
    answer = client.post("/api/v1/systems/report", headers=AUTH, json=data)
    assert answer.status_code == 200, answer.text


def test_the_read_token_reads_and_no_token_is_refused(client: TestClient) -> None:
    for path in NEW_PATHS:
        assert client.get(path).status_code == 401, path
        assert client.get(path, headers=READ_AUTH).status_code == 200, path
        assert client.get(path, headers=AUTH).status_code == 200, path


def test_overview_counts_like_the_lists(client: TestClient) -> None:
    empty = client.get("/api/v1/overview", headers=READ_AUTH).json()
    assert empty["portal_version"] == __version__
    assert (empty["systems"], empty["certificates"], empty["firewall_rules"]) == (0, 0, 0)

    _send(client, name="web01.firma.example", disks=[_disk("C:", 1000, 50)])
    _send(client, name="db01.firma.example", disks=[_disk("C:", 1000, 800)])
    overview = client.get("/api/v1/overview", headers=READ_AUTH).json()
    assert (overview["systems"], overview["systems_with_data"]) == (2, 2)
    assert overview["systems_disk_full"] == 1
    assert overview["systems_attention"] == 1
    assert overview["systems_stale"] == 0
    health = client.get("/api/v1/systems/health", headers=READ_AUTH).json()
    assert sum(1 for row in health if row["attention"]) == overview["systems_attention"]


def test_an_app_that_is_off_reports_null(tmp_path: Path) -> None:
    settings = load_settings_api(
        {**base_env(tmp_path), "API_TOKEN": TOKEN, **only_apps("firewall")}
    )
    with TestClient(create_app(settings, start_scheduler=False)) as client:
        overview = client.get("/api/v1/overview", headers=AUTH).json()
    assert overview["firewall_servers"] == 0
    assert overview["certificates"] is None
    assert overview["systems"] is None
    assert overview["software_updates"] is None


def test_health_names_the_issues_and_links_to_the_portal(client: TestClient) -> None:
    _send(client, name="web01.firma.example", disks=[_disk("C:", 1000, 50), _disk("D:", 1000, 900)])
    _send(client, name="db01.firma.example", disks=[_disk("C:", 1000, 800)])
    rows = {r["name"]: r for r in client.get("/api/v1/systems/health", headers=READ_AUTH).json()}
    full = rows["web01.firma.example"]
    assert (full["disk"], full["disk_used_percent"], full["disk_full"]) == ("C:", 95, True)
    assert full["attention"] is True
    assert full["issues"] == "Laufwerk voll"
    assert full["url"] == f"https://portal.example.test/systems/systems/{full['id']}"
    assert full["inventory_title"] == "extern"
    assert full["report_age_days"] == 0
    assert full["patch_state"] in {"missing", "reboot", "current", "unknown"}
    assert rows["db01.firma.example"]["attention"] is False

    only = client.get("/api/v1/systems/health?attention=true", headers=READ_AUTH).json()
    assert [row["name"] for row in only] == ["web01.firma.example"]


def test_a_stale_report_is_an_issue(client: TestClient, settings: Settings) -> None:
    _send(client, name="web01.firma.example")
    old = (datetime.now(UTC) - timedelta(days=9)).strftime("%Y-%m-%dT%H:%M:%SZ")
    with closing(sqlite3.connect(settings.database_path)) as conn, conn:
        conn.execute("UPDATE systems SET last_report_at = ?", (old,))
    row = client.get("/api/v1/systems/health", headers=READ_AUTH).json()[0]
    assert (row["stale"], row["report_age_days"], row["issues"]) == (True, 9, "Meldung veraltet")
    assert client.get("/api/v1/overview", headers=READ_AUTH).json()["systems_stale"] == 1


def test_disks_are_flat_and_the_fullest_comes_first(client: TestClient) -> None:
    _send(
        client, name="web01.firma.example", disks=[_disk("C:", 1000, 50), _disk("D:", 2000, 1800)]
    )
    _send(client, name="db01.firma.example", disks=[_disk("C:", 1000, 500)])
    rows = client.get("/api/v1/systems/disks", headers=READ_AUTH).json()
    assert [(r["system"], r["disk"], r["used_percent"]) for r in rows] == [
        ("web01.firma.example", "C:", 95),
        ("db01.firma.example", "C:", 50),
        ("web01.firma.example", "D:", 10),
    ]
    assert rows[0]["used_bytes"] == 950
    # Eine Messung reicht nicht für eine Prognose: keine Zahl, aber ein Grund.
    assert rows[0]["forecast_days"] is None
    assert rows[0]["forecast_note"]


def test_disk_history_by_range_and_server(client: TestClient) -> None:
    _send(client, name="web01.firma.example", disks=[_disk("C:", 1000, 400)])
    _send(client, name="db01.firma.example", disks=[_disk("C:", 1000, 900)])
    rows = client.get("/api/v1/systems/disks/history", headers=READ_AUTH).json()
    assert {(r["system"], r["disk"], r["used_percent"]) for r in rows} == {
        ("web01.firma.example", "C:", 60.0),
        ("db01.firma.example", "C:", 10.0),
    }
    assert rows[0]["series"] in {"web01.firma.example C:", "db01.firma.example C:"}
    one = client.get(
        "/api/v1/systems/disks/history?system=WEB01.firma.example", headers=READ_AUTH
    ).json()
    assert [r["system"] for r in one] == ["web01.firma.example"]
    # Grafana schickt für „alle“ den Wert der Variablen: Ein Stern heißt alle Server.
    assert len(client.get("/api/v1/systems/disks/history?system=*", headers=READ_AUTH).json()) == 2
    now = int(datetime.now(UTC).timestamp() * 1000)
    window = f"from={now - 3_600_000}&to={now + 60_000}"
    assert len(client.get(f"/api/v1/systems/disks/history?{window}", headers=READ_AUTH).json()) == 2
    past = f"from={now - 7_200_000}&to={now - 3_600_000}"
    assert client.get(f"/api/v1/systems/disks/history?{past}", headers=READ_AUTH).json() == []
    assert client.get("/api/v1/systems/disks/history?days=0", headers=READ_AUTH).status_code == 422
    assert client.get("/api/v1/systems/disks/history?from=-1", headers=READ_AUTH).status_code == 422


def test_folders_are_flat_and_the_largest_comes_first(client: TestClient) -> None:
    folders = [
        {"path": "C:\\Temp", "exists": True, "size": "100", "files": "2", "complete": True},
        {"path": "C:\\Install", "exists": True, "size": "9000", "files": "7", "complete": False,
         "reason": "time"},
    ]  # fmt: skip
    _send(client, name="web01.firma.example", folders=folders)
    rows = client.get("/api/v1/systems/folders", headers=READ_AUTH).json()
    assert [(r["system"], r["path"], r["size_bytes"], r["reason"]) for r in rows] == [
        ("web01.firma.example", "C:\\Install", 9000, "time"),
        ("web01.firma.example", "C:\\Temp", 100, ""),
    ]


def test_certificates_carry_month_and_state_in_words(
    client: TestClient, settings: Settings
) -> None:
    database = Database(settings.database_path)
    user = Repository(database).create_user("zert", "ein-langes-passwort")
    not_after = datetime.now(UTC) + timedelta(days=20)
    bundle = make_bundle("app.firma.example", not_after=not_after)
    CertificateRepository(database).add_certificate(
        parse_certificate_file(bundle.leaf_pem).certificate,
        metadata=CertificateMetadata(),
        source_filename=None,
        created_by=user,
    )
    rows = client.get("/api/v1/certmanager/certificates", headers=READ_AUTH).json()
    assert len(rows) == 1
    assert rows[0]["not_after_month"] == not_after.strftime("%Y-%m")
    assert (rows[0]["state"], rows[0]["state_title"]) == ("warning", "Ablauf in 30 Tagen")
    overview = client.get("/api/v1/overview", headers=READ_AUTH).json()
    assert (overview["certificates"], overview["certificates_warning"]) == (1, 1)


def test_the_api_page_lists_endpoints_by_application(client: TestClient) -> None:
    """Seit 4.0.0 ein Reiter „Endpunkte“ mit einem Abschnitt je Anwendung, wie die Tokens; jeder
    Endpunkt nennt, ob er liest oder schreibt. Bis 3.x zwei Reiter nach der Methode."""
    assert login(client).status_code == 303
    page = client.get("/api").text
    assert 'href="/api" aria-current="page">Endpunkte' in page
    assert "Funktionale API" not in page
    assert "Monitoring-API</a>" not in page
    assert '<h2 class="endpoints-title">Endpunkte nach Anwendung</h2>' in page
    for path in (*NEW_PATHS, "/api/v1/systems/report", "/api/v1/overview"):
        assert path in page
    # Abschnitte in der Reihenfolge der Tokens, Portal zuerst. Seit 2026-12-23 ist jede
    # Anwendung eine Zeile, die aufklappt; sie ersetzt die Sprungliste.
    assert page.index('id="api-portal"') < page.index('id="api-systems"')
    row = page[page.index('<section class="api-app" id="api-systems">') :]
    row = row[: row.index("</summary>")]
    assert '<details class="api-app-fold" data-fold="api-systems">' in row
    assert '<span class="api-app-title">Server / Systeme</span>' in row
    assert '<span class="tab-count">' in row
    assert "/api/v1/overview, /suggestions" in page
    # Das Recht folgt der Prüfung der Route: GET /systems/checks gehört zum Heartbeat-Lauf.
    systems = page[page.index('id="api-systems"') :]
    checks = systems[: systems.index("/api/v1/systems/checks</span>")]
    assert checks.rsplit('<span class="access ', 1)[1].startswith('access-write">schreibt')
    health = systems[: systems.index("/api/v1/systems/health</span>")]
    assert health.rsplit('<span class="access ', 1)[1].startswith('access-read">liest')
    assert 'href="/api?open=all"' in page
    assert 'href="/api">Alle zuklappen' in client.get("/api?open=all").text
    # Alte Adressen der Reiter landen bei den Endpunkten.
    for old in ("monitoring", "funktional", "x"):
        assert "Endpunkte nach Anwendung</h2>" in client.get(f"/api?tab={old}").text


# --- Dashboards -----------------------------------------------------------------------------


def _generator():
    spec = importlib.util.spec_from_file_location("erzeugen", GRAFANA / "erzeugen.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_dashboard_files_match_their_generator() -> None:
    generator = _generator()
    for name, build in generator.DASHBOARDS.items():
        assert (DASHBOARDS / name).read_text(encoding="utf-8") == generator.render(build), name


def _expressions(board: dict):
    for item in board["panels"]:
        for target in item.get("targets", []):
            yield item["title"], target["datasource"], target["expr"]
    for variable in board["templating"]["list"]:
        if variable["type"] == "query":
            yield "Variable " + variable["name"], variable["datasource"], variable["definition"]


def test_dashboards_only_use_series_the_portal_delivers() -> None:
    """Seit 3.4.0 lesen die Dashboards Prometheus. Adresse und Anmeldung stehen in der
    Datenquelle; jede Reihe ``portal_*``, die eine Abfrage nennt, liefert das Portal auch."""
    from datetime import UTC, datetime

    from infraportal.automic.config import AutomicSettings
    from infraportal.automic.evaluate import Evaluation
    from infraportal.automic.metrics import automic_families
    from infraportal.licenses.evaluate import Evaluation as LicenseEvaluation
    from infraportal.licenses.metrics import license_families
    from infraportal.monitoring import metrics, metrics_extra
    from infraportal.sap.config import SapSettings
    from infraportal.sap.metrics import sap_families

    delivered = metrics.collect(
        metrics.MetricSources(
            list_view=lambda: type("View", (), {"systems": []})(),
            certificates_due=lambda now: [],
            endpoints=lambda: [],
            certificate_rows=lambda: [],
            monitor_rows=lambda: [],
            software_updates=lambda: [],
            external_probes=lambda: metrics.ExternalRows(results=[], collectors=[]),
            maintenance=lambda now: [],
            vulnerabilities=lambda: metrics.VulnerabilityRows(
                open=[], fixed=[], last_success=None, limit=0
            ),
            # Seit 3.25.0 bzw. 3.29.0: AD-Gruppen, Ticket-Übersicht, Reifegrad.
            ad_groups=lambda now: [],
            extra=(
                lambda now: metrics_extra.ticket_families(metrics_extra.TicketRows()),
                lambda now: metrics_extra.maturity_families(metrics_extra.MaturityRows()),
                # Seit 3.40.0: Automic.
                lambda now: automic_families(
                    Evaluation(now=now, fetched=True),
                    AutomicSettings(url="https://a.example.test/ae/api/v1", client=1, token="t"),
                ),
                # Seit 3.41.0: Lizenzen und Zugänge.
                lambda now: license_families(LicenseEvaluation()),
                # Seit 3.45.0: SAP.
                lambda now: sap_families([], SapSettings(), now),
                # Seit 3.60.0: Auslastung der Server.
                lambda now: metrics_extra.load_families([]),
            ),
        ),
        datetime.now(UTC),
    )
    known = set(re.findall(r"^# TYPE (portal_[a-z_]+) ", delivered, re.M))
    seen = 0
    names = set()
    for name in _generator().DASHBOARDS:
        text = (DASHBOARDS / name).read_text(encoding="utf-8")
        assert "http://" not in text, name
        assert "https://" not in text, name
        assert "infinity" not in text, name
        board = json.loads(text)
        assert board["templating"]["list"][0]["type"] == "datasource"
        assert board["templating"]["list"][0]["query"] == "prometheus"
        assert board["uid"] not in names
        names.add(board["uid"])
        for title, datasource, expression in _expressions(board):
            assert datasource == {"type": "prometheus", "uid": "${datasource}"}, (name, title)
            for series in re.findall(r"portal_[a-z_]+", expression):
                assert series in known, (name, title, series)
                seen += 1
    assert seen > 50
    assert len(names) == 13  # seit 3.29.0 mit Tickets, Reifegrad, AD-Gruppen; 3.40.0 Automic;
    # 3.41.0 Lizenzen und Zugänge; 3.45.0 SAP
