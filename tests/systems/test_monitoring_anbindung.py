"""Was Server / Systeme vom Monitoring zeigt und annimmt: Zulieferer der Meldung, Erreichbarkeit.

Hält fest, was die Meldung eines Servers zum Feld ``collector`` antwortet und was die Seite eines
Servers in den Abschnitten „Erreichbarkeit“ und „Wartungsfenster“ zeigt, auch wenn die Anwendung
Monitoring ausgeschaltet ist.
"""

from __future__ import annotations

from datetime import date, time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import Settings
from infraportal.db import Database
from infraportal.monitoring.external import ExternalProbes
from infraportal.monitoring.plans import PlanInput, PlanRepository
from infraportal.monitoring.probes import HttpOptions, ProbeRepository
from infraportal.repository import ROLE_VIEWER, Repository
from infraportal.systems.models import INVENTORY_AUTO, INVENTORY_EXTERN, INVENTORY_NONE
from infraportal.systems.report_parse import parse_report
from infraportal.systems.repositories import SystemRepository

from ..conftest import base_env, load_settings_api, login, make_client, only_apps
from .conftest import AUTH, OTHER, REPORT, TOKEN, report

COLLECTOR_ERROR = "collector: der Name des meldenden Rechners, am besten der FQDN"


def _settings(tmp_path: Path, **extra: str) -> Settings:
    return load_settings_api({**base_env(tmp_path), "API_TOKEN": TOKEN, **extra})


def _system(database: Database, name: str, ip: str, inventory: str) -> int:
    repository = SystemRepository(database)
    system_id = repository.store_report(
        parse_report(
            {
                "name": name,
                "fqdn": name,
                "os": {"family": "windows", "name": "Beispielsystem"},
                "addresses": [{"ip": ip, "prefix": 24}],
                "software": [],
            }
        )
    ).system_id
    repository.set_inventory(system_id, inventory)
    return system_id


def _section(page: str, section_id: str) -> str:
    start = page.index(f'<section class="card" id="{section_id}">')
    return page[start : page.index("</section>", start)]


# --- Meldung: Feld collector --------------------------------------------------------------------


@pytest.mark.parametrize("bad", ["zwei worte", "", "   ", 7, ["mgmt01.firma.example"], "a" * 254])
def test_report_refuses_a_bad_collector_with_the_same_words(
    client: TestClient, settings: Settings, bad: object
) -> None:
    answer = client.post(REPORT, json=report(collector=bad), headers=AUTH)
    assert answer.status_code == 422
    assert answer.json()["detail"] == COLLECTOR_ERROR
    assert answer.json()["code"] == "validation_error"
    # Abgelehnt wird vor dem Speichern: Es gibt weder den Server noch eine Zuordnung.
    database = Database(settings.database_path)
    assert SystemRepository(database).list_systems() == []
    assert ExternalProbes(database).owners() == {}


def test_report_without_or_with_empty_collector_assigns_nobody(
    client: TestClient, settings: Settings
) -> None:
    assert client.post(REPORT, json=report(), headers=AUTH).status_code == 200
    assert client.post(REPORT, json=report(collector=None), headers=AUTH).status_code == 200
    assert ExternalProbes(Database(settings.database_path)).owners() == {}


def test_report_assigns_the_collector_once_and_in_lower_case(
    client: TestClient, settings: Settings
) -> None:
    answer = client.post(REPORT, json=report(collector=" MGMT01.firma.example "), headers=AUTH)
    assert answer.status_code == 200
    system_id = answer.json()["id"]
    probes = ExternalProbes(Database(settings.database_path))
    assert probes.owners() == {system_id: "mgmt01.firma.example"}
    again = client.post(REPORT, json=report(collector="mgmt02.firma.example"), headers=AUTH)
    assert again.status_code == 200
    assert probes.owners() == {system_id: "mgmt01.firma.example"}


def test_report_assigns_the_collector_without_the_monitoring_application(tmp_path: Path) -> None:
    """Die Zuordnung hängt nicht daran, ob die Anwendung Monitoring läuft."""
    settings = _settings(tmp_path, **only_apps("systems"))
    with make_client(settings) as client:
        answer = client.post(REPORT, json=report(collector="mgmt01.firma.example"), headers=AUTH)
        assert answer.status_code == 200
        owners = ExternalProbes(Database(settings.database_path)).owners()
        assert owners == {answer.json()["id"]: "mgmt01.firma.example"}
        bad = client.post(REPORT, json=report(collector="zwei worte"), headers=AUTH)
        assert bad.status_code == 422
        assert bad.json()["detail"] == COLLECTOR_ERROR


# --- Seite eines Servers: Erreichbarkeit und Wartungsfenster ------------------------------------


@pytest.fixture
def filled(tmp_path: Path):
    """Ein Server mit Prüfungen, Abhängigkeit und Wartungsfenster, dazu zwei weitere Server."""
    settings = _settings(
        tmp_path,
        MONITORING_CONFIG_DIR=str(tmp_path / "monitoring"),
        MONITORING_PROMETHEUS_URL="http://127.0.0.1:1",
        MONITORING_ALERTMANAGER_URL="http://127.0.0.1:1",
        MONITORING_SCRAPE_URL="http://127.0.0.1:1/api/v1/monitoring/metrics",
        MONITORING_BLACKBOX_URL="http://127.0.0.1:1",
    )
    database = Database(settings.database_path)
    database.migrate()
    web = _system(database, "web01.firma.example", "192.0.2.10", INVENTORY_AUTO)
    host = _system(database, "host01.firma.example", "192.0.2.11", INVENTORY_AUTO)
    other = _system(database, "db01.firma.example", "192.0.2.12", INVENTORY_AUTO)
    probes = ProbeRepository(database)
    probes.add(web, "tcp", "443")
    probes.add(web, "icmp", "")
    probes.add(
        web,
        "http",
        "https://192.0.2.10/health",
        "bereit",
        HttpOptions(
            status_codes="200,401", absent="Fehler", follow_redirects=False, verify_tls=False
        ),
    )
    probes.set_parent(web, host)
    PlanRepository(database).add(
        web,
        PlanInput(
            rhythm="daily",
            start_time=time(22, 0),
            minutes=90,
            valid_from=date(2026, 1, 1),
            comment="Windows-Updates",
        ),
        created_by="admin",
    )
    with make_client(settings) as client:
        yield client, database, {"web": web, "host": host, "other": other}, settings


def test_server_page_shows_checks_dependency_and_ports(filled) -> None:
    client, database, ids, _ = filled
    web = ids["web"]
    assert login(client).status_code == 303
    block = _section(client.get(f"/systems/systems/{web}").text, "erreichbarkeit")
    # Drei eingetragene Prüfungen und der Heartbeat.
    assert "(4 Prüfungen)" in block
    assert (
        "Jede Minute geprüft. Der Heartbeat (Port der Abfrage, 5986 für WinRM bzw. 22 für SSH)"
        in block
    )
    assert '<a href="/monitoring/probes">Ergebnisse ansehen</a>' in block
    assert '<td data-label="Art">Port (TCP)</td>' in block
    assert '<td data-label="Ziel" class="break">Port 443</td>' in block
    assert '<td data-label="Art">Ping</td>' in block
    assert '<td data-label="Ziel" class="break">Ping</td>' in block
    assert '<td data-label="Art">HTTP(S)</td>' in block
    assert '<td data-label="Ziel" class="break">https://192.0.2.10/health</td>' in block
    http = next(c for c in ProbeRepository(database).for_system(web) if c.kind == "http")
    assert len(http.conditions) > 1
    assert f'<td data-label="Bedingungen" class="break">{" · ".join(http.conditions)}</td>' in block
    assert f'action="/monitoring/checks/{web}/{http.id}/test"' in block
    assert f'action="/monitoring/checks/{web}/{http.id}/delete"' in block
    assert f'action="/monitoring/checks/{web}/add"' in block
    assert f'formaction="/monitoring/checks/{web}/test"' in block
    # Die Arten in der Reihenfolge des Monitorings.
    assert (
        '<option value="tcp">Port (TCP)</option><option value="http">HTTP(S)</option>'
        '<option value="icmp">Ping</option>'
    ) in block
    # Zur Wahl stehen alle anderen Server, nicht der Server selbst; der gewählte ist markiert.
    assert f'action="/monitoring/checks/{web}/parent"' in block
    assert f'<option value="{ids["host"]}" selected>host01.firma.example</option>' in block
    assert f'<option value="{ids["other"]}">db01.firma.example</option>' in block
    assert "web01.firma.example</option>" not in block


def test_server_page_shows_maintenance_plans_with_next_windows(filled) -> None:
    client, database, ids, settings = filled
    assert login(client).status_code == 303
    page = client.get(f"/systems/systems/{ids['web']}").text
    block = _section(page, "wartungsfenster")
    assert '<h2>Wartungsfenster <span class="muted">(1)</span></h2>' in block
    plan = PlanRepository(database).list(ids["web"])[0]
    assert f"<li><strong>{plan.describe}</strong> – Windows-Updates" in block  # noqa: RUF001
    assert "Nächste: " in block
    assert block.count(" · ") == len(plan.next_windows(settings.display_timezone)) - 1
    assert (
        '<a href="/monitoring/silences?server=web01.firma.example#wartungsfenster">'
        "Wartungsfenster bearbeiten</a>"
    ) in block
    # Ein Server ohne Wartungsfenster nennt den Zweck.
    empty = _section(client.get(f"/systems/systems/{ids['other']}").text, "wartungsfenster")
    assert '<h2>Wartungsfenster <span class="muted">(0)</span></h2>' in empty
    assert "Keins. In einem Wartungsfenster schweigen die Alarme des Servers" in empty


def test_server_page_for_readers_names_the_dependency_without_forms(filled) -> None:
    client, database, ids, _ = filled
    Repository(database).create_user("liest", OTHER, ROLE_VIEWER, apps=["monitoring", "systems"])
    assert login(client, "liest", OTHER).status_code == 303
    page = client.get(f"/systems/systems/{ids['web']}").text
    block = _section(page, "erreichbarkeit")
    assert "(4 Prüfungen)" in block
    assert "<p>Hängt ab von host01.firma.example.</p>" in block
    assert "<form" not in block
    assert "Alle Wartungen ansehen</a>" in _section(page, "wartungsfenster")


def test_server_page_tells_how_each_inventory_mode_is_checked(filled) -> None:
    client, database, ids, _ = filled
    repository = SystemRepository(database)
    assert login(client).status_code == 303
    repository.set_inventory(ids["other"], INVENTORY_EXTERN)
    block = _section(client.get(f"/systems/systems/{ids['other']}").text, "erreichbarkeit")
    assert "(1 Prüfung)" in block
    assert "Diesen Server prüft sein Zulieferer" in block
    assert " Noch hat keiner gemeldet. " in block
    ExternalProbes(database).assign(ids["other"], "mgmt01.firma.example")
    block = _section(client.get(f"/systems/systems/{ids['other']}").text, "erreichbarkeit")
    assert " Zulieferer: mgmt01.firma.example. " in block
    repository.set_inventory(ids["other"], INVENTORY_NONE)
    block = _section(client.get(f"/systems/systems/{ids['other']}").text, "erreichbarkeit")
    assert "(0 Prüfungen)" in block
    assert "Geprüft werden nur Server mit Inventarisierung „automatisch“ oder „extern“." in block


def test_server_page_says_when_the_blackbox_exporter_is_missing(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    database = Database(settings.database_path)
    database.migrate()
    system_id = _system(database, "web01.firma.example", "192.0.2.10", INVENTORY_AUTO)
    with make_client(settings) as client:
        assert login(client).status_code == 303
        block = _section(client.get(f"/systems/systems/{system_id}").text, "erreichbarkeit")
    assert (
        "Aktive Prüfungen laufen auf diesem Portal nicht: "
        "Der Blackbox Exporter ist nicht eingerichtet."
    ) in block
    assert "Jede Minute geprüft." not in block


def test_server_page_without_the_monitoring_application_shows_neither_block(
    tmp_path: Path,
) -> None:
    settings = _settings(tmp_path, **only_apps("systems"))
    database = Database(settings.database_path)
    database.migrate()
    system_id = _system(database, "web01.firma.example", "192.0.2.10", INVENTORY_AUTO)
    ProbeRepository(database).add(system_id, "tcp", "443")
    with make_client(settings) as client:
        assert login(client).status_code == 303
        answer = client.get(f"/systems/systems/{system_id}")
    assert answer.status_code == 200
    assert 'id="erreichbarkeit"' not in answer.text
    assert 'id="wartungsfenster"' not in answer.text
    assert "/monitoring/" not in answer.text
