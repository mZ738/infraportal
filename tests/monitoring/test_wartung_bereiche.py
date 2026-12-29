"""Seit 4.6.0: Wartung und Wartungsfenster für alle Server oder die Server eines Sachgebiets."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from infraportal.config import load_settings
from infraportal.db import _MIGRATIONS, Database, _split_statements
from infraportal.monitoring.alertmanager import AlertmanagerClient, Silence
from infraportal.monitoring.availability import (
    AvailabilityRepository,
    Window,
    day_bounds,
    maintenance_window,
)
from infraportal.monitoring.maintenance_scope import (
    CHOICE_ALL,
    SCOPE_ALL,
    SCOPE_SERVER,
    SCOPE_TEAM,
    Scope,
    distinct_teams,
    escape,
    from_matchers,
    resolve,
    wants_broad,
)
from infraportal.monitoring.plans import (
    MAX_PLANS_PER_SERVER,
    PlanInput,
    PlanLimitError,
    PlanRepository,
    schedule,
)
from infraportal.repository import ROLE_USER, Repository
from infraportal.suggestions import SuggestionStore
from infraportal.systems.report_parse import parse_report
from infraportal.systems.repositories import SystemRepository
from infraportal.web import create_app

from ..conftest import base_env, csrf_from, login

BERLIN = ZoneInfo("Europe/Berlin")
OTHER = "Anderes-Passwort-123!"
DAY = date(2026, 11, 24)
START, END = day_bounds(DAY, BERLIN)
STAMP = "2026-12-01T00:00:00Z"
ALL = Scope(SCOPE_ALL)
TEAM_A = Scope(SCOPE_TEAM, team="Team A")
ANY = ("server", ".+", True)


def _system(database: Database, name: str, team: str = "") -> int:
    report = parse_report(
        {"name": name, "fqdn": name, "os": {"family": "windows", "name": "Test"}, "software": []}
    )
    system_id = SystemRepository(database).store_report(report).system_id
    if team:
        with database.transaction() as conn:
            changed = conn.execute(
                "UPDATE servers SET team = ? WHERE system_id = ?", (team, system_id)
            ).rowcount
            if not changed:
                conn.execute(
                    "INSERT INTO servers (system_id, name, team, created_at, updated_at)"
                    " VALUES (?, ?, ?, ?, ?)",
                    (system_id, name, team, STAMP, STAMP),
                )
    return system_id


def _input(**changes: object) -> PlanInput:
    values: dict = {
        "rhythm": "daily",
        "start_time": time(22, 0),
        "minutes": 120,
        "valid_from": date(2026, 12, 1),
        "comment": "Updates",
    }
    values.update(changes)
    return PlanInput(**values)


def silence(matchers, key: str = "s1", start=START, end=END) -> Silence:
    return Silence(key, tuple(matchers), start, end, "admin", "Wartung", "active")


class FakeAlertmanager:
    def __init__(self) -> None:
        self.created: list[tuple[dict, tuple[str, ...]]] = []
        self.expired: list[str] = []

    def create_silence(
        self, matchers, *, hours, created_by, comment, starts_at=None, regex=()
    ) -> str:
        self.created.append((matchers, tuple(regex)))
        return f"s{len(self.created)}"

    def silences(self) -> list[Silence]:
        return []

    def expire_silence(self, silence_id: str) -> None:
        self.expired.append(silence_id)


@pytest.fixture
def database(tmp_path: Path) -> Database:
    database = Database(tmp_path / "portal.sqlite3")
    database.migrate()
    return database


# --- Geltungsbereich und Matcher ---------------------------------------------------------------


def test_matchers_of_each_scope_and_back() -> None:
    assert Scope(SCOPE_SERVER, server="web01.example.test").matchers() == (
        {"server": "web01.example.test"},
        (),
    )
    assert ALL.matchers() == ({"server": ".+"}, ("server",))
    matchers, regex = TEAM_A.matchers()
    assert matchers == {"server": ".+", "sachgebiet": "(?i:Team A)"}
    assert regex == ("server", "sachgebiet")
    for scope in (ALL, TEAM_A, Scope(SCOPE_SERVER, server="web01.example.test")):
        found, names = scope.matchers()
        assert from_matchers([(k, v, k in names) for k, v in found.items()]) == scope
    assert (ALL.title, TEAM_A.title) == ("alle Server", "Sachgebiet Team A")
    assert (ALL.broad, TEAM_A.broad, Scope(SCOPE_SERVER, server="a").broad) == (True, True, False)


def test_team_names_are_escaped_and_limited() -> None:
    odd = Scope(SCOPE_TEAM, team="Netz (Nord) + DMZ|a.b\\c")
    pattern = odd.matchers()[0]["sachgebiet"]
    assert pattern == "(?i:Netz \\(Nord\\) \\+ DMZ\\|a\\.b\\\\c)"
    assert from_matchers([ANY, ("sachgebiet", pattern, True)]) == odd
    assert escape("a.b") == "a\\.b"
    with pytest.raises(ValueError, match="Sachgebiet"):
        Scope(SCOPE_TEAM, team="x" * 201).matchers()
    with pytest.raises(ValueError, match="Sachgebiet"):
        Scope(SCOPE_TEAM).matchers()


@pytest.mark.parametrize(
    "matchers",
    [
        [("server", "a|b", True)],
        [("server", "", False)],
        [("alertname", "X", False)],
        [ANY, ("alertname", "X", False)],
        [ANY, ("sachgebiet", "Team A", False)],
        [ANY, ("sachgebiet", "(?i:Team A|Netz)", True)],
        [ANY, ("sachgebiet", "(?i:)", True)],
        [("server", "a", False), ("sachgebiet", "(?i:Team A)", True)],
        [ANY, ("sachgebiet", "(?i:Team A)", True), ("alertname", "X", False)],
    ],
)
def test_other_silences_are_no_maintenance(matchers: list) -> None:
    assert from_matchers(matchers) is None
    assert maintenance_window(silence(matchers)) is None


def test_choice_resolves_servers_first_and_only_known_teams() -> None:
    servers = {"web01.example.test": 1, "@all": 2}
    teams = distinct_teams(["Team A", "team a", "Netz", " "])
    assert teams == ["Netz", "Team A"]
    assert resolve("web01.example.test", servers, teams).kind == SCOPE_SERVER
    assert resolve("@all", servers, teams) == Scope(SCOPE_SERVER, server="@all")
    assert resolve(CHOICE_ALL, {"web01.example.test"}, teams) == ALL
    assert resolve("@team:TEAM A", servers, teams) == TEAM_A
    assert wants_broad("@team:Fremd", servers)
    assert not wants_broad("@all", servers)
    for bad in ("", "@team:Fremd", "@team:", "unbekannt.example.test"):
        with pytest.raises(ValueError, match="aus der Liste"):
            resolve(bad, servers, teams)


# --- Verfügbarkeit -----------------------------------------------------------------------------


def test_maintenance_window_knows_all_servers_and_teams() -> None:
    assert maintenance_window(silence([ANY])) == Window("", START, END, SCOPE_ALL)
    team = [ANY, ("sachgebiet", "(?i:Team A)", True)]
    assert maintenance_window(silence(team)) == Window("", START, END, SCOPE_TEAM, "Team A")


def test_minutes_of_broad_maintenance_do_not_count(database: Database) -> None:
    own = _system(database, "web01.example.test", "team a")
    foreign = _system(database, "db01.example.test", "Netz")
    without = _system(database, "alt01.example.test")
    repository = AvailabilityRepository(database)
    first = int(START.timestamp())
    # Zehn Minuten, alle nicht erreichbar.
    samples = {
        system_id: {first + 60 * n: False for n in range(10)}
        for system_id in (own, foreign, without)
    }
    repository.mirror(
        [
            silence(
                [ANY, ("sachgebiet", "(?i:Team A)", True)],
                "team",
                START,
                START + timedelta(minutes=4),
            ),
            silence([ANY], "alle", START + timedelta(minutes=8), START + timedelta(minutes=10)),
        ]
    )
    windows = repository.windows(START, END)
    assert [(w.scope, w.team) for w in windows] == [(SCOPE_TEAM, "Team A"), (SCOPE_ALL, "")]
    assert repository.store_day(DAY, samples, windows) == 3
    rows = {r.system_id: (r.samples, r.maintenance) for r in repository.month("2026-11")}
    # Sachgebiet Team A: 4 + 2 Minuten Wartung; die anderen nur die 2 Minuten „alle Server“.
    assert rows == {own: (4, 6), foreign: (8, 2), without: (8, 2)}

    assert repository.in_maintenance_now(START + timedelta(minutes=1)) == ["web01.example.test"]
    assert repository.in_maintenance_now(START + timedelta(minutes=9)) == [
        "alt01.example.test",
        "db01.example.test",
        "web01.example.test",
    ]
    assert repository.in_maintenance_now(START + timedelta(minutes=6)) == []
    # Ein Server, der später dazukommt, ist bei „alle Server“ dabei.
    _system(database, "neu01.example.test", "Netz")
    assert "neu01.example.test" in repository.in_maintenance_now(START + timedelta(minutes=9))


# --- Wartungsfenster ---------------------------------------------------------------------------


def test_schedule_uses_the_matchers_of_the_scope(database: Database) -> None:
    plans = PlanRepository(database)
    own = _system(database, "web01.example.test", "Team A")
    foreign = _system(database, "db01.example.test", "Netz")
    everything = plans.add(ALL, _input(comment="Alle"), created_by="mmuster")
    team_a = plans.add(TEAM_A, _input(comment="Team A"), created_by="mmuster")
    single = plans.add(foreign, _input(comment="Einzeln"), created_by="mmuster")
    assert [(p.id, p.target.title) for p in plans.list()] == [
        (everything, "alle Server"),
        (team_a, "Sachgebiet Team A"),
        (single, "db01.example.test"),
    ]
    assert plans.list(foreign)[0].id == single
    assert [p.id for p in plans.for_system(own, "team a")] == [everything, team_a]
    assert [p.id for p in plans.for_system(foreign, "Netz")] == [everything, single]
    assert [p.id for p in plans.for_system(own, "")] == [everything]

    am = FakeAlertmanager()
    now = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)
    assert schedule(plans, am, BERLIN, now=now) == 21  # type: ignore[arg-type]
    assert {(tuple(sorted(m.items())), r) for m, r in am.created} == {
        ((("server", ".+"),), ("server",)),
        ((("sachgebiet", "(?i:Team A)"), ("server", ".+")), ("server", "sachgebiet")),
        ((("server", "db01.example.test"),), ()),
    }
    assert {t.target for t in plans.tracked(team_a)} == {"@team:Team A"}


def test_limit_counts_per_scope(database: Database) -> None:
    plans = PlanRepository(database)
    for _ in range(MAX_PLANS_PER_SERVER):
        plans.add(TEAM_A, _input(), created_by="mmuster")
    with pytest.raises(PlanLimitError, match="je Sachgebiet"):
        plans.add(Scope(SCOPE_TEAM, team="TEAM A"), _input(), created_by="mmuster")
    plans.add(Scope(SCOPE_TEAM, team="Netz"), _input(), created_by="mmuster")
    plans.add(ALL, _input(), created_by="mmuster")
    assert (plans.count(TEAM_A), plans.count(ALL)) == (MAX_PLANS_PER_SERVER, 1)


def test_renaming_the_team_renames_the_plan_and_replaces_future_silences(
    database: Database,
) -> None:
    plans = PlanRepository(database)
    _system(database, "web01.example.test", "Team A")
    plan_id = plans.add(TEAM_A, _input(), created_by="mmuster")
    am = FakeAlertmanager()
    now = datetime(2026, 12, 16, 21, 30, tzinfo=UTC)  # der Termin vom 16. läuft schon
    assert schedule(plans, am, BERLIN, now=now) == 8  # type: ignore[arg-type]

    store = SuggestionStore(database, ["monitoring", "firewall"])
    assert store.rename("team", "Team A", "Betrieb", apply_to_records=True) >= 1
    plan = plans.get(plan_id)
    assert plan is not None
    assert plan.target == Scope(SCOPE_TEAM, team="Betrieb")
    # Die sieben künftigen gehen und entstehen neu; die laufende endet wie geplant.
    assert schedule(plans, am, BERLIN, now=now) == 7  # type: ignore[arg-type]
    assert am.expired == [f"s{n}" for n in range(2, 9)]
    assert [m["sachgebiet"] for m, _ in am.created[8:]] == ["(?i:Betrieb)"] * 7
    assert schedule(plans, am, BERLIN, now=now) == 0  # type: ignore[arg-type]


def test_migration_121_keeps_plans_and_their_days(tmp_path: Path) -> None:
    path = tmp_path / "portal.sqlite3"
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("PRAGMA foreign_keys = ON")
        for script in _MIGRATIONS[:120]:
            for statement in _split_statements(script):
                conn.execute(statement)
        conn.execute("PRAGMA user_version = 120")
        conn.execute(
            "INSERT INTO systems (name, first_report_at, last_report_at)"
            " VALUES ('web01.example.test', ?, ?)",
            (STAMP, STAMP),
        )
        conn.execute(
            "INSERT INTO maintenance_plans (id, system_id, rhythm, start_time, minutes,"
            " valid_from, comment, created_by, created_at, updated_at)"
            " VALUES (7, 1, 'daily', '22:00', 120, '2026-12-01', 'Updates', 'admin', ?, ?)",
            (STAMP, STAMP),
        )
        conn.execute("INSERT INTO maintenance_plan_skips (plan_id, day) VALUES (7, '2026-12-20')")
        conn.execute(
            "INSERT INTO maintenance_plan_silences (plan_id, day, silence_id, starts_at)"
            " VALUES (7, '2026-12-18', 'abc', ?)",
            (STAMP,),
        )
        conn.execute(
            "INSERT INTO maintenance (silence_id, server, starts_at, ends_at)"
            " VALUES ('abc', 'web01.example.test', ?, ?)",
            (STAMP, STAMP),
        )
    database = Database(path)
    database.migrate()
    plans = PlanRepository(database)
    plan = plans.get(7)
    assert plan is not None
    assert (plan.scope, plan.system_id, plan.server) == (SCOPE_SERVER, 1, "web01.example.test")
    assert plan.skips == frozenset({date(2026, 12, 20)})
    assert [(t.silence_id, t.target) for t in plans.tracked(7)] == [("abc", "")]
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("PRAGMA foreign_keys = ON")
        assert conn.execute("SELECT scope, scope_team FROM maintenance").fetchall() == [
            ("server", "")
        ]
        assert not conn.execute("PRAGMA foreign_key_check").fetchall()
        # Die Bedingungen der neuen Tabelle halten Bereich und Ziel zusammen.
        for scope, system_id, team in (("all", 1, ""), ("server", None, ""), ("team", None, "")):
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO maintenance_plans (system_id, scope, scope_team, rhythm,"
                    " start_time, minutes, valid_from, comment, created_by, created_at,"
                    " updated_at) VALUES (?, ?, ?, 'daily', '22:00', 120, '2026-12-01', 'x',"
                    " 'admin', ?, ?)",
                    (system_id, scope, team, STAMP, STAMP),
                )
        # Mit dem Server gehen weiter seine Pläne samt Tagen.
        conn.execute("DELETE FROM systems WHERE id = 1")
        assert conn.execute("SELECT COUNT(*) FROM maintenance_plan_skips").fetchone()[0] == 0


# --- Seite und Rechte --------------------------------------------------------------------------


@pytest.fixture
def portal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    env = {
        **base_env(tmp_path),
        "MONITORING_CONFIG_DIR": str(tmp_path / "monitoring"),
        "MONITORING_PROMETHEUS_URL": "http://127.0.0.1:1",
        "MONITORING_ALERTMANAGER_URL": "http://127.0.0.1:1",
        "MONITORING_SCRAPE_URL": "http://127.0.0.1:1/api/v1/monitoring/metrics",
    }
    settings = load_settings(env)
    am = FakeAlertmanager()
    state: dict[str, list[Silence]] = {"silences": []}
    monkeypatch.setattr(AlertmanagerClient, "silences", lambda self: state["silences"])
    monkeypatch.setattr(
        AlertmanagerClient,
        "create_silence",
        lambda self, matchers, **kw: am.create_silence(matchers, **kw),
    )
    monkeypatch.setattr(
        AlertmanagerClient, "expire_silence", lambda self, silence_id: am.expire_silence(silence_id)
    )
    monkeypatch.setattr(
        AlertmanagerClient, "update_comment", lambda self, silence_id, comment: silence_id
    )
    with TestClient(create_app(settings, start_scheduler=False)) as client:
        database = Database(settings.database_path)
        own = _system(database, "web01.example.test", "Team A")
        _system(database, "db01.example.test", "Netz")
        yield client, database, am, state, own


def _user(client: TestClient, database: Database, name: str, *, teams=None) -> str:
    repository = Repository(database)
    repository.create_user(name, OTHER, ROLE_USER, apps=["monitoring", "systems"])
    if teams is not None:
        repository.set_teams(name, teams, restricted=True)
    client.cookies.clear()
    assert login(client, name, OTHER).status_code == 303
    return csrf_from(client.get("/account").text)


def _plan_form(token: str, server: str, **changes: str) -> dict:
    return {
        "csrf_token": token,
        "server": server,
        "rhythm": "daily",
        "nth": "1",
        "weekday": "0",
        "offset_days": "0",
        "start_time": "22:00",
        "duration": "2:00",
        "valid_from": date.today().isoformat(),
        "valid_until": "",
        "comment": "Updates",
        **changes,
    }


def _audit(database: Database) -> list[tuple[str, str]]:
    with database.connect() as conn:
        return [
            (r["action"], r["target"])
            for r in conn.execute("SELECT action, target FROM audit_log ORDER BY id")
        ]


def test_unrestricted_user_plans_for_all_servers_and_a_team(portal) -> None:
    client, database, am, _state, own = portal
    token = _user(client, database, "schreibt")
    page = client.get("/monitoring/silences").text
    assert page.count('<option value="@all">Alle Server</option>') == 2
    assert page.count('<option value="@team:Team A">Sachgebiet Team A</option>') == 2
    assert '<option value="@team:Netz">Sachgebiet Netz</option>' in page

    answer = client.post(
        "/monitoring/silences/plans", data=_plan_form(token, "@all"), follow_redirects=False
    )
    assert answer.status_code == 303, answer.text
    answer = client.post(
        "/monitoring/silences/plans",
        data=_plan_form(token, "@team:team a", comment="Patchen"),
        follow_redirects=False,
    )
    assert answer.status_code == 303, answer.text
    unknown = client.post("/monitoring/silences/plans", data=_plan_form(token, "@team:Fremd"))
    assert unknown.status_code == 400
    assert "Bitte einen Server aus der Liste wählen." in unknown.text
    plans = PlanRepository(database).list()
    assert [p.target for p in plans] == [ALL, TEAM_A]
    assert ({"server": ".+"}, ("server",)) in am.created
    assert (
        {"server": ".+", "sachgebiet": "(?i:Team A)"},
        ("server", "sachgebiet"),
    ) in am.created

    page = client.get("/monitoring/silences").text
    assert "<strong>alle Server</strong>" in page
    assert "<strong>Sachgebiet Team A</strong>" in page
    edit = client.get(f"/monitoring/silences?plan={plans[1].id}").text
    assert "Wartungsfenster bearbeiten" in edit
    assert '<input type="hidden" name="server" value="@team:Team A">' in edit
    answer = client.post(
        f"/monitoring/silences/plans/{plans[1].id}",
        data=_plan_form(token, "@all", duration="1:00"),
        follow_redirects=False,
    )
    assert answer.status_code == 303
    changed = PlanRepository(database).get(plans[1].id)
    assert changed is not None
    assert (changed.target, changed.minutes) == (TEAM_A, 60)

    # Auf der Seite des Servers stehen beide; beim Server des anderen Sachgebiets nur „alle“.
    detail = client.get(f"/systems/systems/{own}").text
    assert '<span class="pill">alle Server</span>' in detail
    assert '<span class="pill">Sachgebiet Team A</span>' in detail
    other = SystemRepository(database).list_systems()
    foreign = next(s.id for s in other if s.name == "db01.example.test")
    detail = client.get(f"/systems/systems/{foreign}").text
    assert '<span class="pill">alle Server</span>' in detail
    assert "Sachgebiet Team A" not in detail

    # Einmalige Wartung.
    created = len(am.created)
    for server in ("@all", "@team:Netz"):
        answer = client.post(
            "/monitoring/silences/maintenance",
            data={
                "csrf_token": token,
                "server": server,
                "start": "",
                "hours": "2",
                "comment": "Umzug",
            },
            follow_redirects=False,
        )
        assert answer.status_code == 303, answer.text
    assert am.created[created:] == [
        ({"server": ".+"}, ("server",)),
        ({"server": ".+", "sachgebiet": "(?i:Netz)"}, ("server", "sachgebiet")),
    ]
    audit = _audit(database)
    for entry in (
        ("Wartungsfenster anlegen", "alle Server: Täglich, 22:00, 2 h"),
        ("Wartungsfenster anlegen", "Sachgebiet Team A: Täglich, 22:00, 2 h"),
        ("Wartungsfenster ändern", "Sachgebiet Team A: Täglich, 22:00, 1 h"),
        ("Wartung einplanen", "alle Server (2 h)"),
        ("Wartung einplanen", "Sachgebiet Netz (2 h)"),
    ):
        assert entry in audit, entry


def test_admin_may_plan_for_all_servers(portal) -> None:
    client, database, _am, _state, _own = portal
    assert login(client).status_code == 303
    token = csrf_from(client.get("/account").text)
    answer = client.post(
        "/monitoring/silences/plans", data=_plan_form(token, "@all"), follow_redirects=False
    )
    assert answer.status_code == 303, answer.text
    assert [p.target for p in PlanRepository(database).list()] == [ALL]


def test_restricted_user_sees_broad_windows_but_cannot_touch_them(portal) -> None:
    client, database, am, state, _own = portal
    plans = PlanRepository(database)
    everything = plans.add(ALL, _input(comment="Alle zusammen"), created_by="admin")
    team_a = plans.add(TEAM_A, _input(comment="Eigenes Sachgebiet"), created_by="admin")
    state["silences"] = [
        silence([ANY], "alle", end=datetime.now(UTC) + timedelta(hours=2)),
        silence(
            [ANY, ("sachgebiet", "(?i:Team A)", True)],
            "team",
            end=datetime.now(UTC) + timedelta(hours=2),
        ),
        silence(
            [("server", "web01.example.test", False)],
            "einzeln",
            end=datetime.now(UTC) + timedelta(hours=2),
        ),
    ]
    token = _user(client, database, "eingeschraenkt", teams=("Team A",))

    page = client.get("/monitoring/silences").text
    # Sie stehen in der Liste, auch das eigene Sachgebiet, aber ohne Auswahl und ohne Knöpfe.
    assert "<strong>alle Server</strong>" in page
    assert "Alle zusammen" in page
    assert "Eigenes Sachgebiet" in page
    assert "@all" not in page
    assert "@team:" not in page
    assert "Wartungsfenster anlegen" in page
    assert '<option value="web01.example.test">' in page
    assert "db01.example.test" not in page
    for plan_id in (everything, team_a):
        assert f"/silences/plans/{plan_id}/delete" not in page
        assert f"/silences/plans/{plan_id}/skip" not in page
        assert f"silences?plan={plan_id}#" not in page
    assert "/silences/alle/expire" not in page
    assert "/silences/team/expire" not in page
    assert "/silences/einzeln/expire" in page
    # Die Adresse zum Bearbeiten öffnet das Formular nicht.
    assert (
        "Wartungsfenster bearbeiten"
        not in client.get(f"/monitoring/silences?plan={everything}").text
    )

    day = date.today().isoformat()
    denied = [
        ("/monitoring/silences/plans", _plan_form(token, "@all")),
        ("/monitoring/silences/plans", _plan_form(token, "@team:Team A")),
        ("/monitoring/silences/plans", _plan_form(token, "@team:Netz")),
        (f"/monitoring/silences/plans/{everything}", _plan_form(token, "@all")),
        (f"/monitoring/silences/plans/{team_a}", _plan_form(token, "web01.example.test")),
        (f"/monitoring/silences/plans/{everything}/delete", {"csrf_token": token}),
        (f"/monitoring/silences/plans/{team_a}/delete", {"csrf_token": token}),
        (
            f"/monitoring/silences/plans/{team_a}/skip",
            {"csrf_token": token, "day": day, "skip": "1"},
        ),
        (
            "/monitoring/silences/maintenance",
            {"csrf_token": token, "server": "@all", "start": "", "hours": "2", "comment": "x"},
        ),
        (
            "/monitoring/silences/maintenance",
            {
                "csrf_token": token,
                "server": "@team:Team A",
                "start": "",
                "hours": "2",
                "comment": "x",
            },
        ),
        ("/monitoring/silences/alle/expire", {"csrf_token": token}),
        ("/monitoring/silences/team/expire", {"csrf_token": token}),
        ("/monitoring/silences/alle/comment", {"csrf_token": token, "comment": "anders"}),
    ]
    for path, data in denied:
        answer = client.post(path, data=data, follow_redirects=False)
        assert answer.status_code == 403, (path, data.get("server"))
    assert am.created == []
    assert am.expired == []
    assert [p.id for p in plans.list()] == [everything, team_a]
    unchanged = plans.get(team_a)
    assert unchanged is not None
    assert unchanged.skips == frozenset()

    # Für den eigenen Server bleibt alles wie bisher.
    answer = client.post(
        "/monitoring/silences/plans",
        data=_plan_form(token, "web01.example.test"),
        follow_redirects=False,
    )
    assert answer.status_code == 303, answer.text
    answer = client.post(
        "/monitoring/silences/einzeln/expire", data={"csrf_token": token}, follow_redirects=False
    )
    assert answer.status_code == 303
    assert am.expired == ["einzeln"]
    foreign = client.post("/monitoring/silences/plans", data=_plan_form(token, "db01.example.test"))
    assert foreign.status_code == 400
