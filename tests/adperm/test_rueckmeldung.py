"""Rückmeldung zu Aufträgen: offen, umgesetzt, nicht umgesetzt, nicht prüfbar."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from infraportal import teamscope
from infraportal.adperm.repository import AdRepository
from infraportal.adperm.verify import (
    DONE,
    LATE,
    MAX_GROUPS_PER_RUN,
    OPEN,
    UNKNOWN,
    WINDOW,
    OrderCheck,
    order_state,
)
from infraportal.db import Database, to_db_timestamp, utc_now
from infraportal.integrations.ldap.directory import AdUser
from infraportal.jobs import JOB_AD_ORDERS, last_runs

from ..conftest import load_settings_api
from .test_web import FakeDirectory, add_config, admin, env, fake, repository, send

__all__ = ["admin", "env", "fake", "repository"]

GROUP = "Gruppe-SAP-Lesen"


def order(action: str = "ADD", username: str = "ebeispiel", **values: str) -> dict[str, str]:
    return {
        "actor": "admin",
        "start_user": "amuster",
        "tenant": "Mandant A",
        "tenant_number": "11",
        "ad_group": GROUP,
        "action": action,
        "username": username,
        "display_name": "Beispiel, Erika",
        "csv_file": "ADD.csv",
        "domain": "a.example",
        **values,
    }


class World:
    def __init__(self, path: Path) -> None:
        self.database = Database(path)
        self.database.migrate()
        self.orders = AdRepository(self.database)
        self.directory = FakeDirectory()
        self.asked: list[str] = []
        read = self.directory.members

        def members(group: str, domain: str) -> list[AdUser]:
            self.asked.append(f"{group}@{domain}")
            return read(group, domain)

        self.directory.members = members  # type: ignore[method-assign]

    def run(self, at: datetime | None = None, hours: int = 24) -> str:
        moment = at or utc_now()
        return OrderCheck(
            self.directory, self.orders, self.database, hours, now=lambda: moment
        ).run()

    def state(self, at: datetime | None = None, index: int = 0) -> str:
        return order_state(self.orders.orders()[index], 24, at or utc_now()).state


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path / "p.sqlite3")


def test_add_is_open_until_the_ad_shows_it(world: World) -> None:
    world.orders.record_orders([order()])
    assert world.state() == OPEN
    world.run()
    assert world.state() == OPEN
    assert world.orders.orders()[0].checked_at is not None
    # Nur über eine Untergruppe Mitglied: Der Auftrag an dieser Gruppe ist nicht umgesetzt.
    world.directory.members_of[GROUP].append(AdUser("ebeispiel", "", via="Unter"))
    world.run()
    assert world.state() == OPEN
    world.directory.members_of[GROUP][-1] = AdUser("EBeispiel", "")
    assert world.run() == "1 offene Aufträge geprüft, 1 umgesetzt"
    first = world.orders.orders()[0].done_at
    assert world.state() == DONE
    # Einmal festgestellt bleibt es stehen; der Auftrag wird nicht mehr gefragt.
    world.asked.clear()
    assert world.run(utc_now() + timedelta(hours=1)) == "keine offenen Aufträge"
    assert world.asked == []
    assert world.orders.orders()[0].done_at == first


def test_remove_is_done_when_the_direct_membership_is_gone(world: World) -> None:
    world.orders.record_orders([order("REMOVE", "mmuster")])
    world.run()
    assert world.state() == OPEN
    world.directory.members_of[GROUP] = [AdUser("mmuster", "", via="Unter")]
    world.run()
    assert world.state() == DONE


def test_late_only_after_a_check_beyond_the_limit(world: World) -> None:
    world.orders.record_orders([order()])
    later = utc_now() + timedelta(hours=25)
    world.run()
    # Die Schwelle ist vorbei, geprüft wurde aber nur davor: kein Urteil.
    assert world.state(later) == OPEN
    world.directory.fail = True
    before = world.orders.orders()[0].checked_at
    assert "1 Gruppen nicht gelesen" in world.run(later)
    assert last_runs(world.database)[JOB_AD_ORDERS].ok is False
    assert world.orders.orders()[0].checked_at == before
    assert world.state(later) == OPEN
    world.directory.fail = False
    world.run(later)
    assert world.state(later) == LATE
    # Danach seltener: erst nach zwölf Stunden wieder, und nach 14 Tagen gar nicht mehr.
    world.asked.clear()
    world.run(later + timedelta(hours=11))
    assert world.asked == []
    world.run(later + timedelta(hours=12))
    assert len(world.asked) == 1
    world.run(utc_now() + WINDOW + timedelta(hours=1))
    assert len(world.asked) == 1


def test_an_unknown_group_never_counts_as_removed(world: World) -> None:
    world.orders.record_orders([order("REMOVE", "mmuster", ad_group="Gibt-es-nicht")])
    world.run()
    found = world.orders.orders()[0]
    assert (found.done_at, found.problem) == (None, "Gruppe im AD nicht gefunden")
    assert world.state() == UNKNOWN


def test_old_orders_use_the_tenant_only_when_it_is_clear(world: World) -> None:
    world.orders.add_tenant("Mandant A", "a.example", "11")
    world.orders.record_orders(
        [order(domain=""), order(domain="", tenant="Weg"), order(domain="", tenant_number="99")]
    )
    with world.database.transaction() as conn:
        conn.execute("DELETE FROM ad_order_checks")  # wie vor der Migration
    world.directory.members_of[GROUP].append(AdUser("ebeispiel", ""))
    world.run()
    assert world.asked == [f"{GROUP}@a.example"]
    assert [world.state(index=i) for i in range(3)] == [UNKNOWN, UNKNOWN, DONE]


def test_the_opposite_order_proves_the_first(world: World) -> None:
    """Entfernen kann nur beauftragen, wer Mitglied ist: Das Hinzufügen war also umgesetzt."""
    world.orders.record_orders([order()])
    world.orders.record_orders([order("REMOVE")])
    assert [world.state(index=i) for i in range(2)] == [OPEN, DONE]


def test_a_run_is_limited_and_skips_a_silent_domain(world: World) -> None:
    names = [f"Gruppe-{n:03}" for n in range(MAX_GROUPS_PER_RUN + 5)]
    world.directory.members_of = {name: [] for name in names}
    world.orders.record_orders([order(ad_group=name) for name in names])
    world.run()
    assert len(world.asked) == MAX_GROUPS_PER_RUN
    world.asked.clear()
    world.run()
    # Die fünf übrigen kommen im nächsten Lauf zuerst.
    assert {name.split("@")[0] for name in world.asked[:5]} == set(names[-5:])
    calls = []
    world.directory.fail = True
    ask = world.directory.find_group
    world.directory.find_group = lambda n, d: (calls.append(n), ask(n, d))[1]  # type: ignore[method-assign]
    world.run()
    assert len(calls) == 1


def test_restricted_users_see_and_write_only_their_checks(world: World) -> None:
    tenant = world.orders.add_tenant("Mandant A", "a.example", "11")
    for team, group in (("Team A", GROUP), ("Team B", "Fremd")):
        world.orders.add_group(world.orders.add_application(tenant, team, team), group)
    world.orders.record_orders([order(), order(ad_group="Fremd")])
    with teamscope.restricted(["Team A"]):
        assert [o.ad_group for o in world.orders.orders()] == [GROUP]
        with world.database.connect() as conn:
            assert conn.execute("SELECT COUNT(*) FROM ad_order_checks").fetchone()[0] == 1
        world.orders.record_orders([order("REMOVE")])
        with pytest.raises(teamscope.TeamDenied):
            world.orders.record_orders([order("REMOVE", ad_group="Fremd")])
    assert len(world.orders.orders()) == 3


def test_list_and_api_show_the_state(admin, repository, fake, env) -> None:
    add_config(admin)
    repository.set_ad_account("admin", "amuster")
    send(admin, "ADD", "ebeispiel")
    page = admin.get("/adperm/orders").text
    assert "noch nicht geprüft" in page
    check = admin.app.state.adperm.state.order_check
    fake.members_of[GROUP].append(fake.users["ebeispiel"])
    check.run()
    page = admin.get("/adperm/orders").text
    assert '<span class="pill done">umgesetzt</span>' in page
    assert "Letzte Prüfung:" in page
    item = admin.get("/api/v1/adperm/orders", headers={"Authorization": "Bearer " + "r" * 40})
    found = item.json()[0]
    assert (found["domain"], found["state"]) == ("a.example", "done")
    assert found["done_at"]
    # Ein alter, nie geprüfter Auftrag ist nicht „nicht umgesetzt“.
    with Database(load_settings_api(env).database_path).transaction() as conn:
        conn.execute("UPDATE ad_order_checks SET done_at = NULL, checked_at = NULL")
        old = to_db_timestamp(datetime(2026, 1, 1, tzinfo=UTC))
        conn.execute("UPDATE ad_orders SET created_at = ?", (old,))
    assert "nicht rechtzeitig geprüft" in admin.get("/adperm/orders").text


def test_zero_switches_the_check_off(env) -> None:
    settings = load_settings_api({**env, "AD_ORDER_LATE_HOURS": "0"})
    assert settings.ad.order_late_hours == 0
