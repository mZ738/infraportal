"""Seit 3.66.0: Runbook-Link je Alarmart und je Server."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import load_settings
from infraportal.db import Database
from infraportal.monitoring import generate
from infraportal.monitoring.config import MonitoringSettings
from infraportal.monitoring.rules import RuleInputs, alert_types, rule_file
from infraportal.monitoring.runbooks import (
    ANNOTATION,
    RunbookRepository,
    Runbooks,
    check_target,
    resolve,
)
from infraportal.repository import ROLE_USER, ROLE_VIEWER, Repository
from infraportal.systems.report_parse import parse_report
from infraportal.systems.repositories import SystemRepository
from infraportal.web import create_app

from ..conftest import base_env, csrf_from, login

BASE = "https://portal.example.test"
OTHER = "Anderes-Passwort-123!"


@pytest.mark.parametrize(
    "target",
    ["#docs/12", "#docs/12#neustart", "https://wiki.example.test/Runbook?x=1#a", " #docs/3 "],
)
def test_valid_targets(target: str) -> None:
    assert check_target(target) == target.strip()


@pytest.mark.parametrize(
    ("target", "message"),
    [
        ("", "Bitte ein Ziel"),
        ("#tasks/12", "#docs/Nummer"),
        ("#docs/abc", "#docs/Nummer"),
        ("http://wiki.example.test/x", "https://"),
        ("javascript:alert(1)", "https://"),
        ("https://", "https://"),
        ("https://wiki.example.test/{{ .x }}", "Zeichen"),
        ("https://wiki.example.test/a b", "Zeichen"),
        ("https://wiki.example.test/" + "x" * 500, "Höchstens"),
    ],
)
def test_invalid_targets(target: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        check_target(target)


def test_docs_become_portal_addresses() -> None:
    assert resolve("#docs/12", BASE) == f"{BASE}/docs/12"
    assert resolve("#docs/12#neustart", BASE + "/") == f"{BASE}/docs/12#neustart"
    assert resolve("#docs/12", None) == "/docs/12"
    assert resolve("https://wiki.example.test/x", BASE) == "https://wiki.example.test/x"


def test_annotation_with_and_without_server_exceptions() -> None:
    runbooks = Runbooks(
        {"LaufwerkVoll": "#docs/12", "NurServer": ""},
        {
            "LaufwerkVoll": {"web01": "https://wiki.example.test/web01", "db01": "#docs/20"},
            "OhneVorgabe": {"web01": "#docs/30"},
        },
    )
    assert runbooks.annotation("Unbekannt", BASE) == ""
    assert Runbooks({"A": "#docs/1"}, {}).annotation("A", BASE) == f"{BASE}/docs/1"
    assert runbooks.annotation("LaufwerkVoll", BASE) == (
        '{{ if eq $labels.server "db01" }}' + f"{BASE}/docs/20"
        '{{ else if eq $labels.server "web01" }}https://wiki.example.test/web01'
        "{{ else }}" + f"{BASE}/docs/12" + "{{ end }}"
    )
    # Ohne Vorgabe: nur die Server mit Eintrag bekommen einen Link, sonst leer.
    assert runbooks.annotation("OhneVorgabe", BASE) == (
        '{{ if eq $labels.server "web01" }}' + f"{BASE}/docs/30" + "{{ end }}"
    )


def _inputs(tmp_path: Path, runbooks: Runbooks | None) -> RuleInputs:
    settings = MonitoringSettings(config_dir=str(tmp_path))
    return RuleInputs(
        settings=settings,
        base_url=BASE,
        forecast_warn_days=14,
        systems=True,
        certificates=False,
        endpoints=False,
        probes=True,
        runbooks=runbooks,
    )


def test_rules_carry_the_runbook_annotation(tmp_path: Path) -> None:
    names = [name for name, _ in alert_types(_inputs(tmp_path, None))]
    assert "Watchdog" not in names
    assert names == sorted(names, key=str.casefold)
    assert len(names) == len(set(names))
    first = names[0]
    data = rule_file(_inputs(tmp_path, Runbooks({first: "#docs/7"}, {})))
    found = [
        rule
        for group in data["groups"]  # type: ignore[union-attr]
        for rule in group["rules"]
        if rule["alert"] == first
    ]
    assert found
    assert all(rule["annotations"][ANNOTATION] == f"{BASE}/docs/7" for rule in found)
    others = [
        rule
        for group in data["groups"]  # type: ignore[union-attr]
        for rule in group["rules"]
        if rule["alert"] != first
    ]
    assert all(ANNOTATION not in rule["annotations"] for rule in others)


def test_notifications_carry_the_runbook_link() -> None:
    text = generate.template_text(BASE)
    assert "[Runbook]({{ .Annotations.runbook_url }})" in text
    assert "Runbook: {{ .Annotations.runbook_url }}" in text
    assert '<a href="{{ .Annotations.runbook_url }}">Runbook</a>' in text


# --- Seite ------------------------------------------------------------------------------------


@pytest.fixture
def portal(tmp_path: Path):
    env = {
        **base_env(tmp_path),
        "BASE_URL": BASE,
        "MONITORING_CONFIG_DIR": str(tmp_path / "monitoring"),
        "MONITORING_PROMETHEUS_URL": "http://127.0.0.1:1",
        "MONITORING_ALERTMANAGER_URL": "http://127.0.0.1:1",
        "MONITORING_SCRAPE_URL": "http://127.0.0.1:1/api/v1/monitoring/metrics",
    }
    settings = load_settings(env)
    with TestClient(create_app(settings, start_scheduler=False)) as client:
        yield client, settings


def _user(client: TestClient, settings, name: str, role: str) -> str:
    database = Database(settings.database_path)
    database.migrate()
    Repository(database).create_user(name, OTHER, role, apps=["monitoring", "systems"])
    assert login(client, name, OTHER).status_code == 303
    return csrf_from(client.get("/account").text)


def _system(database: Database, name: str = "web01.example.test") -> int:
    report = parse_report(
        {"name": name, "fqdn": name, "os": {"family": "windows", "name": "Test"}, "software": []}
    )
    return SystemRepository(database).store_report(report).system_id


def _rules_text(settings) -> str:
    return (Path(settings.monitoring.config_dir) / "prometheus" / "rules.yml").read_text("utf-8")


def test_page_sets_defaults_and_server_exceptions(portal) -> None:
    client, settings = portal
    database = Database(settings.database_path)
    database.migrate()
    _system(database)
    token = _user(client, settings, "schreibt", ROLE_USER)
    page = client.get("/monitoring/runbooks").text
    assert "Runbooks" in page
    assert "LaufwerkVoll" in page or "ServerNichtErreichbar" in page
    name = next(
        n
        for n, _ in alert_types(
            RuleInputs(
                settings=settings.monitoring,
                base_url=BASE,
                forecast_warn_days=14,
                systems=True,
                certificates=False,
                endpoints=False,
                probes=True,
            )
        )
    )

    bad = client.post(
        "/monitoring/runbooks/default",
        data={"csrf_token": token, "alertname": name, "target": "http://x.example.test"},
    )
    assert bad.status_code == 400
    assert "https://" in bad.text
    # Die Zeile der abgelehnten Alarmart steht offen, der erste Reiter vorn.
    edit = '<details class="ack-edit runbook-edit"'
    row = bad.text[bad.text.index(f'<tr id="a-{name}"') :]
    assert f"{edit} open>" in row[: row.index("</tr>")]
    assert bad.text.count(f"{edit} open>") == 1
    assert "data-tab-start" not in bad.text
    answer = client.post(
        "/monitoring/runbooks/default",
        data={"csrf_token": token, "alertname": name, "target": "#docs/12"},
        follow_redirects=False,
    )
    assert answer.status_code == 303
    assert answer.headers["location"] == f"/monitoring/runbooks?open={name}&msg=runbook_saved"
    assert RunbookRepository(database).defaults()[name][0] == "#docs/12"
    saved = client.get(answer.headers["location"]).text
    row = saved[saved.index(f'<tr id="a-{name}" class="selected">') :]
    row = row[: row.index("</tr>")]
    assert f"{edit} open>" in row, "nach dem Speichern bleibt die Zeile offen"
    assert '<span class="pill runbook-set">gesetzt</span>' in row
    assert saved.count(f"{edit} open>") == 1
    assert saved.count('<span class="muted">nicht gesetzt</span>') == saved.count(edit) - 1
    assert saved.count(edit) == saved.count('<tr id="a-'), "je Alarmart eine Zeile"
    unknown = client.post(
        "/monitoring/runbooks/default",
        data={"csrf_token": token, "alertname": "GibtEsNicht", "target": "#docs/12"},
    )
    assert unknown.status_code == 404

    answer = client.post(
        "/monitoring/runbooks/server",
        data={
            "csrf_token": token,
            "server": "web01.example.test",
            "alertname": name,
            "target": "https://wiki.example.test/web01",
        },
        follow_redirects=False,
    )
    assert answer.status_code == 303
    assert answer.headers["location"] == "/monitoring/runbooks?tab=server&msg=runbook_saved"
    # Nach einer Aktion je Server steht dessen Reiter vorn (tabs.js liest data-tab-selected).
    after = client.get(answer.headers["location"]).text
    assert '<nav class="page-tabs" data-tabs data-tab-start="server"' in after
    assert 'id="tab-server" href="#server" data-tab-selected' in after
    assert "tab-start.js" not in after
    assert "tabs.js" in after
    assert '<details class="create-fold" id="abweichung-eintragen">' in after
    missing = client.post(
        "/monitoring/runbooks/server",
        data={"csrf_token": token, "server": "", "alertname": name, "target": "#docs/12"},
    )
    assert missing.status_code == 400
    assert 'data-tab-start="server"' in missing.text
    assert '<details class="create-fold" id="abweichung-eintragen" open>' in missing.text
    page = client.get("/monitoring/runbooks").text
    assert "data-tab-start" not in page
    assert 'id="tab-alarmarten" href="#alarmarten" data-tab-selected' in page
    assert "https://wiki.example.test/web01" in page
    rules = _rules_text(settings)
    assert ANNOTATION in rules
    assert "https://wiki.example.test/web01" in rules
    assert f"{BASE}/docs/12" in rules

    answer = client.post(
        "/monitoring/runbooks/server",
        data={
            "csrf_token": token,
            "server": "web01.example.test",
            "alertname": name,
            "remove": "1",
        },
        follow_redirects=False,
    )
    assert answer.headers["location"] == "/monitoring/runbooks?tab=server&msg=runbook_removed"
    assert RunbookRepository(database).servers() == []
    empty = client.get("/monitoring/runbooks").text
    assert '<details class="create-fold" id="abweichung-eintragen" open>' in empty, "ohne Einträge"
    answer = client.post(
        "/monitoring/runbooks/default",
        data={"csrf_token": token, "alertname": name, "target": ""},
        follow_redirects=False,
    )
    assert "runbook_removed" in answer.headers["location"]
    assert ANNOTATION not in _rules_text(settings)
    with database.connect() as conn:
        actions = {r["action"] for r in conn.execute("SELECT action FROM audit_log")}
    assert {
        "Runbook der Alarmart setzen",
        "Runbook je Server setzen",
        "Runbook je Server entfernen",
        "Runbook der Alarmart entfernen",
    } <= actions


def test_readers_see_runbooks_but_cannot_change_them(portal) -> None:
    client, settings = portal
    token = _user(client, settings, "liest", ROLE_VIEWER)
    page = client.get("/monitoring/runbooks")
    assert page.status_code == 200
    assert "Abweichung eintragen" not in page.text
    for path in ("/monitoring/runbooks/default", "/monitoring/runbooks/server"):
        assert client.post(path, data={"csrf_token": token}).status_code == 403, path
