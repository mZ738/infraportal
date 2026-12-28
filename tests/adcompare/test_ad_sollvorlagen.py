"""AD-Sollvorlagen (3.69.0): Benutzer gegen eine Gruppenliste abgleichen, Fehlendes als ein Ticket.

AD-Soll-Vorlagen und fehlende Gruppen: als ein Ticket beantragen, ohne ins AD zu schreiben.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing
from datetime import UTC, date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from infraportal.adcompare.targets import (
    STATE_DIRECT,
    STATE_INHERITED,
    STATE_MISSING,
    Target,
    TargetError,
    TargetTicketSettings,
    build_draft,
    check,
    load_target_template,
    parse_groups,
)
from infraportal.config import load_settings
from infraportal.db import Database, utc_now
from infraportal.env import ConfigError
from infraportal.integrations.ldap.directory import AdGroup, AdUser, UserGroups
from infraportal.repository import ROLE_VIEWER, Repository
from infraportal.web import create_app

from ..conftest import FakeWorkItems, base_env, csrf_from, hold_pat, login, name_person, use_own_pat
from .test_ad_vergleich import OTHER, FakeDirectory

AZDO = {
    "AZDO_URL": "https://devops.example.test/Sammlung",
    "AZDO_PAT": "pat-geheim",
    "BASE_URL": "https://portal.example.test",
    "ADCOMPARE_TICKETS_PROJECT": "Berechtigungen",
    "ADCOMPARE_TICKETS_PARENT_ID": "42",
}
GROUPS = (
    "Alle-Mitarbeiter\nteam-11-Geerbt\nteam-11-Neu-lesen\nteam-11-Neu-schreiben\nalle-mitarbeiter\n"
)


def test_groups_are_one_per_line_without_duplicates() -> None:
    assert parse_groups(GROUPS) == (
        "Alle-Mitarbeiter",
        "team-11-Geerbt",
        "team-11-Neu-lesen",
        "team-11-Neu-schreiben",
    )
    with pytest.raises(TargetError):
        parse_groups(" \n ")
    with pytest.raises(TargetError):
        parse_groups("\n".join(f"g{i}" for i in range(101)))


def test_check_counts_inherited_groups_as_present() -> None:
    target = Target(1, "Fach", "", parse_groups(GROUPS), utc_now())
    found = UserGroups(
        AdUser("anna", "Albers, Anna"),
        "mandant-a.test",
        (
            AdGroup("alle-mitarbeiter", "mandant-a.test"),
            AdGroup("team-11-Geerbt", "mandant-a.test", "team-11-Fach-schreiben"),
        ),
    )
    result = check(target, found)
    assert [(row.group, row.state, row.via) for row in result.rows] == [
        ("Alle-Mitarbeiter", STATE_DIRECT, ""),
        ("team-11-Geerbt", STATE_INHERITED, "team-11-Fach-schreiben"),
        ("team-11-Neu-lesen", STATE_MISSING, ""),
        ("team-11-Neu-schreiben", STATE_MISSING, ""),
    ]
    assert result.missing == ("team-11-Neu-lesen", "team-11-Neu-schreiben")


def test_ticket_template_knows_its_placeholders() -> None:
    load_target_template()
    with pytest.raises(ConfigError):
        load_target_template("Titel: {unbekannt}\n")


@pytest.fixture
def work_items() -> FakeWorkItems:
    return FakeWorkItems()


@pytest.fixture
def portal(tmp_path: Path, work_items: FakeWorkItems) -> Iterator[TestClient]:
    settings = load_settings(
        {**base_env(tmp_path), "AUTH_AD_DOMAINS": "mandant-a.test,mandant-b.test", **AZDO}
    )
    app = create_app(
        settings, start_scheduler=False, directory=FakeDirectory(), work_items=work_items
    )
    with TestClient(app, base_url="https://portal.example.test") as client:
        login(client)
        # Ein Ticket legt nur an, wer ein eigenes Zugriffstoken hinterlegt hat.
        hold_pat(client)
        yield client


def add_target(client: TestClient, name: str = "Anwendung") -> None:
    token = csrf_from(client.get("/adcompare/vorlagen").text)
    saved = client.post(
        "/adcompare/vorlagen/new",
        data={
            "csrf_token": token,
            "name": name,
            "description": "Benutzer",
            "groups": GROUPS,
        },
        follow_redirects=False,
    )
    assert saved.status_code == 303


def test_templates_are_kept_and_checked_against_one_user(portal: TestClient) -> None:
    add_target(portal)
    listing = portal.get("/adcompare/vorlagen").text
    assert "Anwendung" in listing
    assert "4 Gruppen" in listing
    token = csrf_from(listing)
    twice = portal.post(
        "/adcompare/vorlagen/new",
        data={"csrf_token": token, "name": "anwendung", "groups": "x"},
    )
    assert twice.status_code == 400
    assert "gibt es schon" in twice.text

    page = portal.get(
        "/adcompare/", params={"a": "anna", "da": "mandant-a.test", "vorlage": "1"}
    ).text
    assert "Abgleich mit „Anwendung“" in page
    assert "2 vorhanden" in page
    assert "2 fehlen" in page
    assert 'geerbt über <span class="mono">team-11-Fach-schreiben</span>' in page
    assert "2 fehlende Gruppen als ein Ticket beantragen" in page
    # Zwei Benutzer: kein Abgleich.
    both = portal.get(
        "/adcompare/",
        params={
            "a": "anna",
            "da": "mandant-a.test",
            "b": "bernd",
            "db": "mandant-b.test",
            "vorlage": "1",
        },
    ).text
    assert "Abgleich mit „" not in both


def test_missing_groups_become_one_ticket(portal: TestClient, work_items: FakeWorkItems) -> None:
    add_target(portal)
    page = portal.get("/adcompare/", params={"a": "anna", "da": "mandant-a.test", "vorlage": "1"})
    sent = portal.post(
        "/adcompare/vorlagen/1/beantragen",
        data={"csrf_token": csrf_from(page.text), "a": "anna", "da": "mandant-a.test"},
        follow_redirects=False,
    )
    assert sent.status_code == 303
    assert "msg=requested" in sent.headers["location"]
    assert len(work_items.drafts) == 1
    draft = work_items.drafts[0]
    assert draft.project == "Berechtigungen"
    assert draft.parent_id == 42
    assert draft.title == "AD-Gruppen für anna: 2 fehlen laut Vorlage Anwendung"
    assert "team-11-Neu-lesen" in draft.description_html
    assert "team-11-Neu-schreiben" in draft.description_html
    assert "Alle-Mitarbeiter" not in draft.description_html
    assert "https://portal.example.test/adcompare/?a=anna" in draft.description_html

    again = portal.get(sent.headers["location"]).text
    assert "Das Ticket für die fehlenden Gruppen wurde angelegt." in again
    assert "schon beantragt" in again
    assert "Ticket 5001" in again


def test_failed_ticket_is_said_and_not_recorded(
    portal: TestClient, work_items: FakeWorkItems
) -> None:
    add_target(portal)
    work_items.fail_on = "AD-Gruppen"
    page = portal.get("/adcompare/vorlagen").text
    sent = portal.post(
        "/adcompare/vorlagen/1/beantragen",
        data={"csrf_token": csrf_from(page), "a": "anna", "da": "mandant-a.test"},
        follow_redirects=False,
    )
    assert "msg=ticket_failed" in sent.headers["location"]
    again = portal.get(sent.headers["location"]).text
    assert "Das Ticket ließ sich nicht anlegen." in again
    assert "schon beantragt" not in again


def test_without_project_there_is_no_request_button(tmp_path: Path) -> None:
    settings = load_settings({**base_env(tmp_path), "AUTH_AD_DOMAINS": "mandant-a.test"})
    app = create_app(settings, start_scheduler=False, directory=FakeDirectory())
    with TestClient(app, base_url="https://portal.example.test") as client:
        login(client)
        add_target(client)
        page = client.get(
            "/adcompare/", params={"a": "anna", "da": "mandant-a.test", "vorlage": "1"}
        ).text
        assert "2 fehlen" in page
        assert "als ein Ticket beantragen" not in page
        assert "sobald unter Verwaltung → AD-Vergleich ein Projekt" in page
        denied = client.post(
            "/adcompare/vorlagen/1/beantragen",
            data={"csrf_token": csrf_from(page), "a": "anna", "da": "mandant-a.test"},
        )
        assert denied.status_code == 404


def test_viewers_see_but_do_not_change(tmp_path: Path) -> None:
    settings = load_settings({**base_env(tmp_path), "AUTH_AD_DOMAINS": "mandant-a.test", **AZDO})
    app = create_app(
        settings, start_scheduler=False, directory=FakeDirectory(), work_items=FakeWorkItems()
    )
    with TestClient(app, base_url="https://portal.example.test") as client:
        login(client)
        add_target(client)
        Repository(Database(settings.database_path)).create_user(
            "leser", OTHER, ROLE_VIEWER, apps=["adcompare"]
        )
    with TestClient(app, base_url="https://portal.example.test") as client:
        assert login(client, "leser", OTHER).status_code == 303
        listing = client.get("/adcompare/vorlagen").text
        assert "Anwendung" in listing
        assert "Neue Vorlage" not in listing
        page = client.get(
            "/adcompare/", params={"a": "anna", "da": "mandant-a.test", "vorlage": "1"}
        ).text
        assert "2 fehlen" in page
        assert "als ein Ticket beantragen" not in page
        refused = client.post(
            "/adcompare/vorlagen/1/delete", data={"csrf_token": csrf_from(listing)}
        )
        assert refused.status_code == 403


def test_changes_are_logged(portal: TestClient, tmp_path: Path) -> None:
    add_target(portal)
    path = load_settings(base_env(tmp_path)).database_path
    with closing(sqlite3.connect(path)) as conn:
        actions = [row[0] for row in conn.execute("SELECT action FROM audit_log")]
    assert "AD-Sollvorlage anlegen" in actions


def test_a_change_writes_exactly_one_audit_entry(portal: TestClient, tmp_path: Path) -> None:
    """Der fachliche Eintrag ersetzt „POST Pfad“ der zentralen Prüfung, statt daneben zu stehen."""
    path = load_settings(base_env(tmp_path)).database_path
    token = csrf_from(portal.get("/adcompare/vorlagen").text)
    with closing(sqlite3.connect(path)) as conn:
        (before,) = conn.execute("SELECT COALESCE(MAX(id), 0) FROM audit_log").fetchone()
    add_target(portal)
    portal.post("/adcompare/vorlagen/1/delete", data={"csrf_token": token})
    with closing(sqlite3.connect(path)) as conn:
        rows = conn.execute(
            "SELECT actor, ip, action, target, outcome FROM audit_log WHERE id > ? ORDER BY id",
            (before,),
        ).fetchall()
    assert rows == [
        ("admin", "testclient", "AD-Sollvorlage anlegen", "Anwendung (4)", "ok"),
        ("admin", "testclient", "AD-Sollvorlage löschen", "Anwendung", "ok"),
    ]


def test_own_token_creates_the_ticket(portal: TestClient, work_items: FakeWorkItems) -> None:
    """Seit 4.2.0 (docs/azure-devops.md, „Eigenes Zugriffstoken je Benutzer“)."""
    own = use_own_pat(portal, work_items)
    add_target(portal)
    portal.post(
        "/adcompare/vorlagen/1/beantragen",
        data={
            "csrf_token": csrf_from(portal.get("/adcompare/vorlagen").text),
            "a": "anna",
            "da": "mandant-a.test",
        },
    )
    assert len(own.drafts) == 1
    assert work_items.drafts == []


def test_without_an_own_token_no_ticket_is_requested(
    portal: TestClient, work_items: FakeWorkItems
) -> None:
    """Kein Ticket ohne eigenes Zugriffstoken: Hinweis vor dem Absenden, Ablehnung danach."""
    add_target(portal)
    token = csrf_from(portal.get("/account").text)
    portal.post("/account/devops", data={"csrf_token": token, "remove": "1"})
    query = {"a": "anna", "da": "mandant-a.test", "vorlage": "1"}
    page = portal.get("/adcompare/", params=query).text
    assert "als ein Ticket beantragen" in page
    assert "Kein eigenes Zugriffstoken" in page
    assert 'href="/account#devops"' in page

    answer = portal.post(
        "/adcompare/vorlagen/1/beantragen",
        data={"csrf_token": token, "a": "anna", "da": "mandant-a.test"},
        follow_redirects=False,
    )
    assert answer.status_code == 303
    assert "msg=pat_required" in answer.headers["location"]
    shown = portal.get(answer.headers["location"]).text
    assert "Kein Ticket angelegt: Dafür brauchst du ein eigenes Zugriffstoken" in shown
    assert work_items.drafts == []
    assert work_items.validated == []
    # Lesen geht weiter, und mit Token entsteht das Ticket unter dem eigenen.
    assert "2 fehlen" in shown
    hold_pat(portal)
    assert "Kein eigenes Zugriffstoken" not in portal.get("/adcompare/", params=query).text
    portal.post(
        "/adcompare/vorlagen/1/beantragen",
        data={"csrf_token": token, "a": "anna", "da": "mandant-a.test"},
    )
    assert len(work_items.drafts) == 1
    assert work_items.own == work_items.drafts


def test_new_template_is_a_button_above_the_list(portal: TestClient) -> None:
    """„Neue Vorlage“ klappt über der Liste auf."""
    empty = portal.get("/adcompare/vorlagen").text
    # Ohne Vorlage ist das Formular von Anfang an offen.
    assert '<details class="create-fold" id="bearbeiten" open>' in empty
    assert '<summary class="button primary">Neue Vorlage</summary>' in empty
    assert empty.index('id="bearbeiten"') < empty.index("Noch keine Sollvorlage.")
    add_target(portal)
    listing = portal.get("/adcompare/vorlagen").text
    assert '<details class="create-fold" id="bearbeiten">' in listing
    assert listing.index('id="bearbeiten"') < listing.index("<caption")
    assert listing.count('id="bearbeiten"') == 1
    # Beim Bearbeiten und nach einem Fehler ist es offen.
    editing = portal.get("/adcompare/vorlagen/1").text
    assert '<details class="create-fold" id="bearbeiten" open>' in editing
    assert "Vorlage „Anwendung“ bearbeiten</summary>" in editing
    bad = portal.post(
        "/adcompare/vorlagen/new",
        data={"csrf_token": csrf_from(listing), "name": "Zweite", "groups": " "},
    )
    assert bad.status_code == 400
    assert '<details class="create-fold" id="bearbeiten" open>' in bad.text


# --- Gemeinsamer Ablauf (devopstickets): Grund auf der Seite, Änderungsprotokoll, Fälligkeit ----


def _request(client: TestClient):
    page = client.get("/adcompare/vorlagen").text
    return client.post(
        "/adcompare/vorlagen/1/beantragen",
        data={"csrf_token": csrf_from(page), "a": "anna", "da": "mandant-a.test"},
        follow_redirects=False,
    )


def _request_log(tmp_path: Path) -> list[tuple[str, str, str]]:
    path = load_settings(base_env(tmp_path)).database_path
    with closing(sqlite3.connect(path)) as conn:
        return conn.execute(
            "SELECT action, target, outcome FROM audit_log WHERE action = 'AD-Gruppen beantragen'"
            " ORDER BY id"
        ).fetchall()


def test_failed_ticket_shows_its_reason_and_is_logged(
    portal: TestClient, work_items: FakeWorkItems, tmp_path: Path
) -> None:
    """Bis 4.11.0 verwies die Seite auf das Log des Portals."""
    reason = "Azure DevOps antwortete mit HTTP 400: Feld fehlt"
    add_target(portal)
    work_items.fail_on = "AD-Gruppen"
    sent = _request(portal)
    assert "msg=ticket_failed&grund=" in sent.headers["location"]
    assert "HTTP" not in sent.headers["location"]  # in der Adresse steht nur der Schlüssel
    again = portal.get(sent.headers["location"]).text
    assert f"Das Ticket ließ sich nicht anlegen. Grund: {reason}." in again
    other = portal.get(
        "/adcompare/",
        params={"a": "anna", "da": "mandant-a.test", "msg": "ticket_failed", "grund": "Erfunden"},
    ).text
    assert "nicht anlegen. Der Grund steht im Änderungsprotokoll." in other
    assert "Grund: Erfunden" not in other  # der Export-Link trägt die Adresse weiter
    assert _request_log(tmp_path) == [
        (
            "AD-Gruppen beantragen",
            f"anna@mandant-a.test: Anwendung ({reason})",
            "fehlgeschlagen",
        )
    ]


def test_created_ticket_is_logged_with_its_number(
    portal: TestClient, work_items: FakeWorkItems, tmp_path: Path
) -> None:
    add_target(portal)
    assert "msg=requested" in _request(portal).headers["location"]
    path = load_settings(base_env(tmp_path)).database_path
    shown = name_person(path, "admin", "Muster, Kim")
    query = {"a": "anna", "da": "mandant-a.test", "vorlage": "1"}
    assert f"2 Gruppen · {shown}" in portal.get("/adcompare/", params=query).text
    assert _request_log(tmp_path) == [
        ("AD-Gruppen beantragen", "#5001 anna@mandant-a.test: Anwendung (2)", "ok")
    ]


def test_due_date_counts_in_the_portal_time_zone() -> None:
    """Bis 4.11.0 in UTC: kurz nach Mitternacht einen Tag zu früh."""
    target = Target(1, "Fach", "", ("team-11-Neu-lesen",), utc_now())
    found = UserGroups(AdUser("anna", "Albers, Anna"), "mandant-a.test", ())
    settings = TargetTicketSettings(project="Berechtigungen", parent_id=42)
    late = datetime(2026, 12, 31, 23, 30, tzinfo=UTC)

    def due(zone) -> date | None:
        return build_draft(
            settings, check(target, found), found, actor="admin", link="", now=late, zone=zone
        ).due_date

    assert due(ZoneInfo("Europe/Berlin")) == date(2027, 1, 15)
    assert due(UTC) == date(2027, 1, 14)
