"""Seit 3.29.0: Messwerte und Grafana-Dashboards für Tickets, Reifegrad und AD-Gruppen.

Für die neuen Zahlen auch Grafana-Dashboards. Die Reihen tragen Namen
von Projekten, Status, Prüfungen und Servern, aber keine Personen.
"""

from __future__ import annotations

import importlib.util
import json
from datetime import UTC, datetime
from pathlib import Path

from infraportal.integrations.prometheus.exposition import Family
from infraportal.monitoring import metrics
from infraportal.monitoring.metrics_extra import (
    MaturityRows,
    TicketRows,
    maturity_families,
    ticket_families,
)

GRAFANA = Path(__file__).resolve().parents[2] / "deploy" / "grafana"
DASHBOARDS = Path(__file__).resolve().parents[2] / "src/infraportal/monitoring/dashboards"
NOW = datetime(2026, 11, 28, 8, 0, tzinfo=UTC)


def text(families: list[Family]) -> str:
    return "\n".join(family.render() for family in families)


def samples(output: str, name: str) -> list[str]:
    """Die Zeilen mit Werten einer Reihe, ohne ihre Kopfzeilen."""
    return [line for line in output.splitlines() if line.startswith(name)]


def test_ticket_series() -> None:
    out = text(
        ticket_families(
            TicketRows(
                counts=[("Projekt A", 7, 2, 1)],
                states=[("Projekt A", "Aktiv", "InProgress", 9), ("Projekt A", "Alt", "", 3)],
                done_today={"Projekt A": 4},
                fetched_at=NOW,
            )
        )
    )
    assert 'portal_tickets_stale{project="Projekt A"} 7' in out
    assert 'portal_tickets_due_passed{project="Projekt A"} 2' in out
    assert 'portal_tickets_unassigned{project="Projekt A"} 1' in out
    assert 'portal_tickets_state{category="InProgress",project="Projekt A",state="Aktiv"} 9' in out
    # Ein Status ohne Kategorie bekommt „none“, damit der Filter der Dashboards ihn als offen sieht.
    assert 'portal_tickets_state{category="none",project="Projekt A",state="Alt"} 3' in out
    assert 'portal_tickets_done_today{project="Projekt A"} 4' in out
    assert f"portal_tickets_last_fetch_timestamp_seconds {int(NOW.timestamp())}" in out
    # Ohne Abruf gibt es die Reihen, aber keine Werte.
    empty = text(ticket_families(TicketRows()))
    assert "# TYPE portal_tickets_stale gauge" in empty
    assert not samples(empty, "portal_tickets_last_fetch_timestamp_seconds")


def test_maturity_series() -> None:
    out = text(
        maturity_families(
            MaturityRows(
                average=82,
                bands={"gut": 5, "mittel": 2, "schwach": 1, "ohne": 0},
                checks=[("patch", "Patch-Stand aktuell", 6, 2)],
                servers=[("web01.firma.example", 3, 100), ("alt01.firma.example", 7, 62)],
                levels=[
                    ("web01.firma.example", 3, "mittel"),
                    ("alt01.firma.example", 7, "schwach"),
                ],
            )
        )
    )
    assert "portal_maturity_average_percent 82" in out
    assert 'portal_maturity_servers{band="schwach"} 1' in out
    assert (
        'portal_maturity_check_servers{check="patch",result="failed",title="Patch-Stand aktuell"} 2'
        in out
    )
    assert 'portal_system_maturity_percent{server="alt01.firma.example",server_id="7"} 62' in out
    # Die Stufe ist ein eigener Wert: 100 % und trotzdem nur „mittel“.
    assert 'portal_system_maturity_level{server="web01.firma.example",server_id="3"} 2' in out
    assert 'portal_system_maturity_level{server="alt01.firma.example",server_id="7"} 1' in out
    nothing = text(maturity_families(MaturityRows()))
    assert not samples(nothing, "portal_maturity_average_percent")


def test_ad_groups_report_their_member_count_once_known() -> None:
    out = text(
        metrics.ad_group_families(
            [
                metrics.AdGroupWatch("firma.test", "Gruppe-Admins", 1, False, members=4),
                metrics.AdGroupWatch("firma.test", "Gruppe-Neu", 0, False),
            ]
        )
    )
    assert 'portal_ad_group_members{domain="firma.test",group="Gruppe-Admins"} 4' in out
    assert 'group="Gruppe-Neu"} ' not in out.split("portal_ad_group_members gauge", 1)[1]


def test_extra_builders_are_part_of_the_collection() -> None:
    out = metrics.collect(
        metrics.MetricSources(
            extra=(
                lambda now: ticket_families(TicketRows(counts=[("P", 1, 0, 0)])),
                lambda now: maturity_families(MaturityRows(average=50)),
            )
        ),
        NOW,
    )
    assert 'portal_tickets_stale{project="P"} 1' in out
    assert "portal_maturity_average_percent 50" in out


def _generator():
    spec = importlib.util.spec_from_file_location("erzeugen", GRAFANA / "erzeugen.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


def test_three_new_dashboards_exist_and_carry_no_names_of_people() -> None:
    generator = _generator()
    for name, uid in (
        ("portal-tickets.json", "portal-tickets"),
        ("portal-reifegrad.json", "portal-reifegrad"),
        ("portal-ad-gruppen.json", "portal-ad-gruppen"),
    ):
        assert name in generator.DASHBOARDS
        board = json.loads((DASHBOARDS / name).read_text(encoding="utf-8"))
        assert board["uid"] == uid
        assert board["tags"] == ["infrastruktur-portal"]
        kinds = {panel["type"] for panel in board["panels"]}
        assert {"stat", "table", "timeseries"} <= kinds
        expressions = " ".join(
            target["expr"] for panel in board["panels"] for target in panel.get("targets", [])
        )
        for forbidden in ("sam", "display_name", "mail"):
            assert forbidden not in expressions
    tickets = json.loads((DASHBOARDS / "portal-tickets.json").read_text(encoding="utf-8"))
    variables = [variable["name"] for variable in tickets["templating"]["list"]]
    assert variables == ["datasource", "portal", "project"]
    assert tickets["templating"]["list"][-1]["definition"] == (
        "label_values(portal_tickets_state, project)"
    )
