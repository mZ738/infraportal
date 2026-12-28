"""Seit 3.45.0: Benutzer auf Sachgebiete einschränken (teamscope.py, Temp-Views je Verbindung)."""

from __future__ import annotations

import re
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import pytest

from infraportal import teamscope
from infraportal.config import load_settings
from infraportal.db import Database
from infraportal.monitoring import metrics
from infraportal.monitoring.alertmanager import Alert, AlertmanagerClient
from infraportal.monitoring.metrics import EndpointVerdict
from infraportal.monitoring.pushchecks import PushCheckRepository, ReportedCheck
from infraportal.monitoring.receivers import KIND_EMAIL, ReceiverInput
from infraportal.monitoring.rules import MISMATCH_EXPR
from infraportal.notifications.routing import matches, subscription_matchers, team_matcher
from infraportal.notifications.store import (
    SubscriptionError,
    SubscriptionInput,
    SubscriptionStore,
    UserReceiverStore,
)
from infraportal.repository import ROLE_USER, Repository
from infraportal.secretstore import SecretBox
from infraportal.suggestions import SuggestionStore
from infraportal.teams import check_team

from ..conftest import base_env, csrf_from, login, make_client

NOW = datetime(2026, 12, 6, 8, 0, tzinfo=UTC)
OTHER = "Ein-anderes-Passwort-2026!"


def seed(database: Database) -> None:
    PushCheckRepository(database).store(
        "host",
        [
            ReportedCheck("Eigene Prüfung", "ok", team="Team A"),
            ReportedCheck("Fremde Prüfung", "ok", team="Netz"),
            ReportedCheck("Ohne Sachgebiet", "ok"),
        ],
        NOW,
    )
    with database.transaction() as conn:
        conn.execute(
            "INSERT INTO sap_systems (sid, description, team, created_at) VALUES"
            " ('P01', 'Eigenes', 'team a', '2026-12-01T00:00:00Z'),"
            " ('Q01', 'Fremdes', 'Netz', '2026-12-01T00:00:00Z')"
        )


@pytest.fixture
def portal(tmp_path: Path):
    settings = load_settings(base_env(tmp_path))
    with make_client(settings) as client:
        database = Database(settings.database_path)
        seed(database)
        repository = Repository(database)
        repository.create_user("nutzer", OTHER, ROLE_USER, must_change_password=False)
        yield client, settings, database, repository


def push_ids(settings) -> dict[str, int]:
    with closing(sqlite3.connect(settings.database_path)) as conn:
        return dict(conn.execute("SELECT name, id FROM push_checks").fetchall())


def as_restricted(client, repository: Repository, teams=("Team A",)) -> str:
    repository.set_teams("nutzer", teams, restricted=True)
    client.cookies.clear()
    assert login(client, "nutzer", OTHER).status_code == 303
    return csrf_from(client.get("/").text)


def test_admin_restricts_a_team_and_with_it_its_members(portal) -> None:
    """Seit Migration 134: zuordnen unter Benutzer, einschränken unter Sachgebiete."""
    client, settings, _database, repository = portal
    assert login(client).status_code == 303
    page = client.get("/admin/users").text
    answer = client.post(
        "/admin/users/teams",
        data={"csrf_token": csrf_from(page), "username": "nutzer", "team-1": "Team A"},
        follow_redirects=False,
    )
    assert answer.status_code == 303
    row = next(r for r in repository.user_rows() if r.username == "nutzer")
    assert (row.member_teams, row.teams) == (("Team A",), None)  # zugeordnet, noch offen
    page = client.get("/admin/teams").text
    # Die Seite nennt das Sachgebiet in der Schreibweise der Vorschlagsliste.
    index = re.search(r'name="team:(\d+)" value="(team a)"', page, re.IGNORECASE)
    assert index is not None
    shown = index.group(2)
    rows = dict(re.findall(r'name="(team:\d+)" value="([^"]*)"', page))
    answer = client.post(
        "/admin/teams",
        data={
            "csrf_token": csrf_from(page),
            **rows,
            f"restricted:{index.group(1)}": "1",
        },
        follow_redirects=False,
    )
    assert answer.status_code == 303
    row = next(r for r in repository.user_rows() if r.username == "nutzer")
    assert row.teams == ("Team A",)
    with closing(sqlite3.connect(settings.database_path)) as conn:
        audit = conn.execute(
            "SELECT action, target FROM audit_log WHERE action IN"
            " ('Sachgebiete des Benutzers setzen', 'Einschränkung des Sachgebiets ändern')"
            " ORDER BY id"
        ).fetchall()
    assert audit == [
        ("Sachgebiete des Benutzers setzen", "nutzer: Team A"),
        ("Einschränkung des Sachgebiets ändern", f"{shown}: eingeschränkt"),
    ]


def test_teams_without_restriction_also_for_admins(portal) -> None:
    """Seit 3.48.0: Sachgebiete sind Zugehörigkeit; sie allein schränkt nicht ein."""
    client, settings, _database, repository = portal
    assert login(client).status_code == 303
    token = csrf_from(client.get("/admin/users").text)
    for username in ("nutzer", "admin"):
        answer = client.post(
            "/admin/users/teams",
            data={"csrf_token": token, "username": username, "team-1": "Team A", "team-2": "Netz"},
            follow_redirects=False,
        )
        assert answer.status_code == 303, username
    rows = {r.username: r for r in repository.user_rows()}
    for username in ("nutzer", "admin"):
        assert rows[username].member_teams == ("Netz", "Team A")
        assert rows[username].teams is None  # nicht eingeschränkt
    with closing(sqlite3.connect(settings.database_path)) as conn:
        audit = conn.execute(
            "SELECT target FROM audit_log WHERE action = 'Sachgebiete des Benutzers setzen'"
            " ORDER BY id"
        ).fetchall()
    assert audit == [
        ("nutzer: Team A, Netz",),
        ("admin: Team A, Netz",),
    ]
    page = client.get("/admin/users").text
    assert "Gehört zu diesen Sachgebieten" in page
    assert "Administratoren sehen immer alles." in page
    # Ohne Einschränkung sieht der Benutzer weiter alles.
    client.cookies.clear()
    assert login(client, "nutzer", OTHER).status_code == 303
    overview = client.get("/monitoring/push").text
    assert "Eigene Prüfung" in overview
    assert "Fremde Prüfung" in overview
    # Alles abwählen: kein Sachgebiet, nicht eingeschränkt.
    client.cookies.clear()
    assert login(client).status_code == 303
    token = csrf_from(client.get("/admin/users").text)
    client.post("/admin/users/teams", data={"csrf_token": token, "username": "nutzer"})
    row = next(r for r in repository.user_rows() if r.username == "nutzer")
    assert (row.member_teams, row.teams) == ((), None)


def test_restricted_user_sees_only_own_entries(portal) -> None:
    client, settings, _database, repository = portal
    as_restricted(client, repository)
    ids = push_ids(settings)
    overview = client.get("/monitoring/push").text
    assert "Eigene Prüfung" in overview
    assert "Fremde Prüfung" not in overview
    assert "Ohne Sachgebiet" not in overview
    assert client.get(f"/monitoring/push/{ids['Eigene Prüfung']}").status_code == 200
    assert client.get(f"/monitoring/push/{ids['Fremde Prüfung']}").status_code == 404
    sap = client.get("/sap/").text
    assert 'href="/sap/systems/P01"' in sap  # Groß-/Kleinschreibung egal
    assert 'href="/sap/systems/Q01"' not in sap
    assert client.get("/sap/systems/Q01").status_code == 404


def test_restricted_user_cannot_touch_foreign_entries(portal) -> None:
    client, settings, _database, repository = portal
    token = as_restricted(client, repository)
    ids = push_ids(settings)
    foreign = client.post(
        f"/monitoring/push/{ids['Fremde Prüfung']}/delete",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert foreign.status_code == 404
    assert "Fremde Prüfung" in push_ids(settings)
    edit = {"csrf_token": token, "description": "x", "environment": "", "team": "Team A"}
    assert client.post("/sap/systems/Q01/edit", data=edit).status_code == 404


def test_restricted_user_can_only_set_own_team(portal) -> None:
    client, settings, _database, repository = portal
    token = as_restricted(client, repository)
    data = {"csrf_token": token, "description": "x", "environment": "", "team": "Netz"}
    answer = client.post("/sap/systems/P01/edit", data=data)
    assert answer.status_code == 400
    assert "Nur eigene Sachgebiete möglich (Team A)." in answer.text
    data["team"] = "Team A"
    assert (
        client.post("/sap/systems/P01/edit", data=data, follow_redirects=False).status_code == 303
    )
    with closing(sqlite3.connect(settings.database_path)) as conn:
        assert conn.execute("SELECT team FROM sap_systems WHERE sid = 'P01'").fetchone() == (
            "Team A",
        )


def test_admins_and_unrestricted_users_see_everything(portal) -> None:
    client, _settings, _database, repository = portal
    repository.set_teams("nutzer", None)
    assert login(client, "nutzer", OTHER).status_code == 303
    assert "Fremde Prüfung" in client.get("/monitoring/push").text
    client.cookies.clear()
    repository.set_teams("admin", ("Team A",), restricted=True)  # wirkt bei Admins nicht
    assert login(client).status_code == 303
    assert "Fremde Prüfung" in client.get("/monitoring/push").text


def test_scope_filters_reads_and_guards_writes(tmp_path: Path) -> None:
    database = Database(tmp_path / "portal.sqlite3")
    database.migrate()
    seed(database)
    token = teamscope.activate(("Team A",))
    try:
        with database.connect() as conn:
            names = {row["name"] for row in conn.execute("SELECT name FROM push_checks")}
        assert names == {"Eigene Prüfung"}
        with pytest.raises(teamscope.TeamDenied), database.transaction() as conn:
            conn.execute("UPDATE push_checks SET team = 'Team A' WHERE name = 'Fremde Prüfung'")
        with pytest.raises(teamscope.TeamDenied), database.transaction() as conn:
            conn.execute("UPDATE push_checks SET team = 'Netz' WHERE name = 'Eigene Prüfung'")
        with database.transaction() as conn:
            conn.execute("UPDATE push_checks SET team = 'TEAM A' WHERE name = 'Eigene Prüfung'")
        with teamscope.unrestricted(), database.connect() as conn:
            assert conn.execute("SELECT COUNT(*) FROM push_checks").fetchone()[0] == 3
    finally:
        teamscope.reset(token)
    with database.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM push_checks").fetchone()[0] == 3


def test_team_validation_and_suggestions(tmp_path: Path) -> None:
    database = Database(tmp_path / "portal.sqlite3")
    database.migrate()
    seed(database)
    store = SuggestionStore(database, ("monitoring", "sap"))
    assert {"Team A", "Netz"} <= {t.casefold().title() for t in store.for_forms()["team"]}
    token = teamscope.activate(("Team A",))
    try:
        assert check_team(" team a ") == "team a"
        with pytest.raises(ValueError, match="Nur eigene Sachgebiete"):
            check_team("Netz")
        with pytest.raises(ValueError, match="Nur eigene Sachgebiete"):
            check_team("", required=False)
        assert store.for_forms()["team"] == ["Team A"]
    finally:
        teamscope.reset(token)
    assert check_team("Netz") == "Netz"


def test_alerts_are_filtered_by_label(monkeypatch: pytest.MonkeyPatch) -> None:
    def alert(fingerprint: str, labels: dict[str, str]) -> dict:
        return {"fingerprint": fingerprint, "labels": labels, "status": {"state": "active"}}

    answer = [
        alert("a", {"alertname": "X", "sachgebiet": "Team A"}),
        alert("b", {"alertname": "X", "sachgebiet": "Netz"}),
        alert("c", {"alertname": "X"}),
    ]
    client = AlertmanagerClient("http://alertmanager.example.test:9093")
    monkeypatch.setattr(client, "_call", lambda *_args, **_kw: answer)
    assert [a.fingerprint for a in client.alerts()] == ["a", "b", "c"]
    token = teamscope.activate(("team a",))
    try:
        found: list[Alert] = client.alerts()
    finally:
        teamscope.reset(token)
    assert [a.fingerprint for a in found] == ["a"]


def test_rename_follows_into_user_teams(portal) -> None:
    _client, _settings, database, repository = portal
    repository.set_teams("nutzer", ("Team A", "Netz"), restricted=True)
    store = SuggestionStore(database, ("monitoring", "sap"))
    store.rename("team", "team a", "Betrieb", apply_to_records=True)
    row = next(r for r in repository.user_rows() if r.username == "nutzer")
    assert sorted(row.teams or ()) == ["Betrieb", "Netz"]


def test_rename_keeps_the_lead(portal) -> None:
    """Bis 4.3.0 verlor eine Leitung ihren Haken, wenn ihr Sachgebiet umbenannt wurde."""
    _client, _settings, database, repository = portal
    repository.set_teams("nutzer", ("Team A", "Netz"), restricted=False, leads=("Team A",))
    store = SuggestionStore(database, ("monitoring", "sap"))
    store.rename("team", "Team A", "Betrieb", apply_to_records=True)
    row = next(r for r in repository.user_rows() if r.username == "nutzer")
    assert row.lead_teams == ("Betrieb",)
    # Zusammengeführt mit einem Sachgebiet, das der Benutzer schon hat: Die Leitung bleibt.
    store.rename("team", "Betrieb", "Netz", apply_to_records=True)
    row = next(r for r in repository.user_rows() if r.username == "nutzer")
    assert (row.member_teams, row.lead_teams) == (("Netz",), ("Netz",))


# --- Schritt 3: Abonnements und Wochenübersicht ---------------------------------------------


def test_subscriptions_of_a_restricted_owner_carry_his_teams(portal, tmp_path: Path) -> None:
    _client, _settings, database, repository = portal
    user_id = user_id_of(database, "nutzer")
    box = SecretBox(tmp_path / "portal.key")
    own = UserReceiverStore(database, lambda: box).add_for(
        user_id, ReceiverInput("Postfach", KIND_EMAIL, address="n@example.test")
    )
    store = SubscriptionStore(database)
    store.add(SubscriptionInput("push"), created_by="nutzer", user_id=user_id, user_receiver_id=own)
    (free,) = store.for_user(user_id)
    assert free.owner_teams is None
    assert subscription_matchers(free) == [['source="portal"', 'bereich="push"']]

    repository.set_teams("nutzer", ("Netz", "Team A"), restricted=True)
    (sub,) = store.for_user(user_id)
    assert sub.owner_teams == ("Netz", "Team A")
    (matchers,) = subscription_matchers(sub)
    assert matchers[-1] == 'sachgebiet=~"(?i)(Netz|Team A)"'
    assert matches(sub, {"bereich": "push", "sachgebiet": "team a"})
    assert not matches(sub, {"bereich": "push", "sachgebiet": "Andere"})
    assert not matches(sub, {"bereich": "push"})  # ohne Sachgebiet nie
    assert matches(sub, {"bereich": "push", "sachgebiet": frozenset({"x", "Netz"})})


def test_team_matcher_escapes_and_never_matches_without_teams() -> None:
    assert team_matcher(("A.B",)) == r'sachgebiet=~"(?i)(A\\.B)"'
    assert team_matcher(()) == 'sachgebiet!~".*"'


def test_restricted_user_subscribes_only_to_own_teams(portal, tmp_path: Path) -> None:
    _client, _settings, database, _repository = portal
    user_id = user_id_of(database, "nutzer")
    own = UserReceiverStore(database, lambda: SecretBox(tmp_path / "portal.key")).add_for(
        user_id, ReceiverInput("Postfach", KIND_EMAIL, address="n@example.test")
    )
    store = SubscriptionStore(database)
    token = teamscope.activate(("Team A",))
    try:
        with pytest.raises(SubscriptionError, match="Nur eigene Sachgebiete"):
            store.add(
                SubscriptionInput("push", team="Netz"),
                created_by="nutzer",
                user_id=user_id,
                user_receiver_id=own,
            )
        store.add(
            SubscriptionInput("push", team="Team A"),
            created_by="nutzer",
            user_id=user_id,
            user_receiver_id=own,
        )
    finally:
        teamscope.reset(token)


def test_endpoint_team_series_and_mismatch_rule() -> None:
    verdicts = [
        EndpointVerdict("a:443", mismatch=True, result="other", team="Team A"),
        EndpointVerdict("b:443", mismatch=False, result="", team="Netz", judged=False),
        EndpointVerdict("c:443", mismatch=True, result="unknown"),
    ]
    mismatch = metrics.endpoint_family(verdicts).render()
    assert 'endpoint="b:443"' not in mismatch
    teams = metrics.endpoint_team_family(verdicts).render()
    assert 'portal_endpoint_team{endpoint="a:443",sachgebiet="Team A"} 1' in teams
    assert 'portal_endpoint_team{endpoint="b:443",sachgebiet="Netz"} 1' in teams
    assert 'endpoint="c:443"' not in teams
    assert "group_left(sachgebiet) portal_endpoint_team" in MISMATCH_EXPR
    assert "unless on(endpoint) portal_endpoint_team" in MISMATCH_EXPR


def test_ad_group_series_carry_the_team() -> None:
    rows = [
        metrics.AdGroupWatch("firma", "Gruppe-A", 1, False, 3, team="Team A"),
        metrics.AdGroupWatch("firma", "Gruppe-B", 0, False),
    ]
    text = "".join(f.render() for f in metrics.ad_group_families(rows))
    assert 'portal_ad_group_changes{domain="firma",group="Gruppe-A",sachgebiet="Team A"} 1' in text
    assert 'portal_ad_group_changes{domain="firma",group="Gruppe-B"} 0' in text


def user_id_of(database: Database, username: str) -> int:
    with database.connect() as conn:
        return conn.execute("SELECT id FROM users WHERE username = ?", (username,)).fetchone()[0]
