"""Seit 3.44.0: Wochenübersicht der Abonnements „wöchentlich“: Takt, Inhalt, Versand, Seiten."""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import closing
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar

import pytest

from infraportal.config import load_settings
from infraportal.db import _MIGRATIONS, Database, _split_statements
from infraportal.env import ConfigError
from infraportal.licenses.models import CredentialInput, LicenseInput
from infraportal.monitoring.alertmanager import Alert, BundleError
from infraportal.monitoring.config import load_monitoring_settings
from infraportal.monitoring.receivers import KIND_EMAIL, KIND_TEAMS, KIND_WEBHOOK, ReceiverInput
from infraportal.notifications.delivery import DeliveryError, post_json, send_email
from infraportal.notifications.digest import WeeklyRunner, slot_for, week_key
from infraportal.notifications.routing import matches
from infraportal.notifications.store import MODE_NOW, MODE_WEEKLY, SubscriptionInput
from infraportal.notifications.weekly import (
    MAX_LINES,
    Digest,
    Facts,
    Line,
    Section,
    Upcoming,
    collect_upcoming,
    sections_for,
)

from ..conftest import base_env, csrf_from, login, make_client
from .test_benachrichtigungen_3440 import HOOK, OTHER, Stores, subscription

# Montag, 7. Dezember 2026, 06:00 UTC = 07:00 in Berlin (Winterzeit).
MONDAY_7 = datetime(2026, 12, 7, 6, 0, tzinfo=UTC)
SECRET = "wochen-geheim-456"


def alert(name: str, severity: str = "warning", silenced: bool = False, **labels: str) -> Alert:
    return Alert(
        fingerprint=name,
        labels={"alertname": name, "source": "portal", "severity": severity, **labels},
        annotations={
            "summary": f"{name} Zusammenfassung",
            "url": f"https://portal.example.test/{name}",
        },
        starts_at=MONDAY_7,
        state="suppressed" if silenced else "active",
        silenced_by=("s1",) if silenced else (),
        inhibited_by=(),
    )


# --- Einstellungen und Takt -------------------------------------------------------------------


def test_weekday_and_time_are_checked() -> None:
    assert load_monitoring_settings({}).weekly_time == "07:00"
    assert load_monitoring_settings({}).weekly_weekday == 0
    settings = load_monitoring_settings(
        {"MONITORING_WEEKLY_TIME": "7:30", "MONITORING_WEEKLY_DAY": "4"}
    )
    assert settings.weekly_time == "07:30"
    assert settings.weekly_hour_minute == (7, 30)
    assert settings.weekly_weekday == 4
    for raw in ("25:00", "07:60", "7 Uhr", "0730"):
        with pytest.raises(ConfigError):
            load_monitoring_settings({"MONITORING_WEEKLY_TIME": raw})
    with pytest.raises(ConfigError):
        load_monitoring_settings({"MONITORING_WEEKLY_DAY": "7"})


def test_slot_and_week() -> None:
    from zoneinfo import ZoneInfo

    berlin = ZoneInfo("Europe/Berlin")
    wednesday = datetime(2026, 12, 9, 15, 0, tzinfo=berlin)
    assert slot_for(wednesday, 0, 7, 0) == datetime(2026, 12, 7, 7, 0, tzinfo=berlin)
    assert slot_for(wednesday, 6, 18, 30) == datetime(2026, 12, 13, 18, 30, tzinfo=berlin)
    assert week_key(date(2026, 12, 7)) == "2026-W50"
    assert week_key(date(2027, 1, 1)) == "2026-W53"


class Sent:
    def __init__(self, fail: int = 0) -> None:
        self.calls: list[tuple[str, Digest, str, str]] = []
        self.fail = fail

    def __call__(self, receiver, secrets, digest, week, owner) -> None:  # type: ignore[no-untyped-def]
        if self.fail:
            self.fail -= 1
            raise DeliveryError("Gegenstelle antwortet mit HTTP 503")
        self.calls.append((receiver.name, digest, week, owner))


def runner(stores: Stores, tmp_path: Path, sent: Sent, alerts=None) -> WeeklyRunner:  # type: ignore[no-untyped-def]
    settings = load_settings({**base_env(tmp_path), "BASE_URL": "https://portal.example.test"})
    return WeeklyRunner(
        stores.database,
        settings,
        receivers=stores.receivers,
        user_receivers=stores.user_receivers,
        subscriptions=stores.subscriptions,
        alerts=alerts if alerts is not None else (lambda: []),
        send=sent,
    )


@pytest.fixture
def stores(tmp_path: Path) -> Stores:
    return Stores(tmp_path)


def _weekly_user(stores: Stores, **extra: object) -> tuple[int, int]:
    user_id = stores.user("leitung", apps=("licenses",))
    own = stores.user_receivers.add_for(user_id, ReceiverInput("Hook", KIND_WEBHOOK, url=HOOK))
    stores.subscriptions.add(
        SubscriptionInput("lizenzen", mode=MODE_WEEKLY, **extra),  # type: ignore[arg-type]
        created_by="leitung",
        user_id=user_id,
        user_receiver_id=own,
    )
    return user_id, own


def test_due_once_on_the_day_with_retry(stores: Stores, tmp_path: Path) -> None:
    _weekly_user(stores)
    stores.licenses.save_license(
        LicenseInput(product="Editor", ends_on=MONDAY_7.date() + timedelta(days=30))
    )
    sent = Sent(fail=1)
    weekly = runner(stores, tmp_path, sent)
    # Vor 07:00 und an einem anderen Tag nichts.
    assert weekly.run_due(MONDAY_7 - timedelta(minutes=1)) is None
    assert weekly.run_due(MONDAY_7 + timedelta(days=1)) is None
    # Erster Versuch scheitert und steht im Protokoll, ohne Adresse.
    assert weekly.run_due(MONDAY_7) == "0 gesendet, 0 ohne Inhalt, 1 gescheitert"
    [run] = weekly.log.recent()
    assert (run.week, run.ok, run.attempts) == ("2026-W50", False, 1)
    assert "hook.example.test" not in run.summary
    # Neuer Versuch erst nach 30 Minuten, dann einmal und nicht wieder.
    assert weekly.run_due(MONDAY_7 + timedelta(minutes=10)) is None
    assert (
        weekly.run_due(MONDAY_7 + timedelta(minutes=31))
        == "1 gesendet, 0 ohne Inhalt, 0 gescheitert"
    )
    assert weekly.run_due(MONDAY_7 + timedelta(hours=3)) is None
    [run] = weekly.log.recent()
    assert (run.ok, run.attempts) == (True, 2)
    [(name, digest, week, owner)] = sent.calls
    assert (name, week, owner) == ("Hook", "2026-W50", "leitung")
    assert "Lizenz Editor: läuft ab am 06.01.2027 (in 30 Tagen)" in digest.text()


def test_empty_digest_is_not_sent_and_rights_count(stores: Stores, tmp_path: Path) -> None:
    user_id, own = _weekly_user(stores)
    other = stores.user("ohne", apps=("systems",))
    other_receiver = stores.user_receivers.add_for(
        other, ReceiverInput("Hook", KIND_WEBHOOK, url=HOOK)
    )
    stores.subscriptions.add(
        SubscriptionInput("lizenzen", mode=MODE_WEEKLY),
        created_by="admin",
        user_id=other,
        user_receiver_id=other_receiver,
    )
    stores.subscriptions.add(
        SubscriptionInput("lizenzen", mode=MODE_NOW),
        created_by="x",
        user_id=user_id,
        user_receiver_id=own,
    )
    sent = Sent()
    weekly = runner(stores, tmp_path, sent)
    # Nur das Ziel von „leitung“: „ohne“ darf Lizenzen nicht sehen, „sofort“ zählt nicht.
    assert [t.key for t in weekly.targets()] == [f"benutzer-{user_id}-ziel-{own}"]
    assert weekly.run_due(MONDAY_7) == "0 gesendet, 1 ohne Inhalt, 0 gescheitert"
    assert sent.calls == []


def test_admin_target_gets_one_message_and_send_now_keeps_the_schedule(
    stores: Stores, tmp_path: Path
) -> None:
    target = stores.receivers.add(ReceiverInput("Leitstand", KIND_WEBHOOK, url=HOOK))
    for area in ("lizenzen", "server"):
        stores.subscriptions.add(
            SubscriptionInput(area, mode=MODE_WEEKLY),
            created_by="admin",
            monitor_receiver_id=target,
        )
    alerts = [alert("DienstSteht", "critical", bereich="server", server_id="3")]
    sent = Sent()
    weekly = runner(stores, tmp_path, sent, alerts=lambda: alerts)
    assert (
        weekly.send_now(MONDAY_7 - timedelta(days=2)) == "1 gesendet, 0 ohne Inhalt, 0 gescheitert"
    )
    assert weekly.run_due(MONDAY_7) == "1 gesendet, 0 ohne Inhalt, 0 gescheitert"
    assert len(sent.calls) == 2
    digest = sent.calls[0][1]
    assert [s.title for s in digest.sections] == ["Server: offene Alarme"]
    assert sent.calls[0][3] == "Leitstand"


# --- Inhalt ------------------------------------------------------------------------------------


def test_matching_follows_the_route_semantics() -> None:
    group = subscription(area="ad", objects=(("gruppe", "DOM\\Admins"),))
    assert matches(group, {"bereich": "ad", "domain": "DOM", "group": "Admins"})
    assert not matches(group, {"bereich": "ad", "domain": "DOM", "group": "Andere"})
    certs = subscription(
        area="zertifikate", objects=(("server", "4"),), tenants=("A",), team="Betrieb"
    )
    labels = {
        "bereich": "zertifikate",
        "server_id": frozenset({"3", "4"}),
        "mandanten": "|A|B|",
        "sachgebiet": "Betrieb",
    }
    assert matches(certs, labels)
    assert not matches(certs, {**labels, "sachgebiet": "Andere"})
    assert not matches(certs, {**labels, "mandanten": "|B|"})
    assert matches(certs, {**labels, "mandanten": frozenset({"A"})})
    assert not matches(certs, {**labels, "bereich": "server"})
    licenses = subscription(objects=(("pool", "2"),))
    assert matches(licenses, {"bereich": "lizenzen", "pool": "pool-2", "objekt": "lizenz-9"})
    assert not matches(licenses, {"bereich": "lizenzen", "objekt": "lizenz-2"})


def test_sections_filter_severity_and_cap_lines() -> None:
    alerts = [
        alert("LizenzLaeuftAb", "warning", bereich="lizenzen", objekt="lizenz-1"),
        alert("LizenzUeberbucht", "critical", True, bereich="lizenzen", objekt="lizenz-1"),
        alert("DienstSteht", "critical", bereich="server"),
    ]
    facts = Facts(alerts=alerts)
    [section] = sections_for(subscription(), facts)
    assert [line.text for line in section.lines] == [
        "kritisch: LizenzUeberbucht Zusammenfassung (quittiert)",
        "Warnung: LizenzLaeuftAb Zusammenfassung",
    ]
    assert section.lines[0].link == "https://portal.example.test/LizenzUeberbucht"
    [critical] = sections_for(subscription(min_severity="critical"), facts)
    assert critical.title == "Lizenzen und Zugänge: offene Alarme (nur kritisch)"
    assert len(critical.lines) == 1
    many = [
        Upcoming("lizenzen", "Ablauf", {"bereich": "lizenzen"}, Line(f"Eintrag {n}"), f"{n:03d}")
        for n in range(MAX_LINES + 5)
    ]
    [preview] = sections_for(subscription(), Facts(upcoming=many))
    assert len(preview.lines) == MAX_LINES
    assert preview.more == 5
    unreachable = sections_for(subscription(), Facts(alert_problem="Alertmanager nicht erreichbar"))
    assert unreachable[0].lines[0].text == "nicht verfügbar: Alertmanager nicht erreichbar"


def test_upcoming_from_the_tables(stores: Stores) -> None:
    today = MONDAY_7.date()
    soon = stores.licenses.save_license(
        LicenseInput(product="Editor", ends_on=today + timedelta(days=10), team="Arbeitsplatz")
    )
    stores.licenses.save_license(LicenseInput(product="Fern", ends_on=today + timedelta(days=200)))
    stores.licenses.save_license(LicenseInput(product="Alt", ends_on=today - timedelta(days=1)))
    token = stores.licenses.save_credential(
        CredentialInput(name="svc_backup", expires_on=today + timedelta(days=1))
    )
    with stores.database.transaction() as conn:
        conn.execute("INSERT INTO adwatch_groups (id, domain, name) VALUES (1, 'DOM', 'Admins')")
        conn.execute(
            "INSERT INTO adwatch_changes (group_id, at, kind, sam, display_name)"
            " VALUES (1, '2026-12-05T10:00:00Z', 'added', 'neu', 'Neu Person'),"
            " (1, '2026-11-01T10:00:00Z', 'removed', 'alt', '')"
        )
    items = collect_upcoming(
        stores.database,
        today=today,
        now=MONDAY_7,
        base_url="https://portal.example.test",
        enabled=lambda app: True,
    )
    texts = {item.line.text: item for item in items}
    editor = texts["Lizenz Editor: läuft ab am 17.12.2026 (in 10 Tagen)"]
    assert editor.labels == {
        "bereich": "lizenzen",
        "objekt": f"lizenz-{soon}",
        "sachgebiet": "Arbeitsplatz",
    }
    assert editor.line.link == f"https://portal.example.test/licenses/licenses/{soon}"
    assert (
        texts["Zugang svc_backup: läuft ab am 08.12.2026 (morgen)"].labels["objekt"]
        == f"zugang-{token}"
    )
    assert "DOM\\Admins: neu (Neu Person) aufgenommen am 05.12.2026" in texts
    assert len(items) == 3
    assert (
        collect_upcoming(
            stores.database, today=today, now=MONDAY_7, base_url="", enabled=lambda app: False
        )
        == []
    )


# --- Darstellung und Versand -----------------------------------------------------------------


def _digest() -> Digest:
    return Digest(
        title="Wochenübersicht Portal: KW 50/2026",
        intro="Stand 07.12.2026 07:00.",
        sections=(
            Section(
                "lizenzen",
                "Lizenzen und Zugänge: offene Alarme",
                (
                    Line(
                        "Warnung: <b>*fett*</b> [x](y)",
                        "https://portal.example.test/a?b=1&c=2",
                        "warning",
                    ),
                ),
                more=2,
            ),
        ),
        base_url="https://portal.example.test",
    )


def test_formats_escape_their_markup() -> None:
    digest = _digest()
    text = digest.text()
    assert "- Warnung: <b>*fett*</b> [x](y) <https://portal.example.test/a?b=1&c=2>" in text
    assert "- … und 2 weitere" in text
    assert "https://portal.example.test/account/notifications" in text
    page = digest.html()
    assert "&lt;b&gt;" in page
    assert 'href="https://portal.example.test/a?b=1&amp;c=2"' in page
    card = digest.teams()["attachments"][0]["content"]  # type: ignore[index]
    lines = card["body"][3]["text"]
    assert "\\*fett\\*" in lines
    assert "\\[x\\]\\(y\\)" in lines
    hook = digest.webhook("2026-W50", "leitung")
    assert hook["type"] == "portal.weekly"
    assert hook["text"] == digest.intro  # seit 3.63.1
    assert hook["sections"][0]["items"][0]["severity"] == "warning"  # type: ignore[index]
    assert not Digest("t", "i", (Section("a", "s", ()),)).text().count("- ")


class _Hook(BaseHTTPRequestHandler):
    status = 200
    seen: ClassVar[list[tuple[str, str, dict]]] = []

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers["Content-Length"]))
        _Hook.seen.append((self.path, self.headers.get("Authorization", ""), json.loads(body)))
        self.send_response(_Hook.status)
        self.end_headers()

    def log_message(self, format: str, *args: object) -> None:
        pass


def test_post_json_reports_status_without_the_address() -> None:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Hook)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}/hook?sig={SECRET}"
    try:
        _Hook.status = 204
        post_json(url, {"a": 1}, "tok-123")
        assert _Hook.seen[-1] == (f"/hook?sig={SECRET}", "Bearer tok-123", {"a": 1})
        _Hook.status = 500
        with pytest.raises(DeliveryError) as caught:
            post_json(url, {"a": 1})
        assert str(caught.value) == "Gegenstelle antwortet mit HTTP 500"
    finally:
        server.shutdown()
        server.server_close()
    with pytest.raises(DeliveryError) as caught:
        post_json(url, {"a": 1})
    assert SECRET not in str(caught.value)
    assert "127.0.0.1" not in str(caught.value)
    with pytest.raises(DeliveryError, match="kein Mailserver"):
        send_email(None, ["a@example.test"], "s", "t", "<p>t</p>")


def test_teams_and_webhook_targets_get_their_format(
    stores: Stores, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import infraportal.notifications.digest as digest_module

    settings = load_settings(base_env(tmp_path))
    calls: list[tuple[str, dict, str]] = []

    def fake_post(url: str, payload: dict, token: str = "") -> None:
        calls.append((url, payload, token))

    monkeypatch.setattr(digest_module, "post_json", fake_post)
    send = digest_module.send_digest(settings)
    teams = stores.receivers.get(stores.receivers.add(ReceiverInput("Kanal", KIND_TEAMS, url=HOOK)))
    hook = stores.receivers.get(
        stores.receivers.add(ReceiverInput("Hook", KIND_WEBHOOK, url=HOOK, token="tok-9"))
    )
    mail = stores.receivers.get(
        stores.receivers.add(ReceiverInput("Mail", KIND_EMAIL, address="a@example.test"))
    )
    send(teams, stores.receivers.secrets, _digest(), "2026-W50", "x")
    send(hook, stores.receivers.secrets, _digest(), "2026-W50", "x")
    with pytest.raises(DeliveryError, match="kein Mailserver"):
        send(mail, stores.receivers.secrets, _digest(), "2026-W50", "x")
    assert calls[0][0] == HOOK
    assert calls[0][1]["type"] == "message"
    assert calls[0][2] == ""
    assert calls[1][1]["type"] == "portal.weekly"
    assert calls[1][2] == "tok-9"


def test_alertmanager_problem_is_named_not_raised(stores: Stores, tmp_path: Path) -> None:
    _weekly_user(stores)

    def broken() -> list[Alert]:
        raise BundleError("Alertmanager nicht erreichbar (URLError)")

    sent = Sent()
    weekly = runner(stores, tmp_path, sent, alerts=broken)
    assert weekly.run_due(MONDAY_7) == "1 gesendet, 0 ohne Inhalt, 0 gescheitert"
    assert "nicht verfügbar: Alertmanager nicht erreichbar (URLError)" in sent.calls[0][1].text()


# --- Schema und Seiten -----------------------------------------------------------------------


def test_migration_63_from_a_database_with_data(tmp_path: Path) -> None:
    path = tmp_path / "portal.sqlite3"
    stamp = "2026-12-01T00:00:00Z"
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("PRAGMA foreign_keys = ON")
        for script in _MIGRATIONS[:62]:
            for statement in _split_statements(script):
                conn.execute(statement)
        conn.execute("PRAGMA user_version = 62")
        conn.execute(
            "INSERT INTO monitor_receivers (name, kind, address, created_at, updated_at)"
            " VALUES ('Betrieb', 'email', 'b@example.test', ?, ?)",
            (stamp, stamp),
        )
        conn.execute(
            "INSERT INTO user_subscriptions (monitor_receiver_id, area, mode, created_at,"
            " updated_at) VALUES (1, 'server', 'woechentlich', ?, ?)",
            (stamp, stamp),
        )
    database = Database(path)
    database.migrate()
    assert database.schema_version() == len(_MIGRATIONS) >= 63
    with database.connect() as conn:
        assert conn.execute("SELECT mode FROM user_subscriptions").fetchone()[0] == "woechentlich"
        assert conn.execute("SELECT COUNT(*) FROM notification_digests").fetchone()[0] == 0


@pytest.fixture
def portal(tmp_path: Path):
    settings = load_settings(base_env(tmp_path))
    with make_client(settings) as client:
        yield client, Stores(tmp_path)


def test_preview_and_send_now_pages(portal, monkeypatch: pytest.MonkeyPatch) -> None:
    import infraportal.notifications.digest as digest_module

    def unreachable(url: str, payload: object, token: str = "") -> None:
        raise DeliveryError("Gegenstelle nicht erreichbar (URLError)")

    monkeypatch.setattr(digest_module, "post_json", unreachable)
    client, stores = portal
    user_id, own = _weekly_user(stores)
    stores.licenses.save_license(
        LicenseInput(product="Editor", ends_on=date.today() + timedelta(days=20))
    )
    assert login(client, "leitung", OTHER).status_code == 303
    page = client.get("/account/notifications/weekly")
    assert page.status_code == 200
    assert "Lizenz Editor: läuft ab am" in page.text
    assert "Montag, 07:00 Uhr" in page.text
    assert 'href="/account/notifications/weekly"' in client.get("/account/notifications").text
    token = csrf_from(client.get("/account").text)
    assert (
        client.post("/admin/notifications/weekly/send", data={"csrf_token": token}).status_code
        == 403
    )
    client.post("/logout", data={"csrf_token": token})
    assert login(client).status_code == 303
    token = csrf_from(client.get("/account").text)
    assert client.post("/admin/notifications/weekly/send", data={}).status_code == 403
    answer = client.post(
        "/admin/notifications/weekly/send", data={"csrf_token": token}, follow_redirects=False
    )
    target = "/admin/notifications?msg=notif_weekly_sent#wochenuebersicht"
    assert answer.headers["location"].endswith(target)
    overview = client.get("/admin/notifications").text
    assert "Wochenübersicht" in overview
    assert "Hook (leitung)" in overview
    # Der Versand scheitert hier; das Protokoll nennt den Grund, nie die Adresse.
    assert "gescheitert" in overview
    assert "hook.example.test" not in overview
    assert "abo-geheim" not in overview
    with stores.database.connect() as conn:
        actions = [row[0] for row in conn.execute("SELECT action FROM audit_log")]
    assert "Benachrichtigung: Wochenübersicht jetzt senden" in actions
    del user_id, own


def test_replace_keeps_weekly_settings(tmp_path: Path) -> None:
    settings = load_settings(
        {**base_env(tmp_path), "MONITORING_WEEKLY_DAY": "2", "MONITORING_WEEKLY_TIME": "18:15"}
    )
    stores = Stores(tmp_path)
    weekly = WeeklyRunner(
        stores.database,
        replace(settings),
        receivers=stores.receivers,
        user_receivers=stores.user_receivers,
        subscriptions=stores.subscriptions,
        alerts=lambda: [],
    )
    assert weekly.schedule_text() == "Mittwoch, 18:15 Uhr"
    assert weekly.next_slot(MONDAY_7).weekday() == 2
