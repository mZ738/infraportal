"""Seit 3.44.0: eigene Ziele, Abonnements, Glocke und ihre Routen im Alertmanager."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import load_settings
from infraportal.db import _MIGRATIONS, Database, _split_statements
from infraportal.licenses.models import LicenseInput
from infraportal.licenses.repository import LicenseRepository
from infraportal.monitoring.config import MonitoringSettings
from infraportal.monitoring.generate import ALERTMANAGER_FILE, GenerateInputs, render_all
from infraportal.monitoring.receivers import (
    KIND_EMAIL,
    KIND_WEBHOOK,
    SEVERITY_CRITICAL,
    ReceiverError,
    ReceiverInput,
    ReceiverStore,
)
from infraportal.monitoring.rules import RuleInputs
from infraportal.notifications.areas import AREAS, quote, regex_escape, tenant_matcher
from infraportal.notifications.pages import path_id, safe_back
from infraportal.notifications.routing import (
    Personal,
    subscription_matchers,
    subscription_routes,
)
from infraportal.notifications.store import (
    MODE_WEEKLY,
    Recipient,
    Subscription,
    SubscriptionError,
    SubscriptionInput,
    SubscriptionStore,
    UserReceiverStore,
    allowed,
)
from infraportal.repository import ROLE_ADMIN, ROLE_USER, Repository
from infraportal.secretstore import SecretBox

from ..conftest import base_env, csrf_from, login, make_client

OTHER = "Anderes-Passwort-123!"
HOOK = "https://hook.example.test/abo?sig=abo-geheim-789"
STAMP = datetime(2026, 12, 5, 8, 0, tzinfo=UTC)


class Stores:
    def __init__(self, tmp_path: Path) -> None:
        self.database = Database(tmp_path / "portal.sqlite3")
        self.database.migrate()
        box = SecretBox(tmp_path / "portal.key")
        self.receivers = ReceiverStore(self.database, lambda: box)
        self.user_receivers = UserReceiverStore(self.database, lambda: box)
        self.subscriptions = SubscriptionStore(self.database)
        self.users = Repository(self.database)
        self.licenses = LicenseRepository(self.database)

    def user(self, name: str, role: str = ROLE_USER, apps: tuple[str, ...] = ("licenses",)) -> int:
        self.users.create_user(name, OTHER, role, apps=list(apps))
        with self.database.connect() as conn:
            return int(
                conn.execute("SELECT id FROM users WHERE username = ?", (name,)).fetchone()[0]
            )


@pytest.fixture
def stores(tmp_path: Path) -> Stores:
    return Stores(tmp_path)


def subscription(**changes: object) -> Subscription:
    base = Subscription(
        id=1,
        user_id=1,
        user_receiver_id=1,
        monitor_receiver_id=None,
        area="lizenzen",
        mode="sofort",
        min_severity="warning",
        objects=(),
        tenants=(),
        team="",
        enabled=True,
        created_by="admin",
        updated_at=STAMP,
    )
    return replace(base, **changes)


# --- Schema ----------------------------------------------------------------------------------


def test_migration_62_from_a_database_with_data(tmp_path: Path) -> None:
    path = tmp_path / "portal.sqlite3"
    stamp = "2026-12-01T00:00:00Z"
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("PRAGMA foreign_keys = ON")
        for script in _MIGRATIONS[:61]:
            for statement in _split_statements(script):
                conn.execute(statement)
        conn.execute("PRAGMA user_version = 61")
        conn.execute(
            "INSERT INTO users (id, username, password_hash, role, created_at)"
            " VALUES (7, 'leitung', 'x', 'user', ?)",
            (stamp,),
        )
        conn.execute(
            "INSERT INTO monitor_receivers (name, kind, address, created_at, updated_at)"
            " VALUES ('Betrieb', 'email', 'betrieb@example.test', ?, ?)",
            (stamp, stamp),
        )
    database = Database(path)
    database.migrate()
    assert database.schema_version() == len(_MIGRATIONS) >= 62
    box = SecretBox(tmp_path / "portal.key")
    receivers = UserReceiverStore(database, lambda: box)
    subscriptions = SubscriptionStore(database)
    own = receivers.add_for(7, ReceiverInput("Postfach", KIND_EMAIL, address="l@example.test"))
    subscriptions.add(
        SubscriptionInput("lizenzen"), created_by="admin", user_id=7, user_receiver_id=own
    )
    subscriptions.add(SubscriptionInput("server"), created_by="admin", monitor_receiver_id=1)
    assert [r.name for r in ReceiverStore(database, lambda: box).list()] == ["Betrieb"]
    with database.connect() as conn:
        # Genau eine Art Ziel; ein Abonnement ohne Besitzer geht nicht an ein eigenes Ziel.
        for values in ((7, own, 1), (None, None, None), (None, own, None)):
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO user_subscriptions (user_id, user_receiver_id,"
                    " monitor_receiver_id, area, created_at, updated_at) VALUES (?, ?, ?,"
                    " 'lizenzen', ?, ?)",
                    (*values, stamp, stamp),
                )
        conn.execute("DELETE FROM users WHERE id = 7")
        conn.commit()
        assert conn.execute("SELECT COUNT(*) FROM user_receivers").fetchone()[0] == 0
        left = conn.execute("SELECT area FROM user_subscriptions").fetchall()
        assert [row[0] for row in left] == ["server"]


# --- Eigene Ziele ----------------------------------------------------------------------------


def test_first_receiver_is_the_default_and_the_default_moves_on_delete(stores: Stores) -> None:
    one = stores.user("eins")
    two = stores.user("zwei")
    first = stores.user_receivers.add_for(one, ReceiverInput("Hook", KIND_WEBHOOK, url=HOOK))
    second = stores.user_receivers.add_for(
        one, ReceiverInput("Postfach", KIND_EMAIL, address="eins@example.test")
    )
    assert stores.user_receivers.default_for(one).id == first
    # Gleicher Name bei einem anderen Benutzer ist erlaubt, beim selben nicht.
    stores.user_receivers.add_for(two, ReceiverInput("Hook", KIND_WEBHOOK, url=HOOK))
    with pytest.raises(ReceiverError):
        stores.user_receivers.add_for(one, ReceiverInput("hook", KIND_WEBHOOK, url=HOOK))
    # Fremde Ziele sind nicht zu sehen.
    assert stores.user_receivers.get_for(two, first) is None
    with stores.database.connect() as conn:
        raw = conn.execute("SELECT secret FROM user_receivers WHERE id = ?", (first,)).fetchone()[0]
    assert raw.startswith("enc:v1:")
    assert "abo-geheim" not in raw
    assert stores.user_receivers.delete_for(one, first)
    assert stores.user_receivers.default_for(one).id == second
    assert stores.user_receivers.set_default(one, second)
    assert not stores.user_receivers.delete_for(two, second)


# --- Abonnements -----------------------------------------------------------------------------


def test_subscription_input_is_checked(stores: Stores) -> None:
    owner = stores.user("eins")
    other = stores.user("zwei")
    mine = stores.user_receivers.add_for(owner, ReceiverInput("Hook", KIND_WEBHOOK, url=HOOK))
    foreign = stores.user_receivers.add_for(other, ReceiverInput("Hook", KIND_WEBHOOK, url=HOOK))
    number = stores.licenses.save_license(LicenseInput(product="Editor"))

    def add(data: SubscriptionInput, receiver: int = mine) -> int:
        return stores.subscriptions.add(
            data, created_by="admin", user_id=owner, user_receiver_id=receiver
        )

    cases = (
        (SubscriptionInput("gibt-es-nicht"), "area"),
        (SubscriptionInput("lizenzen", mode="stündlich"), "mode"),
        (SubscriptionInput("lizenzen", min_severity="info"), "min_severity"),
        (SubscriptionInput("lizenzen", objects=(("lizenz", "999"),)), "objects"),
        (SubscriptionInput("lizenzen", objects=(("server", str(number)),)), "objects"),
    )
    for data, field_name in cases:
        with pytest.raises(SubscriptionError) as caught:
            add(data)
        assert caught.value.field == field_name
    with pytest.raises(SubscriptionError):
        add(SubscriptionInput("lizenzen"), foreign)
    with pytest.raises(SubscriptionError):
        stores.subscriptions.add(SubscriptionInput("lizenzen"), created_by="admin", user_id=owner)
    sid = add(
        SubscriptionInput(
            "lizenzen",
            objects=(("lizenz", str(number)), ("lizenz", str(number))),
            tenants="Mandant A",
            team="  Arbeits   platz ",
        )
    )
    item = stores.subscriptions.get(sid)
    # Lizenzen tragen keinen Mandanten; doppelte Einträge zählen einmal.
    assert item.objects == (("lizenz", str(number)),)
    assert item.tenants == ()
    assert item.team == "Arbeits platz"
    assert not item.covers("lizenzen", "lizenz", str(number))  # mit Filter nur teilweise
    stores.subscriptions.update(sid, SubscriptionInput("lizenzen", mode=MODE_WEEKLY), mine)
    item = stores.subscriptions.get(sid)
    assert item.mode == MODE_WEEKLY
    assert item.covers("lizenzen", "lizenz", "12345")  # ganzer Bereich
    with pytest.raises(SubscriptionError):
        stores.subscriptions.update(sid, SubscriptionInput("lizenzen"), foreign)


def test_delivery_needs_read_access_to_the_area() -> None:
    recipients = {
        1: Recipient("liest", is_admin=False, disabled=False, apps=frozenset({"licenses"})),
        2: Recipient("fremd", is_admin=False, disabled=False, apps=frozenset({"systems"})),
        3: Recipient("chef", is_admin=True, disabled=False),
        4: Recipient("weg", is_admin=False, disabled=True, apps=frozenset({"licenses"})),
    }
    assert allowed(subscription(user_id=1), recipients)
    assert not allowed(subscription(user_id=2), recipients)
    assert allowed(subscription(user_id=3), recipients)
    assert not allowed(subscription(user_id=4), recipients)
    assert not allowed(subscription(user_id=99), recipients)
    assert not allowed(subscription(user_id=1, enabled=False), recipients)
    target = subscription(user_id=None, user_receiver_id=None, monitor_receiver_id=5)
    assert allowed(target, {})


# --- Matcher und Routen ----------------------------------------------------------------------


def test_matchers_escape_every_value() -> None:
    assert regex_escape("a.b|c") == "a\\.b\\|c"
    assert quote('x"y\\z\nw') == 'x\\"y\\\\z w'
    group = subscription(area="ad", objects=(("gruppe", 'DOM\\Grup"pe'),))
    assert subscription_matchers(group) == [
        [
            'source="portal"',
            'bereich="ad"',
            'domain="DOM"',
            'group="Grup\\"pe"',
        ]
    ]
    licenses = subscription(objects=(("lizenz", "1"), ("lizenz", "2"), ("pool", "3")))
    assert subscription_matchers(licenses) == [
        ['source="portal"', 'bereich="lizenzen"', 'objekt=~"lizenz-1|lizenz-2"'],
        ['source="portal"', 'bereich="lizenzen"', 'pool="pool-3"'],
    ]
    assert tenant_matcher(["A.B", "C"]) == 'mandanten=~".*\\\\|(A\\\\.B|C)\\\\|.*"'
    servers = subscription(area="server", tenants=("A",), team="Betrieb")
    assert subscription_matchers(servers) == [
        [
            'source="portal"',
            'bereich="server"',
            'sachgebiet="Betrieb"',
            'mandanten=~".*\\\\|(A)\\\\|.*"',
        ]
    ]
    # Lizenzen kennen keinen Mandanten: der Filter fällt weg statt nie zu treffen.
    assert "mandanten" not in str(subscription_matchers(subscription(tenants=("A",))))
    critical = subscription(min_severity=SEVERITY_CRITICAL)
    routes = subscription_routes(critical, "r", repeat_critical="60m", repeat_warning="4h")
    assert [r["matchers"][-1] for r in routes] == ['severity="critical"']
    assert not any("continue" in r for r in routes)


def test_every_area_selection_has_a_label_the_alerts_carry() -> None:
    labels = {sel.label for area in AREAS.values() for sel in area.selections}
    assert labels == {
        "objekt",
        "pool",
        "certificate_id",
        "server_id",
        "name",
        "id",
        "collector",
        "domain",
        "sid",  # seit 3.45.0: SAP-Systeme (portal_sap_problem)
    }


def _inputs(tmp_path: Path, stores: Stores, personal: Personal) -> GenerateInputs:
    settings = MonitoringSettings(
        config_dir=str(tmp_path / "monitoring"),
        prometheus_url="http://prometheus:9090",
        alertmanager_url="http://alertmanager:9093",
        scrape_url="http://portal:8080/api/v1/monitoring/metrics",
    )
    return GenerateInputs(
        settings=settings,
        rules=RuleInputs(settings, "https://portal.example.test", 30, True, True, False),
        receivers=stores.receivers.list(),
        receiver_secrets=stores.receivers.secrets,
        smtp=None,
        base_url="https://portal.example.test",
        personal=personal,
        user_receiver_secrets=stores.user_receivers.secrets,
    )


def test_alertmanager_gets_user_receivers_and_subscription_routes(
    tmp_path: Path, stores: Stores
) -> None:
    owner = stores.user("leitung")
    blind = stores.user("ohne", apps=("systems",))
    own = stores.user_receivers.add_for(owner, ReceiverInput("Hook", KIND_WEBHOOK, url=HOOK))
    blind_receiver = stores.user_receivers.add_for(
        blind, ReceiverInput("Hook", KIND_WEBHOOK, url=HOOK)
    )
    stores.subscriptions.add(
        SubscriptionInput("lizenzen"), created_by="admin", user_id=owner, user_receiver_id=own
    )
    stores.subscriptions.add(
        SubscriptionInput("lizenzen"),
        created_by="admin",
        user_id=blind,
        user_receiver_id=blind_receiver,
    )
    stores.subscriptions.add(
        SubscriptionInput("lizenzen", mode=MODE_WEEKLY),
        created_by="admin",
        user_id=owner,
        user_receiver_id=own,
    )
    stores.receivers.add(ReceiverInput("Betrieb", KIND_WEBHOOK, url="https://b.example.test/x"))
    target = stores.receivers.add(
        ReceiverInput("Leitstand", KIND_WEBHOOK, url="https://l.example.test/x")
    )
    stores.subscriptions.add(
        SubscriptionInput("server", min_severity=SEVERITY_CRITICAL),
        created_by="admin",
        monitor_receiver_id=target,
    )
    personal = Personal(
        receivers=stores.user_receivers.everything(),
        subscriptions=stores.subscriptions.everything(),
        recipients=stores.subscriptions.recipients(),
    )
    rendered = render_all(_inputs(tmp_path, stores, personal))
    config = rendered.files[ALERTMANAGER_FILE]
    assert "abo-geheim" not in config
    assert HOOK in rendered.secret_files.values()
    data = json.loads(config.split("\n", 2)[2])
    names = [r["name"] for r in data["receivers"]]
    mine = f"benutzer-{owner}-ziel-{own}"
    assert mine in names
    assert f"{mine}-test" in names
    routes = data["route"]["routes"]
    test_route = next(r for r in routes if r["receiver"] == f"{mine}-test")
    assert f'receiver_id="u{own}"' in test_route["matchers"]
    blocks = {r["routes"][0]["receiver"]: r for r in routes if "routes" in r}
    personal_routes = blocks[mine]["routes"]
    # Nur das Abonnement „sofort“; das wöchentliche geht nicht über den Alertmanager.
    assert [r["matchers"] for r in personal_routes] == [
        ['source="portal"', 'bereich="lizenzen"', 'severity="critical"'],
        ['source="portal"', 'bereich="lizenzen"', 'severity="warning"'],
    ]
    # Ohne Leserecht auf Lizenzen keine Route, auch wenn das Abonnement noch besteht.
    assert set(blocks) == {mine, f"ziel-{target}"}
    assert f"benutzer-{blind}-ziel-{blind_receiver}" not in [r["receiver"] for r in routes]
    watchdog = next(i for i, r in enumerate(routes) if r["matchers"] == ['alertname="Watchdog"'])
    assert routes.index(blocks[mine]) < watchdog
    # Ein Ziel der Verwaltung mit Abonnement bekommt nur noch, was das Abonnement trifft.
    leitstand = [r["matchers"] for r in blocks[f"ziel-{target}"]["routes"]]
    assert leitstand == [['source="portal"', 'bereich="server"', 'severity="critical"']]
    betrieb = [r["matchers"] for r in routes if r["receiver"] == "ziel-1"]
    assert betrieb == [
        ['source="portal"', 'severity="critical"'],
        ['source="portal"', 'severity="warning"'],
    ]
    assert rendered.problems == []


# --- Seiten ----------------------------------------------------------------------------------


def test_path_ids_and_back_links() -> None:
    assert path_id("12") == 12
    for raw in ("0", "-1", "1e3", "١٢", "1234567890", ""):
        assert path_id(raw) is None, raw
    assert safe_back("/licenses/licenses?team=A", "/x") == "/licenses/licenses?team=A"
    for raw in ("//evil.example", "https://evil.example", "/a\\b", "/a b", "/a\tb", ""):
        assert safe_back(raw, "/x") == "/x", raw


@pytest.fixture
def portal(tmp_path: Path):
    settings = load_settings(base_env(tmp_path))
    with make_client(settings) as client:
        yield client, Stores(tmp_path)


def _token(client: TestClient) -> str:
    return csrf_from(client.get("/account").text)


def test_own_receiver_subscription_and_bell(portal) -> None:
    client, stores = portal
    number = stores.licenses.save_license(LicenseInput(product="Editor"))
    stores.user("leitung", apps=("licenses",))
    assert login(client, "leitung", OTHER).status_code == 303
    token = _token(client)
    bell = {"csrf_token": token, "area": "lizenzen", "kind": "lizenz", "key": str(number)}
    # Ohne eigenes Ziel führt die Glocke zum Anlegen.
    answer = client.post(
        "/account/notifications/bell",
        data={**bell, "back": "/licenses/licenses"},
        follow_redirects=False,
    )
    where = "/account/notifications?msg=notif_need_receiver#ziel-neu"
    assert answer.headers["location"].endswith(where)
    answer = client.post(
        "/account/notifications/receivers/new",
        data={
            "csrf_token": token,
            "name": "Hook",
            "kind": KIND_WEBHOOK,
            "url": HOOK,
            "enabled": "1",
        },
        follow_redirects=False,
    )
    assert answer.status_code == 303
    page = client.get("/account/notifications").text
    assert "Hook" in page
    assert "abo-geheim" not in page
    listing = client.get("/licenses/licenses").text
    assert 'aria-pressed="false"' in listing
    answer = client.post(
        "/account/notifications/bell",
        data={**bell, "back": "/licenses/licenses"},
        follow_redirects=False,
    )
    assert answer.headers["location"].endswith("/licenses/licenses")
    listing = client.get("/licenses/licenses").text
    assert 'aria-pressed="true"' in listing
    assert 'class="bell-count" aria-hidden="true">1<' in listing
    [item] = stores.subscriptions.everything()
    assert item.objects == (("lizenz", str(number)),)
    # Rücksprung nur innerhalb des Portals.
    answer = client.post(
        "/account/notifications/bell",
        data={**bell, "back": "//evil.example/"},
        follow_redirects=False,
    )
    assert answer.headers["location"].endswith("/account/notifications")
    assert stores.subscriptions.everything() == []
    # Ohne CSRF-Token nichts.
    assert (
        client.post("/account/notifications/bell", data={**bell, "csrf_token": ""}).status_code
        == 403
    )
    # Ein Bereich der ganzen Anwendung füllt die Glocke, ohne Knopf.
    answer = client.post(
        "/account/notifications/subscriptions/new",
        data={
            "csrf_token": token,
            "area": "lizenzen",
            "mode": "sofort",
            "min_severity": "warning",
            "enabled": "1",
            "receiver": str(stores.user_receivers.everything()[0].id),
        },
        follow_redirects=False,
    )
    assert answer.status_code == 303
    listing = client.get("/licenses/licenses").text
    assert "abonniert über den ganzen Bereich" in listing
    assert 'aria-pressed="true"' not in listing


def test_bell_shows_entries_of_a_multi_entry_subscription_as_covered(portal) -> None:
    client, stores = portal
    one = stores.licenses.save_license(LicenseInput(product="Editor"))
    two = stores.licenses.save_license(LicenseInput(product="Archiv"))
    user_id = stores.user("leitung", apps=("licenses",))
    own = stores.user_receivers.add_for(user_id, ReceiverInput("Hook", KIND_WEBHOOK, url=HOOK))
    stores.subscriptions.add(
        SubscriptionInput("lizenzen", objects=(("lizenz", str(one)), ("lizenz", str(two)))),
        created_by="leitung",
        user_id=user_id,
        user_receiver_id=own,
    )
    assert login(client, "leitung", OTHER).status_code == 303
    listing = client.get("/licenses/licenses").text
    assert listing.count("abonniert über ein Abonnement mit mehreren Einträgen") == 2
    assert 'aria-pressed="true"' not in listing


def test_foreign_subscriptions_and_areas_stay_closed(portal) -> None:
    client, stores = portal
    other = stores.user("fremd", apps=("licenses",))
    foreign_receiver = stores.user_receivers.add_for(
        other, ReceiverInput("Hook", KIND_WEBHOOK, url=HOOK)
    )
    foreign = stores.subscriptions.add(
        SubscriptionInput("lizenzen"),
        created_by="fremd",
        user_id=other,
        user_receiver_id=foreign_receiver,
    )
    server_user = stores.user("server", apps=("systems",))
    assert login(client, "server", OTHER).status_code == 303
    token = _token(client)
    assert client.get(f"/account/notifications/subscriptions/{foreign}").status_code == 404
    assert client.get(f"/account/notifications/receivers/{foreign_receiver}").status_code == 404
    for path in (
        f"/account/notifications/subscriptions/{foreign}/delete",
        f"/account/notifications/subscriptions/{foreign}/enabled",
        f"/account/notifications/receivers/{foreign_receiver}/delete",
    ):
        assert client.post(path, data={"csrf_token": token, "confirm": "1"}).status_code == 404, (
            path
        )
    assert len(stores.subscriptions.everything()) == 1
    # Lizenzen darf dieses Konto nicht sehen: weder Glocke noch Abonnement.
    bell = {"csrf_token": token, "area": "lizenzen", "kind": "lizenz", "key": "1", "back": "/"}
    assert client.post("/account/notifications/bell", data=bell).status_code == 404
    mine = stores.user_receivers.add_for(
        server_user, ReceiverInput("Mail", KIND_EMAIL, address="s@example.test")
    )
    answer = client.post(
        "/account/notifications/subscriptions/new",
        data={
            "csrf_token": token,
            "area": "lizenzen",
            "mode": "sofort",
            "min_severity": "warning",
            "enabled": "1",
            "receiver": str(mine),
        },
    )
    assert answer.status_code == 400
    assert 'value="lizenzen"' not in client.get("/account/notifications/subscriptions/new").text
    # Die Verwaltung bleibt Admins vorbehalten.
    assert client.get("/admin/notifications").status_code == 403


def test_admin_manages_subscriptions_of_users_and_targets(portal) -> None:
    client, stores = portal
    user_id = stores.user("leitung", apps=("licenses",))
    target = stores.receivers.add(
        ReceiverInput("Leitstand", KIND_WEBHOOK, url="https://l.example.test/x")
    )
    assert login(client).status_code == 303
    token = _token(client)
    base = f"/admin/notifications/users/{user_id}"
    answer = client.post(
        f"{base}/receivers/new",
        data={
            "csrf_token": token,
            "name": "Postfach",
            "kind": KIND_EMAIL,
            "address": "l@example.test",
            "enabled": "1",
        },
        follow_redirects=False,
    )
    assert answer.headers["location"].endswith(f"{base}?msg=notif_receiver_added#ziele")
    [own] = stores.user_receivers.for_user(user_id)
    answer = client.post(
        f"{base}/subscriptions/new",
        data={
            "csrf_token": token,
            "area": "lizenzen",
            "mode": "sofort",
            "min_severity": "critical",
            "enabled": "1",
            "receiver": str(own.id),
        },
        follow_redirects=False,
    )
    assert answer.status_code == 303
    answer = client.post(
        f"/admin/notifications/targets/{target}/subscriptions/new",
        data={
            "csrf_token": token,
            "area": "server",
            "mode": "sofort",
            "min_severity": "warning",
            "enabled": "1",
        },
        follow_redirects=False,
    )
    assert answer.status_code == 303
    items = {item.area: item for item in stores.subscriptions.everything()}
    assert items["lizenzen"].user_id == user_id
    assert items["lizenzen"].created_by == "admin"
    assert items["server"].monitor_receiver_id == target
    overview = client.get("/admin/notifications").text
    assert "leitung" in overview
    assert "Leitstand" in overview
    assert "<caption" in overview
    # Bereiche mit Titel, nicht mit dem internen Schlüssel.
    assert "Lizenzen und Zugänge 1" in overview
    assert "lizenzen 1" not in overview
    # Die Auswahl „Neues Abonnement für“ ist nicht leer (base.html hat eine eigene Variable areas).
    page = client.get(base).text
    assert '<option value="lizenzen">Lizenzen und Zugänge</option>' in page
    assert client.get("/admin/notifications/users/999").status_code == 404
    assert client.get("/admin/notifications/targets/999").status_code == 404
    assert client.get("/admin/notifications/users/abc").status_code == 404
    # Ziele der Verwaltung haben keine eigenen Ziele.
    assert client.get(f"/admin/notifications/targets/{target}/receivers/1").status_code in (
        404,
        405,
    )
    with stores.database.connect() as conn:
        actions = [row[0] for row in conn.execute("SELECT action FROM audit_log")]
    assert "Benachrichtigung: abonnieren" in actions
    assert "Benachrichtigung: Ziel anlegen" in actions


def test_deleting_a_receiver_needs_confirmation(portal) -> None:
    client, stores = portal
    user_id = stores.user("leitung", ROLE_ADMIN)
    own = stores.user_receivers.add_for(user_id, ReceiverInput("Hook", KIND_WEBHOOK, url=HOOK))
    assert login(client, "leitung", OTHER).status_code == 303
    token = _token(client)
    path = f"/account/notifications/receivers/{own}/delete"
    answer = client.post(path, data={"csrf_token": token}, follow_redirects=False)
    assert answer.headers["location"].endswith(f"/receivers/{own}?msg=notif_confirm_delete")
    assert stores.user_receivers.for_user(user_id)
    answer = client.post(path, data={"csrf_token": token, "confirm": "1"}, follow_redirects=False)
    assert answer.status_code == 303
    assert stores.user_receivers.for_user(user_id) == []


def test_an_own_receiver_writes_exactly_one_audit_entry(portal, tmp_path: Path) -> None:
    """Der fachliche Eintrag ersetzt „POST Pfad“ der zentralen Prüfung, statt daneben zu stehen."""
    client, stores = portal
    stores.user("leitung", apps=("licenses",))
    assert login(client, "leitung", OTHER).status_code == 303
    token = _token(client)
    path = load_settings(base_env(tmp_path)).database_path
    with closing(sqlite3.connect(path)) as conn:
        (before,) = conn.execute("SELECT COALESCE(MAX(id), 0) FROM audit_log").fetchone()
    client.post(
        "/account/notifications/receivers/new",
        data={"csrf_token": token, "name": "Hook", "kind": KIND_WEBHOOK, "url": HOOK},
        follow_redirects=False,
    )
    with closing(sqlite3.connect(path)) as conn:
        rows = conn.execute(
            "SELECT actor, ip, action, target, outcome FROM audit_log WHERE id > ? ORDER BY id",
            (before,),
        ).fetchall()
    assert rows == [("leitung", "testclient", "Benachrichtigung: Ziel anlegen", "Hook", "ok")]
