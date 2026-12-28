"""Seit 3.25.0: Anwendung „AD-Gruppen-Wächter“.

Beobachtet werden die Gruppen aus der Liste in der Verwaltung;
die Rolle „Benutzer“ sieht Namen, „Nur-Lesen“ nur Zahlen; eine Änderung meldet das Monitoring
als Warnung ohne Namen.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.adwatch.config import load_watch_settings, parse_groups
from infraportal.adwatch.repository import ADDED, REMOVED, WatchRepository
from infraportal.adwatch.sync import WatchSync
from infraportal.config import Settings, load_settings
from infraportal.db import Database, utc_now
from infraportal.env import ConfigError
from infraportal.integrations.ldap.directory import AdGroup, AdUser, DirectoryError
from infraportal.monitoring.metrics import AdGroupWatch, ad_group_families
from infraportal.monitoring.rules import RuleInputs, rule_file
from infraportal.repository import ROLE_USER, ROLE_VIEWER, Repository
from infraportal.web import create_app

from ..conftest import background_done, base_env, csrf_from, login

OTHER = "Ein-anderes-Passwort-2026!"
MINUS = chr(0x2212)
"""Das Minuszeichen der Seite (kein Bindestrich)."""
ADMINS = ("firma.test", "Gruppe-Admins")
BACKUP = ("firma.test", "Gruppe-Backup")
ANNA = AdUser("anna", "Albers, Anna")
BERND = AdUser("bernd", "Brandt, Bernd")
CARL = AdUser("carl", "Conrad, Carl", via="Gruppe-Unter (firma.test)")


@dataclass
class FakeDirectory:
    members_of: dict[tuple[str, str], list[AdUser]] = field(
        default_factory=lambda: {
            ("firma.test", "gruppe-admins"): [ANNA, BERND, CARL],
            ("firma.test", "gruppe-backup"): [ANNA],
        }
    )
    fail: set[str] = field(default_factory=set)
    asked: list[tuple[str, str]] = field(default_factory=list)

    def check(self, domain: str) -> None:
        return None

    def resolve(self, term: str, domain: str):  # pragma: no cover - hier nicht gebraucht
        raise AssertionError("nicht erwartet")

    def find_group(self, name: str, domain: str) -> AdGroup | None:
        if name.lower() in self.fail:
            raise DirectoryError("AD firma.test:636 nicht erreichbar oder Anmeldung abgelehnt.")
        if (domain, name.lower()) not in self.members_of:
            return None
        # Das AD kennt die Schreibweise.
        return AdGroup(name.upper().replace("Gruppe-", "Gruppe-", 1), domain)

    def members(self, group: str, domain: str) -> list[AdUser]:
        self.asked.append((group, domain))
        return list(self.members_of.get((domain, group.lower()), []))


@pytest.fixture
def fake() -> FakeDirectory:
    return FakeDirectory()


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return load_settings(
        {
            **base_env(tmp_path),
            "ADWATCH_GROUPS": "firma.test\\Gruppe-Admins\nFIRMA.test.\\Gruppe-Backup",
        }
    )


@pytest.fixture
def client(settings: Settings, fake: FakeDirectory):
    app = create_app(settings, start_scheduler=False, directory=fake)
    with TestClient(app, base_url="https://portal.example.test") as test_client:
        yield test_client


def make_sync(settings: Settings, fake: FakeDirectory, **changes: object):
    database = Database(settings.database_path)
    database.migrate()
    repository = WatchRepository(database)
    config = settings.adwatch
    if changes:
        from dataclasses import replace

        config = replace(config, **changes)  # type: ignore[arg-type]
    return WatchSync(fake, repository, config, database), repository, database


def as_admin(client: TestClient) -> str:
    assert login(client).status_code == 303
    return csrf_from(client.get("/account").text)


def checked(client: TestClient) -> str:
    token = as_admin(client)
    answer = client.post("/adwatch/pruefen", data={"csrf_token": token}, follow_redirects=False)
    assert answer.status_code == 303
    assert answer.headers["location"] == "/adwatch/?msg=started"
    background_done(client, "adwatch")
    return token


# --- Einstellungen ------------------------------------------------------------------------------


def test_groups_are_read_as_domain_and_name() -> None:
    assert parse_groups(
        "firma.test\\Gruppe-Admins, Firma.TEST.\\gruppe-admins\nx.example\\Zwei  Wörter"
    ) == (
        ("firma.test", "Gruppe-Admins"),
        ("x.example", "Zwei Wörter"),
    )
    assert parse_groups("") == ()
    plain = load_watch_settings({})
    assert (plain.groups, plain.interval_minutes, plain.nested, plain.alert) == (
        (),
        1440,
        True,
        True,
    )


@pytest.mark.parametrize(
    "raw",
    [
        "Gruppe-Admins",
        "firma\\Gruppe-Admins",
        "firma.test\\",
        "firma test.example\\G",
        "\\Gruppe-Admins",
    ],
)
def test_groups_without_domain_are_refused(raw: str) -> None:
    with pytest.raises(ConfigError, match="ADWATCH_GROUPS"):
        parse_groups(raw)


# --- Prüfung ------------------------------------------------------------------------------------


def test_the_first_check_is_the_baseline(settings: Settings, fake: FakeDirectory) -> None:
    sync, repository, _ = make_sync(settings, fake)
    assert sync.due()
    assert sync.run() == (True, "2 Gruppen geprüft, 0 hinzugekommen, 0 entfernt")
    assert not sync.due()
    admins, backup = repository.groups()
    assert (admins.name, admins.domain, admins.members, admins.ok) == (
        "GRUPPE-ADMINS",
        "firma.test",
        3,
        True,
    )
    assert admins.baseline_at is not None
    assert backup.members == 1
    assert [user.sam for user in repository.members(admins.id)] == ["anna", "bernd", "carl"]
    assert repository.changes(utc_now() - timedelta(days=1)) == []


def test_later_checks_record_who_came_and_who_left(settings: Settings, fake: FakeDirectory) -> None:
    sync, repository, _ = make_sync(settings, fake)
    sync.run()
    fake.members_of[("firma.test", "gruppe-admins")] = [ANNA, AdUser("DORA", "Dietz, Dora"), CARL]
    assert sync.run() == (True, "2 Gruppen geprüft, 1 hinzugekommen, 1 entfernt")
    changes = repository.changes(utc_now() - timedelta(days=1))
    assert {(c.kind, c.sam, c.display_name, c.group) for c in changes} == {
        (ADDED, "DORA", "Dietz, Dora", "GRUPPE-ADMINS"),
        (REMOVED, "bernd", "Brandt, Bernd", "GRUPPE-ADMINS"),
    }
    admins = repository.groups()[0]
    assert repository.change_counts(utc_now() - timedelta(days=1)) == {admins.id: (1, 1)}
    # Unverändert: keine neue Änderung, auch nicht bei anderer Schreibung des Kontos.
    fake.members_of[("firma.test", "gruppe-admins")] = [ANNA, AdUser("dora", "Dietz, Dora"), CARL]
    assert sync.run()[1] == "2 Gruppen geprüft, 0 hinzugekommen, 0 entfernt"
    assert len(repository.changes(utc_now() - timedelta(days=1))) == 2


def test_a_failed_check_removes_nobody(settings: Settings, fake: FakeDirectory) -> None:
    sync, repository, _ = make_sync(settings, fake)
    sync.run()
    fake.fail = {"gruppe-admins"}
    del fake.members_of[("firma.test", "gruppe-backup")]
    ok, text = sync.run()
    assert (ok, text) == (False, "2 Gruppen geprüft, 0 hinzugekommen, 0 entfernt, 2 nicht prüfbar")
    admins, backup = repository.groups()
    assert (admins.ok, admins.members) == (False, 3)
    assert "nicht erreichbar" in admins.error
    assert (backup.ok, backup.error, backup.members) == (False, "Gruppe im AD nicht gefunden.", 1)
    assert repository.changes(utc_now() - timedelta(days=1)) == []
    # Danach wieder erreichbar: Der Vergleich läuft gegen den alten Stand weiter.
    fake.fail = set()
    fake.members_of[("firma.test", "gruppe-admins")] = [ANNA]
    assert sync.run()[1] == "2 Gruppen geprüft, 0 hinzugekommen, 2 entfernt, 1 nicht prüfbar"


def test_only_direct_members_when_nesting_is_off(settings: Settings, fake: FakeDirectory) -> None:
    sync, repository, _ = make_sync(settings, fake, nested=False)
    sync.run()
    assert [user.sam for user in repository.members(repository.groups()[0].id)] == ["anna", "bernd"]


def test_a_group_taken_off_the_list_loses_its_data(settings: Settings, fake: FakeDirectory) -> None:
    sync, repository, database = make_sync(settings, fake)
    sync.run()
    fake.members_of[("firma.test", "gruppe-backup")] = []
    sync.run()
    smaller, _, _ = make_sync(settings, fake, groups=(ADMINS,))
    smaller.run()
    assert [group.name for group in repository.groups()] == ["GRUPPE-ADMINS"]
    with database.connect() as conn:
        members = conn.execute("SELECT COUNT(*) FROM adwatch_members").fetchone()[0]
        changes = conn.execute("SELECT COUNT(*) FROM adwatch_changes").fetchone()[0]
    assert (members, changes) == (3, 0)


def test_old_changes_are_purged_and_the_interval_counts(
    settings: Settings, fake: FakeDirectory
) -> None:
    database = Database(settings.database_path)
    database.migrate()
    repository = WatchRepository(database)
    clock = [datetime(2026, 1, 1, 8, 0, tzinfo=UTC)]
    sync = WatchSync(fake, repository, settings.adwatch, database, now=lambda: clock[0])
    sync.run()
    clock[0] += timedelta(days=1)
    fake.members_of[("firma.test", "gruppe-admins")] = [ANNA]
    sync.run()
    assert len(repository.changes(datetime(2025, 1, 1, tzinfo=UTC))) == 2
    clock[0] += timedelta(days=401)
    sync.run()
    assert repository.changes(datetime(2025, 1, 1, tzinfo=UTC)) == []
    off, _, _ = make_sync(settings, fake, interval_minutes=0)
    assert not off.due()
    none, _, _ = make_sync(settings, fake, groups=())
    assert not none.due()


def test_two_objects_for_one_database_share_the_lock(
    settings: Settings, fake: FakeDirectory, tmp_path: Path
) -> None:
    """Der neu gebaute Wächter startet keine zweite Prüfung neben der des alten."""
    old, _, _ = make_sync(settings, fake)
    new, repository, _ = make_sync(settings, fake)
    assert old._lock is new._lock
    with old._lock:
        assert new.run() == (False, "Eine Prüfung läuft bereits.")
    assert fake.asked == []
    assert repository.groups() == []
    assert new.run()[0]

    (tmp_path / "anders").mkdir()
    elsewhere = load_settings(base_env(tmp_path / "anders"))
    other, _, _ = make_sync(elsewhere, fake)
    assert other._lock is not old._lock


# --- Seiten -------------------------------------------------------------------------------------


def change_once(client: TestClient, fake: FakeDirectory) -> str:
    token = checked(client)
    fake.members_of[("firma.test", "gruppe-admins")] = [
        ANNA,
        CARL,
        AdUser("dora", "<b>Dietz</b>, Dora"),
    ]
    client.post("/adwatch/pruefen", data={"csrf_token": token})
    background_done(client, "adwatch")
    return token


def test_the_role_user_sees_who_came_and_left(client: TestClient, fake: FakeDirectory) -> None:
    change_once(client, fake)
    page = client.get("/adwatch/").text
    assert "2 Gruppen geprüft, 1 hinzugekommen, 1 entfernt" in page
    assert f'<span class="aw-plus">+1</span> <span class="aw-minus">{MINUS}1</span>' in page
    assert '<span class="pill aw-added">+ hinzugekommen</span>' in page
    assert f'<span class="pill late">{MINUS} entfernt</span>' in page
    assert '<td data-label="Konto" class="mono">bernd</td>' in page
    assert "&lt;b&gt;Dietz&lt;/b&gt;, Dora" in page
    assert "<b>Dietz</b>" not in page
    assert 'href="/adwatch/changes.csv?days=30"' in page
    assert '<a href="/adwatch/gruppen/1">GRUPPE-ADMINS</a>' in page
    group = client.get("/adwatch/gruppen/1").text
    assert "Mitglieder (3)" in group
    assert "indirekt über Gruppe-Unter (firma.test)" in group
    assert client.get("/adwatch/gruppen/99").status_code == 404
    log = client.get("/admin/audit").text
    assert "AD-Gruppenmitglieder ansehen" in log
    assert "GRUPPE-ADMINS@firma.test" in log
    assert "AD-Gruppen prüfen" in log


def test_read_only_sees_numbers_but_no_names(
    client: TestClient, settings: Settings, fake: FakeDirectory
) -> None:
    token = change_once(client, fake)
    client.post("/logout", data={"csrf_token": token})
    Repository(Database(settings.database_path)).create_user(
        "liest", OTHER, ROLE_VIEWER, apps=["adwatch"]
    )
    assert login(client, "liest", OTHER).status_code == 303
    page = client.get("/adwatch/").text
    assert '<span class="aw-plus">+1</span>' in page
    assert "1 hinzugekommen" in page
    assert "Wer dazukam oder wegfiel, sieht die Rolle „Benutzer“" in page
    for hidden in ("bernd", "Brandt", "Dietz", "dora", "anna", "Jetzt prüfen", "changes.csv"):
        assert hidden not in page
    assert "/adwatch/gruppen/1" not in page
    token = csrf_from(client.get("/account").text)
    assert client.get("/adwatch/gruppen/1").status_code == 403
    assert client.get("/adwatch/changes.csv").status_code == 403
    assert client.post("/adwatch/pruefen", data={"csrf_token": token}).status_code == 403


def test_export_and_period(client: TestClient, settings: Settings, fake: FakeDirectory) -> None:
    token = change_once(client, fake)
    answer = client.get("/adwatch/changes.csv", params={"days": "7"})
    assert answer.status_code == 200
    assert "ad-gruppen-aenderungen-7-tage.csv" in answer.headers["content-disposition"]
    lines = answer.content.decode("utf-8")[1:].strip().split("\r\n")
    assert lines[0] == "Zeitpunkt;Domäne;Gruppe;Änderung;Konto;Name;Geerbt über"
    assert len(lines) == 3
    assert any(
        line.endswith(";firma.test;GRUPPE-ADMINS;entfernt;bernd;Brandt, Bernd;") for line in lines
    )
    assert "AD-Gruppenänderungen exportieren" in client.get("/admin/audit").text
    assert 'aria-current="true">90 Tage</a>' in client.get("/adwatch/?days=90").text
    # Unsinn als Zeitraum: die Vorgabe.
    assert 'aria-current="true">30 Tage</a>' in client.get("/adwatch/?days=31").text
    client.post("/logout", data={"csrf_token": token})
    Repository(Database(settings.database_path)).create_user(
        "prueft", OTHER, ROLE_USER, apps=["adwatch"]
    )
    assert login(client, "prueft", OTHER).status_code == 303
    assert "Brandt, Bernd" in client.get("/adwatch/").text
    assert client.get("/adwatch/changes.csv").status_code == 200


def test_problems_are_said_at_the_group(client: TestClient, fake: FakeDirectory) -> None:
    token = checked(client)
    fake.fail = {"gruppe-admins"}
    answer = client.post("/adwatch/pruefen", data={"csrf_token": token}, follow_redirects=False)
    assert answer.headers["location"] == "/adwatch/?msg=started"
    assert "Die Prüfung läuft im Hintergrund." in client.get(answer.headers["location"]).text
    background_done(client, "adwatch")
    page = client.get("/adwatch/").text
    assert "1 nicht prüfbar." in page
    assert '<span class="pill late">nicht prüfbar</span>' in page
    assert "nicht erreichbar oder Anmeldung abgelehnt" in page
    assert "Letzte Prüfung gescheitert" in client.get("/adwatch/gruppen/1").text


def test_without_groups_or_without_ad(tmp_path: Path, fake: FakeDirectory) -> None:
    empty = create_app(load_settings(base_env(tmp_path)), start_scheduler=False, directory=fake)
    with TestClient(empty, base_url="https://portal.example.test") as client:
        login(client)
        page = client.get("/adwatch/").text
        assert "Noch keine Gruppe eingetragen." in page
        assert "Jetzt prüfen" not in page
        assert '<a class="tile" href="/adwatch/">' in client.get("/").text
    (tmp_path / "x").mkdir()
    no_ad = create_app(
        load_settings({**base_env(tmp_path / "x"), "ADWATCH_GROUPS": "firma.test\\G"}),
        start_scheduler=False,
    )
    with TestClient(no_ad, base_url="https://portal.example.test") as client:
        login(client)
        assert "Der AD-Zugang ist nicht eingerichtet" in client.get("/adwatch/").text
        token = csrf_from(client.get("/account").text)
        assert client.post("/adwatch/pruefen", data={"csrf_token": token}).status_code == 409


# --- Monitoring ---------------------------------------------------------------------------------


def test_metrics_carry_group_and_count_but_no_person() -> None:
    families = ad_group_families(
        [
            AdGroupWatch("firma.test", "Gruppe-Admins", 2, False),
            AdGroupWatch("firma.test", "Gruppe-Backup", 0, True),
        ]
    )
    text = "\n".join(family.render() for family in families)
    assert 'portal_ad_group_changes{domain="firma.test",group="Gruppe-Admins"} 2' in text
    assert 'portal_ad_group_check_failed{domain="firma.test",group="Gruppe-Backup"} 1' in text
    assert "anna" not in text


def test_rules_only_when_the_watcher_reports(settings: Settings) -> None:
    def groups(ad: bool) -> list[str]:
        inputs = RuleInputs(
            settings=settings.monitoring,
            base_url="https://portal.example.test",
            forecast_warn_days=30,
            systems=False,
            certificates=False,
            endpoints=False,
            ad_groups=ad,
        )
        return [group["name"] for group in rule_file(inputs)["groups"]]  # type: ignore[index]

    assert "portal-ad-gruppen" not in groups(False)
    assert "portal-ad-gruppen" in groups(True)
    inputs = RuleInputs(
        settings=settings.monitoring,
        base_url="https://portal.example.test",
        forecast_warn_days=30,
        systems=False,
        certificates=False,
        endpoints=False,
        ad_groups=True,
    )
    (found,) = [g for g in rule_file(inputs)["groups"] if g["name"] == "portal-ad-gruppen"]  # type: ignore[index]
    names = {rule["alert"]: rule for rule in found["rules"]}  # type: ignore[index]
    assert set(names) == {"AdGruppeGeaendert", "AdGruppeNichtPruefbar"}
    assert names["AdGruppeGeaendert"]["expr"] == "portal_ad_group_changes > 0"
    assert (
        names["AdGruppeGeaendert"]["annotations"]["url"] == "https://portal.example.test/adwatch/"
    )


def test_the_metrics_page_reports_changes_in_the_window(
    client: TestClient, fake: FakeDirectory, settings: Settings
) -> None:
    change_once(client, fake)
    from infraportal.web.api_pages import _ad_group_rows

    class Apps:
        adwatch = client.app.state.apps.adwatch if hasattr(client.app.state, "apps") else None

    repository = WatchRepository(Database(settings.database_path))

    class App:
        class state:  # noqa: N801
            pass

    App.state.repository = repository
    Apps.adwatch = App
    read = _ad_group_rows(settings, Apps)  # type: ignore[arg-type]
    assert read is not None
    rows = {row.group: row for row in read(utc_now())}
    assert (rows["GRUPPE-ADMINS"].changes, rows["GRUPPE-ADMINS"].failed) == (2, False)
    assert rows["GRUPPE-BACKUP"].changes == 0
    # Nach dem Fenster ist die Warnung vorbei.
    assert sum(row.changes for row in read(utc_now() + timedelta(hours=25))) == 0
    off = load_settings(
        {
            "DATABASE_PATH": str(settings.database_path),
            "ADWATCH_GROUPS": "firma.test\\Gruppe-Admins",
            "ADWATCH_ALERT": "false",
            "COOKIE_SECURE": "false",
        }
    )
    assert _ad_group_rows(off, Apps) is None  # type: ignore[arg-type]


def test_team_is_set_on_the_group_page_and_required(
    client: TestClient, settings: Settings, fake: FakeDirectory
) -> None:
    """Seit 3.45.0: Sachgebiet der Gruppe (Sachgebiet-Einschränkung)."""
    token = checked(client)
    overview = client.get("/adwatch/").text
    assert '<td data-label="Sachgebiet"><span class="muted">fehlt</span></td>' in overview
    page = client.get("/adwatch/gruppen/1").text
    assert 'action="/adwatch/gruppen/1/team"' in page
    assert " required" in page[page.index('id="field-team"') :].split(">", 1)[0]

    refused = client.post("/adwatch/gruppen/1/team", data={"csrf_token": token, "team": ""})
    assert refused.status_code == 400
    assert "Bitte das Sachgebiet angeben." in refused.text
    assert (
        client.post("/adwatch/gruppen/99/team", data={"csrf_token": token, "team": "x"}).status_code
        == 404
    )
    saved = client.post(
        "/adwatch/gruppen/1/team",
        data={"csrf_token": token, "team": " Plattform "},
        follow_redirects=False,
    )
    assert saved.headers["location"] == "/adwatch/gruppen/1?msg=team_saved"
    assert WatchRepository(Database(settings.database_path)).group(1).team == "Plattform"
    assert '<td data-label="Sachgebiet">Plattform</td>' in client.get("/adwatch/").text
    assert "AD-Gruppe: Sachgebiet setzen" in client.get("/admin/audit").text

    # Nur „Benutzer“ der Anwendung setzen es.
    Repository(Database(settings.database_path)).create_user(
        "leser", "Ein-Leser-Passwort-2026!", ROLE_VIEWER, apps=["adwatch"]
    )
    client.post("/logout", data={"csrf_token": token})
    login(client, "leser", "Ein-Leser-Passwort-2026!")
    reader = csrf_from(client.get("/account").text)
    assert (
        client.post("/adwatch/gruppen/1/team", data={"csrf_token": reader, "team": "X"}).status_code
        == 403
    )
