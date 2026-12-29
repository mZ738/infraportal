"""Fällige Firewall-Regeln als Aufgabe: eine je Server, erledigt sich nach dem Bestätigen."""

from __future__ import annotations

from datetime import UTC, datetime, time, timedelta
from pathlib import Path

import pytest

from infraportal.db import to_db_timestamp, utc_now
from infraportal.expirytasks import KIND_RULES, ExpiryRule, ExpiryTaskSettings
from infraportal.firewall.repository import Repository
from infraportal.firewall.reviews import ReviewStore, RuleReviews
from infraportal.firewall.validation import RuleInput, ServerInput
from infraportal.tasks.expiry import ExpiryTasks
from infraportal.tasks.models import STATUS_DONE, STATUS_OPEN, Task

from ..conftest import TEST_PASSWORD
from .helpers import World
from .test_ablauf_aufgaben import _all, _only, _world


@pytest.fixture
def world(tmp_path: Path) -> World:
    return _world(tmp_path)


class Setup:
    def __init__(self, world: World) -> None:
        self.world = world
        self.repository = Repository(world.database)
        self.store = ReviewStore(world.database, 12, world.settings.display_timezone)
        user = world.users.authenticate("admin", TEST_PASSWORD)
        assert user is not None
        self.user = user

    def server(self, name: str = "db01", ip: str = "10.0.10.6") -> int:
        data = ServerInput(name=name, ip_address=ip, network="10.0.10.0/24", team="Betrieb")
        return self.repository.create_server(data.validated(), self.user)

    def rule(self, server: int, ports: str, age: int = 400, ip: str = "10.0.10.6") -> int:
        data = RuleInput(server_role="destination", peer="10.0.20.0/24", ports=ports)
        rule_id = self.repository.add_rule(server, data.validated(ip), self.user)
        stamp = to_db_timestamp(utc_now() - timedelta(days=age))
        with self.world.database.transaction() as conn:
            conn.execute("UPDATE firewall_rules SET created_at = ? WHERE id = ?", (stamp, rule_id))
        return rule_id

    def confirm(self, server: int, *rules: int) -> None:
        stamps = {r.id: r.stamp for r in self.repository.list_rules(server) if r.id in rules}
        assert self.store.confirm(server, stamps, "anna") == len(rules)

    def run(self, days: int = 0, months: int = 12) -> None:
        zone = self.world.settings.display_timezone
        self.store.months = months
        job = ExpiryTasks(
            self.world.database,
            self.world.tasks,
            [RuleReviews(self.repository, self.store)],
            ExpiryTaskSettings(rules=ExpiryRule(enabled=months > 0, days=0)),
            zone,
            lambda _action, _target: None,
        )
        day = self.store.today() + timedelta(days=days)
        job.run(day, datetime.combine(day, time(12, 0), tzinfo=UTC))

    def task(self) -> Task:
        return _only(self.world)


@pytest.fixture
def setup(world: World) -> Setup:
    return Setup(world)


def test_one_task_per_server_closes_after_the_last_rule(setup: Setup) -> None:
    server = setup.server()
    first, second = setup.rule(server, "443"), setup.rule(server, "8443")
    setup.rule(server, "9443", age=5)
    setup.run()
    task = setup.task()
    assert task.title == "2 Firewall-Regeln von db01 bestätigen"
    assert task.auto_kind == KIND_RULES
    assert task.team == "Betrieb"
    assert "TCP 8443" in task.description
    assert "TCP 9443" not in task.description
    assert "läuft am" not in task.description

    setup.confirm(server, first)
    setup.run()
    assert setup.task().status == STATUS_OPEN
    setup.confirm(server, second)
    setup.run()
    assert setup.task().status == STATUS_DONE


def test_no_second_task_while_one_is_open(setup: Setup) -> None:
    """Die älteste Regel ist bestätigt, eine andere noch fällig: gleiche Aufgabe, neues Datum."""
    server = setup.server()
    oldest = setup.rule(server, "443", age=500)
    setup.rule(server, "8443", age=400)
    setup.run()
    setup.confirm(server, oldest)
    setup.run(days=1)
    assert setup.task().status == STATUS_OPEN


def test_deleting_the_rules_closes_the_task(setup: Setup) -> None:
    server = setup.server()
    rule = setup.rule(server, "443")
    setup.run()
    setup.repository.delete_rule(server, rule)
    setup.run()
    assert setup.task().status == STATUS_DONE


def test_switching_off_closes_and_creates_nothing(setup: Setup) -> None:
    server = setup.server()
    setup.rule(server, "443")
    setup.run(months=0)
    assert _all(setup.world) == []
    setup.run()
    setup.run(months=0)
    assert setup.task().status == STATUS_DONE


def test_the_person_responsible_for_the_server_gets_it(setup: Setup) -> None:
    server = setup.server()
    setup.rule(server, "443")
    anna = setup.world.ids["anna"]
    stamp = to_db_timestamp(utc_now())
    with setup.world.database.transaction() as conn:
        system = conn.execute("SELECT system_id FROM servers WHERE id = ?", (server,)).fetchone()[0]
        conn.execute(
            "INSERT INTO system_owners (system_id, owner_user_id, updated_by, updated_at)"
            " VALUES (?, ?, 'admin', ?)",
            (system, anna, stamp),
        )
    setup.run()
    assert setup.task().assignee_id == anna
