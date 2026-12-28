"""Systeme Teil 2 (seit 1.31.0): Suche über alle Systeme, Aufbewahrung, Nutzung in Firewall und
Zertifikaten."""

from __future__ import annotations

import csv
import io
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import CERTIFICATES_APP, FIREWALL_APP, SYSTEMS_APP, Settings, load_settings
from infraportal.db import Database
from infraportal.env import ConfigError
from infraportal.systems.report_parse import parse_report
from infraportal.systems.repositories import SystemRepository

from ..conftest import base_env, csrf_from, login, system_suggestion_store
from .conftest import AUTH, REPORT, report


def software(*items: tuple[str, str]) -> list[dict]:
    return [{"name": name, "version": version} for name, version in items]


# --- Suche über alle Systeme --------------------------------------------------------------


def test_search_matches_name_part_and_version_prefix(repository: SystemRepository) -> None:
    repository.store_report(
        parse_report(report(software=software(("Laufzeit", "8.0.11"), ("Editor", "1.0"))))
    )
    repository.store_report(
        parse_report(
            report(name="db01", software=software(("Laufzeit", "9.0.1"), ("Laufzeit_X", "8.1")))
        )
    )
    assert [(h.system, h.version) for h in repository.search_software("laufzeit")] == [
        ("web01", "8.0.11"),
        ("db01", "9.0.1"),
        ("db01", "8.1"),
    ]
    assert [(h.system, h.name) for h in repository.search_software("lauf", "8.")] == [
        ("web01", "Laufzeit"),
        ("db01", "Laufzeit_X"),
    ]
    assert [h.system for h in repository.search_software(version="9")] == ["db01"]
    # Platzhalter der Datenbank sind gewöhnliche Zeichen.
    assert [h.name for h in repository.search_software("_X")] == ["Laufzeit_X"]
    assert repository.search_software("%") == []


def test_search_page_lists_hits_and_exports_them(client: TestClient) -> None:
    client.post(REPORT, headers=AUTH, json=report(software=software(("Laufzeit", "8.0.11"))))
    client.post(
        REPORT,
        headers=AUTH,
        json=report(name="db01.firma.example", software=software(("=Laufzeit", "9.0.1"))),
    )
    login(client)
    empty = client.get("/systems/software").text
    assert "Anwendung suchen" in empty
    assert "<table" not in empty
    page = client.get("/systems/software", params={"q": "laufzeit"}).text
    assert "2 Treffer auf 2 Servern" in page
    assert '<a href="/systems/systems/1">web01.firma.example</a>' in page
    assert 'href="/systems/software.csv?q=laufzeit"' in page
    assert (
        "Keine Anwendung passt zur Suche."
        in client.get("/systems/software", params={"q": "gibt-es-nicht"}).text
    )
    exported = client.get("/systems/software.csv", params={"q": "laufzeit"})
    assert exported.headers["content-type"].startswith("text/csv")
    # Seit 1.43.0 mit BOM wie alle Exporte (Excel liest sonst Umlaute falsch).
    assert exported.text.startswith(chr(0xFEFF))
    rows = list(csv.reader(io.StringIO(exported.text.lstrip(chr(0xFEFF))), delimiter=";"))
    assert rows[0] == ["Server", "Anwendung", "Version", "Hersteller", "Installiert"]
    # Eine Zelle, die wie eine Formel beginnt, wird als Text gekennzeichnet.
    assert rows[1:] == [
        ["db01.firma.example", "'=Laufzeit", "9.0.1", "", ""],
        ["web01.firma.example", "Laufzeit", "8.0.11", "", ""],
    ]
    assert client.get("/systems/software.csv").text.count("\n") == 1
    detail = client.get("/systems/systems/1").text
    assert 'href="/systems/software?q=Laufzeit"' in detail


# --- Aufbewahrung des Verlaufs ------------------------------------------------------------


def test_old_history_is_removed_with_the_next_report(repository: SystemRepository) -> None:
    start = datetime(2025, 1, 1, tzinfo=UTC)
    repository.store_report(parse_report(report(software=software(("A", "1")))), now=start)
    repository.store_report(
        parse_report(report(software=software(("A", "2")))), now=start + timedelta(days=1)
    )
    later = start + timedelta(days=400)
    result = repository.store_report(
        parse_report(report(software=software(("A", "3")))), now=later, history_days=365
    )
    changes = repository.changes(result.system_id)
    assert [(c.old_version, c.new_version) for c in changes] == [("2", "3")]


def test_history_without_limit_is_kept(repository: SystemRepository) -> None:
    start = datetime(2025, 1, 1, tzinfo=UTC)
    repository.store_report(parse_report(report(software=software(("A", "1")))), now=start)
    repository.store_report(
        parse_report(report(software=software(("A", "2")))), now=start + timedelta(days=1)
    )
    result = repository.store_report(
        parse_report(report(software=software(("A", "3")))), now=start + timedelta(days=400)
    )
    assert len(repository.changes(result.system_id)) == 2


def test_history_setting_is_checked(tmp_path: Path) -> None:
    env = base_env(tmp_path)
    assert load_settings(env).systems_history_days == 365
    assert load_settings({**env, "SYSTEMS_HISTORY_DAYS": "90"}).systems_history_days == 90
    with pytest.raises(ConfigError):
        load_settings({**env, "SYSTEMS_HISTORY_DAYS": "7"})


# --- Vorschlagsliste Server / System ------------------------------------------------------


def test_reported_systems_are_suggested_and_renamed_with_the_list(
    repository: SystemRepository, settings: Settings
) -> None:
    """Seit 1.33.0 benennt die Liste auch das System um; der neue Name muss ein FQDN sein."""
    system_id = repository.store_report(parse_report(report(name="web01.firma.example"))).system_id
    store = system_suggestion_store(
        Database(settings.database_path), [CERTIFICATES_APP, FIREWALL_APP, SYSTEMS_APP]
    )
    assert "web01.firma.example" in store.for_forms()["system"]
    with pytest.raises(ValueError, match=r"kein vollständiger Name \(FQDN\)"):
        store.rename("system", "web01.firma.example", "web99", apply_to_records=True)
    assert repository.find_by_name("web01.firma.example") is not None
    store.rename("system", "web01.firma.example", "web99.firma.example", apply_to_records=True)
    assert repository.find_by_name("web01.firma.example") is None
    renamed = repository.find_by_name("web99.firma.example")
    assert renamed is not None
    assert renamed.id == system_id
    assert "web99.firma.example" in store.for_forms()["system"]


# --- Firewall-Management nutzt die Meldung --------------------------------------------------


def lookup(client: TestClient, **fields: str):
    form = client.get("/systems/servers/new?back=firewall")
    data = {
        "name": "web01.firma.example",
        "ip_address": "",
        "network": "",
        "vlan": "",
        "products": "",
        "applications": "",
        "team": "Betrieb",
        "description": "",
        "lookup": "1",
        "csrf_token": csrf_from(form.text),
    }
    data.update(fields)
    return client.post("/systems/servers/new?back=firewall", data=data, follow_redirects=False)


def test_new_server_suggests_reported_systems(client: TestClient) -> None:
    client.post(REPORT, headers=AUTH, json=report())
    login(client)
    form = client.get("/systems/servers/new?back=firewall").text
    assert '<option value="web01.firma.example"></option>' in form


def test_lookup_takes_addresses_and_network_from_the_report(client: TestClient) -> None:
    client.post(REPORT, headers=AUTH, json=report())
    login(client)
    first = lookup(client)
    assert first.status_code == 200
    assert "laut seiner Meldung in „Server / Systeme“" in first.text
    assert 'name="ip_address" value="192.0.2.10"' in first.text
    assert 'name="network" value="192.0.2.0/24"' in first.text
    assert "trägt 2001:db8:1:2::5 unter" in first.text
    both = lookup(client, lookup_all="1", ip_address="192.0.2.10", network="192.0.2.0/24")
    assert 'name="addr-0-ip_address" value="2001:db8:1:2::5"' in both.text
    assert 'name="addr-0-network" value="2001:db8:1:2::/64"' in both.text


def test_lookup_without_report_still_asks_dns(client: TestClient) -> None:
    login(client)
    response = lookup(client, name="unbekannt")
    assert "keine Adresse gefunden: nicht auflösbar" in response.text
    assert "Meldung in „Server / Systeme“" not in response.text


def test_server_page_compares_with_the_report(client: TestClient) -> None:
    client.post(REPORT, headers=AUTH, json=report())
    login(client)
    form = client.get("/systems/servers/new?back=firewall")
    created = client.post(
        "/systems/servers/new?back=firewall",
        data={
            "name": "web01.firma.example",
            "ip_address": "192.0.2.10",
            "network": "192.0.2.0/24",
            "vlan": "",
            "products": "",
            "applications": "",
            "team": "Betrieb",
            "description": "",
            "addr-0-ip_address": "192.0.2.99",
            "addr-0-network": "",
            "addr-0-vlan": "",
            "csrf_token": csrf_from(form.text),
        },
        follow_redirects=False,
    )
    page = client.get(created.headers["location"]).text
    assert "Der Server meldet andere Adressen als hier eingetragen." in page
    assert 'Gemeldet, aber nicht eingetragen: <span class="mono">2001:db8:1:2::5</span>' in page
    assert 'Eingetragen, aber nicht gemeldet: <span class="mono">192.0.2.99</span>' in page
    assert 'href="/systems/lookup?name=web01.firma.example"' in page


def test_server_page_is_quiet_when_addresses_match_or_nothing_is_reported(
    client: TestClient,
) -> None:
    client.post(REPORT, headers=AUTH, json=report(addresses=[{"ip": "192.0.2.10", "prefix": "24"}]))
    login(client)
    for name in ("web01.firma.example", "ohne-meldung.firma.example"):
        form = client.get("/systems/servers/new?back=firewall")
        created = client.post(
            "/systems/servers/new?back=firewall",
            data={
                "name": name,
                "ip_address": "192.0.2.10" if name == "web01.firma.example" else "192.0.2.50",
                "network": "",
                "vlan": "",
                "products": "",
                "applications": "",
                "team": "Betrieb",
                "description": "",
                "csrf_token": csrf_from(form.text),
            },
            follow_redirects=False,
        )
        page = client.get(created.headers["location"]).text
        assert "meldet andere Adressen" not in page
        # Seit 2.6.2 immer ein Verweis ins Inventar, auch ohne Meldung.
        assert f"/systems/lookup?name={name}" in page
        reported = name == "web01.firma.example"
        assert ("Betriebssystem und installierte Anwendungen anzeigen" in page) == reported
        assert ("(noch keine Daten gemeldet)" in page) == (not reported)
        target = client.get(f"/systems/lookup?name={name}", follow_redirects=False)
        assert target.headers["location"].startswith("/systems/systems/")


# --- Zertifikatsinventar -------------------------------------------------------------------


def test_monitoring_form_suggests_reported_names(client: TestClient) -> None:
    client.post(REPORT, headers=AUTH, json=report())
    client.post(REPORT, headers=AUTH, json=report(name="ohne", fqdn="ohne"))
    login(client)
    page = client.get("/certmanager/monitoring").text
    assert (
        '<datalist id="host-suggestions"><option value="web01.firma.example"></option></datalist>'
        in page
    )


def test_certificate_form_suggests_reported_systems(client: TestClient) -> None:
    client.post(REPORT, headers=AUTH, json=report())
    login(client)
    page = client.get("/certmanager/certificates/new")
    assert page.status_code == 200
    lists = client.get("/suggestions", params={"field": "system"}).text
    assert "web01" in lists
