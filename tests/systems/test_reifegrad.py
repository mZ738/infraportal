"""Seit 3.26.0: Reifegrad je Server.

Eine Kennzahl je Server aus dem, was das Portal ohnehin prüft
(Patch-Stand, Support, Speicher, Dienste, Zertifikate, Virenschutz, Schwachstellen, Team).
Deckel der Stufe, neue Prüfungen, Serverliste und Seite des Servers: ``test_reifegrad_ampel.py``.
"""

from __future__ import annotations

import re
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

from infraportal.config import GROUP_SECURITY, KNOWN_APPS, Settings
from infraportal.db import Database
from infraportal.systems.checks import SUPPORT_ENDED, Findings
from infraportal.systems.maturity import (
    BAND_FAIR,
    BAND_GOOD,
    BAND_NONE,
    BAND_WEAK,
    CERTIFICATES,
    CHECK_TITLES,
    DEFENDER,
    DISK,
    DOCUMENTATION,
    INVENTORY,
    OWNER,
    PATCH,
    RUNTIMES,
    SERVICES,
    SUPPORT,
    VULNERABILITIES,
    Details,
    Inputs,
    Summary,
    rate,
    summarize,
    weakest_first,
)
from infraportal.systems.maturity_store import MaturityStore
from infraportal.systems.models import DEFENDER_ABSENT, DEFENDER_PRESENT, Defender
from infraportal.systems.patchstate import STATE_CURRENT, STATE_MISSING, STATE_UNKNOWN
from infraportal.systems.repositories import SystemRepository
from infraportal.systems.runtime_checks import RuntimeEntry
from infraportal.systems.runtime_support import Support
from infraportal.systems.runtimes import PRODUCT_PHP, Runtime

from ..conftest import login
from .conftest import AUTH, REPORT, report

NOW = datetime(2026, 11, 28, 8, 0, tzinfo=UTC)
FULL = Details(
    address=True, team="Betrieb", environment="Produktion", products="Webshop", owner=True
)


def system(number: int, name: str = "", **changes: object) -> SimpleNamespace:
    values = {
        "id": number,
        "name": name or f"srv{number:02d}",
        "inventory": "auto",
        "last_report_at": NOW,
        "has_report": True,
        "os_family": "windows",
        "defender": Defender(DEFENDER_PRESENT),
    }
    values.update(changes)
    return SimpleNamespace(**values)


def health(state: str) -> SimpleNamespace:
    return SimpleNamespace(patch=SimpleNamespace(state=state))


def php(version: str, state: str, **changes: object) -> RuntimeEntry:
    runtime = Runtime(PRODUCT_PHP, version, version.rpartition(".")[0])
    return RuntimeEntry(runtime, Support(state), **changes)  # type: ignore[arg-type]


def inputs(**changes: object) -> Inputs:
    values: dict = {
        "health": {1: health(STATE_CURRENT)},
        "findings": {1: Findings()},
        "failed_ids": set(),
        "full_ids": set(),
        "filling_ids": set(),
    }
    values.update(changes)
    return Inputs(**values)


# --- Bewertung ----------------------------------------------------------------------------------


def test_a_healthy_server_passes_what_applies() -> None:
    rating = rate(system(1), inputs())  # type: ignore[arg-type]
    assert rating.results == {
        INVENTORY: True,
        PATCH: True,
        SUPPORT: None,
        RUNTIMES: None,
        DISK: True,
        SERVICES: True,
        CERTIFICATES: True,
        DEFENDER: True,
        VULNERABILITIES: None,
        DOCUMENTATION: None,
        OWNER: None,
    }
    assert (rating.passed, rating.applicable, rating.score, rating.band) == (6, 6, 100, BAND_GOOD)
    assert rating.failed == []
    assert set(rating.results) == set(CHECK_TITLES)


def test_every_check_can_fail_on_its_own() -> None:
    bad_findings = Findings(
        stopped_services=("x",),  # type: ignore[arg-type]
        expiring_certificates=("y",),  # type: ignore[arg-type]
        defender_problems=("Signaturen alt",),
        support=SimpleNamespace(),  # type: ignore[arg-type]
        support_state="ended",
        runtimes=(php("8.1.30", SUPPORT_ENDED),),
    )
    rating = rate(
        system(1),  # type: ignore[arg-type]
        inputs(
            health={1: health(STATE_MISSING)},
            findings={1: bad_findings},
            failed_ids={1},
            full_ids={1},
            vulnerabilities={1: {4: 2, 1: 9}},
            details={1: Details(address=True, team="  ", environment="Produktion")},
            documented=frozenset(),
        ),
    )
    assert rating.failed == list(CHECK_TITLES)
    assert (rating.score, rating.band) == (0, BAND_WEAK)
    # Nur niedrige Funde und ein Team: beides erfüllt.
    better = rate(
        system(1),  # type: ignore[arg-type]
        inputs(vulnerabilities={1: {1: 9, 2: 3}}, details={1: FULL}),
    )
    assert better.results[VULNERABILITIES] is True
    assert better.results[OWNER] is True


def test_missing_data_counts_neither_for_nor_against() -> None:
    # Ohne Inventar: nur was sich ohne Meldung des Servers sagen lässt.
    quiet = rate(
        system(1, inventory="none"),  # type: ignore[arg-type]
        inputs(health={1: health(STATE_UNKNOWN)}, findings={}, details={1: FULL}),
    )
    assert quiet.results[INVENTORY] is None
    assert quiet.results[PATCH] is None
    assert quiet.results[DISK] is None
    assert (quiet.applicable, quiet.score) == (1, 100)
    nothing = rate(system(1, inventory="none"), inputs(health={}, findings={}))  # type: ignore[arg-type]
    assert (nothing.applicable, nothing.score, nothing.band) == (0, None, BAND_NONE)
    # Linux hat keinen Defender; ein Host, den das Security Center nicht kennt, keine Wertung.
    linux = rate(system(1, os_family="linux", defender=None), inputs(vulnerabilities={2: {4: 1}}))  # type: ignore[arg-type]
    assert linux.results[DEFENDER] is None
    # Windows ohne gemeldeten oder mit entferntem Defender: unbekannt, nicht erfüllt.
    for missing in (None, Defender(DEFENDER_ABSENT)):
        assert rate(system(1, defender=missing), inputs()).results[DEFENDER] is None  # type: ignore[arg-type]
    assert linux.results[VULNERABILITIES] is None
    # Die Prognose „läuft bald voll“ zählt wie „voll“.
    assert rate(system(1), inputs(filling_ids={1})).results[DISK] is False  # type: ignore[arg-type]


def test_summary_and_order() -> None:
    good = rate(system(1), inputs())  # type: ignore[arg-type]
    fair = rate(
        system(2),
        inputs(health={2: health(STATE_CURRENT)}, findings={2: Findings()}, failed_ids={2}),
    )  # type: ignore[arg-type]
    weak = rate(
        system(3),  # type: ignore[arg-type]
        inputs(
            health={3: health(STATE_MISSING)},
            findings={3: Findings(defender_problems=("x",))},
            failed_ids={3},
            full_ids={3},
        ),
    )
    none = rate(system(4, inventory="none"), inputs(health={}, findings={}))  # type: ignore[arg-type]
    assert (fair.score, fair.band) == (83, BAND_FAIR)
    assert (weak.score, weak.band) == (33, BAND_WEAK)
    summary = summarize([good, fair, weak, none])
    assert (summary.servers, summary.rated, summary.average) == (4, 3, 72)
    assert summary.bands == {BAND_GOOD: 1, BAND_FAIR: 1, BAND_WEAK: 1, BAND_NONE: 1}
    by_key = {item.key: item for item in summary.checks}
    assert (by_key[INVENTORY].passed, by_key[INVENTORY].failed, by_key[INVENTORY].skipped) == (
        1,
        2,
        1,
    )
    assert by_key[INVENTORY].percent == 33
    assert by_key[SUPPORT].percent is None
    assert [r.system.id for r in weakest_first([none, good, weak, fair])] == [3, 2, 1, 4]


# --- Seite --------------------------------------------------------------------------------------


def test_the_details_check_names_what_is_missing() -> None:
    """Seit 3.63.0: Adresse, Sachgebiet, Umgebung und Produkt zählen als eine Prüfung, seit
    3.66.0 auch die verantwortliche Person."""
    assert CHECK_TITLES[OWNER] == "Angaben zum Server vollständig"
    assert FULL.missing == ()
    assert Details().missing == ("Adresse", "Sachgebiet", "Umgebung", "Produkt", "Verantwortlich")
    partly = rate(
        system(1),  # type: ignore[arg-type]
        inputs(
            details={
                1: Details(address=False, team="Betrieb", environment=" ", products="x", owner=True)
            }
        ),
    )
    assert partly.results[OWNER] is False
    assert partly.missing_details == ("Adresse", "Umgebung")
    # Ein System ohne Server im Portal hat keine Angaben: alles fehlt.
    unknown = rate(system(1), inputs(details={}))  # type: ignore[arg-type]
    assert unknown.results[OWNER] is False
    assert unknown.missing_details == (
        "Adresse",
        "Sachgebiet",
        "Umgebung",
        "Produkt",
        "Verantwortlich",
    )
    # Ohne die Angaben überhaupt (Tabelle nicht lesbar) zählt die Prüfung nicht.
    without = rate(system(1), inputs())  # type: ignore[arg-type]
    assert without.results[OWNER] is None
    assert without.missing_details == ()
    assert rate(system(1), inputs(details={1: FULL})).results[OWNER] is True  # type: ignore[arg-type]


def test_the_page_and_the_export_name_missing_details(
    client: TestClient, settings: Settings
) -> None:
    assert client.post(REPORT, json=report(), headers=AUTH).status_code == 200
    login(client)
    # Nur vom Inventar gemeldet, ohne Server-Eintrag: alle Angaben fehlen.
    text = client.get("/systems/reifegrad").text
    assert (
        "Angaben zum Server vollständig: Adresse, Sachgebiet, Umgebung, Produkt, Verantwortlich"
        " fehlt</span>" in text
    )
    with Database(settings.database_path).transaction() as conn:
        conn.execute(
            "INSERT INTO servers (system_id, name, products, applications, team, environment,"
            " tenants, description, created_by, created_at, updated_at)"
            " SELECT y.id, y.name, 'Webshop', '', 'Betrieb', '', '', '', u.id, ?, ?"
            " FROM systems y, users u LIMIT 1",
            ("2026-12-15T08:00:00Z", "2026-12-15T08:00:00Z"),
        )
        row = conn.execute("SELECT id FROM servers WHERE system_id IS NOT NULL").fetchone()
        assert row is not None
    text = client.get("/systems/reifegrad").text
    assert "Angaben zum Server vollständig: Adresse, Umgebung, Verantwortlich fehlt</span>" in text
    csv = client.get("/systems/reifegrad.csv").content.decode("utf-8")[1:].strip().split("\r\n")
    ending = ";Angaben zum Server vollständig;Fehlende Angaben;Stufe;Deckel der Stufe"
    assert csv[0].endswith(ending)
    assert ";nein;Adresse, Umgebung, Verantwortlich;" in csv[1]
    with Database(settings.database_path).transaction() as conn:
        conn.execute(
            "INSERT INTO server_addresses (server_id, position, ip_address) VALUES (?, 0, ?)",
            (row["id"], "192.0.2.10"),
        )
        conn.execute("UPDATE servers SET environment = 'Produktion' WHERE id = ?", (row["id"],))
        # Seit 3.66.0: eine verantwortliche Person (nicht nur Vertretung).
        conn.execute(
            "INSERT INTO system_owners (system_id, owner_user_id, updated_by, updated_at)"
            " SELECT s.system_id, u.id, 'admin', ? FROM servers s, users u WHERE s.id = ?"
            " LIMIT 1",
            ("2026-12-15T08:00:00Z", row["id"]),
        )
    text = client.get("/systems/reifegrad").text
    assert '<span class="pill mt-fail">Angaben zum Server vollständig' not in text
    csv = client.get("/systems/reifegrad.csv").content.decode("utf-8")[1:].strip().split("\r\n")
    assert ";ja;;" in csv[1]


def test_the_page_lists_servers_weakest_first(client: TestClient, settings: Settings) -> None:
    assert client.post(REPORT, json=report(), headers=AUTH).status_code == 200
    old = {
        "family": "windows",
        "name": "Windows Server 2012 R2 Standard",
        "version": "6.3.9600",
        "build": "9600",
        "last_boot": "2026-01-01T06:00:00Z",
        "last_update": "2025-01-01",
    }
    assert (
        client.post(
            REPORT, json=report(name="alt01", fqdn="alt01.firma.example", os=old), headers=AUTH
        ).status_code
        == 200
    )
    login(client)
    page = client.get("/systems/reifegrad")
    assert page.status_code == 200
    text = page.text
    assert "<h1>Reifegrad</h1>" in text
    assert "Durchschnitt über 2 bewertete Server" in text
    assert text.index(">alt01.firma.example</a>") < text.index(">web01.firma.example</a>")
    assert '<span class="pill mt-fail">Betriebssystem im Support</span>' in text
    assert "<progress max=" in text
    for title in CHECK_TITLES.values():
        assert title in text
    # Der Knopf in der Leiste der Anwendung und der Filter über eine Prüfung.
    assert 'href="/systems/reifegrad" aria-current="page">Reifegrad</a>' in text
    only = client.get("/systems/reifegrad", params={"check": "support"}).text
    assert ">alt01.firma.example</a>" in only
    assert ">web01.firma.example</a>" not in only
    assert "nicht erfüllt: Betriebssystem im Support" in only
    assert 'href="/systems/reifegrad.csv?check=support"' in only
    # Unsinn als Filter: alle.
    assert (
        ">web01.firma.example</a>"
        in client.get("/systems/reifegrad", params={"check": "x", "band": "y"}).text
    )
    csv = client.get("/systems/reifegrad.csv").content.decode("utf-8")[1:].strip().split("\r\n")
    assert csv[0].startswith("Server;Reifegrad (%);Erfüllt;Anwendbar;Inventar wird gelesen;")
    assert csv[1].startswith("alt01.firma.example;")
    assert len(csv) == 3
    assert client.get("/systems/patches").status_code == 200


def test_the_daily_value_is_recorded_once_per_day(client: TestClient, settings: Settings) -> None:
    client.post(REPORT, json=report(), headers=AUTH)
    record = client.app.state.systems.state.maturity_record
    first = record()
    second = record()
    assert first.servers == second.servers == 1
    with Database(settings.database_path).connect() as conn:
        rows = [
            tuple(row) for row in conn.execute("SELECT servers, rated, average FROM maturity_daily")
        ]
    assert rows == [(1, 1, first.average)]
    login(client)
    page = client.get("/systems/reifegrad").text
    assert "<h2>Verlauf</h2>" in page
    assert f"{first.average} %" in page


def test_the_store_keeps_one_row_per_day_and_reads_the_newest_first(
    repository: SystemRepository, tmp_path: Path
) -> None:
    """Das SQL des Reifegrads steht in einer Klasse der Anwendung, nicht in der Oberfläche."""
    store = MaturityStore(repository.database)
    # Kein Server eingetragen: lesbar, aber leer. Das ist etwas anderes als „nicht lesbar“.
    assert store.details() == {}
    assert store.history(90) == []

    def summary(average: int | None, rated: int) -> Summary:
        bands = {BAND_GOOD: rated, BAND_FAIR: 0, BAND_WEAK: 0, BAND_NONE: 3 - rated}
        return Summary(servers=3, rated=rated, average=average, bands=bands, checks=[])

    store.record(date(2026, 12, 16), summary(60, 2))
    store.record(date(2026, 12, 17), summary(None, 0))
    store.record(date(2026, 12, 17), summary(80, 3))
    assert store.history(90) == [(date(2026, 12, 17), 80, 3), (date(2026, 12, 16), 60, 2)]
    assert store.history(1) == [(date(2026, 12, 17), 80, 3)]
    with repository.database.connect() as conn:
        rows = [tuple(row) for row in conn.execute("SELECT * FROM maturity_daily ORDER BY day")]
    assert rows == [("2026-12-16", 3, 2, 60, 2, 0, 0), ("2026-12-17", 3, 3, 80, 3, 0, 0)]
    # Ohne Schema lassen sich die Angaben nicht lesen: None, die Prüfung zählt dann nicht.
    assert MaturityStore(Database(tmp_path / "leer.sqlite")).details() is None


def test_sap_sits_with_security_and_operations_by_default() -> None:
    (sap,) = [app for app in KNOWN_APPS if app.id == "sap"]
    assert sap.group == GROUP_SECURITY


def test_the_page_has_tabs_and_filters_open_the_servers(client: TestClient) -> None:
    """Kennzahlen oben, darunter Reiter."""
    client.post(REPORT, json=report(), headers=AUTH)
    client.app.state.systems.state.maturity_record()
    login(client)
    page = client.get("/systems/reifegrad").text
    keys = ["pruefungen", "server", "verlauf"]
    assert re.findall(r'<a id="tab-([a-z-]+)"', page) == keys
    for key in keys:
        assert f'id="{key}" data-tab-panel' in page
        assert page.count(f'id="{key}"') == 1
    assert 'href="#pruefungen" data-tab-selected>Prüfungen</a>' in page
    assert '>Server <span class="tab-count">1</span></a>' in page
    assert page.index('class="mt-stats"') < page.index('class="page-tabs"')
    assert "/-/static/tabs.js" in page
    # Ein Filter zeigt sein Ergebnis: Der Reiter „Server“ steht vorn, die Links nennen ihn.
    assert 'href="/systems/reifegrad?band=gut#server"' in page
    only = client.get("/systems/reifegrad", params={"check": "support"}).text
    assert 'href="#server" data-tab-selected' in only
    assert only.count("data-tab-selected") == 1
    assert 'href="/systems/reifegrad#server">Alle anzeigen</a>' in only
