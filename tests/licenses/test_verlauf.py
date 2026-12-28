"""Seit 3.42.0: Verlauf der Nutzung je Lizenz (Migration 57, Seite, Kürzen, Messwerte, Grafana)."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from infraportal.config import load_settings
from infraportal.db import _MIGRATIONS, Database, _split_statements, to_db_timestamp
from infraportal.licenses.config import LicenseSettings, load_license_settings
from infraportal.licenses.evaluate import evaluate
from infraportal.licenses.history import NARROW, nice_top, usage_chart
from infraportal.licenses.metrics import license_families
from infraportal.licenses.models import LicenseInput, UsagePoint
from infraportal.licenses.repository import LicenseRepository
from infraportal.monitoring.config import MonitoringSettings
from infraportal.monitoring.rules import RuleInputs, rule_file

from ..conftest import base_env, login, make_client
from .test_web import license_form

ROOT = Path(__file__).resolve().parents[2]


def repo(tmp_path: Path) -> LicenseRepository:
    database = Database(tmp_path / "portal.sqlite3")
    database.migrate()
    return LicenseRepository(database)


def test_migration_57_gives_each_license_a_starting_point(tmp_path: Path) -> None:
    path = tmp_path / "portal.sqlite3"
    stamp = "2026-12-01T00:00:00Z"
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("PRAGMA foreign_keys = ON")
        for script in _MIGRATIONS[:56]:
            for statement in _split_statements(script):
                conn.execute(statement)
        conn.execute("PRAGMA user_version = 56")
        conn.execute(
            "INSERT INTO licenses (product, purchased, used, created_at, updated_at)"
            " VALUES ('Editor', 10, 4, ?, ?), ('Leer', NULL, NULL, ?, ?)",
            (stamp, stamp, stamp, stamp),
        )
    database = Database(path)
    database.migrate()
    assert database.schema_version() == len(_MIGRATIONS) >= 57
    repository = LicenseRepository(database)
    editor, empty = (item.id for item in sorted(repository.licenses(), key=lambda i: i.product))
    points = repository.usage_history(editor)
    assert [(p.purchased, p.used) for p in points] == [(10, 4)]
    # Zeitpunkt der Migration, nicht der Anlage der Lizenz.
    assert points[0].at > datetime(2026, 12, 1, tzinfo=UTC)
    assert [(p.purchased, p.used) for p in repository.usage_history(empty)] == [(None, None)]
    # Löschen der Lizenz löscht ihren Verlauf.
    repository.delete_license(editor)
    with closing(sqlite3.connect(path)) as conn:
        left = conn.execute("SELECT COUNT(*) FROM license_usage_history").fetchone()[0]
    assert left == 1


def test_only_changes_of_the_numbers_add_a_point(tmp_path: Path) -> None:
    repository = repo(tmp_path)
    number = repository.save_license(LicenseInput(product="Editor", purchased=10, used=4))
    repository.save_license(LicenseInput(product="Editor neu", purchased=10, used=4), number)
    assert len(repository.usage_history(number)) == 1
    repository.save_license(LicenseInput(product="Editor neu", purchased=10, used=7), number)
    repository.save_license(LicenseInput(product="Editor neu", purchased=12, used=7), number)
    history = repository.usage_history(number)
    assert [(p.purchased, p.used) for p in history] == [(12, 7), (10, 7), (10, 4)]
    assert history[0].percent == 58
    assert UsagePoint(history[0].at, None, 3).percent is None


def test_pruning_keeps_the_last_point_before_the_limit(tmp_path: Path) -> None:
    repository = repo(tmp_path)
    number = repository.save_license(LicenseInput(product="Editor", purchased=10, used=1))
    now = datetime(2026, 12, 4, tzinfo=UTC)
    with repository.database.transaction() as conn:
        conn.execute("DELETE FROM license_usage_history")
        for days, used in ((100, 1), (80, 2), (60, 3), (10, 4)):
            conn.execute(
                "INSERT INTO license_usage_history (license_id, recorded_at, purchased, used)"
                " VALUES (?, ?, 10, ?)",
                (number, to_db_timestamp(now - timedelta(days=days)), used),
            )
    assert repository.prune_usage_history(0, now) == 0
    assert repository.prune_usage_history(30, now) == 2
    assert [p.used for p in repository.usage_history(number)] == [4, 3]
    assert load_license_settings({"LICENSES_HISTORY_DAYS": "365"}).history_days == 365
    assert load_license_settings({}).history_days == 0


def test_chart_is_a_step_line_up_to_now() -> None:
    start = datetime(2026, 11, 1, tzinfo=UTC)
    history = [
        UsagePoint(start + timedelta(days=20), 10, 8),
        UsagePoint(start, 10, 4),
    ]
    chart = usage_chart(history, start + timedelta(days=30))
    assert chart is not None
    assert chart.top == 10
    # Vier Punkte „genutzt“: Start, waagerecht bis zur Änderung, Änderung, waagerecht bis heute.
    assert len(chart.used.split()) == 4
    assert len(chart.purchased.split()) == 2  # unverändert: von links bis heute
    assert usage_chart([], start) is None
    assert usage_chart([UsagePoint(start, None, None)], start) is None
    # Runde Teilstriche (0, Mitte, Maximum) und fünf bzw. drei Datumsmarken.
    assert [tick.label for tick in chart.y_ticks] == ["0", "5", "10"]
    assert len(chart.x_ticks) == 5
    assert chart.x_ticks[0].label == "01.11.2026"
    assert chart.x_ticks[-1].label == "01.12.2026"
    assert chart.x_ticks[0].anchor == "start"
    assert chart.x_ticks[-1].anchor == "end"
    narrow = usage_chart(history, start + timedelta(days=30), NARROW, 3)
    assert narrow is not None
    assert narrow.width == NARROW
    assert [tick.label for tick in narrow.x_ticks] == ["01.11.2026", "16.11.2026", "01.12.2026"]
    # Kurzer Verlauf: dasselbe Datum nur einmal.
    same_day = usage_chart([UsagePoint(start, 1, 1)], start + timedelta(hours=1))
    assert same_day is not None
    assert [tick.label for tick in same_day.x_ticks] == ["01.11.2026"]


@pytest.mark.parametrize(
    ("highest", "expected"),
    [
        (1, (1, 1)),
        (3, (3, 1)),
        (7, (8, 2)),
        (10, (10, 5)),
        (58, (60, 20)),
        (95, (100, 50)),
        (250, (300, 100)),
        (1234, (1500, 500)),
    ],
)
def test_round_ticks(highest: int, expected: tuple[int, int]) -> None:
    assert nice_top(highest) == expected


def test_page_shows_the_history(tmp_path: Path) -> None:
    settings = load_settings(base_env(tmp_path))
    with make_client(settings) as client:
        assert login(client).status_code == 303
        client.post("/licenses/licenses/new", data=license_form(client))
        repository = LicenseRepository(Database(settings.database_path))
        number = repository.licenses()[0].id
        page = client.post(
            f"/licenses/licenses/{number}",
            data=license_form(client, f"/licenses/licenses/{number}", used="9"),
            follow_redirects=False,
        )
        assert page.status_code == 303
        text = client.get(f"/licenses/licenses/{number}").text
    assert "Nutzung im Verlauf" in text
    assert 'class="lic-used"' in text
    assert "lic-chart-wide" in text
    assert "lic-chart-narrow" in text
    assert "90 %" in text
    assert "40 %" in text
    assert text.index("90 %") < text.index("40 %")  # neueste zuerst


def test_metrics_for_every_license_without_changing_labels(tmp_path: Path) -> None:
    repository = repo(tmp_path)
    repository.save_license(LicenseInput(product="Voll", purchased=10, used=12))
    repository.save_license(LicenseInput(product="Ruhig", purchased=100, used=5))
    repository.save_license(LicenseInput(product="Ohne Zahlen"))
    families = {
        family.name: family
        for family in license_families(evaluate(repository, LicenseSettings(), date(2026, 12, 4)))
    }
    text = "\n".join(families[name].render() for name in families)
    assert 'portal_licenses_purchased{id="1",name="Voll"} 10' in text
    assert 'portal_licenses_used{id="2",name="Ruhig"} 5' in text
    assert "Ohne Zahlen" not in text.split("portal_licenses_used")[-1]
    usage = families["portal_licenses_usage_percent"].render()
    assert "purchased=" not in usage
    assert "used=" not in usage


def test_rules_and_dashboard_use_the_new_series() -> None:
    inputs = RuleInputs(
        settings=MonitoringSettings(),
        base_url="https://portal.example.test",
        forecast_warn_days=14,
        systems=False,
        certificates=False,
        endpoints=False,
        licenses=True,
    )
    rules = json.dumps(rule_file(inputs), ensure_ascii=False)
    assert "portal_licenses_usage_percent" in rules
    assert "$labels.used" not in rules
    assert "$labels.purchased" not in rules
    board = json.loads(
        (ROOT / "src/infraportal/monitoring/dashboards/portal-lizenzen.json").read_text("utf-8")
    )
    titles = [panel["title"] for panel in board["panels"]]
    assert "Nutzung im Verlauf" in titles
    panel = next(p for p in board["panels"] if p["title"] == "Nutzung im Verlauf")
    exprs = " ".join(target["expr"] for target in panel["targets"])
    assert "portal_licenses_used" in exprs
    assert "portal_licenses_purchased" in exprs
    assert "40 Tage" in panel["description"]
    assert [v["name"] for v in board["templating"]["list"]][-1] == "lizenz"


@pytest.mark.parametrize("days", ["-1", "abc"])
def test_invalid_history_days(days: str) -> None:
    from infraportal.env import ConfigError

    with pytest.raises(ConfigError):
        load_license_settings({"LICENSES_HISTORY_DAYS": days})


def test_license_page_has_tabs_only_for_an_existing_license(tmp_path: Path) -> None:
    """Kopf und Reiter; „Weitere Kennzahlen“ nur, wenn es welche gibt."""
    settings = load_settings(base_env(tmp_path))
    with make_client(settings) as client:
        assert login(client).status_code == 303
        new = client.get("/licenses/licenses/new").text
        assert "<h1>Lizenz anlegen</h1>" in new
        assert "data-tabs" not in new
        client.post("/licenses/licenses/new", data=license_form(client))
        repository = LicenseRepository(Database(settings.database_path))
        number = repository.licenses()[0].id
        page = client.get(f"/licenses/licenses/{number}").text
    keys = ["angaben", "verlauf"]
    positions = [page.index(f'<a id="tab-{key}" href="#{key}"') for key in keys]
    assert positions == sorted(positions)
    for key in keys:
        assert f'<div class="tab-panel" id="{key}" data-tab-panel>' in page
    assert 'href="#angaben" data-tab-selected' in page
    assert 'id="tab-kennzahlen"' not in page
    assert page.index("<h2>Lizenz bearbeiten</h2>") > page.index('<nav class="page-tabs"')
    assert page.count('<div class="actions form-bar">') == 1
