"""Seit 3.59.0: bereitgestellte Updates aus dem Client des Configuration Manager (SCCM).

Die Abfrage des Servers liest die Klasse ``CCM_SoftwareUpdate`` mit (was dem Server zugewiesen ist
und noch fehlt, wie im Softwarecenter). Das Portal zeigt die Liste am Server und die Zahl im
Patch-Stand.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import Settings
from infraportal.db import Database
from infraportal.systems import inventory
from infraportal.systems.health import HealthService, HealthSettings
from infraportal.systems.patchstate import (
    STATE_CURRENT,
    STATE_MISSING,
    STATE_PENDING,
    STATE_REBOOT,
    PatchState,
)
from infraportal.systems.report_parse import ReportError, parse_report
from infraportal.systems.repositories import SystemRepository
from infraportal.systems.updates import MAX_UPDATES, STATE_TITLES, PendingUpdate

from ..conftest import login
from .conftest import AUTH, REPORT, report

NOW = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)
CUMULATIVE = {
    "id": "Site_0000/SUM_1111",
    "article": "5143580",
    "name": "2026-12 Cumulative Update for Microsoft server operating system (KB5143580)",
    "state": "8",
    "deadline": "2026-12-11T10:46:00Z",
    "available": "2026-12-11T10:46:00Z",
    "restart_deadline": "2026-12-11T10:46:00Z",
    "error": "0",
    "percent": "0",
    "url": "https://support.microsoft.com/help/5143580",
}
BROWSER = {
    "id": "Site_0000/SUM_2222",
    "article": "",
    "name": "Microsoft Edge-Stable Channel Version 159 Update",
    "state": "0",
    "deadline": "2026-12-11T06:00:00Z",
    "available": "2026-12-11T06:00:00Z",
    "restart_deadline": "",
    "error": "0",
    "percent": "0",
    "url": "javascript:alert(1)",
}
FAILED = {
    "id": "Site_0000/SUM_3333",
    "article": "5000001",
    "name": "Sicherheitsupdate für ein Produkt (KB5000001)",
    "state": "13",
    "deadline": "2026-12-20T06:00:00Z",
    "error": "2149842976",
}


def with_updates(*updates: dict, **changes: object) -> dict:
    return report(updates=list(updates), **changes)


# --- Meldung ------------------------------------------------------------------------------------


def test_report_without_the_part_means_not_reported() -> None:
    assert parse_report(report()).updates is None
    assert parse_report(with_updates()).updates == ()


def test_updates_are_read_and_sorted_by_urgency() -> None:
    found = parse_report(with_updates(BROWSER, CUMULATIVE, FAILED)).updates
    assert found is not None
    assert [u.article for u in found] == ["5000001", "5143580", ""]
    failed, cumulative, browser = found
    assert failed.failed
    assert failed.error_label == "0x80240020"
    assert failed.state_title == "Fehler"
    assert cumulative.restart_needed
    assert cumulative.kb == "KB5143580"
    assert cumulative.state_title == "Neustart nötig"
    assert cumulative.restart_deadline == datetime(2026, 12, 11, 10, 46, tzinfo=UTC)
    assert cumulative.link == "https://support.microsoft.com/help/5143580"
    assert browser.kb == ""
    assert browser.error_label == ""
    assert browser.restart_deadline is None
    # Nur https wird zum Link.
    assert browser.link == ""


def test_deadline_counts_only_before_the_installation() -> None:
    cumulative, browser = parse_report(with_updates(CUMULATIVE, BROWSER)).updates or ()
    assert browser.deadline_reached(NOW)
    assert not browser.deadline_reached(datetime(2026, 12, 11, 5, 0, tzinfo=UTC))
    # Installiert und wartet auf den Neustart: Die Frist ist kein Hinweis mehr.
    assert not cumulative.deadline_reached(NOW)


def test_every_documented_state_has_a_title() -> None:
    assert sorted(STATE_TITLES) == list(range(24))
    unknown = PendingUpdate("", "", "x", 42, None, None, None, None, None, "")
    assert unknown.state_title == "Zustand 42"
    assert PendingUpdate("", "", "x", None, None, None, None, None, None, "").state_title == (
        "unbekannt"
    )


@pytest.mark.parametrize(
    ("updates", "message"),
    [
        ("x", "updates: Liste erwartet"),
        (["x"], "updates[0]: Objekt erwartet"),
        ([{"name": ""}], "updates[0]: name erwartet"),
        ([{"name": "A", "state": "x"}], "updates[0].state: Zahl erwartet"),
        ([{"name": "A", "deadline": "morgen"}], "updates[0].deadline: Zeitpunkt"),
        ([{"name": "A", "percent": "101"}], "updates[0].percent: Zahl außerhalb"),
        ([{"name": "A"}] * (MAX_UPDATES + 1), f"updates: höchstens {MAX_UPDATES}"),
    ],
)
def test_invalid_updates_are_rejected(updates: object, message: str) -> None:
    with pytest.raises(ReportError, match=message.replace("[", r"\[").replace("]", r"\]")):
        parse_report(report(updates=updates))


# --- Speicher -----------------------------------------------------------------------------------


def test_each_full_report_replaces_the_list(settings: Settings) -> None:
    database = Database(settings.database_path)
    database.migrate()
    repository = SystemRepository(database)
    stored = repository.store_report(parse_report(with_updates(CUMULATIVE, BROWSER)), now=NOW)
    system = repository.get_system(stored.system_id)
    assert system is not None
    assert system.updates_reported
    assert [u.article for u in repository.pending_updates(system.id)] == ["5143580", ""]
    counts = repository.update_counts(NOW)[system.id]
    assert (counts.total, counts.restart, counts.failed, counts.due) == (2, 1, 0, 1)
    # Alles installiert: Der Client meldet eine leere Liste.
    repository.store_report(parse_report(with_updates()), now=NOW)
    assert repository.pending_updates(system.id) == []
    assert repository.get_system(system.id).updates_reported  # type: ignore[union-attr]
    assert system.id not in repository.update_counts(NOW)
    # Ohne den Teil (kein Client, nicht lesbar): nicht gemeldet.
    repository.store_report(parse_report(report()), now=NOW)
    assert not repository.get_system(system.id).updates_reported  # type: ignore[union-attr]


# --- Patch-Stand --------------------------------------------------------------------------------


def patch_of(repository: SystemRepository, data: dict, now: datetime = NOW) -> PatchState:
    stored = repository.store_report(parse_report(data), now=now)
    system = repository.get_system(stored.system_id)
    assert system is not None
    return HealthService(repository, HealthSettings()).assess_one(system, now).patch


@pytest.fixture
def repository(settings: Settings) -> SystemRepository:
    database = Database(settings.database_path)
    database.migrate()
    return SystemRepository(database)


def current(**changes: object) -> dict:
    """Server, der ohne die Liste des Clients als „aktuell“ gilt."""
    data = report(**changes)
    data["os"] = {**data["os"], "last_update": "2026-12-10", "last_boot": "2026-12-10T06:00:00Z"}
    return data


def test_open_updates_end_the_state_current(repository: SystemRepository) -> None:
    assert patch_of(repository, current()).state == STATE_CURRENT
    assert patch_of(repository, current(updates=[])).state == STATE_CURRENT
    later = {**BROWSER, "deadline": "2026-12-20T06:00:00Z"}
    waiting = patch_of(repository, current(updates=[later]))
    assert waiting.state == STATE_PENDING
    assert waiting.title == "Updates offen"
    assert waiting.reasons == ("1 bereitgestelltes Update offen (SCCM).",)
    # Die Frist läuft noch: Für den Reifegrad ist das in Ordnung.
    assert not waiting.urgent


def test_reached_deadline_or_error_is_urgent(repository: SystemRepository) -> None:
    due = patch_of(repository, current(updates=[BROWSER]))
    assert due.state == STATE_PENDING
    assert due.urgent
    assert due.reasons == ("1 bereitgestelltes Update offen (SCCM), davon 1 mit erreichter Frist.",)
    failed = patch_of(repository, current(updates=[FAILED, BROWSER]))
    assert failed.urgent
    assert failed.reasons == (
        "2 bereitgestellte Updates offen (SCCM), davon 1 mit Fehler, 1 mit erreichter Frist.",
    )


def test_update_waiting_for_the_restart_means_restart_pending(
    repository: SystemRepository,
) -> None:
    found = patch_of(repository, current(updates=[CUMULATIVE]))
    assert found.state == STATE_REBOOT
    assert found.reasons == (
        "1 bereitgestelltes Update offen (SCCM), davon 1 installiert, Neustart nötig.",
    )


def test_missing_patchday_names_the_open_updates_too(repository: SystemRepository) -> None:
    old = report(updates=[BROWSER])
    old["os"] = {**old["os"], "last_update": "2026-10-01"}
    found = patch_of(repository, old)
    assert found.state == STATE_MISSING
    assert found.reasons[-1].startswith("1 bereitgestelltes Update offen (SCCM)")


def test_maturity_counts_open_updates_only_when_urgent(client: TestClient) -> None:
    later = {**BROWSER, "deadline": "2099-01-01T06:00:00Z"}
    assert client.post(REPORT, json=current(updates=[later]), headers=AUTH).status_code == 200
    login(client)
    page = client.get("/systems/patches").text
    assert '<span class="pill">Updates offen</span>' in page
    assert "Updates offen (1)" in page
    only = client.get("/systems/patches", params={"state": "pending"}).text
    assert "web01" in only


# --- Oberfläche ---------------------------------------------------------------------------------


def system_id_of(client: TestClient) -> int:
    page = client.get("/systems/").text
    return int(page.split('href="/systems/systems/')[1].split('"')[0])


def test_server_page_lists_the_updates(client: TestClient) -> None:
    assert (
        client.post(
            REPORT, json=with_updates(BROWSER, CUMULATIVE, FAILED), headers=AUTH
        ).status_code
        == 200
    )
    login(client)
    detail = client.get(f"/systems/systems/{system_id_of(client)}").text
    section = detail.split('id="updates"')[1].split("</section>")[0]
    assert "Bereitgestellte Updates" in section
    assert "(3)" in section
    assert "KB5143580" in section
    assert '<span class="pill">Neustart nötig</span>' in section
    assert '<span class="pill">Fehler</span>' in section
    assert "0x80240020" in section
    assert 'href="https://support.microsoft.com/help/5143580"' in section
    assert "javascript:" not in section
    assert "Frist erreicht" in section
    assert "Diese Seite zeigt nur an" in section


def test_server_page_without_open_updates_and_without_client(client: TestClient) -> None:
    assert client.post(REPORT, json=with_updates(), headers=AUTH).status_code == 200
    login(client)
    number = system_id_of(client)
    detail = client.get(f"/systems/systems/{number}").text
    assert "Kein bereitgestelltes Update offen." in detail
    assert client.post(REPORT, json=report(), headers=AUTH).status_code == 200
    assert 'id="updates"' not in client.get(f"/systems/systems/{number}").text


def test_patch_overview_counts_only_where_reported(client: TestClient) -> None:
    login(client)
    assert client.post(REPORT, json=report(), headers=AUTH).status_code == 200
    # Kein Server meldet den Teil: keine Spalte.
    assert "Offene Updates" not in client.get("/systems/patches").text
    other = with_updates(CUMULATIVE, FAILED, name="db01", fqdn="db01.firma.example")
    assert client.post(REPORT, json=other, headers=AUTH).status_code == 200
    page = client.get("/systems/patches").text
    assert "Offene Updates</th>" in page
    row = page.split("db01")[1].split("</tr>")[0]
    assert '#updates">2</a>' in row
    assert "1 mit Fehler" in row
    assert "Neustart nötig" in row
    plain = page.split("web01")[1].split("</tr>")[0]
    assert '<td data-label="Offene Updates" class="num">—</td>' in plain
    export = client.get("/systems/patches.csv").content.decode("utf-8-sig").splitlines()
    assert "Offene Updates (SCCM)" in export[0]
    column = export[0].split(";").index("Offene Updates (SCCM)")
    by_name = {line.split(";")[0]: line.split(";")[column] for line in export[1:]}
    assert by_name["db01.firma.example"] == "2"
    assert by_name["web01.firma.example"] == ""


# --- Abfrageblock -------------------------------------------------------------------------------


def test_query_reads_the_client_only_where_it_exists() -> None:
    script = inventory.SCRIPT
    assert r"HKLM:\SYSTEM\CurrentControlSet\Services\CcmExec" in script
    assert r'-Namespace "root\ccm\ClientSDK" -ClassName CCM_SoftwareUpdate' in script
    assert "updates   = $updates" in script
    assert '$missing += "SCCM-Updates"' in script
    # Der Block liest nur: kein Aufruf einer Methode des Clients.
    assert "Invoke-CimMethod" not in script
    assert "InstallUpdates" not in script


def test_collection_script_carries_the_same_block() -> None:
    root = Path(__file__).parent.parent.parent
    text = (root / "deploy" / "skripte" / "system-abfrage.ps1").read_text(encoding="utf-8-sig")
    assert "CCM_SoftwareUpdate" in text
