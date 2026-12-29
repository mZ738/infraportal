"""Automatisches Update: Dateien der Aufgabe, Termin, Aktionen, Meldung und Ergebnis."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from infraportal import __version__, autoupdate
from infraportal.autoupdate import (
    AutoUpdateSettings,
    Plan,
    StatusError,
    load_auto_update,
    next_due,
    notice_text,
    parse_days,
    parse_status,
    read_status,
    write_plan,
)
from infraportal.autoupdateplan import (
    STATE_KEY,
    AutoUpdate,
    GoneError,
    PlanError,
    State,
    load_state,
)
from infraportal.db import Database
from infraportal.env import ConfigError
from infraportal.host import PortalHost
from infraportal.repository import ROLE_ADMIN, ROLE_USER, Repository
from infraportal.runtime_settings import SettingsStore

from ..conftest import TEST_PASSWORD, base_env, csrf_from, load_settings_api, login

BERLIN = ZoneInfo("Europe/Berlin")
NOW = datetime(2026, 12, 29, 18, 30, tzinfo=UTC)
"""Dienstag, 19:30 Uhr in Berlin."""
SHA, OTHER = "a" * 64, "b" * 64
NEW = "99.1.0"
PATH = "/admin/settings/auto-update"


def package(state: str = "bereit", sha: str = SHA, version: str = NEW, **extra) -> dict:
    return {"version": version, "file": "p.zip", "sha256": sha, "state": state, "problem": ""} | (
        extra
    )


def last(identifier: str = "g1", result: str = "ok", **extra) -> dict:
    return {
        "id": identifier,
        "from": __version__,
        "to": NEW,
        "started_at": "2026-12-29T19:00:00Z",
        "finished_at": "2026-12-29T19:04:00.1234567Z",
        "result": result,
        "message": "Text",
    } | extra


def status(now: datetime = NOW, **extra) -> dict:
    return {
        "format": 1,
        "checked_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "directory": r"C:\Pakete",
        "directory_problem": "",
        "installed": __version__,
        "package": package(),
        "running": None,
        "last": None,
    } | extra


class Desk:
    """Austauschordner und Dienst einer Test-Datenbank."""

    def __init__(self, tmp_path: Path) -> None:
        self.folder = tmp_path / "auto-update"
        for name in ("status", "plan"):
            (self.folder / name).mkdir(parents=True)
        self.env = base_env(tmp_path) | {"AUTO_UPDATE_DIR": str(self.folder)}
        self.database = Database(Path(self.env["DATABASE_PATH"]))
        self.sent: list[tuple[int, object]] = []

    def service(self, **env: str) -> AutoUpdate:
        settings = load_settings_api(self.env | env)
        return AutoUpdate(settings, self.database, self._send)

    def _send(self, user_id: int, notice: object) -> bool:
        self.sent.append((user_id, notice))
        return True

    def report(self, now: datetime = NOW, **extra) -> None:
        text = json.dumps(status(now, **extra))
        (self.folder / "status" / "status.json").write_text(text, encoding="utf-8")

    def plan(self) -> dict:
        return json.loads((self.folder / "plan" / "plan.json").read_text(encoding="utf-8"))

    def audit(self) -> list[tuple[str, str, str]]:
        with self.database.connect() as conn:
            rows = conn.execute("SELECT action, target, outcome FROM audit_log ORDER BY id")
            return [
                (row["action"], row["target"], row["outcome"])
                for row in rows
                if row["action"].startswith("Automatisches Update")
            ]


@pytest.fixture
def desk(tmp_path: Path) -> Desk:
    found = Desk(tmp_path)
    found.database.migrate()
    return found


# --- status.json ----------------------------------------------------------------------------------


def test_status_is_read() -> None:
    found = parse_status(json.dumps(status(last=last())))
    assert found.package is not None
    assert (found.package.version, found.package.state) == (NEW, "bereit")
    assert found.last is not None
    assert found.last.finished_at is not None
    assert found.checked_at == NOW
    assert not found.stale(NOW + timedelta(minutes=30))
    assert found.stale(NOW + timedelta(minutes=31))


@pytest.mark.parametrize(
    "change",
    [
        {"format": 2},
        {"format": True},
        {"checked_at": None},
        {"checked_at": "gestern"},
        {"checked_at": "2026-12-29T19:00:00"},
        {"checked_at": "0001-01-01T00:00:00+14:00"},
        {"installed": 6},
        {"package": []},
        {"package": package(state="neu")},
        {"package": package(sha="")},
        {"package": package(sha="xyz")},
        {"package": package(version="6.1")},
        {"running": {"version": NEW}},
        {"last": last(result="toll")},
        {"last": last("")},
        {"directory": ["C:"]},
    ],
)
def test_unexpected_status_is_rejected(change: dict) -> None:
    with pytest.raises(StatusError):
        parse_status(json.dumps(status() | change))


def test_control_characters_do_not_reach_the_page() -> None:
    bad = "a" + chr(0) + chr(10) + chr(0x85) + "b"
    found = parse_status(json.dumps(status(directory_problem=bad)))
    assert found.directory_problem == "a b"


def test_an_incomplete_package_needs_no_version() -> None:
    raw = package("unvollstaendig", sha="", version="")
    found = parse_status(json.dumps(status(package=raw)))
    assert found.package is not None
    assert found.package.version == ""


def test_broken_files_are_a_state_not_a_crash(tmp_path: Path) -> None:
    with pytest.raises(StatusError, match="fehlt"):
        read_status(tmp_path)
    (tmp_path / "status").mkdir()
    target = tmp_path / "status" / "status.json"
    for data in (b"", b"{", b"\xff\xfe{", b"[" * 60000, b" " * (autoupdate.MAX_STATUS_BYTES + 1)):
        target.write_bytes(data)
        with pytest.raises(StatusError):
            read_status(tmp_path)
    target.unlink()
    target.mkdir()
    with pytest.raises(StatusError):
        read_status(tmp_path)


# --- Einstellungen und Termin ---------------------------------------------------------------------


def test_settings_have_defaults_and_limits() -> None:
    found = load_auto_update({})
    assert found == AutoUpdateSettings(None, True, "20:00", tuple(range(7)), 24)
    assert not found.available
    assert parse_days("So, montag") == (0, 6)
    for bad in (
        {"AUTO_UPDATE_TIME": "25:00"},
        {"AUTO_UPDATE_DAYS": "Mo,Feiertag"},
        {"AUTO_UPDATE_NOTICE_HOURS": "0"},
        {"AUTO_UPDATE_NOTICE_HOURS": "337"},
    ):
        with pytest.raises(ConfigError, match=next(iter(bad))):
            load_auto_update(bad)


def due(now: datetime, at: str = "20:00", days: str = "", notice: int = 24) -> datetime:
    own = AutoUpdateSettings(at=at, days=parse_days(days), notice_hours=notice)
    return next_due(own, BERLIN, now).astimezone(BERLIN)


def test_due_keeps_the_notice_and_the_weekdays() -> None:
    assert f"{due(NOW):%d.%m. %H:%M}" == "30.12. 20:00"
    assert f"{due(NOW + timedelta(hours=1)):%d.%m. %H:%M}" == "31.12. 20:00"
    assert f"{due(NOW, days='Mo'):%d.%m. %H:%M}" == "04.01. 20:00"
    # Nur dienstags und heute zu knapp: erst in einer Woche.
    assert f"{due(NOW, days='Di', notice=1):%d.%m. %H:%M}" == "05.01. 20:00"
    assert f"{due(NOW, notice=336):%d.%m. %H:%M}" == "12.01. 20:00"


def test_due_across_the_clock_change() -> None:
    # Beginn der Sommerzeit am 28.03.2027: 20:00 bleibt 20:00, 24 Stunden Vorlauf zählen echt.
    before = datetime(2027, 3, 27, 18, 30, tzinfo=UTC)
    # Von 19:30 Winterzeit bis 20:00 Sommerzeit sind es nur 23,5 Stunden: ein Tag später.
    assert due(before).isoformat() == "2027-03-29T20:00:00+02:00"
    assert due(before, notice=23).isoformat() == "2027-03-28T20:00:00+02:00"
    assert due(before, notice=12).isoformat() == "2027-03-28T20:00:00+02:00"
    # 02:30 gibt es an dem Tag nicht: 03:30.
    assert due(before, at="02:30", notice=1).isoformat() == "2027-03-28T03:30:00+02:00"
    # Ende der Sommerzeit am 31.10.2027: 02:30 gibt es zweimal, es gilt die erste.
    autumn = datetime(2027, 10, 30, 18, 0, tzinfo=UTC)
    assert due(autumn, at="02:30", notice=1).isoformat() == "2027-10-31T02:30:00+02:00"
    assert due(autumn, notice=12).isoformat() == "2027-10-31T20:00:00+01:00"


def test_notice_names_the_day() -> None:
    def text(when: datetime, version: str = "") -> str:
        return notice_text(when, BERLIN, NOW, version)

    assert text(due(NOW)) == (
        "Morgen um 20:00 Uhr wird das Portal automatisch aktualisiert und ist kurz nicht "
        "erreichbar."
    )
    assert text(NOW + timedelta(minutes=30)).startswith("Heute um 20:00 Uhr")
    assert text(due(NOW, days="Mo")).startswith("Am Montag, 04.01. um 20:00 Uhr wird")
    assert "auf Version 6.1.0 aktualisiert" in text(due(NOW), "6.1.0")
    assert text(NOW).startswith("In wenigen Minuten wird")


# --- plan.json ------------------------------------------------------------------------------------


def test_plan_matches_the_agreed_format(desk: Desk) -> None:
    write_plan(desk.folder, Plan(True, due(NOW), NEW, SHA))
    assert desk.plan() == {
        "format": 1,
        "enabled": True,
        "due_at": "2026-12-30T19:00:00Z",
        "version": NEW,
        "sha256": SHA,
        "retry": False,
    }
    assert [item.name for item in (desk.folder / "plan").iterdir()] == ["plan.json"]


def test_plan_is_replaced_only_when_it_changes(desk: Desk, monkeypatch) -> None:
    write_plan(desk.folder, Plan(True))
    monkeypatch.setattr(Path, "replace", lambda *_: pytest.fail("unnötig geschrieben"))
    write_plan(desk.folder, Plan(True))


def test_plan_waits_while_the_task_reads_the_file(desk: Desk, monkeypatch) -> None:
    monkeypatch.setattr(autoupdate.clock_time, "sleep", lambda _: None)
    tries = []
    original = Path.replace

    def busy(self: Path, target: Path) -> Path:
        tries.append(1)
        if len(tries) < 3:
            raise PermissionError
        return original(self, target)

    monkeypatch.setattr(Path, "replace", busy)
    write_plan(desk.folder, Plan(True))
    assert desk.plan()["enabled"] is True


# --- Planen ---------------------------------------------------------------------------------------


def test_ready_package_is_planned_once_and_the_date_stays(desk: Desk) -> None:
    desk.report()
    service = desk.service()
    assert "geplant" in service.run(NOW)
    first = desk.plan()
    assert (first["due_at"], first["sha256"]) == ("2026-12-30T19:00:00Z", SHA)
    later = NOW + timedelta(hours=20)
    desk.report(later)
    desk.service().run(later)
    assert desk.plan() == first
    assert [entry[0] for entry in desk.audit()] == ["Automatisches Update eingeplant"]


def test_new_package_or_settings_move_the_date(desk: Desk) -> None:
    desk.report()
    desk.service().run(NOW)
    later = NOW + timedelta(hours=20)
    desk.report(later, package=package(sha=OTHER, version="99.2.0"))
    desk.service().run(later)
    assert (desk.plan()["due_at"], desk.plan()["version"]) == ("2026-12-31T19:00:00Z", "99.2.0")
    desk.service(AUTO_UPDATE_TIME="21:15").run(later)
    assert desk.plan()["due_at"] == "2026-12-31T20:15:00Z"


def test_missed_date_is_planned_again(desk: Desk) -> None:
    desk.report()
    desk.service().run(NOW)
    inside = datetime(2026, 12, 30, 20, 59, tzinfo=UTC)
    desk.report(inside)
    desk.service().run(inside)
    assert desk.plan()["due_at"] == "2026-12-30T19:00:00Z"
    after = datetime(2026, 12, 30, 21, 1, tzinfo=UTC)
    desk.report(after)
    desk.service().run(after)
    assert desk.plan()["due_at"] == "2027-01-01T19:00:00Z"


@pytest.mark.parametrize(
    "found",
    [
        None,
        package("unvollstaendig", sha="", version=""),
        package("pruefsumme"),
        package("aelter"),
        package("fehlgeschlagen"),
        package(version=__version__),
        package(version="1.0.0"),
    ],
)
def test_other_packages_are_not_planned(desk: Desk, found: dict | None) -> None:
    desk.report(package=found)
    service = desk.service()
    service.run(NOW)
    assert desk.plan()["due_at"] is None
    assert service.notice(with_version=True, now=NOW) == ""


def test_switched_off_plans_nothing(desk: Desk) -> None:
    desk.report()
    desk.service().run(NOW)
    service = desk.service(AUTO_UPDATE_ENABLED="false")
    assert service.notice(with_version=False, now=NOW) == ""
    service.run(NOW)
    assert (desk.plan()["enabled"], desk.plan()["due_at"]) == (False, None)


def test_stale_or_missing_status_plans_nothing_new_but_keeps_the_date(desk: Desk) -> None:
    desk.report(NOW - timedelta(hours=1))
    service = desk.service()
    service.run(NOW)
    assert desk.plan()["due_at"] is None
    desk.report()
    service.run(NOW)
    (desk.folder / "status" / "status.json").write_text("{", encoding="utf-8")
    assert "Stand der Aufgabe" in service.run(NOW)
    assert desk.plan()["due_at"] == "2026-12-30T19:00:00Z"
    service.run(NOW + timedelta(days=2))
    assert desk.plan()["due_at"] is None


def test_running_update_leaves_the_plan_alone(desk: Desk) -> None:
    desk.report()
    desk.service().run(NOW)
    desk.report(package=None, running={"version": NEW, "started_at": "2026-12-29T18:29:00Z"})
    desk.service().run(NOW)
    assert desk.plan()["sha256"] == SHA


def test_missing_plan_folder_is_shown_and_nothing_is_announced(desk: Desk) -> None:
    desk.report()
    (desk.folder / "plan").rmdir()
    service = desk.service()
    with pytest.raises(PlanError):
        service.run(NOW)
    assert service.notice(with_version=False, now=NOW) == ""
    assert "nicht schreibbar" in service.view(NOW).problem
    (desk.folder / "plan").mkdir()
    service.run(NOW)
    assert service.view(NOW).problem == ""


@pytest.mark.parametrize("raw", [None, "", "[]", "{", '{"x": 1}', '{"due_at": "bald"}'])
def test_unreadable_state_counts_as_none(raw: str | None) -> None:
    assert load_state(raw) == State()


def test_naive_date_in_the_state_counts_as_none() -> None:
    assert load_state('{"due_at": "2026-12-30T19:00:00"}') == State()


# --- Aktionen -------------------------------------------------------------------------------------


@pytest.fixture
def current(desk: Desk) -> Desk:
    desk.report(datetime.now(UTC))
    desk.service().run()
    return desk


def test_pause_and_resume(current: Desk) -> None:
    service = current.service()
    service.pause(SHA)
    assert (current.plan()["enabled"], current.plan()["due_at"]) == (True, None)
    service.run()
    assert current.plan()["due_at"] is None
    assert service.view().paused
    # Ein neues Paket ist nicht ausgesetzt.
    current.report(datetime.now(UTC), package=package(sha=OTHER))
    service.run()
    assert current.plan()["sha256"] == OTHER
    current.report(datetime.now(UTC))
    service.run()
    service.resume(SHA)
    assert current.plan()["sha256"] == SHA
    assert not service.view().paused


def test_pause_works_without_a_status(current: Desk) -> None:
    (current.folder / "status" / "status.json").unlink()
    current.service().pause(SHA)
    assert current.plan()["due_at"] is None


def test_start_now_is_due_at_once_and_stays(current: Desk) -> None:
    service = current.service()
    service.start_now(SHA)
    planned = current.plan()["due_at"]
    assert datetime.fromisoformat(planned) <= datetime.now(UTC)
    service.run()
    assert current.plan()["due_at"] == planned
    assert service.notice(with_version=False).startswith("In wenigen Minuten")


def test_retry_allows_exactly_one_more_try(current: Desk) -> None:
    now = datetime.now(UTC)
    service = current.service()
    current.report(now, package=package("fehlgeschlagen"), last=last("g1", "zurueckgerollt"))
    service.run()
    assert (current.plan()["due_at"], current.plan()["retry"]) == (None, False)
    assert service.view().can_retry
    service.retry(SHA)
    assert current.plan()["retry"] is True
    assert current.plan()["due_at"] is not None
    current.report(now, package=package("fehlgeschlagen"), last=last("g2", "zurueckgerollt"))
    service.run()
    assert (current.plan()["due_at"], current.plan()["retry"]) == (None, False)


def test_action_needs_the_package_that_was_shown(current: Desk) -> None:
    service = current.service()
    before = current.plan()
    for action in (service.pause, service.resume, service.start_now, service.retry):
        for wrong in ("", OTHER):
            with pytest.raises(GoneError):
                action(wrong)
    current.report(datetime.now(UTC) - timedelta(hours=1))
    with pytest.raises(GoneError):
        service.start_now(SHA)
    assert current.plan() == before


# --- Ergebnis -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("result", "outcome"),
    [
        ("ok", "ok"),
        ("zurueckgerollt", "Fehler"),
        ("nicht_begonnen", "Fehler"),
        ("kaputt", "Fehler"),
    ],
)
def test_result_is_reported_once_to_active_admins(desk: Desk, result: str, outcome: str) -> None:
    people = Repository(desk.database)
    boss = people.create_user("chefin", TEST_PASSWORD, ROLE_ADMIN)
    people.create_user("gast", TEST_PASSWORD, ROLE_USER)
    desk.report(package=None, last=last(result=result))
    for _ in range(2):
        desk.service().run(NOW)
    entries = desk.audit()
    assert len(entries) == 1
    assert entries[0][1:] == (f"{__version__} → {NEW}: Text", outcome)
    assert [user for user, _ in desk.sent] == [boss.id]
    desk.report(package=None, last=last("g2", result))
    desk.service().run(NOW)
    assert len(desk.sent) == 2


# --- Oberfläche -----------------------------------------------------------------------------------


@pytest.fixture
def portal(desk: Desk) -> Iterator[TestClient]:
    desk.report(datetime.now(UTC))
    desk.service().run()
    with TestClient(PortalHost(desk.env, start_scheduler=False)) as client:
        yield client


def act(client: TestClient, action: str, sha: str = SHA, **extra: str):
    token = csrf_from(client.get("/admin/settings").text)
    data = {"csrf_token": token, "action": action, "sha256": sha} | extra
    return client.post(PATH, data=data, follow_redirects=False)


def test_notice_on_login_page_without_and_in_the_portal_with_version(
    desk: Desk, portal: TestClient
) -> None:
    page = portal.get("/login").text
    assert "wird das Portal automatisch aktualisiert" in page
    assert NEW not in page
    wrong = login(portal, password="falsch-falsch-falsch")
    assert "wird das Portal automatisch aktualisiert" in wrong.text
    Repository(desk.database).create_user("gast", TEST_PASSWORD, ROLE_USER)
    assert login(portal, "gast").status_code == 303
    for path in ("/", "/account", "/tasks/", "/certmanager/"):
        text = portal.get(path).text
        assert text.count('class="update-notice"') == 1, path
        assert f"automatisch auf Version {NEW} aktualisiert" in text, path


def test_admin_sees_the_card_and_uses_the_buttons(desk: Desk, portal: TestClient) -> None:
    login(portal)
    page = portal.get("/admin/settings").text
    assert 'id="automatisches-update"' in page
    assert 'id="AUTO_UPDATE_TIME"' in page
    assert "AUTO_UPDATE_TIME" in portal.get("/admin/search?q=Uhrzeit+des+Updates").text
    assert (
        act(portal, "pause")
        .headers["location"]
        .startswith("/admin/settings?msg=auto_update_paused")
    )
    page = portal.get("/admin/settings").text
    assert "Fortsetzen" in page
    assert 'class="update-notice"' not in page
    act(portal, "resume")
    assert desk.plan()["due_at"]
    assert "auto_update_confirm" in act(portal, "now").headers["location"]
    assert "auto_update_now" in act(portal, "now", confirm="1").headers["location"]
    assert "auto_update_gone" in act(portal, "pause", OTHER).headers["location"]
    assert act(portal, "loeschen").status_code == 404
    names = [entry[0] for entry in desk.audit()]
    assert names == [
        "Automatisches Update eingeplant",
        "Automatisches Update ausgesetzt",
        "Automatisches Update fortgesetzt",
        "Automatisches Update sofort gestartet",
        "Automatisches Update ausgesetzt",
    ]


def test_buttons_need_token_and_admin(desk: Desk, portal: TestClient) -> None:
    before = desk.plan()
    login(portal)
    data = {"action": "pause", "sha256": SHA}
    assert portal.post(PATH, data=data, follow_redirects=False).status_code == 403
    Repository(desk.database).create_user("gast", TEST_PASSWORD, ROLE_USER)
    portal.cookies.clear()
    login(portal, "gast")
    token = csrf_from(portal.get("/account").text)
    answer = portal.post(PATH, data=data | {"csrf_token": token}, follow_redirects=False)
    assert answer.status_code == 403
    assert desk.plan() == before


@pytest.mark.parametrize("content", ["{", None])
def test_page_survives_a_broken_status(desk: Desk, portal: TestClient, content: str | None) -> None:
    target = desk.folder / "status" / "status.json"
    target.unlink()
    if content is not None:
        target.write_text(content, encoding="utf-8")
    login(portal)
    page = portal.get("/admin/settings")
    assert page.status_code == 200
    assert "Kein Stand der Aufgabe" in page.text


def test_page_escapes_and_names_every_state(desk: Desk, portal: TestClient) -> None:
    login(portal)
    old = datetime.now(UTC) - timedelta(hours=1)
    for state in autoupdate.PACKAGE_STATES:
        for result in autoupdate.RESULTS:
            desk.report(
                old,
                package=package(state, problem="<b>x</b>"),
                last=last(result=result, message="<i>y</i>"),
            )
            page = portal.get("/admin/settings").text
            assert autoupdate.PACKAGE_STATES[state] in page
            assert autoupdate.RESULTS[result] in page
            assert "<b>x</b>" not in page
            assert "<i>y</i>" not in page
            assert "Die Aufgabe hat sich zuletzt" in page
            assert "Jetzt aktualisieren" not in page


def test_without_the_folder_there_is_nothing(tmp_path: Path) -> None:
    with TestClient(PortalHost(base_env(tmp_path), start_scheduler=False)) as client:
        assert "aktualisiert" not in client.get("/login").text
        login(client)
        page = client.get("/admin/settings").text
        assert "automatisches-update" not in page
        assert "AUTO_UPDATE_" not in page
        assert "AUTO_UPDATE_" not in client.get("/admin/search?q=Uhrzeit+des+Updates").text
        assert act(client, "pause").status_code == 404


def test_background_service_works_without_monitoring(desk: Desk) -> None:
    from infraportal.config import load_settings
    from infraportal.web.auto_update import background_service

    class NoApps:
        monitoring = None

    desk.report()
    service = background_service(load_settings(desk.env), desk.database, NoApps())  # type: ignore[arg-type]
    service.run(NOW)
    assert SettingsStore(desk.database).meta(STATE_KEY)
