"""Seit 3.20.0: Anwendung AD-Vergleich.

Einen oder zwei Benutzer eingeben, die Gruppen anzeigen und vergleichen.
Über Domänen hinweg unterscheiden sich gleiche Gruppen oft nur in einer Nummer
(team-11-App-User-lesen, team-15-App-User-lesen); solche Gruppen stehen in derselben Zeile.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.adcompare.compare import LEFT, NUMBER, RIGHT, SAME, align, counts, parts, pattern
from infraportal.adcompare.members import align_members, member_counts
from infraportal.adcompare.web.common import AD_UNAVAILABLE
from infraportal.config import load_settings
from infraportal.db import Database
from infraportal.integrations.ldap.directory import (
    AdGroup,
    AdUser,
    DirectoryError,
    Resolution,
    UserGroups,
)
from infraportal.repository import ROLE_VIEWER, Repository
from infraportal.web import create_app

from ..conftest import base_env, login

OTHER = "ein-zweites-langes-passwort"


def groups(*names: str, via: dict[str, str] | None = None) -> tuple[AdGroup, ...]:
    return tuple(AdGroup(name, "x.test", (via or {}).get(name, "")) for name in names)


# --- Vergleichslogik ----------------------------------------------------------------------------


def test_pattern_ignores_numbers_and_case() -> None:
    assert (
        pattern("team-11-App-User-lesen")
        == pattern("Team-15-app-user-LESEN")
        == "team-#-app-user-lesen"
    )
    assert pattern("G2-Team10") == "g#-team#"
    assert pattern("Ohne-Nummer") != pattern("Ohne-Nummern")


def test_groups_that_differ_only_in_a_number_share_a_row() -> None:
    rows = align(
        groups("team-11-App-User-lesen", "Alle-Mitarbeiter", "team-11-Fach-schreiben", "Nur-A"),
        groups("team-15-App-User-lesen", "alle-mitarbeiter", "Nur-B"),
    )
    found = {
        (row.left.name if row.left else "", row.right.name if row.right else ""): row.status
        for row in rows
    }
    assert found == {
        ("Alle-Mitarbeiter", "alle-mitarbeiter"): SAME,
        ("team-11-App-User-lesen", "team-15-App-User-lesen"): NUMBER,
        ("team-11-Fach-schreiben", ""): LEFT,
        ("Nur-A", ""): LEFT,
        ("", "Nur-B"): RIGHT,
    }
    assert counts(rows) == {SAME: 1, NUMBER: 1, LEFT: 2, RIGHT: 1}
    # Sortiert nach dem Muster, damit Zusammengehöriges beieinander steht.
    assert [row.pattern for row in rows] == sorted(row.pattern for row in rows)


def test_the_differing_number_is_marked() -> None:
    marked = [(part.text, part.differs) for part in parts("team-11-App-v2", "team-15-App-v2")]
    assert marked == [("team-", False), ("11", True), ("-App-v", False), ("2", False)]
    assert all(not part.differs for part in parts("team-11-App", None))


def test_same_name_pairs_first_then_by_number() -> None:
    rows = align(
        groups("team-11-App", "team-12-App"), groups("team-12-App", "team-30-App", "team-31-App")
    )
    pairs = [
        (row.left.name if row.left else "", row.right.name if row.right else "", row.status)
        for row in rows
    ]
    assert pairs == [
        ("team-12-App", "team-12-App", SAME),
        ("team-11-App", "team-30-App", NUMBER),
        ("", "team-31-App", RIGHT),
    ]


# --- Seiten -------------------------------------------------------------------------------------


@dataclass
class FakeDirectory:
    """Zwei Domänen mit je einem Benutzer; merkt sich die Abfragen."""

    asked: list[tuple[str, str]] = field(default_factory=list)
    searched: list[tuple[str, str, int]] = field(default_factory=list)
    fail: bool = False
    people: dict[tuple[str, str], UserGroups] = field(
        default_factory=lambda: {
            ("anna", "mandant-a.test"): UserGroups(
                AdUser("anna", "Albers, Anna"),
                "mandant-a.test",
                (
                    AdGroup("Alle-Mitarbeiter", "mandant-a.test"),
                    AdGroup("team-11-App-User-lesen", "mandant-a.test"),
                    AdGroup("team-11-Fach-schreiben", "mandant-a.test"),
                    AdGroup("team-11-Geerbt", "mandant-a.test", "team-11-Fach-schreiben"),
                ),
            ),
            ("bernd", "mandant-b.test"): UserGroups(
                AdUser("bernd", "Brandt, Bernd"),
                "mandant-b.test",
                (
                    AdGroup("Alle-Mitarbeiter", "mandant-b.test"),
                    AdGroup("team-15-App-User-lesen", "mandant-b.test"),
                    AdGroup("team-15-Sonder", "mandant-b.test"),
                ),
            ),
        }
    )

    crowd: dict[tuple[str, str], list[AdUser]] = field(
        default_factory=lambda: {
            ("team-11-app-user-lesen", "mandant-a.test"): [
                AdUser("anna", "Albers, Anna"),
                AdUser("carl", "Conrad, Carl"),
                AdUser("dora", "Dietz, Dora", via="team-11-Unter (mandant-a.test)"),
            ],
            ("team-15-app-user-lesen", "mandant-b.test"): [
                AdUser("ANNA", "Albers, Anna"),
                AdUser("bernd", "Brandt, Bernd"),
            ],
            ("leer", "mandant-a.test"): [],
        }
    )
    looked: list[tuple[str, str]] = field(default_factory=list)

    def check(self, domain: str) -> None:
        return None

    def find_group(self, name: str, domain: str) -> AdGroup | None:
        if self.fail:
            raise DirectoryError("AD mandant-a.test:636 nicht erreichbar oder Anmeldung abgelehnt.")
        for group, home in self.crowd:
            if (group, home) == (name.lower(), domain):
                # Das AD kennt die Schreibweise: nicht die Eingabe, sondern der echte Name.
                return AdGroup(group.replace("app-user", "App-User"), home)
        return None

    def first_members(self, group: str, domain: str, limit: int) -> list[AdUser]:
        return self.members(group, domain)[:limit]

    def members(self, group: str, domain: str) -> list[AdUser]:
        self.looked.append((group, domain))
        return list(self.crowd.get((group.lower(), domain), []))

    def search_groups(self, term: str, domain: str, limit: int = 10) -> list[AdGroup]:
        if self.fail:
            raise DirectoryError("AD mandant-a.test:636 nicht erreichbar oder Anmeldung abgelehnt.")
        self.searched.append((term, domain, limit))
        return [
            AdGroup(group, home)
            for group, home in self.crowd
            if home == domain and group.startswith(term.lower())
        ][:limit]

    def resolve(self, term: str, domain: str) -> Resolution:
        if self.fail:
            raise DirectoryError("AD mandant-a.test:636 nicht erreichbar oder Anmeldung abgelehnt.")
        if term == "muster":
            return Resolution(
                term,
                "ambiguous",
                candidates=(AdUser("mmuster", "Muster, Max"), AdUser("mxm", "Muster, Maxi")),
            )
        found = self.people.get((term.lower(), domain))
        return Resolution(term, "found", found.user) if found else Resolution(term, "not_found")

    def user_groups(self, sam: str, domain: str) -> UserGroups | None:
        self.asked.append((sam, domain))
        return self.people.get((sam, domain))

    def search_users(self, term: str, domain: str, limit: int = 10) -> list[AdUser]:
        if self.fail:
            raise DirectoryError("AD mandant-a.test:636 nicht erreichbar oder Anmeldung abgelehnt.")
        self.searched.append((term, domain, limit))
        hits = [
            found.user
            for (sam, home), found in self.people.items()
            if home == domain and sam.startswith(term.lower())
        ]
        return hits[:limit]


@pytest.fixture
def fake() -> FakeDirectory:
    return FakeDirectory()


@pytest.fixture
def settings(tmp_path: Path):
    return load_settings({**base_env(tmp_path), "AUTH_AD_DOMAINS": "mandant-a.test,mandant-b.test"})


@pytest.fixture
def client(settings, fake: FakeDirectory) -> Iterator[TestClient]:
    app = create_app(settings, start_scheduler=False, directory=fake)
    with TestClient(app, base_url="https://portal.example.test") as test_client:
        login(test_client)
        yield test_client


BOTH = {"a": "anna", "da": "mandant-a.test", "b": "bernd", "db": "mandant-b.test"}


def test_the_empty_page_offers_the_form_and_the_domains(client: TestClient) -> None:
    page = client.get("/adcompare/").text
    assert "Gruppen prüfen und vergleichen" in page
    assert '<option value="mandant-a.test">' in page
    assert '<option value="mandant-b.test">' in page
    assert "<h2>Vergleich</h2>" not in page
    home = client.get("/").text
    assert '<a class="tile" href="/adcompare/">' in home
    assert '<span class="tile-icon tone-adcompare"><svg class="app-icon"' in home


def test_one_user_lists_his_direct_groups(client: TestClient, fake: FakeDirectory) -> None:
    page = client.get("/adcompare/", params={"a": "Anna", "da": "MANDANT-A.test."}).text
    assert "Gruppen von <strong>Albers, Anna</strong>" in page
    assert "3 Gruppen, ohne geerbte." in page
    assert "team-11-Geerbt" not in page
    assert fake.asked == [("anna", "mandant-a.test")]
    nested = client.get(
        "/adcompare/", params={"a": "anna", "da": "mandant-a.test", "nested": "1"}
    ).text
    assert "4 Gruppen." in nested
    assert "indirekt über team-11-Fach-schreiben" in nested
    # Nur das zweite Feld ausgefüllt: derselbe Blick auf einen Benutzer.
    second = client.get("/adcompare/", params={"b": "bernd", "db": "mandant-b.test"}).text
    assert "Gruppen von <strong>Brandt, Bernd</strong>" in second


def test_two_users_are_compared_row_by_row(client: TestClient) -> None:
    page = client.get("/adcompare/", params=BOTH).text
    assert "<h2>Vergleich</h2>" in page
    assert '<span class="pill">1 gleich</span>' in page
    assert "1 nur die Nummer weicht ab" in page
    assert '<span class="pill late">1 nur links</span>' in page
    assert '<span class="pill late">1 nur rechts</span>' in page
    row = page[
        page.index('<tr class="adv-number">') : page.index(
            "</tr>", page.index('<tr class="adv-number">')
        )
    ]
    assert "team-<mark>11</mark>-App-User-lesen" in row
    assert "team-<mark>15</mark>-App-User-lesen" in row
    assert "nur die Nummer weicht ab" in row
    assert page.count("<tr class=") == 4
    # Nur Unterschiede: die gleiche Zeile fällt weg, die Zahlen oben bleiben.
    diff = client.get("/adcompare/", params={**BOTH, "show": "unterschiede"}).text
    assert diff.count("<tr class=") == 3
    assert '<tr class="adv-same">' not in diff
    assert '<span class="pill">1 gleich</span>' in diff
    # Mit geerbten Gruppen kommt eine Zeile nur links dazu.
    nested = client.get("/adcompare/", params={**BOTH, "nested": "1"}).text
    assert '<span class="pill late">2 nur links</span>' in nested
    assert '<span class="tag" title="geerbt über team-11-Fach-schreiben">indirekt</span>' in nested


def test_problems_are_said_on_the_page(client: TestClient, fake: FakeDirectory) -> None:
    missing = client.get("/adcompare/", params={"a": "niemand", "da": "mandant-a.test"}).text
    assert "Kein Benutzer „niemand“ in mandant-a.test gefunden." in missing
    several = client.get("/adcompare/", params={"a": "muster", "da": "mandant-a.test"}).text
    assert "Mehrere Benutzer passen." in several
    assert '<span class="mono">mmuster</span> Muster, Max' in several
    no_domain = client.get("/adcompare/", params={"a": "anna", "da": "keine domäne"}).text
    assert "Bitte eine Domäne wählen" in no_domain
    # Einer gefunden, einer nicht: der gefundene steht da, der Fehler auch.
    half = client.get("/adcompare/", params={**BOTH, "b": "niemand"}).text
    assert "Gruppen von <strong>Albers, Anna</strong>" in half
    assert "Kein Benutzer „niemand“ in mandant-b.test gefunden." in half
    fake.fail = True
    down = client.get("/adcompare/", params=BOTH).text
    assert down.count("nicht erreichbar oder Anmeldung abgelehnt") == 2
    assert "<h2>Vergleich</h2>" not in down


def test_input_is_escaped_and_every_lookup_is_logged(client: TestClient) -> None:
    page = client.get("/adcompare/", params={"a": "<b>x</b>", "da": "mandant-a.test"}).text
    assert "<b>x</b>" not in page
    assert "&lt;b&gt;x&lt;/b&gt;" in page
    client.get("/adcompare/", params=BOTH)
    log = client.get("/admin/audit").text
    assert "AD-Gruppen ansehen" in log
    assert "anna@mandant-a.test, bernd@mandant-b.test" in log


def test_read_only_users_may_use_it_and_others_may_not(settings, fake: FakeDirectory) -> None:
    repository = Repository(Database(settings.database_path))
    app = create_app(settings, start_scheduler=False, directory=fake)
    with TestClient(app, base_url="https://portal.example.test") as test_client:
        login(test_client)
        repository.create_user("liest", OTHER, ROLE_VIEWER, apps=["adcompare"])
        repository.create_user("fremd", OTHER, ROLE_VIEWER, apps=["tickets"])
    for name, status in (("liest", 200), ("fremd", 403)):
        with TestClient(app, base_url="https://portal.example.test") as visitor:
            assert login(visitor, name, OTHER).status_code == 303
            assert visitor.get("/adcompare/", params=BOTH).status_code == status


def test_without_ad_access_the_app_says_so(tmp_path: Path) -> None:
    app = create_app(load_settings(base_env(tmp_path)), start_scheduler=False)
    with TestClient(app, base_url="https://portal.example.test") as plain:
        login(plain)
        page = plain.get("/adcompare/", params=BOTH).text
        assert "Der AD-Zugang ist nicht eingerichtet" in page
        assert "<h2>Vergleich</h2>" not in page
        settings_page = plain.get("/admin/settings?app=adcompare")
    assert settings_page.status_code in (200, 404)


# --- Domäne auswählen, Vorschläge beim Tippen -------------------------------------------------


def test_domains_come_from_the_tenants_of_the_ad_app(settings, fake: FakeDirectory) -> None:
    from infraportal.adperm.repository import AdRepository

    repository = AdRepository(Database(settings.database_path))
    app = create_app(settings, start_scheduler=False, directory=fake)
    with TestClient(app, base_url="https://portal.example.test") as test_client:
        login(test_client)
        repository.add_tenant("Mandant A", "mandant-a.test", "11")
        repository.add_tenant("Mandant C", "mandant-c.test", "30")
        page = test_client.get("/adcompare/", params={"a": "anna", "da": "mandant-a.test"}).text
    # Eine Auswahlliste statt eines Textfelds, mit dem Namen des Mandanten.
    assert '<select id="field-da" name="da">' in page
    assert '<option value="mandant-a.test" selected>Mandant A (mandant-a.test)</option>' in page
    assert '<option value="mandant-c.test">Mandant C (mandant-c.test)</option>' in page
    # Domänen der AD-Anmeldung ohne Mandanten stehen mit ihrem Namen da.
    assert '<option value="mandant-b.test">mandant-b.test</option>' in page
    assert '<option value="">Bitte wählen</option>' in page
    assert 'type="text" id="field-da"' not in page


def test_without_known_domains_nothing_is_asked(tmp_path: Path, fake: FakeDirectory) -> None:
    """Bis 4.11.0 stand hier ein Textfeld für eine beliebige Domäne."""
    app = create_app(load_settings(base_env(tmp_path)), start_scheduler=False, directory=fake)
    with TestClient(app, base_url="https://portal.example.test") as plain:
        login(plain)
        page = plain.get("/adcompare/").text
        asked = plain.get("/adcompare/", params={"a": "anna", "da": "mandant-a.test"}).text
    assert '<select id="field-da" name="da" disabled>' in page
    assert "Keine Domäne bekannt" in page
    assert 'type="text" id="field-da"' not in page
    assert "Bitte eine Domäne wählen." in asked
    assert fake.asked == []


class Tripwire:
    """Ein Verzeichnis, das jede Abfrage festhält: Für eine Domäne, die nicht zur Auswahl steht,
    darf keine ankommen (jede wäre eine Verbindung dorthin mit dem Dienstkonto)."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def _note(self, name: str, domain: str) -> None:
        self.calls.append((name, domain))

    def check(self, domain: str) -> None:
        self._note("check", domain)

    def find_group(self, name: str, domain: str) -> AdGroup | None:
        self._note("find_group", domain)
        return None

    def members(self, group: str, domain: str) -> list[AdUser]:
        self._note("members", domain)
        return []

    def search_groups(self, term: str, domain: str, limit: int = 10) -> list[AdGroup]:
        self._note("search_groups", domain)
        return []

    def resolve(self, term: str, domain: str) -> Resolution:
        self._note("resolve", domain)
        return Resolution(term, "not_found")

    def user_groups(self, sam: str, domain: str) -> UserGroups | None:
        self._note("user_groups", domain)
        return None

    def search_users(self, term: str, domain: str, limit: int = 10) -> list[AdUser]:
        self._note("search_users", domain)
        return []


@pytest.mark.parametrize(
    "domain",
    ["fremd.example.org", "192.0.2.10", "mandant-c.test", "mandant-a.test.fremd.example.org"],
)
def test_no_directory_call_for_a_domain_outside_the_list(settings, domain: str) -> None:
    """Auch „Nur-Lesen“ konnte bis 4.11.0 jeden Namen mit Punkt und jede IPv4-Adresse als Domäne
    schicken; das Portal verband sich dorthin und meldete sich mit dem Dienstkonto an."""
    wire = Tripwire()
    app = create_app(settings, start_scheduler=False, directory=wire)  # type: ignore[arg-type]
    repository = Repository(Database(settings.database_path))
    with TestClient(app, base_url="https://portal.example.test") as reader:
        repository.create_user("liest", OTHER, ROLE_VIEWER, apps=["adcompare"])
        assert login(reader, "liest", OTHER).status_code == 303
        for path in ("/adcompare/", "/adcompare/gruppen"):
            both = {"a": "anna", "da": domain, "b": "bernd", "db": domain.upper() + "."}
            page = reader.get(path, params=both)
            assert page.status_code == 200
            assert page.text.count("Bitte eine Domäne wählen.") == 2
        assert reader.get("/adcompare/", params={"a": "x", "da": domain, "vorlage": "1"}).text
        for path in ("/adcompare/export.csv", "/adcompare/gruppen/export.csv"):
            assert reader.get(path, params={"a": "anna", "da": domain}).status_code == 404
        for path, key in (("/adcompare/suggest", "users"), ("/adcompare/suggest-groups", "groups")):
            assert reader.get(path, params={"q": "anna", "domain": domain}).json() == {key: []}
        assert wire.calls == []
        # Gegenprobe: Eine Domäne der Auswahl wird gefragt, in jeder Schreibweise.
        reader.get("/adcompare/", params={"a": "anna", "da": "MANDANT-A.Test."})
        reader.get("/adcompare/suggest", params={"q": "anna", "domain": "Mandant-B.test"})
    assert wire.calls == [("resolve", "mandant-a.test"), ("search_users", "mandant-b.test")]


def test_suggestions_while_typing(client: TestClient, fake: FakeDirectory) -> None:
    page = client.get("/adcompare/").text
    assert 'data-suggest="/adcompare/suggest" data-domain="field-da"' in page
    assert "/adcompare/static/suggest.js?v=" in page
    assert client.get("/adcompare/static/suggest.js").status_code == 200
    found = client.get("/adcompare/suggest", params={"q": "an", "domain": "MANDANT-A.test"})
    assert found.json() == {"users": [{"sam": "anna", "name": "Albers, Anna"}]}
    assert fake.searched == [("an", "mandant-a.test", 10)]
    # Zu kurz, ohne Domäne oder mit Unsinn als Domäne: keine Abfrage ans AD.
    for params in (
        {"q": "a", "domain": "mandant-a.test"},
        {"q": "anna"},
        {"q": "anna", "domain": "x"},
    ):
        assert client.get("/adcompare/suggest", params=params).json() == {"users": []}
    assert len(fake.searched) == 1
    # Vorschläge nennen Konten, keine Gruppen, und stehen nicht im Änderungsprotokoll.
    assert "AD-Gruppen ansehen" not in client.get("/admin/audit").text
    fake.fail = True
    down = client.get("/adcompare/suggest", params={"q": "anna", "domain": "mandant-a.test"}).json()
    assert down["users"] == []
    # Eigene Meldung, nicht der Text der Ausnahme (Adresse und Port des DCs).
    assert down["error"] == AD_UNAVAILABLE
    assert "mandant-a.test:636" not in down["error"]


def test_suggestions_need_the_app_right(settings, fake: FakeDirectory) -> None:
    repository = Repository(Database(settings.database_path))
    app = create_app(settings, start_scheduler=False, directory=fake)
    with TestClient(app, base_url="https://portal.example.test") as test_client:
        assert test_client.get("/adcompare/suggest", follow_redirects=False).status_code in (
            303,
            401,
        )
        login(test_client)
        repository.create_user("fremd", OTHER, ROLE_VIEWER, apps=["tickets"])
    with TestClient(app, base_url="https://portal.example.test") as visitor:
        assert login(visitor, "fremd", OTHER).status_code == 303
        params = {"q": "anna", "domain": "mandant-a.test"}
        assert visitor.get("/adcompare/suggest", params=params).status_code == 403
    assert fake.searched == []


# --- Von der Gruppe aus, CSV-Export (seit 3.22.0) ----------------------------------------------

GROUPS = {
    "a": "Team-11-App-User-lesen",
    "da": "mandant-a.test",
    "b": "team-15-App-User-lesen",
    "db": "mandant-b.test",
}


def test_members_are_aligned_by_account_name() -> None:
    rows = align_members(
        [AdUser("anna", "A"), AdUser("carl", "C")], [AdUser("ANNA", "A"), AdUser("bernd", "B")]
    )
    assert [(row.user.sam, row.status) for row in rows] == [
        ("anna", SAME),
        ("bernd", RIGHT),
        ("carl", LEFT),
    ]
    assert member_counts(rows) == {SAME: 1, LEFT: 1, RIGHT: 1}


def test_both_views_link_to_each_other(client: TestClient) -> None:
    users = client.get("/adcompare/").text
    assert '<a href="/adcompare/" aria-current="page">Benutzer</a>' in users
    assert '<a href="/adcompare/gruppen">Gruppen</a>' in users
    groups_page = client.get("/adcompare/gruppen").text
    assert '<a href="/adcompare/gruppen" aria-current="page">Gruppen</a>' in groups_page
    assert 'data-suggest="/adcompare/suggest-groups" data-domain="field-da"' in groups_page
    assert 'data-none="Keine Gruppe beginnt so."' in groups_page
    assert "CSV exportieren" not in groups_page


def test_one_group_lists_its_direct_members(client: TestClient, fake: FakeDirectory) -> None:
    params = {"a": GROUPS["a"], "da": "MANDANT-A.test."}
    page = client.get("/adcompare/gruppen", params=params).text
    assert "Mitglieder von <strong>team-11-App-User-lesen</strong>" in page
    assert "2 Mitglieder, ohne geerbte." in page
    assert '<span class="mono">carl</span> Conrad, Carl' in page
    assert "dora" not in page
    # Gelesen wird die Gruppe mit dem Namen, den das AD nennt.
    assert fake.looked == [("team-11-App-User-lesen", "mandant-a.test")]
    nested = client.get("/adcompare/gruppen", params={**params, "nested": "1"}).text
    assert "3 Mitglieder." in nested
    assert "indirekt über team-11-Unter (mandant-a.test)" in nested
    empty = client.get("/adcompare/gruppen", params={"b": "leer", "db": "mandant-a.test"}).text
    assert "0 Mitglieder, ohne geerbte." in empty
    assert "Die Gruppe hat keine Benutzer als direkte Mitglieder." in empty


def test_two_groups_are_compared_by_member(client: TestClient) -> None:
    page = client.get("/adcompare/gruppen", params=GROUPS).text
    assert "<h2>Vergleich</h2>" in page
    assert '<span class="pill">1 in beiden</span>' in page
    assert '<span class="pill late">1 nur links</span>' in page
    assert '<span class="pill late">1 nur rechts</span>' in page
    assert page.count("<tr class=") == 3
    assert "Die Gruppen liegen in verschiedenen Domänen." in page
    diff = client.get("/adcompare/gruppen", params={**GROUPS, "show": "unterschiede"}).text
    assert diff.count("<tr class=") == 2
    assert '<tr class="adv-same">' not in diff
    nested = client.get("/adcompare/gruppen", params={**GROUPS, "nested": "1"}).text
    assert '<span class="pill late">2 nur links</span>' in nested
    assert 'title="geerbt über team-11-Unter (mandant-a.test)">indirekt</span>' in nested


def test_group_problems_are_said_on_the_page(client: TestClient, fake: FakeDirectory) -> None:
    missing = client.get(
        "/adcompare/gruppen", params={"a": "<i>x</i>", "da": "mandant-a.test"}
    ).text
    assert "Keine Gruppe „&lt;i&gt;x&lt;/i&gt;“ in mandant-a.test gefunden." in missing
    assert "<i>x</i>" not in missing
    no_domain = client.get("/adcompare/gruppen", params={"a": "leer"}).text
    assert "Bitte eine Domäne wählen" in no_domain
    assert fake.looked == []
    fake.fail = True
    down = client.get("/adcompare/gruppen", params=GROUPS).text
    assert down.count("nicht erreichbar oder Anmeldung abgelehnt") == 2
    assert "<h2>Vergleich</h2>" not in down


def test_group_suggestions_while_typing(client: TestClient, fake: FakeDirectory) -> None:
    found = client.get(
        "/adcompare/suggest-groups", params={"q": "team-1", "domain": "MANDANT-A.test"}
    )
    assert found.json() == {"groups": [{"name": "team-11-app-user-lesen"}]}
    assert fake.searched == [("team-1", "mandant-a.test", 10)]
    for params in (
        {"q": "u", "domain": "mandant-a.test"},
        {"q": "team-11"},
        {"q": "team-1", "domain": "x"},
    ):
        assert client.get("/adcompare/suggest-groups", params=params).json() == {"groups": []}
    assert len(fake.searched) == 1
    fake.fail = True
    down = client.get(
        "/adcompare/suggest-groups", params={"q": "team-1", "domain": "mandant-a.test"}
    )
    assert down.json()["groups"] == []
    assert down.json()["error"] == AD_UNAVAILABLE
    assert "AD-Gruppenmitglieder" not in client.get("/admin/audit").text


def _csv(response) -> list[list[str]]:
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    text = response.content.decode("utf-8")
    assert text.startswith(chr(0xFEFF))
    return [line.split(";") for line in text[1:].strip().split("\r\n")]


def test_user_view_as_csv(client: TestClient) -> None:
    page = client.get("/adcompare/", params=BOTH).text
    assert (
        'href="/adcompare/export.csv?a=anna&amp;da=mandant-a.test&amp;b=bernd&amp;db=mandant-b.test"'
        in page
    )
    answer = client.get("/adcompare/export.csv", params=BOTH)
    assert 'filename="ad-vergleich-anna-bernd.csv"' in answer.headers["content-disposition"]
    rows = _csv(answer)
    assert rows[0] == ["anna@mandant-a.test", "bernd@mandant-b.test", "Ergebnis"]
    assert ["team-11-App-User-lesen", "team-15-App-User-lesen", "nur die Nummer weicht ab"] in rows
    assert ["Alle-Mitarbeiter", "Alle-Mitarbeiter", "gleich"] in rows
    assert len(rows) == 5
    # Dieselben Schalter wie die Seite.
    diff = _csv(client.get("/adcompare/export.csv", params={**BOTH, "show": "unterschiede"}))
    assert len(diff) == 4
    single = _csv(
        client.get(
            "/adcompare/export.csv", params={"a": "anna", "da": "mandant-a.test", "nested": "1"}
        )
    )
    assert single[0] == ["Gruppe", "Domäne", "Geerbt über"]
    assert ["team-11-Geerbt", "mandant-a.test", "team-11-Fach-schreiben"] in single
    assert len(single) == 5


def test_group_view_as_csv(client: TestClient) -> None:
    answer = client.get("/adcompare/gruppen/export.csv", params=GROUPS)
    assert (
        "ad-gruppen-team-11-App-User-lesen-team-15-App-User-lesen.csv"
        in answer.headers["content-disposition"]
    )
    rows = _csv(answer)
    assert rows[0] == [
        "Konto",
        "Name",
        "team-11-App-User-lesen@mandant-a.test",
        "team-15-App-User-lesen@mandant-b.test",
        "Ergebnis",
    ]
    assert rows[1:] == [
        ["anna", "Albers, Anna", "ja", "ja", "in beiden"],
        ["bernd", "Brandt, Bernd", "", "ja", "nur rechts"],
        ["carl", "Conrad, Carl", "ja", "", "nur links"],
    ]
    single = client.get(
        "/adcompare/gruppen/export.csv",
        params={"a": GROUPS["a"], "da": "mandant-a.test", "nested": "1"},
    ).content.decode("utf-8")
    assert "Konto;Name;Geerbt über\r\n" in single
    assert "dora;Dietz, Dora;team-11-Unter (mandant-a.test)\r\n" in single


def test_exports_without_a_result_and_the_audit_log(client: TestClient) -> None:
    assert client.get("/adcompare/export.csv").status_code == 404
    assert client.get("/adcompare/gruppen/export.csv", params={"a": "fehlt"}).status_code == 404
    assert (
        client.get(
            "/adcompare/export.csv", params={"a": "niemand", "da": "mandant-a.test"}
        ).status_code
        == 404
    )
    client.get("/adcompare/gruppen", params=GROUPS)
    client.get("/adcompare/gruppen/export.csv", params=GROUPS)
    client.get("/adcompare/export.csv", params=BOTH)
    log = client.get("/admin/audit").text
    assert "AD-Gruppenmitglieder ansehen" in log
    assert "AD-Gruppenmitglieder exportieren" in log
    assert "AD-Gruppen exportieren" in log
    assert "team-11-App-User-lesen@mandant-a.test, team-15-App-User-lesen@mandant-b.test" in log


def test_group_view_needs_the_app_right(settings, fake: FakeDirectory) -> None:
    repository = Repository(Database(settings.database_path))
    app = create_app(settings, start_scheduler=False, directory=fake)
    with TestClient(app, base_url="https://portal.example.test") as test_client:
        login(test_client)
        repository.create_user("fremd", OTHER, ROLE_VIEWER, apps=["tickets"])
    with TestClient(app, base_url="https://portal.example.test") as visitor:
        assert login(visitor, "fremd", OTHER).status_code == 303
        for path in ("gruppen", "gruppen/export.csv", "export.csv", "suggest-groups"):
            assert visitor.get(f"/adcompare/{path}", params=GROUPS).status_code == 403
    assert fake.looked == []
