"""Seit 3.60.0: Voraussetzungen für den automatischen Start eines Dienstes.

Seit 3.62.0 werden sie als Abhängigkeiten des Dienstes in einem eigenen Formular gepflegt
(``depend``); der automatische Start nutzt dieselbe Liste.

Ein Dienst kann andere Dienste nennen, die laufen müssen, auf demselben oder einem anderen
Server. Solange sie nicht laufen, startet das Portal ihn nicht und verbraucht keinen Versuch.
Startet das Portal die Voraussetzung gerade selbst, wartet auch der Alarm; sonst meldet
„Dienst steht“ wie ohne automatischen Start, und dazu kommt „Dienst wartet auf Voraussetzung“.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing
from dataclasses import replace
from pathlib import Path

import pytest

from infraportal.db import Database
from infraportal.integrations.prometheus.exposition import render
from infraportal.monitoring.config import MonitoringSettings
from infraportal.monitoring.metrics_extra import waiting_families
from infraportal.monitoring.rules import RuleInputs, rule_file
from infraportal.systems.models import INVENTORY_AUTO
from infraportal.systems.repositories import SystemRepository

from ..conftest import csrf_from, load_settings_api
from .conftest import AUTH, READ_TOKEN, REPORT, report
from .test_autostart import FQDN, World, build, env
from .test_pruefungen import service

DB = "db01.firma.example"
READ_AUTH = {"Authorization": f"Bearer {READ_TOKEN}"}


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    """web01 (Nummer 1) wie im Grundtest, dazu db01 (Nummer 2) mit einem gestoppten Dienst."""
    for item in build(load_settings_api(env(tmp_path))):
        second = report(name="db01", fqdn=DB, services=[service("sqldienst")])
        assert item.client.post(REPORT, json=second, headers=AUTH).status_code == 200
        SystemRepository(Database(item.settings.database_path)).set_inventory(2, INVENTORY_AUTO)
        yield item


def depend(world: World, requires: str, *, system: int = 1, name: str = "appdienst"):
    """Abhängigkeiten des Dienstes im eigenen Formular speichern."""
    data = {
        "csrf_token": csrf_from(world.client.get("/account").text),
        "name": name,
        "requires": requires,
    }
    return world.client.post(
        f"/systems/systems/{system}/services/dependencies", data=data, follow_redirects=False
    )


def configure(
    world: World,
    requires: str,
    *,
    system: int = 1,
    name: str = "appdienst",
    mode: str = "all",
    attempts: str = "3",
):
    """Erst die Abhängigkeiten, dann der automatische Start."""
    saved = depend(world, requires, system=system, name=name)
    if saved.status_code != 303:
        return saved
    data = {
        "csrf_token": csrf_from(world.client.get("/account").text),
        "name": name,
        "attempts": attempts,
        "wait": "5",
        "mode": mode,
    }
    return world.client.post(
        f"/systems/systems/{system}/services/autostart", data=data, follow_redirects=False
    )


def requirements(world: World) -> list[tuple[int, str, int, str]]:
    with closing(sqlite3.connect(world.settings.database_path)) as conn:
        return conn.execute(
            "SELECT system_id, name, req_system_id, req_name FROM service_requirements"
            " ORDER BY system_id, name, req_system_id, req_name"
        ).fetchall()


def set_status(world: World, system: int, name: str, status: str) -> None:
    with closing(sqlite3.connect(world.settings.database_path)) as conn, conn:
        conn.execute(
            "UPDATE system_services SET status = ? WHERE system_id = ? AND name = ?",
            (status, system, name),
        )


def join(world: World) -> None:
    for thread in world.starter.threads:
        thread.join(timeout=10)
        assert not thread.is_alive()


def started(world: World) -> list[str]:
    """Die gestarteten Dienste in der Reihenfolge der Aufrufe."""
    names = ("appdienst", "sqldienst", "aus")
    return [next(n for n in names if n in call[3]) for call in world.server.calls]


def test_a_service_waits_for_another_one_on_the_same_server(world: World) -> None:
    assert configure(world, "aus").status_code == 303
    assert requirements(world) == [(1, "appdienst", 1, "aus")]
    world.run()
    # Nichts gestartet, kein Versuch verbraucht, und nichts hält den Alarm zurück.
    assert world.server.calls == []
    assert world.rows() == {"appdienst": (3, 5, 0, "")}
    found = world.findings()
    assert [s.name for s in found.stopped_services] == ["appdienst"]
    assert found.starting_services == ()
    waiting = world.starter.waiting()
    assert [(w.system_id, w.name, w.requirements) for w in waiting] == [(1, "appdienst", "aus")]
    page = world.client.get("/systems/systems/1").text
    assert 'braucht aus <span class="pill">gestoppt</span>' in page
    assert '<span class="pill">wartet auf aus</span>' in page
    metrics = world.client.get("/api/v1/monitoring/metrics", headers=READ_AUTH).text
    assert 'requirement="aus"' in metrics
    assert "portal_system_service_waiting{" in metrics

    # Die Voraussetzung läuft: Der nächste Lauf startet den Dienst.
    set_status(world, 1, "aus", "Running")
    world.run()
    assert started(world) == ["appdienst"]
    assert world.statuses()["appdienst"] == "Running"
    assert world.starter.waiting() == []
    metrics = world.client.get("/api/v1/monitoring/metrics", headers=READ_AUTH).text
    assert "portal_system_service_waiting{" not in metrics


def test_a_requirement_on_another_server_is_started_first(world: World) -> None:
    assert configure(world, "db01/sqldienst").status_code == 303
    assert configure(world, "", system=2, name="sqldienst").status_code == 303
    assert requirements(world) == [(1, "appdienst", 2, "sqldienst")]
    # Das Portal startet die Voraussetzung selbst: Der Alarm wartet für beide.
    found = world.findings()
    assert found.stopped_services == ()
    assert [s.name for s in found.starting_services] == ["appdienst"]
    assert world.starter.waiting() == []
    page = world.client.get("/systems/systems/1").text
    assert f'braucht {DB}: sqldienst <span class="pill">gestoppt</span>' in page

    # Die Abfrage von web01 allein startet nichts.
    world.run()
    assert world.server.calls == []
    # Nach der Abfrage von db01 erst die Voraussetzung, dann der wartende Dienst auf web01.
    world.starter.after_store(2, DB)
    join(world)
    assert started(world) == ["sqldienst", "appdienst"]
    assert world.server.calls[0][0] == DB
    assert world.server.calls[1][0] in ("web01", FQDN)
    assert world.findings().starting_services == ()


def test_without_its_own_automatic_start_the_requirement_is_left_alone(world: World) -> None:
    assert configure(world, "db01/sqldienst").status_code == 303
    world.run()
    world.starter.after_store(2, DB)
    join(world)
    assert world.server.calls == []
    assert [s.name for s in world.findings().stopped_services] == ["appdienst"]
    assert [w.requirements for w in world.starter.waiting()] == [f"{DB}: sqldienst"]
    # Von Hand gestartet und von der nächsten Abfrage des anderen Servers gemeldet.
    set_status(world, 2, "sqldienst", "Running")
    world.starter.after_store(2, DB)
    join(world)
    assert started(world) == ["appdienst"]


def test_all_or_one_of_several(world: World) -> None:
    assert configure(world, "aus\nlaeuft", mode="all").status_code == 303
    world.run()
    assert world.server.calls == []
    assert [w.requirements for w in world.starter.waiting()] == ["aus"]

    assert configure(world, "aus\nlaeuft", mode="any").status_code == 303
    assert "eine Abhängigkeit genügt" in world.client.get("/systems/systems/1").text
    world.run()
    assert started(world) == ["appdienst"]


def test_the_start_can_ignore_the_dependencies(world: World) -> None:
    # Vorgabe: Der Start wartet auf die gestoppte Abhängigkeit.
    assert configure(world, "aus").status_code == 303
    world.run()
    assert world.server.calls == []
    assert [w.name for w in world.starter.waiting()] == ["appdienst"]

    # „nicht abwarten“: sofort starten, die Abhängigkeit bleibt gepflegt.
    assert configure(world, "aus", mode="none").status_code == 303
    assert requirements(world) == [(1, "appdienst", 1, "aus")]
    assert world.starter.waiting() == []
    page = world.client.get("/systems/systems/1").text
    assert "wartet nicht auf Abhängigkeiten" in page
    assert "wartet auf aus" not in page
    form = world.client.get("/systems/systems/1/services/autostart?name=appdienst").text
    assert 'value="none" checked' in form
    # Solange das Portal selbst startet, hält es „Dienst steht“ zurück wie ohne Abhängigkeit.
    assert [s.name for s in world.findings().starting_services] == ["appdienst"]
    world.run()
    assert started(world) == ["appdienst"]
    assert world.statuses()["appdienst"] == "Running"
    metrics = world.client.get("/api/v1/monitoring/metrics", headers=READ_AUTH).text
    assert "portal_system_service_waiting{" not in metrics

    # Zurück auf „alle“: Die Einstellung ist wieder die Vorgabe.
    assert configure(world, "aus", mode="all").status_code == 303
    form = world.client.get("/systems/systems/1/services/autostart?name=appdienst").text
    assert 'value="all" checked' in form


def test_the_form_shows_and_checks_the_requirements(world: World) -> None:
    form = "/systems/systems/1/services/dependencies?name=appdienst"
    assert 'name="requires"' in world.client.get(form).text
    auto = "/systems/systems/1/services/autostart?name=appdienst"
    assert 'name="requires"' not in world.client.get(auto).text
    assert "keine gepflegt" in world.client.get(auto).text
    # Anzeigename und Schreibweise mit Backslash gehen auch.
    assert configure(world, "DB01\\Sqldienst\nLaeuft").status_code == 303
    assert requirements(world) == [(1, "appdienst", 1, "laeuft"), (1, "appdienst", 2, "sqldienst")]
    page = world.client.get(form).text
    assert f"{DB}/sqldienst\nlaeuft" in page
    assert f"{DB}: sqldienst:" in page
    # Das Formular des automatischen Starts zeigt dieselbe Liste und verweist auf die Pflege.
    shown = world.client.get(auto).text
    assert f"{DB}: sqldienst:" in shown
    assert "/systems/systems/1/services/dependencies?name=appdienst" in shown

    for raw, message in (
        ("gibtesnicht/sqldienst", "ist kein Server im Portal"),
        ("db01/gibtesnicht", "hat keinen Dienst"),
        ("gibtesnicht", "hat keinen Dienst"),
        ("appdienst", "nicht von sich selbst abhängen"),
        ("\n".join(["laeuft"] * 11), "höchstens 10 Abhängigkeiten"),
    ):
        response = configure(world, raw)
        assert response.status_code == 400, raw
        assert message in response.text, raw
    # Nach einem Fehler steht noch der gespeicherte Stand.
    assert len(requirements(world)) == 2


def test_two_services_cannot_wait_for_each_other(world: World) -> None:
    assert configure(world, "db01/sqldienst").status_code == 303
    response = configure(world, "web01/appdienst", system=2, name="sqldienst")
    assert response.status_code == 400
    assert "bilden einen Kreis" in response.text
    assert requirements(world) == [(1, "appdienst", 2, "sqldienst")]


def test_choosing_none_keeps_the_dependencies(world: World) -> None:
    assert configure(world, "aus").status_code == 303
    assert configure(world, "aus", attempts="0").status_code == 303
    # Seit 3.62.0 gehören die Abhängigkeiten zum Dienst, nicht zum automatischen Start.
    assert requirements(world) == [(1, "appdienst", 1, "aus")]
    assert world.rows() == {}
    # Ein leeres Feld im eigenen Formular löscht sie.
    assert depend(world, "").status_code == 303
    assert requirements(world) == []


def test_metric_and_rule_name_the_missing_requirement(tmp_path: Path) -> None:
    text = render(waiting_families([("web01", 1, "appdienst", "db01: sqldienst")]))
    assert (
        'portal_system_service_waiting{requirement="db01: sqldienst",server="web01",'
        'server_id="1",service="appdienst"} 1' in text
    )
    settings = replace(
        MonitoringSettings(
            config_dir=str(tmp_path / "monitoring"),
            prometheus_url="http://prometheus:9090",
            alertmanager_url="http://alertmanager:9093",
            scrape_url="http://portal:8080/api/v1/monitoring/metrics",
        )
    )
    inputs = RuleInputs(
        settings=settings,
        base_url="https://portal.example.test",
        forecast_warn_days=30,
        systems=True,
        certificates=False,
        endpoints=False,
    )
    rules = [rule for group in rule_file(inputs)["groups"] for rule in group["rules"]]
    (rule,) = [r for r in rules if r["alert"] == "DienstWartetAufVoraussetzung"]
    assert rule["for"] == "5m"
    assert rule["labels"]["severity"] == "warning"
    assert "portal_system_service_waiting" in rule["expr"]
    assert "group_left(sachgebiet, mandanten) portal_system_info" in rule["expr"]
    assert "{{ $labels.requirement }}" in rule["annotations"]["hint"]


def test_the_form_suggests_services_from_the_inventory(world: World) -> None:
    form = world.client.get("/systems/systems/1/services/dependencies?name=appdienst").text
    assert 'data-suggest-url="/systems/systems/1/services/requirements?name=appdienst"' in form
    assert "/-/static/requirement-suggest.js?v=" in form
    assert world.client.get("/-/static/requirement-suggest.js").status_code == 200

    def suggest(query: str, name: str = "appdienst") -> list[dict[str, str]]:
        response = world.client.get(
            "/systems/systems/1/services/requirements", params={"name": name, "q": query}
        )
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        return response.json()

    # Dienste dieses Servers ohne Servernamen, der Dienst selbst fehlt.
    assert suggest("au") == [{"value": "aus", "label": "Aus · dieser Server · gestoppt"}]
    # Dieser Server zuerst; „e“ passt auch auf den Namen des anderen Servers.
    assert [item["value"] for item in suggest("e")] == ["laeuft", f"{DB}/sqldienst"]
    assert suggest("lae")[0]["label"] == "Laeuft · dieser Server · läuft"
    # Andere Server mit vollem Namen; nach Dienst, nach Server und als Server/Dienst.
    other = [{"value": f"{DB}/sqldienst", "label": f"Sqldienst · {DB} · gestoppt"}]
    assert suggest("sql") == other
    assert suggest("db01") == other
    assert suggest("db01/sq") == other
    assert suggest("DB01\\SQL") == other
    assert suggest("db01/gibtesnicht") == []
    assert suggest("") == []
    # Platzhalter der Suche sind Text, keine Muster.
    assert suggest("%") == []
    assert suggest("_") == []
    # Nur für gemeldete Dienste und nur mit Schreibrecht.
    missing = world.client.get(
        "/systems/systems/1/services/requirements", params={"name": "gibtesnicht", "q": "a"}
    )
    assert missing.status_code == 404
