"""AD-Vergleich: mehrere Sollvorlagen zugleich, „nicht in der Vorlage“ und viele Personen."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.adcompare.people import (
    MAX_FAILURES,
    MAX_PEOPLE,
    PeopleError,
    check_people,
    parse_people,
)
from infraportal.adcompare.targets import Target, combine
from infraportal.config import load_settings
from infraportal.db import Database, utc_now
from infraportal.integrations.ldap.directory import AdGroup, AdUser, DirectoryError, UserGroups
from infraportal.repository import ROLE_USER, ROLE_VIEWER, Repository
from infraportal.web import create_app

from ..conftest import FakeWorkItems, base_env, csrf_from, hold_pat, login
from .test_ad_sollvorlagen import AZDO
from .test_ad_vergleich import OTHER, FakeDirectory

DOMAIN = "mandant-a.test"


def target(number: int, name: str, *groups: str) -> Target:
    return Target(number, name, "", groups, utc_now())


def found(sam: str, *groups: AdGroup, truncated: bool = False) -> UserGroups:
    return UserGroups(AdUser(sam, sam.title()), DOMAIN, groups, truncated)


def test_several_templates_count_as_one() -> None:
    both = combine([target(1, "Fach", "A", "B"), target(2, "Test", "b", "C")])
    assert (both.id, both.name, both.groups) == (1, "Fach + Test", ("A", "B", "C"))
    many = combine([target(n, f"Vorlage {n} " + "x" * 40, "A") for n in range(1, 5)])
    assert many.name.endswith(" + 3 weitere")


def test_the_list_of_accounts_is_checked() -> None:
    assert parse_people(" anna \r\n\nBernd\nANNA\n") == ("anna", "Bernd")
    with pytest.raises(PeopleError, match="mindestens ein Konto"):
        parse_people(" \n")
    with pytest.raises(PeopleError, match="nennt 51 Konten"):
        parse_people("\n".join(f"k{n}" for n in range(MAX_PEOPLE + 1)))
    with pytest.raises(PeopleError, match="100 Zeichen"):
        parse_people("x" * 101)


def test_who_was_not_read_is_never_missing_a_group() -> None:
    def groups(sam: str, domain: str) -> UserGroups | None:
        if sam == "stumm":
            raise DirectoryError("AD antwortet nicht.")
        if sam == "viel":
            return found("viel", AdGroup("A", DOMAIN), truncated=True)
        return None if sam == "fremd" else found(sam, AdGroup("a", DOMAIN))

    rows = check_people(
        target(1, "Fach", "A", "B"), ["anna", "fremd", "stumm", "viel", "bernd"], DOMAIN, groups
    )
    assert [(row.account, row.missing, bool(row.problem)) for row in rows] == [
        ("anna", 1, False),
        ("fremd", 0, True),
        ("stumm", 0, True),
        ("viel", 0, True),
        ("bernd", 1, False),
    ]


def test_the_check_stops_when_the_directory_stays_silent() -> None:
    asked: list[str] = []

    def down(sam: str, domain: str) -> UserGroups | None:
        asked.append(sam)
        raise DirectoryError("AD antwortet nicht.")

    accounts = [f"k{n}" for n in range(10)]
    rows = check_people(target(1, "Fach", "A"), accounts, DOMAIN, down)
    assert len(asked) == MAX_FAILURES
    assert len(rows) == 10
    assert all("AD antwortet nicht." in row.problem for row in rows)


def test_the_check_stops_after_its_time() -> None:
    ticks = iter([0.0, 1.0, 1000.0])
    rows = check_people(
        target(1, "Fach", "A"),
        ["anna", "bernd"],
        DOMAIN,
        lambda sam, domain: found(sam),
        clock=lambda: next(ticks),
    )
    assert [bool(row.problem) for row in rows] == [False, True]


@pytest.fixture
def fake() -> FakeDirectory:
    fake = FakeDirectory()
    anna = fake.people["anna", DOMAIN]
    fake.people["carl", DOMAIN] = UserGroups(AdUser("carl", "Conrad, Carl"), DOMAIN, ())
    fake.people["dora", DOMAIN] = UserGroups(AdUser("dora", "Dietz, Dora"), DOMAIN, anna.groups)
    return fake


@pytest.fixture
def work_items() -> FakeWorkItems:
    return FakeWorkItems()


@pytest.fixture
def portal(tmp_path: Path, fake: FakeDirectory, work_items: FakeWorkItems) -> Iterator[TestClient]:
    settings = load_settings({**base_env(tmp_path), "AUTH_AD_DOMAINS": DOMAIN, **AZDO})
    app = create_app(settings, start_scheduler=False, directory=fake, work_items=work_items)
    with TestClient(app, base_url="https://portal.example.test") as client:
        login(client)
        hold_pat(client)
        for name, groups in (
            ("Fach", "Alle-Mitarbeiter\nteam-11-Geerbt\nNeu-1"),
            ("Test", "team-11-App-User-lesen\nNeu-2"),
        ):
            token = csrf_from(client.get("/adcompare/vorlagen").text)
            client.post(
                "/adcompare/vorlagen/new",
                data={"csrf_token": token, "name": name, "groups": groups},
            )
        yield client


def check(client: TestClient, path: str = "/adcompare/personen", **fields):
    token = csrf_from(client.get("/adcompare/personen").text)
    return client.post(path, data={"csrf_token": token, "da": DOMAIN, "vorlage": "1", **fields})


def log(tmp_path: Path) -> list[tuple[str, str]]:
    path = load_settings(base_env(tmp_path)).database_path
    with closing(sqlite3.connect(path)) as conn:
        return conn.execute(
            "SELECT action, target FROM audit_log WHERE action LIKE '%Personen%' ORDER BY id"
        ).fetchall()


def test_groups_outside_the_template_are_shown(portal: TestClient) -> None:
    query = {"a": "anna", "da": DOMAIN, "vorlage": "1"}
    page = portal.get("/adcompare/", params=query).text
    assert "<h3>Nicht in der Vorlage</h3>" in page
    assert '<span class="pill">2 nicht in der Vorlage</span>' in page
    section = page[page.index("<h3>Nicht in der Vorlage</h3>") : page.index("Gruppen von ")]
    assert '<li class="mono">team-11-App-User-lesen</li>' in section
    assert "Alle-Mitarbeiter" not in section
    assert "zu viel" not in page


def test_inherited_groups_outside_the_template_follow_the_switch(portal: TestClient) -> None:
    query = {"a": "anna", "da": DOMAIN, "vorlage": "2"}
    page = portal.get("/adcompare/", params=query).text
    assert "1 geerbte ist ausgeblendet" in page
    nested = portal.get("/adcompare/", params={**query, "nested": "1"}).text
    section = nested[nested.index("<h3>Nicht in der Vorlage</h3>") : nested.index("Gruppen von ")]
    assert "indirekt über team-11-Fach-schreiben" in section
    assert "ausgeblendet" not in section


def test_several_templates_become_one_ticket(portal: TestClient, work_items: FakeWorkItems) -> None:
    query = {"a": "anna", "da": DOMAIN, "vorlage": ["1", "2"]}
    page = portal.get("/adcompare/", params=query).text
    assert "Abgleich mit „Fach + Test“" in page
    assert "2 fehlende Gruppen als ein Ticket beantragen" in page
    assert '<input type="hidden" name="weitere" value="2">' in page
    sent = portal.post(
        "/adcompare/vorlagen/1/beantragen",
        data={"csrf_token": csrf_from(page), "a": "anna", "da": DOMAIN, "weitere": "2"},
        follow_redirects=False,
    )
    assert "vorlage=1&vorlage=2" in sent.headers["location"]
    (draft,) = work_items.drafts
    assert "Neu-1" in draft.description_html
    assert "Neu-2" in draft.description_html
    # „Schon beantragt“ gilt für die Gruppe, gleich über welche Vorlage.
    alone = portal.get("/adcompare/", params={**query, "vorlage": "2"}).text
    assert "schon beantragt" in alone


def test_odd_template_numbers_are_ignored(portal: TestClient) -> None:
    query = {"a": "anna", "da": DOMAIN, "vorlage": [chr(0xB2), "99", "x", "9" * 30]}
    page = portal.get("/adcompare/", params=query)
    assert page.status_code == 200
    assert "Abgleich mit „" not in page.text


def test_a_list_of_accounts_becomes_a_table(portal: TestClient, tmp_path: Path) -> None:
    page = check(portal, konten="anna\ncarl\nniemand", vorlage=["1", "2"])
    assert page.status_code == 200
    assert "<h2>Fach + Test: Liste</h2>" in page.text
    assert '<th scope="col" class="mono">Neu-2</th>' in page.text
    assert "Conrad, Carl" in page.text
    assert "Konto nicht gefunden oder nicht eindeutig" in page.text
    assert '<span class="muted small">über team-11-Fach-schreiben</span>' in page.text
    assert '<span class="pill late">1 nicht geprüft</span>' in page.text
    assert log(tmp_path) == [
        ("AD-Sollvorlagen für Personen prüfen", "Fach + Test (Liste, 2 Personen): anna, carl")
    ]


def test_members_of_a_group_as_csv(portal: TestClient, tmp_path: Path) -> None:
    answer = check(portal, "/adcompare/personen/export.csv", a="team-11-App-User-lesen")
    assert answer.headers["content-type"].startswith("text/csv")
    lines = answer.text.lstrip(chr(0xFEFF)).splitlines()
    assert lines[0] == "Konto;Name;Domäne;Fehlen;Hinweis;Alle-Mitarbeiter;team-11-Geerbt;Neu-1"
    assert lines[1] == (
        "anna;Albers, Anna;mandant-a.test;1;;direkt;geerbt über team-11-Fach-schreiben;fehlt"
    )
    assert lines[2] == "carl;Conrad, Carl;mandant-a.test;3;;fehlt;fehlt;fehlt"
    assert [action for action, _ in log(tmp_path)] == ["AD-Sollvorlagen für Personen exportieren"]


def test_too_many_people_ask_nobody(portal: TestClient, fake: FakeDirectory) -> None:
    listed = check(portal, konten="\n".join(f"k{n}" for n in range(MAX_PEOPLE + 1)))
    assert listed.status_code == 400
    assert "Die Liste nennt 51 Konten." in listed.text
    fake.crowd["gross", DOMAIN] = [AdUser(f"k{n}", "") for n in range(200)]
    group = check(portal, a="gross")
    assert group.status_code == 400
    assert "hat mehr als 50 Mitglieder." in group.text
    assert fake.asked == []


def test_a_long_list_fits_the_audit_log(
    portal: TestClient, fake: FakeDirectory, tmp_path: Path
) -> None:
    names = [f"konto-nummer-{n:02}" for n in range(MAX_PEOPLE)]
    for name in names:
        fake.people[name, DOMAIN] = UserGroups(AdUser(name, ""), DOMAIN, ())
    check(portal, konten="\n".join(names))
    ((_, entry),) = log(tmp_path)
    assert "(Liste, 50 Personen): konto-nummer-00, " in entry
    assert entry.endswith(" weitere")
    assert len(entry) <= 200


def test_input_problems_are_said(portal: TestClient, fake: FakeDirectory) -> None:
    assert "mindestens eine Sollvorlage" in check(portal, konten="anna", vorlage="").text
    assert "nicht beides" in check(portal, konten="anna", a="leer").text
    assert "Bitte eine Domäne wählen" in check(portal, konten="anna", da="fremd.test").text
    assert "hat keine Mitglieder" in check(portal, a="leer").text
    assert "Keine Gruppe „nix“" in check(portal, a="nix").text
    fake.fail = True
    down = check(portal, a="leer")
    assert down.status_code == 502
    assert "nicht erreichbar" in down.text


def test_viewers_and_users_may_check_strangers_not(tmp_path: Path, fake: FakeDirectory) -> None:
    settings = load_settings({**base_env(tmp_path), "AUTH_AD_DOMAINS": DOMAIN})
    app = create_app(settings, start_scheduler=False, directory=fake)
    with TestClient(app, base_url="https://portal.example.test") as client:
        login(client)
        token = csrf_from(client.get("/adcompare/vorlagen").text)
        client.post(
            "/adcompare/vorlagen/new",
            data={"csrf_token": token, "name": "Fach", "groups": "Neu"},
        )
        users = Repository(Database(settings.database_path))
        users.create_user("leser", OTHER, ROLE_VIEWER, apps=["adcompare"])
        users.create_user("nutzer", OTHER, ROLE_USER, apps=["adcompare"])
        users.create_user("fremd", OTHER, ROLE_USER, apps=["tasks"])
    for name in ("leser", "nutzer"):
        with TestClient(app, base_url="https://portal.example.test") as client:
            login(client, name, OTHER)
            assert "Conrad, Carl" in check(client, konten="carl").text
            bad = client.post("/adcompare/personen", data={"csrf_token": "x", "konten": "carl"})
            assert bad.status_code == 403
    with TestClient(app, base_url="https://portal.example.test") as client:
        login(client, "fremd", OTHER)
        token = csrf_from(client.get("/account").text)
        refused = client.post("/adcompare/personen", data={"csrf_token": token, "konten": "carl"})
        assert refused.status_code == 403
