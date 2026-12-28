"""Seit 4.7.0: Stummschaltungen und Runbook-Vorgaben bei Einschränkung auf Sachgebiete.

Stummschaltungen liegen im Alertmanager; die Einschränkung über die Datenbankverbindung erreicht
sie nicht. Die Seiten „Wartung“ und „Quittiert“ prüfen deshalb selbst, was ein Eingeschränkter
sieht und ändert. Die Runbook-Vorgabe je Alarmart gilt für alle Sachgebiete und ist ihm gesperrt.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal import teamscope
from infraportal.config import load_settings
from infraportal.db import Database
from infraportal.monitoring.alertmanager import Alert, AlertmanagerClient, Silence
from infraportal.monitoring.maintenance_scope import concerns
from infraportal.monitoring.plans import PlanRepository
from infraportal.monitoring.runbooks import RunbookRepository
from infraportal.repository import ROLE_USER, Repository
from infraportal.systems.report_parse import parse_report
from infraportal.systems.repositories import SystemRepository
from infraportal.web import create_app

from ..conftest import base_env, csrf_from, login

OTHER = "Anderes-Passwort-123!"
STAMP = "2026-12-01T00:00:00Z"
OWN, FOREIGN = "web01.example.test", "db01.example.test"
ANY = ("server", ".+", True)
SERVERS = (OWN,)


def _allows(team: str) -> bool:
    return teamscope.TeamScope(("Team A",)).allows(team)


def _silence(key: str, *matchers: tuple[str, str, bool]) -> Silence:
    now = datetime.now(UTC)
    return Silence(
        key, matchers, now, now + timedelta(hours=2), "admin", f"Grund-{key}-Ende", "active"
    )


def _ack(key: str, server: str, team: str) -> Silence:
    """Wie „Quittieren“ sie anlegt: alle Labels des Alarms, auf Gleichheit."""
    return _silence(
        key,
        ("alertname", "ServerNichtErreichbar", False),
        ("sachgebiet", team, False),
        ("server", server, False),
        ("severity", "critical", False),
    )


def _all_silences() -> list[Silence]:
    return [
        _silence("eigen", ("server", OWN, False)),
        _silence("fremd", ("server", FOREIGN, False)),
        _silence("alle", ANY),
        _silence("teameigen", ANY, ("sachgebiet", "(?i:Team A)", True)),
        _silence("teamfremd", ANY, ("sachgebiet", "(?i:Netz)", True)),
        _ack("quitteigen", OWN, "Team A"),
        _ack("quittfremd", FOREIGN, "Netz"),
        _silence("ohnebezug", ("alertname", "ServerNichtErreichbar", False)),
        _silence("mehrere", ("server", "web01.*|db01.*", True)),
        _silence("gebieteigen", ("alertname", "X", False), ("sachgebiet", "team a", False)),
        _silence("gebietfremd", ("alertname", "X", False), ("sachgebiet", "Netz", False)),
    ]


VISIBLE = {"eigen", "alle", "teameigen", "teamfremd", "quitteigen", "gebieteigen"}
BROAD = {"alle", "teameigen", "teamfremd"}
HIDDEN = {"fremd", "quittfremd", "ohnebezug", "mehrere", "gebietfremd"}


# --- Regel -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("matchers", "expected"),
    [
        # (a) genau ein Server
        ([("server", OWN, False)], True),
        ([("server", OWN.upper(), False)], True),
        ([("server", FOREIGN, False)], False),
        ([("server", "", False)], False),
        # (b) Wartung für mehrere Server, auch die eines fremden Sachgebiets
        ([ANY], True),
        ([ANY, ("sachgebiet", "(?i:Team A)", True)], True),
        ([ANY, ("sachgebiet", "(?i:Netz)", True)], True),
        # (c) weitere Matcher: Server und Sachgebiet müssen beide passen
        ([("alertname", "X", False), ("server", OWN, False)], True),
        ([("alertname", "X", False), ("server", FOREIGN, False)], False),
        ([("alertname", "X", False), ("sachgebiet", "TEAM A", False)], True),
        ([("alertname", "X", False), ("sachgebiet", "Netz", False)], False),
        ([("alertname", "X", False), ("sachgebiet", "", False)], False),
        ([("server", OWN, False), ("sachgebiet", "Netz", False)], False),
        ([("server", FOREIGN, False), ("sachgebiet", "Team A", False)], False),
        ([ANY, ("sachgebiet", "(?i:Team A)", True), ("alertname", "X", False)], True),
        ([ANY, ("sachgebiet", "(?i:Netz)", True), ("alertname", "X", False)], False),
        # ohne erkennbaren Bezug
        ([("alertname", "X", False)], False),
        ([("server", "web01.*|db01.*", True)], False),
        ([ANY, ("alertname", "X", False)], False),
        ([("alertname", "X", False), ("sachgebiet", "Team A|Netz", True)], False),
        ([], False),
    ],
)
def test_rule_for_restricted_users(matchers: list, expected: bool) -> None:
    assert concerns(matchers, SERVERS, _allows) is expected


def test_rule_matches_the_list_of_this_file() -> None:
    found = {s.id for s in _all_silences() if concerns(s.matchers, SERVERS, _allows)}
    assert found == VISIBLE
    assert {s.id for s in _all_silences()} == VISIBLE | HIDDEN


# --- Seiten und Rechte -------------------------------------------------------------------------


def _system(database: Database, name: str, team: str) -> int:
    report = parse_report(
        {"name": name, "fqdn": name, "os": {"family": "windows", "name": "Test"}, "software": []}
    )
    system_id = SystemRepository(database).store_report(report).system_id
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


class Bundle:
    """Nachgebauter Alertmanager: was er liefert und was bei ihm ankam."""

    def __init__(self) -> None:
        self.silences: list[Silence] = _all_silences()
        self.alerts: list[Alert] = []
        self.listed = 0
        self.expired: list[str] = []
        self.comments: list[tuple[str, str]] = []

    def list_silences(self) -> list[Silence]:
        self.listed += 1
        return list(self.silences)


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
    bundle = Bundle()
    monkeypatch.setattr(AlertmanagerClient, "silences", lambda self: bundle.list_silences())
    monkeypatch.setattr(AlertmanagerClient, "alerts", lambda self: list(bundle.alerts))
    monkeypatch.setattr(
        AlertmanagerClient, "expire_silence", lambda self, key: bundle.expired.append(key)
    )
    monkeypatch.setattr(
        AlertmanagerClient,
        "update_comment",
        lambda self, key, comment: bundle.comments.append((key, comment)) or key,
    )
    with TestClient(create_app(settings, start_scheduler=False)) as client:
        database = Database(settings.database_path)
        _system(database, OWN, "Team A")
        _system(database, FOREIGN, "Netz")
        yield client, database, bundle


def _user(client: TestClient, database: Database, name: str, *, teams=None) -> str:
    repository = Repository(database)
    repository.create_user(name, OTHER, ROLE_USER, apps=["monitoring", "systems"])
    if teams is not None:
        repository.set_teams(name, teams, restricted=True)
    client.cookies.clear()
    assert login(client, name, OTHER).status_code == 303
    return csrf_from(client.get("/account").text)


def _post(client: TestClient, path: str, token: str, **data: str) -> int:
    return client.post(
        f"/monitoring{path}", data={"csrf_token": token, **data}, follow_redirects=False
    ).status_code


def test_restricted_user_sees_only_silences_that_concern_him(portal) -> None:
    client, database, _bundle = portal
    _user(client, database, "eingeschraenkt", teams=("Team A",))
    page = client.get("/monitoring/silences").text
    for key in VISIBLE:
        assert f"Grund-{key}-Ende" in page, key
    for key in HIDDEN:
        assert f"Grund-{key}-Ende" not in page, key
        assert f"/silences/{key}/" not in page, key
    assert FOREIGN not in page
    assert "Sachgebiet Netz" in page  # Wartung eines fremden Sachgebiets: sichtbar wie seit 4.6.0
    # Knöpfe nur für das, was er ändern darf.
    for key in VISIBLE - BROAD:
        assert f"/silences/{key}/expire" in page, key
        assert f"/silences/{key}/comment" in page, key
    for key in BROAD:
        assert f"/silences/{key}/" not in page, key


def test_restricted_user_changes_only_what_he_sees(portal) -> None:
    client, database, bundle = portal
    token = _user(client, database, "eingeschraenkt", teams=("Team A",))
    for key in (*sorted(HIDDEN), "gibtesnicht"):
        assert _post(client, f"/silences/{key}/expire", token) == 404, key
        assert _post(client, f"/silences/{key}/comment", token, comment="anders") == 404, key
        # Dieselbe Prüfung, wenn die Anfrage von der Seite „Quittiert“ kommt.
        assert _post(client, f"/silences/{key}/expire", token, back="acknowledged") == 404, key
        assert (
            _post(client, f"/silences/{key}/comment", token, comment="x", back="acknowledged")
            == 404
        ), key
    for key in sorted(BROAD):
        assert _post(client, f"/silences/{key}/expire", token) == 403, key
        assert _post(client, f"/silences/{key}/comment", token, comment="anders") == 403, key
    assert bundle.expired == []
    assert bundle.comments == []

    for key in ("eigen", "quitteigen", "gebieteigen"):
        assert _post(client, f"/silences/{key}/comment", token, comment=f"neu {key}") == 303, key
        assert _post(client, f"/silences/{key}/expire", token, back="acknowledged") == 303, key
    assert bundle.expired == ["eigen", "quitteigen", "gebieteigen"]
    assert bundle.comments == [
        ("eigen", "neu eigen"),
        ("quitteigen", "neu quitteigen"),
        ("gebieteigen", "neu gebieteigen"),
    ]
    with database.connect() as conn:
        targets = [
            r["target"]
            for r in conn.execute(
                "SELECT target FROM audit_log WHERE action = 'Stummschaltung aufheben'"
            )
        ]
    assert targets == ["eigen", "quitteigen", "gebieteigen"]


def test_acknowledged_page_hides_silences_without_reference(portal) -> None:
    client, database, bundle = portal
    bundle.alerts = [
        Alert(
            fingerprint="f1",
            labels={
                "alertname": "ServerNichtErreichbar",
                "server": OWN,
                "sachgebiet": "Team A",
                "severity": "critical",
            },
            annotations={"summary": "Server antwortet nicht"},
            starts_at=datetime.now(UTC) - timedelta(minutes=5),
            state="suppressed",
            silenced_by=("quitteigen", "ohnebezug", "alle"),
            inhibited_by=(),
        )
    ]
    _user(client, database, "eingeschraenkt", teams=("Team A",))
    page = client.get("/monitoring/acknowledged").text
    assert "Server antwortet nicht" in page
    assert "Grund-quitteigen-Ende" in page
    assert "/silences/quitteigen/expire" in page
    assert "/silences/quitteigen/comment" in page
    # Greift auch eine Stummschaltung ohne erkennbaren Bezug, steht sie nicht dabei.
    assert "Grund-ohnebezug-Ende" not in page
    assert "/silences/ohnebezug/" not in page
    # Die Wartung für alle Server steht dabei, ohne Knöpfe.
    assert "Grund-alle-Ende" in page
    assert "/silences/alle/" not in page

    # Wer nicht eingeschränkt ist, sieht dort alle drei mit Knöpfen.
    _user(client, database, "schreibt")
    page = client.get("/monitoring/acknowledged").text
    for key in ("quitteigen", "ohnebezug", "alle"):
        assert f"Grund-{key}-Ende" in page, key
        assert f"/silences/{key}/expire" in page, key


@pytest.mark.parametrize("admin", [False, True])
def test_unrestricted_users_see_and_change_everything(portal, admin: bool) -> None:
    client, database, bundle = portal
    if admin:
        assert login(client).status_code == 303
        token = csrf_from(client.get("/account").text)
    else:
        token = _user(client, database, "schreibt")
    page = client.get("/monitoring/silences").text
    for key in VISIBLE | HIDDEN:
        assert f"Grund-{key}-Ende" in page, key
        assert f"/silences/{key}/expire" in page, key
        assert f"/silences/{key}/comment" in page, key
    # Für sie fragt das Portal den Alertmanager vor dem Ändern nicht zusätzlich.
    bundle.listed = 0
    order = sorted(VISIBLE | HIDDEN)
    for key in order:
        assert _post(client, f"/silences/{key}/comment", token, comment="anders") == 303, key
    assert [key for key, _ in bundle.comments] == order
    assert bundle.listed == 0
    for key in order:
        assert _post(client, f"/silences/{key}/expire", token) == 303, key
    assert bundle.expired == order
    # Nach dem Aufheben liest nur der Abgleich der Wartung (``mirror_maintenance``), einmal je
    # Aufruf; ein Eingeschränkter braucht davor einen weiteren Abruf für die Prüfung.
    assert bundle.listed == len(order)


# --- Runbooks ----------------------------------------------------------------------------------


def _alert_type(page: str) -> str:
    found = re.search(r'<tr id="a-([A-Za-z0-9_]+)"', page)
    assert found is not None
    return found.group(1)


def test_runbook_default_is_closed_to_restricted_users(portal) -> None:
    client, database, _bundle = portal
    runbooks = RunbookRepository(database)

    token = _user(client, database, "schreibt")
    page = client.get("/monitoring/runbooks").text
    name = _alert_type(page)
    assert "/runbooks/default" in page
    assert (
        _post(
            client,
            "/runbooks/default",
            token,
            alertname=name,
            target="https://wiki.example.test/vorgabe",
        )
        == 303
    )
    assert runbooks.defaults()[name][0] == "https://wiki.example.test/vorgabe"

    token = _user(client, database, "eingeschraenkt", teams=("Team A",))
    page = client.get("/monitoring/runbooks").text
    # Die Vorgabe sieht er, das Formular dazu nicht.
    assert f'<tr id="a-{name}"' in page
    assert "https://wiki.example.test/vorgabe" in page
    assert "/runbooks/default" not in page
    assert "sie ändert, wer nicht auf Sachgebiete eingeschränkt ist" in page
    for target in ("#docs/13", ""):
        assert _post(client, "/runbooks/default", token, alertname=name, target=target) == 403
    assert _post(client, "/runbooks/default", token, alertname="GibtEsNicht", target="") == 403
    assert runbooks.defaults()[name] == ("https://wiki.example.test/vorgabe", "schreibt")

    # Je Server setzt und entfernt er weiter, aber nur für Server seiner Sachgebiete.
    assert "Abweichung eintragen" in page
    assert f'<option value="{OWN}"' in page
    assert FOREIGN not in page
    own = {"server": OWN, "alertname": name}
    assert (
        _post(client, "/runbooks/server", token, **own, target="https://wiki.example.test/a") == 303
    )
    with teamscope.unrestricted():
        assert [(r.server, r.target) for r in runbooks.servers()] == [
            (OWN, "https://wiki.example.test/a")
        ]
    foreign = client.post(
        "/monitoring/runbooks/server",
        data={
            "csrf_token": token,
            "server": FOREIGN,
            "alertname": name,
            "target": "https://wiki.example.test/b",
        },
    )
    assert foreign.status_code == 400
    assert _post(client, "/runbooks/server", token, **own, remove="1") == 303
    assert runbooks.servers() == []


def test_admin_sets_the_runbook_default(portal) -> None:
    client, database, _bundle = portal
    assert login(client).status_code == 303
    token = csrf_from(client.get("/account").text)
    page = client.get("/monitoring/runbooks").text
    name = _alert_type(page)
    assert "/runbooks/default" in page
    assert "sie ändert, wer nicht" not in page
    assert _post(client, "/runbooks/default", token, alertname=name, target="#docs/12") == 303
    assert RunbookRepository(database).defaults()[name][0] == "#docs/12"


# --- Seit 4.7.1 -----------------------------------------------------------------------------------


def test_unequal_matchers_are_read_from_the_alertmanager() -> None:
    """Bis 4.7.0 las das Portal ``isEqual`` nicht: ``server!="x"`` galt als ``server="x"``."""
    client = object.__new__(AlertmanagerClient)
    answer = [
        {
            "id": "ungleich",
            "matchers": [
                {"name": "server", "value": OWN, "isRegex": False, "isEqual": False},
                {"name": "alertname", "value": "Platte.*", "isRegex": True, "isEqual": False},
                {"name": "severity", "value": "warning", "isRegex": False},
            ],
            "status": {"state": "active"},
        },
        {
            "id": "gleich",
            "matchers": [{"name": "server", "value": OWN, "isRegex": False, "isEqual": True}],
            "status": {"state": "active"},
        },
    ]
    client._call = lambda method, path, body=None: answer  # type: ignore[method-assign]
    unequal, equal = client.silences()
    assert unequal.unequal == {"server", "alertname"}
    assert unequal.matcher_text == f"server!={OWN}, alertname!~Platte.*, severity=warning"
    assert unequal.scope is None  # keine Wartung dieses Servers: Sie gilt für alle anderen.
    assert unequal.label == unequal.matcher_text
    assert equal.unequal == frozenset()
    assert equal.scope is not None
    assert equal.scope.server == OWN


def test_restricted_user_sees_an_unequal_silence_but_cannot_change_it(portal) -> None:
    client, database, bundle = portal
    now = datetime.now(UTC)
    for key, server in (("nichteigen", OWN), ("nichtfremd", FOREIGN)):
        bundle.silences.append(
            Silence(
                key,
                (("server", server, False),),
                now,
                now + timedelta(hours=2),
                "admin",
                f"Grund-{key}-Ende",
                "active",
                frozenset({"server"}),
            )
        )
    token = _user(client, database, "eingeschraenkt", teams=("Team A",))
    page = client.get("/monitoring/silences").text
    for key in ("nichteigen", "nichtfremd"):
        # Sie betrifft alle Server außer dem genannten, also auch seine: sichtbar wie eine
        # Wartung für mehrere Server, aber nicht änderbar.
        assert f"Grund-{key}-Ende" in page, key
        assert f"/silences/{key}/" not in page, key
        assert _post(client, f"/silences/{key}/expire", token) == 403, key
        assert _post(client, f"/silences/{key}/comment", token, comment="anders") == 403, key
    assert f"server!={OWN}" in page
    assert bundle.expired == []
    token = _user(client, database, "frei")
    page = client.get("/monitoring/silences").text
    assert "/silences/nichteigen/expire" in page
    assert _post(client, "/silences/nichteigen/expire", token) == 303
    assert bundle.expired == ["nichteigen"]


def test_receivers_and_sync_need_an_unrestricted_user(portal) -> None:
    """Ziele und der Abgleich gelten für alle Sachgebiete (bis 4.7.0 genügte das Schreibrecht)."""
    client, database, _bundle = portal
    token = _user(client, database, "eingeschraenkt", teams=("Team A",))
    page = client.get("/monitoring/receivers")
    assert page.status_code == 200
    assert "/receivers/new" not in page.text
    assert client.get("/monitoring/receivers/new").status_code == 403
    assert client.get("/monitoring/receivers/1").status_code == 403
    for path in ("/receivers/new", "/receivers/1", "/receivers/1/delete", "/receivers/1/test"):
        assert _post(client, path, token) == 403, path
    assert _post(client, "/status/sync", token) == 403
    assert "/status/sync" not in client.get("/monitoring/status").text
    _user(client, database, "frei")
    assert "/receivers/new" in client.get("/monitoring/receivers").text
    assert client.get("/monitoring/receivers/new").status_code == 200


def test_restricted_user_cannot_touch_the_window_of_a_foreign_server(portal) -> None:
    """Wartungsfenster hängen über ``system_id`` am Server: Ein fremdes gibt es für ihn nicht."""
    client, database, _bundle = portal

    def form(token: str, server: str) -> dict[str, str]:
        return {
            "csrf_token": token,
            "server": server,
            "rhythm": "daily",
            "nth": "1",
            "weekday": "0",
            "offset_days": "0",
            "start_time": "22:00",
            "duration": "2:00",
            "valid_from": datetime.now(UTC).date().isoformat(),
            "valid_until": "",
            "comment": "Updates",
        }

    token = _user(client, database, "frei")
    for server in (OWN, FOREIGN):
        answer = client.post(
            "/monitoring/silences/plans", data=form(token, server), follow_redirects=False
        )
        assert answer.status_code == 303, answer.text
    plans = {p.server: p.id for p in PlanRepository(database).list()}
    assert set(plans) == {OWN, FOREIGN}
    token = _user(client, database, "eingeschraenkt", teams=("Team A",))
    page = client.get("/monitoring/silences").text
    assert f"/silences/plans/{plans[OWN]}/delete" in page
    assert f"/silences/plans/{plans[FOREIGN]}" not in page
    assert FOREIGN not in page
    assert (
        "Wartungsfenster bearbeiten"
        not in client.get(f"/monitoring/silences?plan={plans[FOREIGN]}").text
    )
    foreign = f"/monitoring/silences/plans/{plans[FOREIGN]}"
    assert client.post(foreign, data=form(token, FOREIGN)).status_code == 404
    assert _post(client, f"/silences/plans/{plans[FOREIGN]}/delete", token) == 404
    today = datetime.now(UTC).date().isoformat()
    assert (
        _post(client, f"/silences/plans/{plans[FOREIGN]}/skip", token, day=today, skip="1") == 404
    )
    # Ein neues Fenster für einen fremden Server: Der Name steht für ihn nicht in der Liste.
    answer = client.post("/monitoring/silences/plans", data=form(token, FOREIGN))
    assert answer.status_code == 400
    assert sorted(p.server for p in PlanRepository(database).list()) == sorted((OWN, FOREIGN))
    assert _post(client, f"/silences/plans/{plans[OWN]}/delete", token) == 303
    assert [p.server for p in PlanRepository(database).list()] == [FOREIGN]
