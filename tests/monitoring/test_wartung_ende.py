"""Nach einer Wartung: eine Nachricht je Ziel mit den Alarmen, die noch offen sind."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from infraportal.config import load_settings
from infraportal.db import Database
from infraportal.monitoring.alertmanager import Alert, AlertmanagerClient, BundleError, Silence
from infraportal.monitoring.hints import HintService
from infraportal.monitoring.maintenance_end import MAX_LATE, RETRY, MaintenanceEnd
from infraportal.monitoring.maintenance_scope import CHOICE_ALL, SCOPE_ALL, SCOPE_TEAM, Scope
from infraportal.monitoring.plans import PlanInput, PlanRepository, schedule, withdraw
from infraportal.monitoring.receivers import KIND_EMAIL, ReceiverInput, ReceiverStore
from infraportal.notifications.delivery import DeliveryError
from infraportal.notifications.store import UserReceiverStore
from infraportal.notifications.weekly import Digest
from infraportal.secretstore import SecretBox
from infraportal.systems.report_parse import parse_report
from infraportal.systems.repositories import SystemRepository

from ..conftest import base_env

BERLIN = ZoneInfo("Europe/Berlin")
SERVER = "web01.example.test"
START = datetime(2026, 12, 16, 21, 0, tzinfo=UTC)
END = START + timedelta(minutes=30)
BEFORE = START - timedelta(hours=2)


class Bundle:
    """Ein Alertmanager mit Uhr: Stummschaltungen mit Zustand, Alarme mit „verdeckt von“."""

    def __init__(self) -> None:
        self.now = BEFORE
        self.items: dict[str, Silence] = {}
        self.firing: list[Alert] = []
        self.down = False
        self.refuse = 0

    def _up(self) -> None:
        if self.down:
            raise BundleError("Alertmanager nicht erreichbar (URLError)")

    def _state(self, s: Silence) -> str:
        assert s.starts_at is not None
        assert s.ends_at is not None
        if s.ends_at <= self.now:
            return "expired"
        return "pending" if s.starts_at > self.now else "active"

    def silences(self) -> list[Silence]:
        self._up()
        return [replace(s, state=self._state(s)) for s in self.items.values()]

    def add(self, scope: Scope, start: datetime, end: datetime, comment: str = "Wartung: x") -> str:
        matchers, regex = scope.matchers()
        key = f"s{len(self.items) + 1}"
        found = tuple((k, v, k in regex) for k, v in sorted(matchers.items()))
        self.items[key] = Silence(key, found, start, end, "mmuster", comment, "")
        return key

    def create_silence(
        self, matchers, *, hours, created_by, comment, starts_at=None, regex=()
    ) -> str:
        self._up()
        begin = starts_at or self.now
        found = tuple((k, v, k in regex) for k, v in sorted(matchers.items()))
        key = f"s{len(self.items) + 1}"
        end = begin + timedelta(hours=hours)
        self.items[key] = Silence(key, found, begin, end, created_by, comment, "")
        return key

    def expire_silence(self, key: str) -> None:
        self._up()
        if self.refuse:
            raise BundleError("Alertmanager antwortet mit HTTP 500", status=self.refuse)
        found = self.items[key]
        if self._state(found) == "expired":
            raise BundleError("Alertmanager antwortet mit HTTP 500", status=500)
        pending = self._state(found) == "pending"
        begin = self.now if pending else found.starts_at
        self.items[key] = replace(found, starts_at=begin, ends_at=self.now)

    def silence_ended(self, key: str) -> bool:
        self._up()
        return key not in self.items or self._state(self.items[key]) == "expired"

    def update_end(self, key: str, ends_at: datetime) -> str:
        self._up()
        self.items[key] = replace(self.items[key], ends_at=ends_at)
        return key

    def alerts(self) -> list[Alert]:
        self._up()
        found = []
        for alert in self.firing:
            by = tuple(
                s.id
                for s in self.silences()
                if s.state == "active"
                and s.scope is not None
                and s.scope.covers(alert.labels["server"], alert.labels.get("sachgebiet", ""))
            )
            by += alert.silenced_by
            state = "suppressed" if by or alert.inhibited_by else "active"
            found.append(replace(alert, silenced_by=by, state=state))
        return found


def alert(name: str, began: datetime = BEFORE, severity: str = "warning", **more: object) -> Alert:
    labels = {"alertname": name, "severity": severity, "server": SERVER, "source": "portal"}
    labels.update(more.pop("labels", {}))  # type: ignore[arg-type]
    values: dict = {
        "fingerprint": f"{name}-{severity}-{labels['server']}-{labels.get('disk', '')}",
        "labels": labels,
        "annotations": {"summary": f"{name} an {labels['server']}", "url": "https://p.example/x"},
        "starts_at": began,
        "state": "active",
        "silenced_by": (),
        "inhibited_by": (),
        "receivers": ("ziel-1",),
    }
    values.update(more)
    return Alert(**values)


class World:
    def __init__(self, tmp_path: Path) -> None:
        self.settings = load_settings(
            {
                **base_env(tmp_path),
                "MONITORING_CONFIG_DIR": str(tmp_path / "monitoring"),
                "MONITORING_PROMETHEUS_URL": "http://127.0.0.1:1",
                "MONITORING_ALERTMANAGER_URL": "http://127.0.0.1:1",
                "MONITORING_SCRAPE_URL": "http://127.0.0.1:1/api/v1/monitoring/metrics",
            }
        )
        self.database = Database(self.settings.database_path)
        self.database.migrate()
        box = SecretBox(tmp_path / "portal.key")
        self.receivers = ReceiverStore(self.database, lambda: box)
        self.user_receivers = UserReceiverStore(self.database, lambda: box)
        for number in (1, 2):
            self.receivers.add(
                ReceiverInput(
                    f"Betrieb {number}", KIND_EMAIL, address=f"betrieb{number}@example.com"
                )
            )
        self.am = Bundle()
        self.sent: list[tuple[str, Digest]] = []
        self.broken: set[str] = set()
        self.restart()

    def restart(self) -> None:
        client: AlertmanagerClient = self.am  # type: ignore[assignment]
        hints = HintService(self.settings, client, self.receivers, self.user_receivers)

        def deliver(receiver, secrets, digest, day, owner) -> None:
            if receiver.name in self.broken:
                raise DeliveryError("nicht erreichbar")
            self.sent.append((receiver.name, digest))

        self.runner = MaintenanceEnd(
            self.database, self.settings, client, hints.targets, deliver=deliver
        )

    def at(self, moment: datetime) -> int:
        self.am.now = moment
        return self.runner.run(moment)


@pytest.fixture
def world(tmp_path: Path) -> World:
    world = World(tmp_path)
    world.at(BEFORE)  # Der erste Lauf setzt nur den Merker.
    return world


ONE = Scope("server", server=SERVER)


def test_window_ends_and_the_alert_is_still_there(world: World) -> None:
    """Fenster endet, Alarm besteht weiter: genau eine Nachricht, auch nach einem Neustart."""
    world.am.add(ONE, START, END)
    world.am.firing = [alert("DienstSteht"), alert("Fremd", labels={"server": "db01.example.test"})]
    assert world.at(START + timedelta(minutes=10)) == 0
    assert world.at(END) == 1
    name, digest = world.sent[0]
    assert name == "Betrieb 1"
    assert digest.title == f"Nach der Wartung noch offen: DienstSteht an {SERVER}"
    assert digest.kind == "portal.alert.maintenance_end"
    assert "16.12.2026 22:30" in digest.intro, "Ortszeit, 24 Stunden"
    assert SERVER in digest.intro
    assert "Fremd" not in digest.text()
    world.restart()
    for minute in (0, 1, 2, 90):
        assert world.at(END + timedelta(minutes=minute)) == 0
    assert len(world.sent) == 1


def test_nothing_open_means_no_message(world: World) -> None:
    world.am.add(ONE, START, END)
    assert world.at(END) == 0
    world.am.firing = [alert("DienstSteht")]
    assert world.at(END + timedelta(minutes=1)) == 0, "das Ende ist bearbeitet"


def test_what_the_alertmanager_reports_itself_is_only_counted(world: World) -> None:
    world.am.add(ONE, START, END)
    world.am.firing = [
        alert("DienstSteht"),
        alert("Neu", START + timedelta(minutes=5)),
        # Dieselbe Gruppe (Server, Alarmart, Stufe): Der Alertmanager meldet beide Laufwerke.
        alert("Laufwerk", labels={"disk": "C"}),
        alert("Laufwerk", START + timedelta(minutes=5), labels={"disk": "D"}),
    ]
    world.at(END)
    ((_, digest),) = world.sent
    assert [line.text for line in digest.sections[0].lines] == [f"DienstSteht an {SERVER}"]
    assert "3 weitere offene Alarme kommen als eigene Nachrichten" in digest.intro


def test_only_new_alerts_leave_everything_to_the_alertmanager(world: World) -> None:
    world.am.add(ONE, START, END)
    world.am.firing = [alert("Neu", START + timedelta(minutes=5))]
    assert world.at(END) == 0


def test_a_due_repetition_is_left_to_the_alertmanager(world: World) -> None:
    """Kritisch wiederholt sich nach 60 Minuten: Nach zwei Stunden Wartung ist das fällig."""
    end = START + timedelta(hours=2)
    world.am.add(ONE, START, end)
    world.am.firing = [alert("Kritisch", severity="critical"), alert("Warnung")]
    world.at(end)
    ((_, digest),) = world.sent
    assert digest.title.endswith(f"Warnung an {SERVER}")
    assert "Ein weiterer offener Alarm" in digest.intro


def test_short_window_names_critical_alerts_first(world: World) -> None:
    world.am.add(ONE, START, END)
    world.am.firing = [alert("Warnung"), alert("Kritisch", severity="critical")]
    world.at(END)
    ((_, digest),) = world.sent
    assert digest.title == "Nach der Wartung noch offen: 2 Alarme"
    assert [line.severity for line in digest.sections[0].lines] == ["critical", "warning"]


def test_alerts_still_hidden_are_left_out(world: World) -> None:
    """Quittiert, unterdrückt oder noch in einer anderen Wartung: gehört nicht hinein."""
    world.am.add(ONE, START, END)
    world.am.firing = [
        alert("Quittiert", silenced_by=("q1",)),
        alert("Unterdrueckt", inhibited_by=("x",)),
    ]
    assert world.at(END) == 0
    later = END + timedelta(minutes=20)
    world.am.add(ONE, END + timedelta(minutes=1), END + timedelta(minutes=5))
    world.am.add(Scope(SCOPE_ALL), START, later)
    world.am.firing = [alert("DienstSteht")]
    assert world.at(END + timedelta(minutes=5)) == 0
    assert world.at(later) == 1


def test_overlapping_maintenance_counts_as_one(world: World) -> None:
    """Der Alarm begann in der ersten von zwei überlappenden Wartungen: Er war nie gemeldet."""
    world.am.add(ONE, START, END)
    world.am.add(ONE, END - timedelta(minutes=5), END + timedelta(minutes=30))
    world.am.firing = [alert("Neu", START + timedelta(minutes=5))]
    assert world.at(END) == 0
    assert world.at(END + timedelta(minutes=30)) == 0


def test_windows_ending_together_give_one_message(world: World) -> None:
    world.am.add(ONE, START, END)
    world.am.add(Scope(SCOPE_TEAM, team="Betrieb"), START, END)
    world.am.firing = [
        alert("A", labels={"sachgebiet": "Betrieb"}),
        alert("B", labels={"server": "db01.example.test", "sachgebiet": "betrieb"}),
    ]
    assert world.at(END) == 1
    assert "2 Alarme" in world.sent[0][1].title


def test_each_target_sees_only_its_alerts(world: World) -> None:
    world.am.add(ONE, START, END)
    world.am.firing = [alert("A"), alert("B", receivers=("ziel-1", "ziel-2", "keiner"))]
    assert world.at(END) == 2
    texts = {name: digest.text() for name, digest in world.sent}
    assert "A an" in texts["Betrieb 1"]
    assert "A an" not in texts["Betrieb 2"]


def test_lifted_by_hand_counts_as_an_end_but_not_before_the_start(world: World) -> None:
    running = world.am.add(ONE, START, END)
    planned = world.am.add(ONE, END + timedelta(days=1), END + timedelta(days=2))
    world.am.firing = [alert("DienstSteht")]
    world.am.now = START - timedelta(minutes=5)
    world.am.expire_silence(planned)
    assert world.at(START - timedelta(minutes=4)) == 0
    world.am.now = START + timedelta(minutes=10)
    world.am.expire_silence(running)
    assert world.at(START + timedelta(minutes=11)) == 1


def test_unreachable_alertmanager_is_caught_up_but_not_hours_later(world: World) -> None:
    world.am.add(ONE, START, END)
    world.am.firing = [alert("DienstSteht")]
    world.am.down = True
    with pytest.raises(BundleError):
        world.at(END + timedelta(minutes=1))
    world.am.down = False
    assert world.at(END + timedelta(minutes=20)) == 1

    again = END + timedelta(hours=3)
    world.am.add(ONE, again, again + timedelta(minutes=30))
    world.am.down = True
    with pytest.raises(BundleError):
        world.at(again + timedelta(minutes=31))
    world.am.down = False
    assert world.at(again + timedelta(minutes=30) + MAX_LATE) == 0, "zu spät"


def test_a_failed_target_is_tried_again_without_bothering_the_others(world: World) -> None:
    world.am.add(ONE, START, END)
    world.am.firing = [alert("A", receivers=("ziel-1", "ziel-2"))]
    world.broken = {"Betrieb 2"}
    assert world.at(END) == 1
    assert world.at(END + timedelta(minutes=1)) == 0
    world.broken = set()
    world.at(END + RETRY)
    assert [name for name, _ in world.sent] == ["Betrieb 1", "Betrieb 2"]
    assert world.at(END + 2 * RETRY) == 0


# --- Wartungsfenster: Abgleich mit dem Alertmanager ----------------------------------------------


@pytest.fixture
def plan(tmp_path: Path) -> tuple[PlanRepository, Bundle, int]:
    database = Database(tmp_path / "plan.sqlite3")
    database.migrate()
    report = parse_report(
        {"name": SERVER, "fqdn": SERVER, "os": {"family": "windows", "name": "T"}, "software": []}
    )
    system_id = SystemRepository(database).store_report(report).system_id
    plans, am = PlanRepository(database), Bundle()
    plan_id = plans.add(system_id, _input(), created_by="mmuster")
    run(plans, am, START - timedelta(hours=9))
    return plans, am, plan_id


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


def run(plans: PlanRepository, am: Bundle, now: datetime) -> int:
    am.now = now
    return schedule(plans, am, BERLIN, now=now)  # type: ignore[arg-type]


def states(am: Bundle) -> list[str]:
    return [s.state for s in am.silences()]


def change(plans: PlanRepository, am: Bundle, plan_id: int, now: datetime, **values: object) -> int:
    """Wie die Seite: künftige aufheben, Plan ändern, abgleichen."""
    am.now = now
    withdraw(plans, am, plan_id, now=now)  # type: ignore[arg-type]
    plans.update(plan_id, _input(**values))
    return run(plans, am, now)


RUNNING = START + timedelta(minutes=30)


def test_unreachable_alertmanager_keeps_the_mapping_and_is_caught_up(plan) -> None:
    plans, am, plan_id = plan
    am.down = True
    plans.skip(plan_id, date(2026, 12, 18), skipped=True)
    assert withdraw(plans, am, plan_id, now=am.now, day=date(2026, 12, 18)) == 0
    assert len(plans.tracked(plan_id)) == 7, "nichts vergessen"
    am.down = False
    assert run(plans, am, am.now) == 0
    assert states(am).count("expired") == 1
    assert date(2026, 12, 18) not in {t.day for t in plans.tracked(plan_id)}


def test_refused_but_already_ended_is_forgotten_and_still_active_is_kept(plan) -> None:
    plans, am, plan_id = plan
    first, *_ = plans.tracked(plan_id)
    am.expire_silence(first.silence_id)  # jemand war schneller
    assert withdraw(plans, am, plan_id, now=am.now, day=first.day) == 1
    am.refuse = 500
    second, *_ = plans.tracked(plan_id)
    assert withdraw(plans, am, plan_id, now=am.now, day=second.day) == 0
    assert second in plans.tracked(plan_id)


def test_change_during_an_outage_replaces_the_old_times_later(plan) -> None:
    plans, am, plan_id = plan
    now = am.now
    am.down = True
    with pytest.raises(BundleError):
        change(plans, am, plan_id, now, start_time=time(23, 0))
    am.down = False
    assert run(plans, am, now) == 7
    live = [s for s in am.silences() if s.state != "expired"]
    assert len(live) == 7
    assert {s.starts_at.astimezone(BERLIN).hour for s in live if s.starts_at} == {23}


def test_deleted_during_an_outage_leaves_no_silence_behind(plan) -> None:
    plans, am, plan_id = plan
    foreign = am.add(ONE, START, END, "Wartung: von Hand")
    am.down = True
    withdraw(plans, am, plan_id, now=am.now)
    plans.delete(plan_id)
    am.down = False
    run(plans, am, am.now)
    assert [s.id for s in am.silences() if s.state == "pending"] == [foreign]


def test_changing_a_running_window_takes_effect_at_once(plan) -> None:
    plans, am, plan_id = plan
    change(plans, am, plan_id, RUNNING, minutes=180)
    running = [s for s in am.silences() if s.state == "active"]
    assert [(s.id, s.ends_at) for s in running] == [("s1", START + timedelta(hours=3))]
    change(plans, am, plan_id, RUNNING, minutes=60)
    assert am.items["s1"].ends_at == START + timedelta(hours=1)
    # Mit den neuen Zeiten schon vorbei: endet jetzt und kommt nicht wieder.
    change(plans, am, plan_id, RUNNING, minutes=15)
    assert "active" not in states(am)
    assert run(plans, am, RUNNING) == 0


def test_moving_a_running_window_ends_it_and_plans_it_again(plan) -> None:
    plans, am, plan_id = plan
    change(plans, am, plan_id, RUNNING, start_time=time(23, 30))
    assert "active" not in states(am)
    today = [t for t in plans.tracked(plan_id) if t.day == date(2026, 12, 16)]
    assert [t.starts_at for t in today] == [START + timedelta(minutes=90)]
    # Heute kein Termin mehr: Die laufende endet.
    change(plans, am, plan_id, START + timedelta(minutes=100), rhythm="weekly", weekdays=(4,))
    assert "active" not in states(am)


def test_lifted_by_hand_stays_lifted(plan) -> None:
    plans, am, plan_id = plan
    am.now = RUNNING
    am.expire_silence("s1")
    assert run(plans, am, RUNNING + timedelta(minutes=5)) == 1, "nur der Tag in einer Woche"
    change(plans, am, plan_id, RUNNING + timedelta(minutes=6), minutes=180)
    assert "active" not in states(am)


def test_all_servers_scope_survives_the_comparison(tmp_path: Path) -> None:
    database = Database(tmp_path / "alle.sqlite3")
    database.migrate()
    plans, am = PlanRepository(database), Bundle()
    plans.add(Scope(SCOPE_ALL), _input(), created_by="mmuster")
    assert run(plans, am, START - timedelta(hours=9)) == 7
    assert run(plans, am, START - timedelta(hours=9)) == 0
    assert {t.target for t in plans.tracked(1)} == {CHOICE_ALL}
