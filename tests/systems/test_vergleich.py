"""Zwei Server vergleichen: Auswertung (``systems/compare.py``), Seite, Export und Rechte."""

from __future__ import annotations

import csv
import io
import re

import pytest
from fastapi.testclient import TestClient

from infraportal.config import Settings
from infraportal.db import Database
from infraportal.repository import ROLE_USER, ROLE_VIEWER, Repository
from infraportal.systems.compare import (
    DIFFERENT,
    NOT_REPORTED,
    ONLY_LEFT,
    ONLY_RIGHT,
    SAME,
    UNKNOWN,
    Area,
    Side,
    compare,
)
from infraportal.systems.report_parse import parse_report
from infraportal.systems.repositories import SystemRepository
from infraportal.systems.software_names import without_version

from ..conftest import login
from .conftest import AUTH, OTHER, REPORT, report

PAGE = "/systems/vergleich"
APP01, APP02 = "srv-app-01.example.org", "srv-app-02.example.org"


def server(name: str, **parts: object) -> dict:
    return report(name=name, fqdn=name, **parts)


def service(name: str, start: str = "Automatic", account: str = "LocalSystem", **more) -> dict:
    return {"name": name, "display_name": f"Dienst {name}", "status": "Running",
            "start_type": start, "account": account, **more}  # fmt: skip


def rated(article: str, status: str = "Installed") -> dict:
    return {"id": f"id-{article}", "article": article, "title": f"Update KB{article}",
            "status": status, "scanned": "2026-12-11T12:26:55Z"}  # fmt: skip


def hotfix(article: str) -> dict:
    return {"id": f"KB{article}", "description": "Security Update", "installed": "2026-12-11"}


def java(version: str, vendor: str = "Eclipse Adoptium") -> dict:
    return {"product": "java", "version": version, "vendor": vendor, "path": f"C:\\Java\\{version}"}


def areas(
    repository: SystemRepository, one: dict, two: dict, *, windows: bool = False
) -> dict[str, Area]:
    sides = []
    for data in (one, two):
        number = repository.store_report(parse_report(data)).system_id
        system = repository.get_system(number)
        assert system is not None
        sides.append(
            Side(
                system,
                software=repository.software(number),
                services=repository.services(number),
                patches=repository.patches(number),
                runtimes=repository.runtimes(number).get(number, []),
                runtimes_read=number in repository.runtime_scans(),
            )
        )
    return {area.key: area for area in compare(*sides, windows_services=windows)}


def kinds(area: Area) -> dict[str, str]:
    return {row.name: row.kind for row in area.rows}


# --- Auswertung ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("7-Zip 26.06 (x64)", "7-Zip (x64)"),
        ("Python 3.12.1 Core Interpreter (64-bit)", "Python Core Interpreter (64-bit)"),
        ("Laufzeit (x64) - 14.38.33135", "Laufzeit (x64)"),
        ("Java 8 Update 401 (64-bit)", "Java 8 Update 401 (64-bit)"),
        ("libssl3", "libssl3"),
        ("1.2.3", "1.2.3"),
    ],
)
def test_only_the_version_leaves_the_name(name: str, expected: str) -> None:
    assert without_version(name) == expected


def test_software_pairs_names_that_carry_the_version(repository: SystemRepository) -> None:
    def item(name: str, version: str) -> dict:
        return {"name": name, "version": version}

    area = areas(
        repository,
        server(APP01, software=[
            item("7-Zip 24.08 (x64)", "24.08"), item("7-Zip 24.08 (x86)", "24.08"),
            item("Agent", "7.2"), item("Editor", "1.0"), item("Ohne", ""),
            item("Laufzeit 8.9.0", "8.9.0"), item("Laufzeit 8.10.0", "8.10.0"),
        ]),
        server(APP02, software=[
            item("7-Zip 26.06 (x64)", "26.06"), item("editor", "1.0"), item("Browser", "130.0"),
            item("Ohne", "2.0"), item("Laufzeit 8.10.0", "8.10.0"),
        ]),
    )["anwendungen"]  # fmt: skip
    assert [(row.name, row.left, row.right, row.kind) for row in area.rows] == [
        ("7-Zip (x64)", "24.08", "26.06", DIFFERENT),
        ("Laufzeit", "8.9.0, 8.10.0", "8.10.0", DIFFERENT),
        ("7-Zip 24.08 (x86)", "24.08", "nicht installiert", ONLY_LEFT),
        ("Agent", "7.2", "nicht installiert", ONLY_LEFT),
        ("Browser", "nicht installiert", "130.0", ONLY_RIGHT),
        ("Ohne", "ohne Version", "2.0", UNKNOWN),
        ("Editor", "1.0", "1.0", SAME),
    ]
    assert area.differences == 5


def test_facts_name_an_empty_value_instead_of_a_difference(repository: SystemRepository) -> None:
    more = {"hardware": {"cpu": "CPU A", "logical": "4", "memory": str(16 * 1024**3)}}
    area = areas(repository, server(APP01, **more), server(APP02))["eckdaten"]
    rows = {row.name: row for row in area.rows}
    assert rows["Betriebssystem"].kind == SAME
    memory = rows["Arbeitsspeicher"]
    assert (memory.left, memory.right, memory.kind) == ("16,0 GB", NOT_REPORTED, UNKNOWN)
    assert "Laufwerke" not in rows  # auf keinem der beiden gemeldet
    assert area.differences == 0


def test_services_compare_start_and_account_not_the_state(repository: SystemRepository) -> None:
    system32 = {"path": "C:\\Windows\\System32\\svchost.exe -k x"}
    one = server(APP01, services=[
        service("gleich"), service("start"), service("konto"), service("links"),
        service("Spooler", **system32),
    ])  # fmt: skip
    two = server(APP02, services=[
        service("GLEICH", status="Stopped"), service("start", "Disabled"),
        service("konto", account="EXAMPLE\\svc-app"), service("Spooler", "Disabled", **system32),
    ])  # fmt: skip
    area = areas(repository, one, two)["dienste"]
    assert kinds(area) == {
        "Dienst gleich": SAME,
        "Dienst start": DIFFERENT,
        "Dienst konto": DIFFERENT,
        "Dienst links": ONLY_LEFT,
    }
    assert area.hidden == 1
    start = next(row for row in area.rows if row.name == "Dienst start")
    assert start.left == "Start: automatisch, Konto: LocalSystem"
    assert start.right == "Start: deaktiviert, Konto: LocalSystem"
    everything = areas(repository, one, two, windows=True)["dienste"]
    assert (kinds(everything)["Dienst Spooler"], everything.hidden) == (DIFFERENT, 0)


def test_patches_compare_only_sources_both_report(repository: SystemRepository) -> None:
    """Der Client nennt mehr als Windows: Was nur er kennt, fehlt dem anderen Server nicht."""
    area = areas(
        repository,
        server(APP01, patches=[rated("5000009")], hotfixes=[hotfix("5000001"), hotfix("5000002")]),
        server(APP02, hotfixes=[hotfix("5000002"), hotfix("5000003")]),
    )["patches"]
    assert kinds(area) == {"KB5000001": ONLY_LEFT, "KB5000002": SAME, "KB5000003": ONLY_RIGHT}
    assert area.note == "Verglichen: die Liste von Windows."
    assert next(r for r in area.rows if r.kind == ONLY_LEFT).right == "nicht gefunden"

    rating = areas(
        repository,
        server(APP01, patches=[rated("5000001"), rated("5000002", "Missing")]),
        server(APP02, patches=[rated("5000001", "Missing"), rated("5000002", "Missing")]),
    )["patches"]
    # Auf beiden fehlend ist kein installierter Patch.
    assert [(r.name, r.left, r.right) for r in rating.rows] == [
        ("KB5000001", "installiert", "fehlt")
    ]


def test_patches_from_different_sources_are_not_compared(repository: SystemRepository) -> None:
    area = areas(
        repository,
        server(APP01, patches=[rated("5000001")]),
        server(APP02, hotfixes=[hotfix("5000002")]),
    )["patches"]
    assert area.rows == ()
    assert "verschiedenen Quellen" in area.problem


def test_runtimes_compare_versions_per_branch(repository: SystemRepository) -> None:
    area = areas(
        repository,
        server(APP01, runtimes=[java("17.0.9"), java("21.0.1"), java("11.0.2")]),
        server(APP02, runtimes=[java("17.0.12"), java("21.0.1"), java("11.0.2", "Oracle")]),
    )["laufzeiten"]
    assert kinds(area) == {"Java 17": DIFFERENT, "Java 21": SAME, "Java 11": DIFFERENT}


def test_an_unread_area_is_never_a_difference(repository: SystemRepository) -> None:
    found = areas(
        repository,
        server(APP01, services=[service("a")], hotfixes=[hotfix("5000001")], runtimes=[]),
        server(APP02),
    )
    for key, state in (("dienste", "gemeldet (1)"), ("patches", "gemeldet (1)"),
                       ("laufzeiten", "gemeldet (0)")):  # fmt: skip
        area = found[key]
        assert (area.rows, area.left_state, area.right_state) == ((), state, NOT_REPORTED)
        assert area.differences == 0
    # Gelesen und leer ist etwas anderes als nicht gelesen.
    both = areas(repository, server(APP01, runtimes=[]), server(APP02, runtimes=[java("17.0.9")]))
    assert kinds(both["laufzeiten"]) == {"Java 17": ONLY_RIGHT}


# --- Seite und Export ---------------------------------------------------------------------------


def _send(client: TestClient, *reports: dict) -> list[int]:
    return [client.post(REPORT, json=item, headers=AUTH).json()["id"] for item in reports]


def test_page_shows_differences_and_same_on_request(client: TestClient) -> None:
    one, two = _send(
        client,
        server(APP01),
        server(APP02, software=[{"name": "Editor", "version": "1.1"}, {"name": "Agent <b>",
               "version": "7.2"}, {"name": "Agent", "version": "7.2"}]),
    )  # fmt: skip
    login(client)
    address = f"{PAGE}?links={one}&rechts={two}"
    page = client.get(address).text
    assert re.findall(r'<a id="tab-([a-z]+)"', page) == [
        "eckdaten", "anwendungen", "dienste", "patches", "laufzeiten",
    ]  # fmt: skip
    assert f'<option value="{one}" selected>{APP01}</option>' in page
    assert '<span class="pill">unterschiedlich</span>' in page
    assert '<span class="pill">nur auf srv-app-02</span>' in page
    assert "Agent &lt;b&gt;" in page
    assert 'data-label="Eintrag">Agent</td>' not in page
    assert 'data-label="Eintrag">Agent</td>' in client.get(address + "&gleiche=1").text
    # Dienste, Patches und Laufzeiten hat keiner der beiden gemeldet.
    assert page.count("Kein Vergleich: Der Bereich ist nicht von beiden Servern gemeldet.") == 3
    assert page.count("<dd>nicht gemeldet</dd>") == 6
    assert f'href="/systems/vergleich?links={two}&amp;rechts={one}">Seiten tauschen' in page
    assert "verschiedene Betriebssysteme" not in page


def test_entry_points(client: TestClient) -> None:
    (one,) = _send(client, server(APP01))
    login(client)
    detail = client.get(f"/systems/systems/{one}").text
    assert f'href="/systems/vergleich?links={one}">Mit anderem Server vergleichen</a>' in detail
    page = client.get(f"{PAGE}?links={one}").text
    assert f'<option value="{one}" selected>' in page
    assert "data-tab-panel" not in page
    same = client.get(f"{PAGE}?links={one}&rechts={one}")
    assert same.status_code == 200
    assert "Links und rechts steht derselbe Server." in same.text


def test_windows_and_linux_get_a_hint(client: TestClient) -> None:
    linux = {"family": "linux", "name": "Debian GNU/Linux 12", "version": "12", "build": "6.1"}
    one, two = _send(client, server(APP01, hotfixes=[hotfix("5000001")]), server(APP02, os=linux))
    login(client)
    page = client.get(f"{PAGE}?links={one}&rechts={two}").text
    assert "verschiedene Betriebssysteme (Windows und Linux)" in page
    assert "Linux-Server melden keine Patches" in page


def test_one_area_turns_its_pages_and_the_others_stay(client: TestClient) -> None:
    many = [{"name": f"Paket {n:03}", "version": "1"} for n in range(250)]
    one, two = _send(client, server(APP01, software=many), server(APP02))
    login(client)
    address = f"{PAGE}?links={one}&rechts={two}"
    first = client.get(address).text
    assert f"links={one}&amp;rechts={two}&amp;bereich=anwendungen&amp;page=2#anwendungen" in first
    second = client.get(address + "&bereich=anwendungen&page=2").text
    assert "Paket 249" in second
    assert "Paket 010" not in second
    assert 'id="tab-anwendungen" href="#anwendungen" data-tab-selected' in second


def test_export_has_the_same_rows(client: TestClient) -> None:
    one, two = _send(
        client,
        server(APP01, services=[service("a")]),
        server(APP02, software=[{"name": "Editor", "version": "1.1"}]),
    )
    login(client)
    answer = client.get(f"{PAGE}.csv?links={one}&rechts={two}")
    assert answer.headers["content-type"].startswith("text/csv")
    text = answer.content.decode("utf-8-sig")
    rows = list(csv.reader(io.StringIO(text), delimiter=";"))
    assert rows[0] == ["Bereich", "Eintrag", APP01, APP02, "Unterschied", "Einzelheiten"]
    assert rows[1][0] == "Letzte Meldung"
    assert ["Anwendungen", "Editor", "1.0", "1.1", "unterschiedlich", ""] in rows
    assert ["Dienste", "", "gemeldet (1)", "nicht gemeldet", "kein Vergleich"] in [
        row[:5] for row in rows
    ]
    assert not any(row[4] == "gleich" for row in rows)
    every = client.get(f"{PAGE}.csv?links={one}&rechts={two}&gleiche=1").text
    assert ";gleich;" in every
    alone = client.get(f"{PAGE}.csv?links={one}", follow_redirects=False)
    assert (alone.status_code, alone.headers["location"]) == (303, f"{PAGE}?links={one}")


# --- Rechte -------------------------------------------------------------------------------------


@pytest.mark.parametrize("raw", ["999", "abc", "-1", "9" * 30, "\u0661"])
def test_unknown_server_is_404(client: TestClient, raw: str) -> None:
    (one,) = _send(client, server(APP01))
    login(client)
    for path in (PAGE, f"{PAGE}.csv"):
        params = {"links": str(one), "rechts": raw}
        assert client.get(path, params=params).status_code == 404


def test_viewer_may_compare(client: TestClient, settings: Settings) -> None:
    one, two = _send(client, server(APP01), server(APP02))
    Repository(Database(settings.database_path)).create_user(
        "liest", OTHER, ROLE_VIEWER, apps=["systems"]
    )
    login(client, "liest", OTHER)
    assert client.get(f"{PAGE}?links={one}&rechts={two}").status_code == 200
    assert "Mit anderem Server vergleichen" in client.get(f"/systems/systems/{one}").text


def test_restricted_user_sees_only_servers_of_the_own_team(
    client: TestClient, settings: Settings
) -> None:
    foreign = "srv-db-01.example.org"
    one, two, three = _send(client, server(APP01), server(APP02), server(foreign))
    database = Database(settings.database_path)
    with database.transaction() as conn:
        # Die Meldung legt nur das System an; das Team steht an den Stammdaten des Servers.
        conn.executemany(
            "INSERT INTO servers (system_id, name, team, created_at, updated_at) VALUES"
            " (?, ?, ?, '2026-12-01T00:00:00Z', '2026-12-01T00:00:00Z')",
            [(one, APP01, "Team A"), (two, APP02, "Team A"), (three, foreign, "Team B")],
        )
    users = Repository(database)
    users.create_user("nutzer", OTHER, ROLE_USER, apps=["systems"], must_change_password=False)
    users.set_teams("nutzer", ("Team A",), restricted=True)
    login(client, "nutzer", OTHER)
    page = client.get(f"{PAGE}?links={one}&rechts={two}")
    assert page.status_code == 200
    assert APP02 in page.text
    assert foreign not in page.text
    for path in (PAGE, f"{PAGE}.csv"):
        for query in (f"links={one}&rechts={three}", f"links={three}&rechts={one}",
                      f"links={three}"):  # fmt: skip
            answer = client.get(f"{path}?{query}")
            assert answer.status_code == 404
            assert foreign not in answer.text
