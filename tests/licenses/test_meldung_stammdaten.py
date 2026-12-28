"""Seit 3.46.0: Meldung mit Stammdaten (Hersteller, Produkt, Lizenznummer, Ablauf, Mandant,
Sachgebiet), Migration 68, Sperre im Formular, Zuordnung des Mandanten zur Vorschlagsliste."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import date
from pathlib import Path

import pytest

from infraportal.db import _MIGRATIONS, Database, _split_statements
from infraportal.licenses.api import ReportError, parse_report, resolve_tenant
from infraportal.licenses.models import LicenseInput, ReportedLicense
from infraportal.licenses.repository import LicenseRepository
from infraportal.suggestions import SuggestionStore

from ..conftest import login
from .test_meldung import AUTH, api_client, repo, report  # noqa: F401 (Fixture)
from .test_web import license_form

FULL = {
    "key": "M1",
    "name": "Programm (M1)",
    "purchased": 50,
    "used": 20,
    "vendor": "Beispiel GmbH",
    "product": "Programm",
    "license_number": "99000001",
    "ends_on": "2027-08-31",
    "tenant": "Nord",
    "team": "Betrieb",
}


def test_migration_68_from_a_database_with_data(tmp_path: Path) -> None:
    path = tmp_path / "portal.sqlite3"
    stamp = "2026-12-01T00:00:00Z"
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("PRAGMA foreign_keys = ON")
        for script in _MIGRATIONS[:67]:
            for statement in _split_statements(script):
                conn.execute(statement)
        conn.execute("PRAGMA user_version = 67")
        conn.execute(
            "INSERT INTO licenses (product, vendor, purchased, used, source, source_key,"
            " reported_at, team, created_at, updated_at)"
            " VALUES ('Programm (M1)', '', 50, 20, 'Beispielprogramm', 'M1', ?, '', ?, ?)",
            (stamp, stamp, stamp),
        )
        conn.execute(
            "INSERT INTO licenses (product, contract, team, created_at, updated_at)"
            " VALUES ('Editor', 'V-1', 'Betrieb', ?, ?)",
            (stamp, stamp),
        )
    database = Database(path)
    database.migrate()
    assert database.schema_version() == len(_MIGRATIONS) >= 68
    reported, manual = sorted(LicenseRepository(database).licenses(), key=lambda item: item.id)
    assert (reported.product, reported.source_key, reported.used) == ("Programm (M1)", "M1", 20)
    assert (reported.tenants, reported.license_number, reported.report_fields) == ("", "", ())
    assert (manual.product, manual.contract, manual.team, manual.tenants) == (
        "Editor",
        "V-1",
        "Betrieb",
        "",
    )


@pytest.mark.parametrize(
    ("raw", "choices", "expected"),
    [
        ("Nord", ["12 Nord", "13 Süd"], "12 Nord"),
        ("nord", ["Nord (12)", "Süd (13)"], "Nord (12)"),
        ("12", ["12 Nord", "13 Süd"], "12 Nord"),
        # Gleich gewinnt vor Wort.
        ("Nord", ["Nord", "12 Nord"], "Nord"),
        # Bindestrich trennt keine Wörter.
        ("Nord", ["12 Nord", "14 Nord-Ost"], "12 Nord"),
        ("Nord-Ost", ["12 Nord", "14 Nord-Ost"], "14 Nord-Ost"),
        ("Nord", ["14 Nord-Ost"], None),
        # Seit 3.47.1: Hängt nur eine Nummer per Bindestrich am Wort, zählen beide auch einzeln.
        ("Nord", ["Nord-12", "Süd-13"], "Nord-12"),
        ("nord", ["12-Nord", "13-Süd"], "12-Nord"),
        ("12", ["Nord-12", "Süd-13"], "Nord-12"),
        ("Nord", ["Nord-12", "Nord-Ost-14"], "Nord-12"),
        ("Nord", ["Nord-12", "15 Nord"], None),
        ("12", ["12-13"], None),
        # Mehrdeutig oder kein Treffer: offen lassen.
        ("Nord", ["12 Nord", "15 Nord"], None),
        ("West", ["12 Nord"], None),
        ("Nor", ["12 Nord"], None),
    ],
)
def test_resolve_tenant(raw: str, choices: list[str], expected: str | None) -> None:
    assert resolve_tenant(raw, choices) == expected


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"ends_on": "31.08.2027"}, "entries[0].ends_on: Datum als JJJJ-MM-TT"),
        ({"ends_on": 20270831}, "entries[0].ends_on: Datum als Text"),
        ({"product": "  "}, "entries[0].product: darf nicht leer sein"),
        ({"vendor": 5}, "entries[0].vendor: Text erwartet"),
        ({"license_number": "x" * 201}, "entries[0].license_number: höchstens 200"),
    ],
)
def test_report_names_the_wrong_new_field(change: dict, message: str) -> None:
    with pytest.raises(ReportError, match=message.replace("[", r"\[").replace("]", r"\]")):
        parse_report(report({**FULL, **change}))


def test_old_reports_still_parse_without_master_data() -> None:
    _, (entry,) = parse_report(report())
    assert entry.given() == {}
    assert (entry.tenants, entry.team) == (None, None)


def test_report_sets_master_data_and_keeps_tenant_and_team(tmp_path: Path) -> None:
    repository = repo(tmp_path)
    first = ReportedLicense(
        key="M1",
        name="Programm (M1)",
        purchased=50,
        used=20,
        product="Programm",
        vendor="Beispiel GmbH",
        license_number="99000001",
        ends_on=date(2027, 8, 31),
        tenants="12 Nord",
        team="Betrieb",
    )
    assert repository.apply_report("Beispielprogramm", [first]) == (1, 0)
    (item,) = repository.licenses()
    assert (item.product, item.vendor, item.license_number, item.ends_on) == (
        "Programm",
        "Beispiel GmbH",
        "99000001",
        date(2027, 8, 31),
    )
    assert (item.tenants, item.team) == ("12 Nord", "Betrieb")
    assert item.report_fields == ("product", "vendor", "license_number", "ends_on")
    assert item.locked("ends_on")
    assert item.locked("purchased")
    assert not item.locked("team")

    # Verlängert: neues Datum, andere Nummer. Mandant und Sachgebiet bleiben, wie sie sind.
    second = ReportedLicense(
        key="M1",
        name="Programm (M1)",
        purchased=None,
        used=21,
        product="Programm",
        vendor="Beispiel GmbH",
        license_number="99000002",
        ends_on=date(2028, 8, 31),
        tenants="13 Süd",
        team="Anderes",
    )
    assert repository.apply_report("Beispielprogramm", [second]) == (0, 1)
    item = repository.license(item.id)
    assert item is not None
    assert (item.license_number, item.ends_on, item.purchased, item.used) == (
        "99000002",
        date(2028, 8, 31),
        50,
        21,
    )
    assert (item.tenants, item.team) == ("12 Nord", "Betrieb")

    # Ohne Stammdaten: Werte bleiben, das Formular gibt sie wieder frei.
    repository.apply_report("Beispielprogramm", [ReportedLicense("M1", "x", 50, 22)])
    item = repository.license(item.id)
    assert item is not None
    assert (item.product, item.license_number, item.report_fields) == ("Programm", "99000002", ())
    assert not item.locked("product")


def test_report_fills_empty_tenant_and_team_of_an_existing_license(tmp_path: Path) -> None:
    repository = repo(tmp_path)
    repository.apply_report("Beispielprogramm", [ReportedLicense("M1", "Programm (M1)", 5, 1)])
    (item,) = repository.licenses()
    assert (item.product, item.vendor, item.tenants, item.team) == ("Programm (M1)", "", "", "")
    repository.apply_report(
        "Beispielprogramm",
        [
            ReportedLicense(
                "M1", "Programm (M1)", 5, 1, product="Programm", tenants="12 Nord", team="Betrieb"
            )
        ],
    )
    item = repository.license(item.id)
    assert item is not None
    assert (item.product, item.tenants, item.team) == ("Programm", "12 Nord", "Betrieb")


def test_form_keeps_reported_fields(tmp_path: Path) -> None:
    repository = repo(tmp_path)
    repository.apply_report(
        "Beispielprogramm",
        [ReportedLicense("M1", "x", 5, 1, product="Programm", ends_on=date(2027, 8, 31))],
    )
    (item,) = repository.licenses()
    repository.save_license(
        LicenseInput(
            product="Umbenannt",
            vendor="Hand",
            ends_on=date(2030, 1, 1),
            license_number="L-1",
            tenants="12 Nord",
            team="Betrieb",
        ),
        item.id,
    )
    item = repository.license(item.id)
    assert item is not None
    # product und ends_on kommen aus der Meldung; vendor und Lizenznummer hat sie nicht geliefert.
    assert (item.product, item.ends_on) == ("Programm", date(2027, 8, 31))
    assert (item.vendor, item.license_number, item.tenants) == ("Hand", "L-1", "12 Nord")


def test_api_resolves_the_tenant_from_the_list(api_client) -> None:  # noqa: F811
    client, settings = api_client
    store = SuggestionStore(Database(settings.database_path), settings.enabled_apps)
    store.add("tenants", ["12 Nord", "13 Süd", "14 Nord-Ost"])
    answer = client.post(
        "/api/v1/licenses/report",
        json=report(FULL, {**FULL, "key": "M2", "tenant": "West"}),
        headers=AUTH,
    )
    assert answer.status_code == 200, answer.text
    assert answer.json() == {"added": 2, "updated": 0, "tenants_unresolved": ["M2"]}
    first, second = sorted(
        LicenseRepository(Database(settings.database_path)).licenses(), key=lambda item: item.id
    )
    assert (first.tenants, first.team, first.vendor) == ("12 Nord", "Betrieb", "Beispiel GmbH")
    assert (second.tenants, second.team) == ("", "Betrieb")
    # Mandanten an Lizenzen zählen in der Vorschlagsliste mit.
    overview = {item.field.name: item for item in store.overview()}["tenants"]
    assert ("licenses", 1) in next(e for e in overview.entries if e.value == "12 Nord").usage


def test_form_shows_locks_and_new_fields(api_client) -> None:  # noqa: F811
    client, settings = api_client
    client.post("/api/v1/licenses/report", json=report(FULL), headers=AUTH)
    assert login(client).status_code == 303
    (item,) = LicenseRepository(Database(settings.database_path)).licenses()
    page = client.get(f"/licenses/licenses/{item.id}").text
    assert 'name="product" value="Programm" maxlength="200" required readonly' in page
    assert 'name="license_number" value="99000001" maxlength="200" readonly' in page
    assert 'name="ends_on" value="31.08.2027"' in page
    assert "ebenso die übrigen gemeldeten Felder" in page
    assert 'name="tenants"' in page
    saved = client.post(
        f"/licenses/licenses/{item.id}",
        data=license_form(
            client,
            product="Anders",
            vendor="Anders",
            ends_on="2030-01-01",
            license_number="0",
            tenants="Nord, Süd",
            team="Betrieb",
        ),
        follow_redirects=False,
    )
    assert saved.status_code == 303
    item = LicenseRepository(Database(settings.database_path)).license(item.id)
    assert item is not None
    assert (item.product, item.vendor, item.license_number, item.ends_on) == (
        "Programm",
        "Beispiel GmbH",
        "99000001",
        date(2027, 8, 31),
    )
    assert item.tenants == "Nord, Süd"
    listing = client.get("/licenses/licenses?q=99000001").text
    assert "Programm" in listing
    assert "Nord, Süd" in listing
    csv = client.get("/licenses/licenses.csv").content.decode("utf-8-sig")
    header, row = csv.splitlines()[:2]
    assert header.endswith("Sachgebiet;Mandant;Lizenznummer")
    assert row.endswith("Betrieb;Nord, Süd;99000001")
