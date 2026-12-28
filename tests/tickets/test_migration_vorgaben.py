"""Seit 5.0.0: Migration 139 erhält im Bestand die bisherigen Vorgaben zu Azure DevOps.

Eine neue Installation bekommt die neuen Vorgaben. Bestand ist, wer Azure DevOps benutzt: die
Adresse in den Einstellungen, eine Spur in den Daten oder eine Datenbank von vor 1.19.0, deren
Azure DevOps noch in portal.env stehen kann.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from infraportal.config import Settings
from infraportal.db import Database, latest_schema_version
from infraportal.repository import ROLE_USER, Repository
from infraportal.runtime_settings import ENV_IMPORTED_KEY, SettingsStore, resolve_settings

from ..conftest import base_env

URL = "https://devops.example.test/sammlung"
OLD = {
    "AZDO_WORK_ITEM_TYPE": "Aufgabe",
    "TICKETS_STORY_TASKS": "Test,Umsetzung,Transport/Dokumentation",
    "TASKS_TICKET_MIN_DIGITS": "6",
    "TASKS_TICKET_MAX_DIGITS": "6",
    "TICKETS_TENANT_REQUIRED": "true",
}
"""Was die Migration im Bestand einträgt: bis 4.14.x fest im Programm oder die Vorgabe."""
OWN = {
    "AZDO_WORK_ITEM_TYPE": "Issue",
    "TICKETS_STORY_TASKS": "Planung,Abnahme",
    "TASKS_TICKET_MIN_DIGITS": "3",
    "TASKS_TICKET_MAX_DIGITS": "8",
    "TICKETS_TENANT_REQUIRED": "false",
}
"""Eigene Werte, die schon gesetzt sind."""


def existing(tmp_path: Path, *, marker: bool = True, **values: str) -> Path:
    """Stand 138 mit einem Benutzer. ``marker``: portal.env ist schon übernommen (ab 1.19.0)."""
    path = Path(base_env(tmp_path)["DATABASE_PATH"])
    database = Database(path)
    database.migrate()
    Repository(database).create_user("erika", "langes-Passwort-1", ROLE_USER, apps=["tickets"])
    store = SettingsStore(database)
    if marker:
        store.set_meta(ENV_IMPORTED_KEY, "1.19.0")
    store.replace(values, "admin")
    back(path)
    return path


def back(path: Path) -> None:
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("PRAGMA user_version = 138")


def migrated(path: Path) -> dict[str, str]:
    """Die Einstellungen dieser Migration, nachdem sie gelaufen ist."""
    database = Database(path)
    database.migrate()
    assert database.schema_version() == latest_schema_version() >= 139
    return {key: value for key, value in SettingsStore(database).values().items() if key in OLD}


def notes(path: Path) -> list[str]:
    with closing(sqlite3.connect(path)) as conn:
        rows = conn.execute(
            "SELECT target FROM audit_log WHERE action = 'Einstellung übernehmen'"
            " AND actor = 'Update auf 5.0.0' AND target NOT LIKE 'Bezeichnung für ein Team:%'"
            " ORDER BY id"
        ).fetchall()
    return [row[0] for row in rows]


def effective(tmp_path: Path, **env: str) -> Settings:
    settings, problem = resolve_settings({**base_env(tmp_path), **env})
    assert problem is None
    return settings


def test_a_fresh_installation_gets_the_new_defaults(tmp_path: Path) -> None:
    """Auch wenn ihr Azure DevOps von Anfang an in portal.env steht."""
    settings = effective(tmp_path, AZDO_URL=URL, AZDO_PAT="p" * 52)
    stored = SettingsStore(Database(settings.database_path)).values()
    assert stored["AZDO_URL"] == URL
    assert not OLD.keys() & stored.keys()
    assert notes(settings.database_path) == []
    assert settings.tickets.story_tasks == ("Umsetzung", "Test")
    assert settings.tickets.tenant_required is False
    assert settings.tasks_ticket_digits == (1, 9)
    assert settings.azure_devops is not None
    assert settings.azure_devops.work_item_type == "Task"


def test_an_installation_without_azure_devops_gets_the_new_defaults(tmp_path: Path) -> None:
    path = existing(tmp_path, PORTAL_TITLE="Testportal")
    assert migrated(path) == {}
    assert notes(path) == []


def test_an_installation_with_azure_devops_keeps_the_old_values(tmp_path: Path) -> None:
    path = existing(tmp_path, AZDO_URL=URL)
    assert migrated(path) == OLD
    assert notes(path) == [
        "Tickets, Aufgaben zur User Story: Test, Umsetzung, Transport/Dokumentation (wie bisher)",
        "Azure DevOps, Typ der Arbeitselemente: Aufgabe (wie bisher)",
        "Tickets, Mandant ist Pflicht: an (wie bisher)",
        "Aufgaben, vermerkte Ticketnummer: 6 Stellen (wie bisher)",
    ]
    # Ein zweiter Lauf ändert nichts und schreibt nichts ins Protokoll.
    before = notes(path)
    back(path)
    assert migrated(path) == OLD
    assert notes(path) == before


TRACES = {
    "Zertifikat": "INSERT INTO certificate_tickets (certificate_id, work_item_id, source,"
    " created_at) VALUES (1, 4711, 'auto', '2026-12-01')",
    "Firewall": "INSERT INTO firewall_tickets (server_id, work_item_id, payload_json, created_at)"
    " VALUES (1, 4711, '{}', '2026-12-01')",
    "AD-Gruppen": "INSERT INTO ad_target_requests (template_name, account, domain, groups,"
    " work_item_id, created_by, created_at)"
    " VALUES ('Vorlage', 'erika', 'firma.example', 'Gruppe A', 4711, 'erika', '2026-12-01')",
    "Aufgabe": "INSERT INTO ticket_orders (created_at, username, work_item_id, project, parent_id,"
    " path, title) VALUES ('2026-12-01', 'erika', 4711, 'Alpha', 1, '', 'Titel')",
    "Import": "INSERT INTO ticket_imports (created_at, username, project, parent_id)"
    " VALUES ('2026-12-01', 'erika', 'Alpha', 1)",
    "Token": "INSERT INTO user_devops_tokens (user_id, secret, url, updated_at)"
    " VALUES (1, 'enc', 'https://devops.example.test/sammlung', '2026-12-01')",
    "Übersicht": "INSERT INTO board_tickets (id, title, project, type, state, priority,"
    " changed_at, assigned) VALUES (4711, 'Titel', 'Alpha', 'Task', 'New', '', '2026-12-01', 0)",
    "Zählerstand": "INSERT INTO board_counts (day, project, stale, due_passed, unassigned)"
    " VALUES ('2026-12-01', 'Alpha', 0, 0, 0)",
}


def leave(path: Path, statement: str) -> None:
    """Eine Zeile in den Daten; Zertifikat und Server dahinter sind hier ohne Belang."""
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute(statement)


@pytest.mark.parametrize("trace", TRACES)
def test_a_trace_of_azure_devops_is_enough(tmp_path: Path, trace: str) -> None:
    """Auch wenn die Adresse gerade nicht eingetragen ist."""
    path = existing(tmp_path)
    leave(path, TRACES[trace])
    assert migrated(path) == OLD


def test_a_number_noted_at_a_certificate_is_no_trace(tmp_path: Path) -> None:
    """Ticketnummern lassen sich an einem Zertifikat auch ohne Azure DevOps eintragen."""
    path = existing(tmp_path)
    leave(path, TRACES["Zertifikat"].replace("'auto'", "'manual'"))
    assert migrated(path) == {}


NOTED = {
    "Nummer": "INSERT INTO task_tickets (task_id, number, added_at, added_by)"
    " VALUES (1, 123456, '2026-12-01', 'erika')",
    "Protokoll": "INSERT INTO audit_log (at, actor, ip, action, target, outcome)"
    " VALUES ('2026-12-01', 'erika', '', 'Aufgabe: Ticket vermerken', '#1: 123456', 'ok')",
}


@pytest.mark.parametrize("trace", NOTED)
def test_noted_numbers_keep_six_digits_without_azure_devops(tmp_path: Path, trace: str) -> None:
    """Vermerken geht ohne Anbindung; die anderen Vorgaben betrifft das nicht. Das Protokoll
    zählt, wenn der Vermerk wieder entfernt ist."""
    path = existing(tmp_path)
    leave(path, NOTED[trace])
    assert migrated(path) == {"TASKS_TICKET_MIN_DIGITS": "6", "TASKS_TICKET_MAX_DIGITS": "6"}
    assert notes(path) == ["Aufgaben, vermerkte Ticketnummer: 6 Stellen (wie bisher)"]


def test_one_limit_already_set_keeps_the_other_open(tmp_path: Path) -> None:
    """Sonst stünde neben der gesetzten 8 eine 6, und beide zusammen gälten nicht."""
    path = existing(tmp_path, AZDO_URL=URL, TASKS_TICKET_MIN_DIGITS="8")
    assert {k: v for k, v in migrated(path).items() if k.startswith("TASKS_")} == {
        "TASKS_TICKET_MIN_DIGITS": "8"
    }


def test_a_value_already_set_stays(tmp_path: Path) -> None:
    path = existing(tmp_path, AZDO_URL=URL, **OWN)
    assert migrated(path) == OWN
    assert notes(path) == []


def test_before_1_19_azure_devops_in_portal_env_is_kept(tmp_path: Path) -> None:
    """Die Migration sieht portal.env nicht; das Portal übernimmt es erst danach."""
    existing(tmp_path, marker=False)
    settings = effective(tmp_path, AZDO_URL=URL, AZDO_PAT="p" * 52)
    assert settings.azure_devops is not None
    assert settings.azure_devops.work_item_type == "Aufgabe"
    assert settings.tickets.story_tasks == ("Test", "Umsetzung", "Transport/Dokumentation")
    assert settings.tickets.tenant_required is True
    assert settings.tasks_ticket_digits == (6, 6)


def test_before_1_19_a_value_in_portal_env_wins(tmp_path: Path) -> None:
    path = existing(tmp_path, marker=False)
    effective(tmp_path, AZDO_URL=URL, AZDO_PAT="p" * 52, **OWN)
    assert {k: v for k, v in SettingsStore(Database(path)).values().items() if k in OLD} == OWN


def test_since_1_19_a_line_in_portal_env_changes_nothing(tmp_path: Path) -> None:
    """Dort gilt portal.env für diese Einstellungen nicht mehr, vor wie nach dem Update."""
    path = existing(tmp_path, AZDO_URL=URL)
    resolve_settings({**base_env(tmp_path), **OWN})
    assert {k: v for k, v in SettingsStore(Database(path)).values().items() if k in OLD} == OLD
