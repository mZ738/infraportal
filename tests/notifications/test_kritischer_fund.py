"""Seit 3.72.0: Bereich „Schwachstellen“ der Benachrichtigungen - Sammelmeldung „neuer
kritischer Fund“ je Abruf und Sachgebiet, vom Portal selbst zugestellt."""

from __future__ import annotations

from pathlib import Path

import pytest

from infraportal.config import load_settings
from infraportal.db import Database
from infraportal.monitoring.receivers import KIND_WEBHOOK, ReceiverInput
from infraportal.notifications.areas import AREA_VULNERABILITIES, AREAS
from infraportal.notifications.delivery import DeliveryError
from infraportal.notifications.events import Event, EventNotifier
from infraportal.notifications.preview import event_previews
from infraportal.notifications.routing import Personal, subscription_matchers
from infraportal.notifications.store import (
    MODE_WEEKLY,
    SubscriptionError,
    SubscriptionInput,
)
from infraportal.notifications.weekly import Digest, Line, Section
from infraportal.repository import ROLE_ADMIN
from infraportal.vulnerabilities import sync as sync_module
from infraportal.vulnerabilities.client import SOURCE_FIXED, SOURCE_OPEN
from infraportal.vulnerabilities.sync import VulnerabilitySync
from infraportal.web.vuln_bridge import critical_announcer

from ..conftest import HeldThreads, base_env, csrf_from, login, only_apps
from ..vulnerabilities.test_kritischer_fund import critical, server
from ..vulnerabilities.test_schwachstellen_kern import SETTINGS, transport
from .test_benachrichtigungen_3440 import HOOK, OTHER, Stores, portal, subscription  # noqa: F401
from .test_wochenuebersicht_3440 import Sent

AREA = AREA_VULNERABILITIES
BASE = "https://portal.example.test"


@pytest.fixture
def stores(tmp_path: Path) -> Stores:
    return Stores(tmp_path)


def notifier(stores: Stores, tmp_path: Path, sent: Sent, **env: str) -> EventNotifier:
    settings = load_settings({**base_env(tmp_path), "BASE_URL": BASE, **env})
    return EventNotifier(
        settings,
        receivers=stores.receivers,
        user_receivers=stores.user_receivers,
        subscriptions=stores.subscriptions,
        send=sent,
    )


def event(team: str) -> Event:
    digest = Digest(
        title=f"Neue kritische Funde ({team or 'ohne Sachgebiet'})",
        intro="Text",
        sections=(Section(AREA, "Neue kritische Funde", (Line("web01: Beispiel"),)),),
    )
    return Event(AREA, team, "2026-12-19", digest)


def subscriber(
    stores: Stores,
    name: str,
    *,
    team: str = "",
    apps: tuple[str, ...] = ("vulnerabilities",),
    role: str = "user",
    enabled: bool = True,
) -> int:
    user_id = stores.user(name, role, apps=apps)
    own = stores.user_receivers.add_for(user_id, ReceiverInput(name, KIND_WEBHOOK, url=HOOK))
    stores.subscriptions.add(
        SubscriptionInput(AREA, team=team, enabled=enabled),
        created_by=name,
        user_id=user_id,
        user_receiver_id=own,
    )
    return user_id


def test_the_area_is_an_event_the_portal_delivers_itself(stores: Stores) -> None:
    area = AREAS[AREA]
    assert (area.title, area.app, area.selections, area.tenants) == (
        "Schwachstellen",
        "vulnerabilities",
        (),
        False,
    )
    assert area.event
    [row] = event_previews()[AREA]
    assert row.severities == ("critical",)
    assert "neue kritische Funde" in row.text
    # Kein Alarm in Prometheus: keine Route im Alertmanager, und ein Ziel der Verwaltung mit
    # nur diesem Abonnement bekommt weiter alle Alarme.
    item = subscription(area=AREA, user_id=None, user_receiver_id=None, monitor_receiver_id=4)
    assert subscription_matchers(item) == []
    personal = Personal(subscriptions=[item])
    assert personal.active() == []
    assert personal.monitor_receivers_with_subscriptions() == set()
    other = subscription(area="server", user_id=None, user_receiver_id=None, monitor_receiver_id=4)
    assert Personal(subscriptions=[item, other]).monitor_receivers_with_subscriptions() == {4}
    # Eine Sammelmeldung je Abruf: Die Wochenübersicht gibt es für den Bereich nicht.
    user_id = stores.user("leitung", apps=("vulnerabilities",))
    own = stores.user_receivers.add_for(user_id, ReceiverInput("Hook", KIND_WEBHOOK, url=HOOK))
    with pytest.raises(SubscriptionError) as caught:
        stores.subscriptions.add(
            SubscriptionInput(AREA, mode=MODE_WEEKLY),
            created_by="leitung",
            user_id=user_id,
            user_receiver_id=own,
        )
    assert caught.value.field == "mode"


def test_one_message_per_team_only_for_subscribers(stores: Stores, tmp_path: Path) -> None:
    subscriber(stores, "teama", team="Team A")
    subscriber(stores, "alle")
    subscriber(stores, "netz", team="Netz")
    subscriber(stores, "aus", enabled=False)
    subscriber(stores, "blind", apps=("systems",))
    stores.user("ohne-abo", apps=("vulnerabilities",))
    sent = Sent()
    result = notifier(stores, tmp_path, sent).deliver([event("Team A"), event("")])
    assert result == (3, 0)
    got = sorted((name, digest.title, key, owner) for name, digest, key, owner in sent.calls)
    assert got == [
        ("alle", "Neue kritische Funde (Team A)", "2026-12-19", "alle"),
        ("alle", "Neue kritische Funde (ohne Sachgebiet)", "2026-12-19", "alle"),
        ("teama", "Neue kritische Funde (Team A)", "2026-12-19", "teama"),
    ]


def test_two_subscriptions_of_one_target_give_one_message(stores: Stores, tmp_path: Path) -> None:
    user_id = subscriber(stores, "teama", team="Team A")
    [own] = stores.user_receivers.for_user(user_id)
    stores.subscriptions.add(
        SubscriptionInput(AREA), created_by="teama", user_id=user_id, user_receiver_id=own.id
    )
    sent = Sent()
    assert notifier(stores, tmp_path, sent).deliver([event("Team A")]) == (1, 0)
    assert len(sent.calls) == 1


def test_restricted_owners_get_their_teams_only(stores: Stores, tmp_path: Path) -> None:
    subscriber(stores, "eng")
    stores.users.set_teams("eng", ["Team A"], restricted=True)
    sent = Sent()
    events = [event("Team A"), event("Netz"), event("")]
    assert notifier(stores, tmp_path, sent).deliver(events) == (1, 0)
    assert [digest.title for _, digest, _, _ in sent.calls] == ["Neue kritische Funde (Team A)"]


def test_targets_of_the_administration_and_failures(stores: Stores, tmp_path: Path) -> None:
    target = stores.receivers.add(ReceiverInput("Leitstand", KIND_WEBHOOK, url=HOOK))
    stores.subscriptions.add(
        SubscriptionInput(AREA, team="Team A"), created_by="admin", monitor_receiver_id=target
    )
    subscriber(stores, "chef", role=ROLE_ADMIN, apps=())
    sent = Sent(fail=1)
    assert notifier(stores, tmp_path, sent).deliver([event("Team A")]) == (1, 1)
    # Das erste Ziel scheitert, das zweite bekommt seine Meldung trotzdem.
    assert len(sent.calls) == 1
    # Ein ausgeschaltetes Ziel bekommt nichts.
    with stores.database.transaction() as conn:
        conn.execute("UPDATE monitor_receivers SET enabled = 0 WHERE id = ?", (target,))
    sent = Sent()
    assert notifier(stores, tmp_path, sent).deliver([event("Team A")]) == (1, 0)
    assert [name for name, *_ in sent.calls] == ["chef"]


def test_nothing_is_sent_when_the_application_is_off(stores: Stores, tmp_path: Path) -> None:
    subscriber(stores, "alle")
    sent = Sent()
    off = notifier(stores, tmp_path, sent, **only_apps("systems", "monitoring"))
    assert off.deliver([event("Team A")]) == (0, 0)
    assert sent.calls == []


def test_a_broken_sender_is_counted_not_raised(stores: Stores, tmp_path: Path) -> None:
    subscriber(stores, "alle")

    def broken(*args: object) -> None:
        raise DeliveryError("Gegenstelle antwortet mit HTTP 503")

    settings = load_settings({**base_env(tmp_path), "BASE_URL": BASE})
    sender = EventNotifier(
        settings,
        receivers=stores.receivers,
        user_receivers=stores.user_receivers,
        subscriptions=stores.subscriptions,
        send=broken,
    )
    assert sender.deliver([event("Team A")]) == (0, 1)


# --- vom Abruf bis zur Nachricht ----------------------------------------------------------------


def test_from_the_fetch_to_one_message_per_team(
    stores: Stores, tmp_path: Path, held_threads: HeldThreads
) -> None:
    held_threads.hold(sync_module)
    database: Database = stores.database
    server(database, "web01.firma.example", "192.0.2.10", "Team A")
    server(database, "db01.firma.example", "192.0.2.20", "Netz")
    subscriber(stores, "teama", team="Team A")
    stores.user("ohne-abo", apps=("vulnerabilities",))
    sent = Sent()
    announce = critical_announcer(BASE, notifier(stores, tmp_path, sent))

    def fetch(rows: list[dict]) -> None:
        pages = {SOURCE_OPEN: rows, SOURCE_FIXED: []}
        sync = VulnerabilitySync(database, SETTINGS, transport=transport(pages), announce=announce)
        assert sync.run()[0]
        held_threads.run()

    first = [critical(1)]
    fetch(first)
    assert sent.calls == []
    second = [
        *first,
        critical(2),
        critical(3),
        critical(4, host="db01.firma.example", ip="192.0.2.20"),
    ]
    fetch(second)
    # „teama“ hat nur das Sachgebiet Team A abonniert: eine Meldung, ohne den Fund von „Netz“.
    [(name, digest, key, owner)] = sent.calls
    assert (name, owner) == ("teama", "teama")
    assert digest.title == "Schwachstellen: 2 neue kritische Funde (Sachgebiet Team A)"
    assert digest.kind == "portal.vulnerabilities.critical"
    text = digest.text()
    assert (
        "- web01.firma.example: Beispiel-Schwachstelle 2 <" + BASE + "/vulnerabilities/hosts/"
        in text
    )
    assert "db01" not in text
    assert (
        f"Kritische Funde, manuelle Behebung: {BASE}/vulnerabilities/findings?tab=manual&severity=4"
        in text
    )
    payload = digest.webhook(key, owner)
    assert payload["type"] == "portal.vulnerabilities.critical"
    assert payload["day"] == key
    # Derselbe Stand noch einmal: keine Meldung.
    fetch(second)
    assert len(sent.calls) == 1
    # Ein gescheiterter Abruf: keine Meldung.
    broken = VulnerabilitySync(
        database, SETTINGS, transport=lambda *args: (500, b""), announce=announce
    )
    assert not broken.run()[0]
    held_threads.run()
    assert len(sent.calls) == 1


# --- Seiten -------------------------------------------------------------------------------------


def test_the_form_offers_the_area_without_weekly(portal) -> None:  # noqa: F811
    client, stores = portal
    user_id = stores.user("leitung", apps=("vulnerabilities",))
    own = stores.user_receivers.add_for(user_id, ReceiverInput("Hook", KIND_WEBHOOK, url=HOOK))
    assert login(client, "leitung", OTHER).status_code == 303
    choose = client.get("/account/notifications/subscriptions/new").text
    assert '<option value="schwachstellen">Schwachstellen</option>' in choose
    assert "neue kritische Funde" in choose
    page = client.get("/account/notifications/subscriptions/new?area=schwachstellen").text
    assert "Abonnement anlegen: Schwachstellen" in page
    assert 'value="woechentlich"' not in page
    assert 'name="team"' in page
    assert "eine Sammelmeldung je Abruf und Sachgebiet" in page
    token = csrf_from(page)
    fields = {
        "csrf_token": token,
        "area": "schwachstellen",
        "mode": "sofort",
        "min_severity": "critical",
        "team": "Team A",
        "enabled": "1",
        "receiver": str(own),
    }
    answer = client.post(
        "/account/notifications/subscriptions/new",
        data={**fields, "mode": "woechentlich"},
    )
    assert answer.status_code == 400
    answer = client.post(
        "/account/notifications/subscriptions/new", data=fields, follow_redirects=False
    )
    assert answer.status_code == 303
    [item] = stores.subscriptions.everything()
    assert (item.area, item.team, item.mode) == ("schwachstellen", "Team A", "sofort")
    listing = client.get("/account/notifications").text
    assert "Schwachstellen" in listing
    # Wer die Anwendung nicht sehen darf, bekommt den Bereich nicht angeboten.
    client.post("/logout", data={"csrf_token": csrf_from(listing)})
    stores.user("fremd", apps=("licenses",))
    assert login(client, "fremd", OTHER).status_code == 303
    assert "schwachstellen" not in client.get("/account/notifications/subscriptions/new").text
