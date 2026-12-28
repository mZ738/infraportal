"""Seit 3.63.0: Hinweise an die Ziele eines Alarms und „Ich kümmere mich“.

Wer einen Befund klärt, einen Alarm quittiert, annimmt oder
abgibt, löst einen Hinweis an dieselben Ziele aus, die den Alarm bekommen (mit Grund und, beim
Quittieren, der Dauer). „Ich kümmere mich“ zeigt nur, wer sich kümmert: Der Alarm bleibt offen.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.alertnotes import ACKED, CLAIMED, CLEARED, RELEASED, AlertNote, AlertNotes
from infraportal.db import Database
from infraportal.monitoring import hints
from infraportal.monitoring.alertmanager import Alert, AlertmanagerClient
from infraportal.monitoring.alertmemory import FORGET_MINUTES, AlertMemory
from infraportal.monitoring.hints import ClaimStore, matching, message
from infraportal.monitoring.receivers import KIND_EMAIL, ReceiverInput, ReceiverStore
from infraportal.notifications.delivery import DeliveryError
from infraportal.notifications.store import UserReceiverStore
from infraportal.repository import ROLE_USER, ROLE_VIEWER, Repository
from infraportal.secretstore import SecretBox
from infraportal.web import create_app

from ..conftest import base_env, csrf_from, load_settings_api, login, name_person

OTHER = "Ein-anderes-Passwort-2026!"
NOW = datetime.now(UTC).replace(microsecond=0)


def alert(fingerprint: str = "abc", name: str = "DienstSteht", **more: object) -> Alert:
    labels = {"alertname": name, "severity": "critical", "server": "app01", "server_id": "1"}
    labels.update(more.pop("labels", {}))  # type: ignore[arg-type]
    return Alert(
        fingerprint=fingerprint,
        labels=labels,
        annotations={"summary": f"{name} auf app01", "url": "https://portal.example.test/x"},
        starts_at=NOW - timedelta(hours=2),
        state="active",
        silenced_by=(),
        inhibited_by=(),
        receivers=more.pop("receivers", ("ziel-1",)),  # type: ignore[arg-type]
    )


def env_of(tmp_path: Path) -> dict[str, str]:
    return {
        **base_env(tmp_path),
        "MONITORING_CONFIG_DIR": str(tmp_path / "monitoring"),
        "MONITORING_PROMETHEUS_URL": "http://127.0.0.1:1",
        "MONITORING_ALERTMANAGER_URL": "http://127.0.0.1:1",
        "MONITORING_SCRAPE_URL": "http://127.0.0.1:1/api/v1/monitoring/metrics",
    }


# --- Welcher Alarm, welcher Text ---------------------------------------------------------------


def test_a_note_finds_its_alert_by_fingerprint_or_by_rule_and_labels() -> None:
    alerts = [
        alert("a"),
        alert("b", "AdGruppeGeaendert", labels={"domain": "firma.test", "group": "GRUPPE-ADMINS"}),
        alert("c", "AdGruppeGeaendert", labels={"domain": "firma.test", "group": "Gruppe-Backup"}),
    ]
    assert [a.fingerprint for a in matching(alerts, AlertNote(CLAIMED, "x", fingerprint="a"))] == [
        "a"
    ]
    by_labels = AlertNote(
        CLEARED,
        "x",
        alertname="AdGruppeGeaendert",
        match={"domain": "Firma.Test", "group": "gruppe-admins"},
    )
    assert [a.fingerprint for a in matching(alerts, by_labels)] == ["b"]
    assert matching(alerts, AlertNote(CLEARED, "x")) == []
    assert matching(alerts, AlertNote(CLEARED, "x", fingerprint="zzz")) == []


def test_the_message_names_who_why_and_how_long(tmp_path: Path) -> None:
    settings = load_settings_api({**env_of(tmp_path), "BASE_URL": "https://portal.example.test"})
    cleared = message(
        AlertNote(CLEARED, "anna", reason="Wartung, nachgeholt"), alert(), NOW, settings
    )
    assert cleared.title == "Geklärt: DienstSteht auf app01"
    assert "anna hat den Befund am" in cleared.intro
    assert "Grund: Wartung, nachgeholt" in cleared.intro
    # Seit 3.63.1 auch an einen Webhook: Der Grund stand nur im Text, den das JSON nicht trug.
    assert "Grund: Wartung, nachgeholt" in str(cleared.webhook("2026-12-15", "anna")["text"])
    assert cleared.kind == "portal.alert.cleared"
    until = NOW + timedelta(hours=24)
    acked = message(AlertNote(ACKED, "bernd", reason="", until=until), alert(), NOW, settings)
    local = until.astimezone(settings.display_timezone)
    assert acked.title == f"Quittiert (bis {local:%d.%m.%Y %H:%M}): DienstSteht auf app01"
    assert "Ohne Angabe eines Grundes." in acked.intro
    forever = message(
        AlertNote(ACKED, "bernd", reason="Altsystem", forever=True), alert(), NOW, settings
    )
    assert forever.title.startswith("Quittiert (unbegrenzt):")
    assert "Grund: Altsystem" in forever.intro
    claimed = message(AlertNote(CLAIMED, "carl", previous="anna"), alert(), NOW, settings)
    assert claimed.title == "In Arbeit: DienstSteht auf app01"
    assert "carl kümmert sich seit" in claimed.intro
    assert "Übernommen von anna." in claimed.intro
    released = message(AlertNote(RELEASED, "carl"), alert(), NOW, settings)
    assert released.title == "Wieder frei: DienstSteht auf app01"
    # Text und Verweis für jede Art des Ziels.
    assert "DienstSteht auf app01 <https://portal.example.test/x>" in cleared.text()
    assert "https://portal.example.test/monitoring/" in cleared.text()
    assert cleared.webhook("2026-12-15", "anna")["type"] == "portal.alert.cleared"
    assert not cleared.empty


# --- Wer ihn bekommt ---------------------------------------------------------------------------


class Outbox:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str, str]] = []
        self.fail: set[str] = set()

    def __call__(self, receiver, secrets, digest, key, owner) -> None:  # type: ignore[no-untyped-def]
        if receiver.name in self.fail:
            raise DeliveryError("Mailserver nicht erreichbar (TimeoutError)")
        self.sent.append((receiver.name, digest.title, owner))


def test_the_note_goes_to_the_receivers_of_the_alert_and_to_nobody_else(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = load_settings_api(env_of(tmp_path))
    database = Database(settings.database_path)
    database.migrate()
    box = SecretBox(tmp_path / "portal.key")
    admin = ReceiverStore(database, lambda: box)
    own = UserReceiverStore(database, lambda: box)
    first = admin.add(ReceiverInput("Betrieb", KIND_EMAIL, address="betrieb@example.test"))
    admin.add(ReceiverInput("Leitung", KIND_EMAIL, address="leitung@example.test"))
    off = admin.add(ReceiverInput("Aus", KIND_EMAIL, address="aus@example.test", enabled=False))
    user = Repository(database).create_user("dora", OTHER, ROLE_USER, apps=["monitoring"])
    mine = own.add_for(user.id, ReceiverInput("Dora privat", KIND_EMAIL, address="d@example.test"))
    names = (
        f"ziel-{first}",
        f"ziel-{off}",
        f"benutzer-{user.id}-ziel-{mine}",
        f"benutzer-{user.id + 5}-ziel-{mine}",  # passt zu keinem Ziel dieses Benutzers
        "ziel-999",
        f"ziel-{first}-test",
        "keiner",
    )
    current = [alert("abc", receivers=names), alert("zzz", receivers=("ziel-2",))]
    monkeypatch.setattr(AlertmanagerClient, "alerts", lambda self: list(current))
    outbox = Outbox()
    service = hints.HintService(
        settings,
        AlertmanagerClient(settings.monitoring.alertmanager_url),
        admin,
        own,
        deliver=outbox,
        spawn=lambda work: work(),
    )
    assert service.send(AlertNote(CLAIMED, "dora", fingerprint="abc")) == 2
    assert sorted(outbox.sent) == [
        ("Betrieb", "In Arbeit: DienstSteht auf app01", "dora"),
        ("Dora privat", "In Arbeit: DienstSteht auf app01", "dora"),
    ]
    # Ein Ziel, das scheitert, hält das andere nicht auf; ohne Alarm geht nichts raus.
    outbox.sent.clear()
    outbox.fail = {"Betrieb"}
    assert service.send(AlertNote(CLAIMED, "dora", fingerprint="abc")) == 1
    assert [name for name, _, _ in outbox.sent] == ["Dora privat"]
    outbox.sent.clear()
    assert service.send(AlertNote(CLEARED, "dora", alertname="Fehlt", match={})) == 0
    assert outbox.sent == []


def test_notes_without_a_listener_and_a_failing_listener_do_no_harm() -> None:
    notes = AlertNotes()
    notes.announce(AlertNote(CLAIMED, "x"))

    def broken(note: AlertNote) -> None:
        raise RuntimeError("kaputt")

    notes.connect(broken)
    notes.announce(AlertNote(CLAIMED, "x"))


# --- „Ich kümmere mich“ ------------------------------------------------------------------------


def test_a_claim_is_shown_with_the_alert_and_ends_with_it(tmp_path: Path) -> None:
    database = Database(tmp_path / "portal.sqlite3")
    database.migrate()
    memory, claims = AlertMemory(database), ClaimStore(database)
    memory.observe([alert("a"), alert("b")], NOW, forget=True)
    claims.claim("a", "anna", NOW)
    seen = {a.fingerprint: a for a in memory.observe([alert("a"), alert("b")], NOW)}
    assert (seen["a"].claimed_by, seen["a"].claimed_at) == ("anna", NOW)
    assert seen["b"].claimed_by == ""
    claims.claim("a", "bernd", NOW + timedelta(minutes=5))
    assert claims.get("a").username == "bernd"  # type: ignore[union-attr]
    # Der Alarm ist weg: Nach der Frist verschwindet auch die Annahme.
    memory.observe([alert("b")], NOW + timedelta(minutes=FORGET_MINUTES + 1), forget=True)
    assert claims.get("a") is None
    assert claims.release("a") is False


@pytest.fixture
def portal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Portal mit Bündel; Alertmanager und Versand sind ersetzt, der Versand läuft sofort."""
    settings = load_settings_api(env_of(tmp_path))
    database = Database(settings.database_path)
    database.migrate()
    box = SecretBox(tmp_path / "portal.key")
    target = ReceiverStore(database, lambda: box).add(
        ReceiverInput("Betrieb", KIND_EMAIL, address="betrieb@example.test")
    )
    current = [alert("abc", receivers=(f"ziel-{target}",))]
    outbox = Outbox()
    monkeypatch.setattr(AlertmanagerClient, "alerts", lambda self: list(current))
    monkeypatch.setattr(AlertmanagerClient, "silences", lambda self: [])
    monkeypatch.setattr(hints, "send_digest", lambda settings: outbox)
    monkeypatch.setattr(hints, "_in_thread", lambda work: work())
    with TestClient(create_app(settings, start_scheduler=False)) as client:
        yield client, settings, outbox, current


def user(client: TestClient, settings, name: str, role: str = ROLE_USER) -> str:
    Repository(Database(settings.database_path)).create_user(name, OTHER, role, apps=["monitoring"])
    client.cookies.clear()  # ein weiterer Benutzer im selben Test: frische Sitzung
    assert login(client, name, OTHER).status_code == 303
    return csrf_from(client.get("/account").text)


def audit(settings) -> list[tuple[str, str]]:
    with closing(sqlite3.connect(settings.database_path)) as conn:
        return conn.execute(
            "SELECT action, target FROM audit_log WHERE action LIKE 'Alarm %' ORDER BY id"
        ).fetchall()


def post(client: TestClient, path: str, **data: str) -> str:
    answer = client.post(path, data=data, follow_redirects=False)
    assert answer.status_code == 303, answer.status_code
    return answer.headers["location"]


def test_taking_over_and_handing_back_an_alert(portal) -> None:  # type: ignore[no-untyped-def]
    client, settings, outbox, _ = portal
    claim = "/monitoring/alerts/abc/claim"
    token = user(client, settings, "anna")
    page = client.get("/monitoring/").text
    assert ">Ich kümmere mich</button>" in page
    assert "in Arbeit bei" not in page
    assert post(client, claim, csrf_token=token).endswith("/monitoring/?msg=claimed")
    page = client.get("/monitoring/").text
    assert "in Arbeit bei <strong>anna</strong>" in page
    assert ">Abgeben</button>" in page
    # Noch einmal annehmen ändert nichts und meldet nichts.
    post(client, claim, csrf_token=token)
    assert [title for _, title, _ in outbox.sent] == ["In Arbeit: DienstSteht auf app01"]
    # Ein anderer sieht „Übernehmen“ und kann nicht für anna abgeben.
    token = user(client, settings, "bernd")
    assert ">Übernehmen</button>" in client.get("/monitoring/").text
    assert "msg=claim_failed" in post(client, claim, csrf_token=token, release="1")
    post(client, claim, csrf_token=token)
    shown = name_person(settings.database_path, "bernd", "Beispiel, Bernd")
    page = client.get("/monitoring/").text
    assert f"in Arbeit bei <strong>{shown}</strong>" in page
    # Der Knopf hängt weiter am gespeicherten Anmeldenamen.
    assert ">Abgeben</button>" in page
    assert "msg=released" in post(client, claim, csrf_token=token, release="1")
    assert "in Arbeit bei" not in client.get("/monitoring/").text
    assert [(title, by) for _, title, by in outbox.sent] == [
        ("In Arbeit: DienstSteht auf app01", "anna"),
        ("In Arbeit: DienstSteht auf app01", "bernd"),
        ("Wieder frei: DienstSteht auf app01", "bernd"),
    ]
    assert audit(settings) == [
        ("Alarm annehmen", "DienstSteht auf app01"),
        ("Alarm annehmen", "DienstSteht auf app01 (übernommen von anna)"),
        ("Alarm abgeben", "DienstSteht auf app01"),
    ]
    # Ein Alarm, den es nicht mehr gibt.
    assert "msg=claim_failed" in post(client, "/monitoring/alerts/weg/claim", csrf_token=token)


def test_read_only_users_cannot_claim(portal) -> None:  # type: ignore[no-untyped-def]
    client, settings, outbox, _ = portal
    token = user(client, settings, "liest", ROLE_VIEWER)
    assert ">Ich kümmere mich</button>" not in client.get("/monitoring/").text
    answer = client.post("/monitoring/alerts/abc/claim", data={"csrf_token": token})
    assert answer.status_code == 403
    assert outbox.sent == []


def test_acknowledging_tells_the_receivers_why_and_how_long(
    portal, monkeypatch: pytest.MonkeyPatch
) -> None:  # type: ignore[no-untyped-def]
    client, settings, outbox, _ = portal
    monkeypatch.setattr(
        AlertmanagerClient,
        "create_silence",
        lambda self, matchers, *, hours, created_by, comment, starts_at=None: "s1",
    )
    token = user(client, settings, "anna")
    ack = "/monitoring/alerts/abc/ack"
    assert "msg=acked" in post(client, ack, csrf_token=token, hours="24", comment="Ersatz bestellt")
    assert "msg=acked" in post(client, ack, csrf_token=token, hours="0", comment="Altsystem")
    assert "msg=ack_reason" in post(client, ack, csrf_token=token, hours="0", comment="")
    titles = [title for _, title, _ in outbox.sent]
    assert len(titles) == 2
    assert titles[0].startswith("Quittiert (bis ")
    assert titles[1] == "Quittiert (unbegrenzt): DienstSteht auf app01"


# --- „Geklärt“ aus den Anwendungen -------------------------------------------------------------


def test_clearing_in_an_application_tells_the_receivers_of_its_alert(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ..automic.fake import TOKEN, URL
    from ..automic.test_web import fill
    from ..systems.conftest import AUTH, REPORT, report
    from ..systems.conftest import TOKEN as API_TOKEN

    settings = load_settings_api(
        {
            **env_of(tmp_path),
            "API_TOKEN": API_TOKEN,
            "AUTOMIC_URL": URL,
            "AUTOMIC_CLIENT": "100",
            "AUTOMIC_TOKEN": TOKEN,
        }
    )
    database = Database(settings.database_path)
    database.migrate()
    box = SecretBox(tmp_path / "portal.key")
    target = ReceiverStore(database, lambda: box).add(
        ReceiverInput("Betrieb", KIND_EMAIL, address="betrieb@example.test")
    )
    to = (f"ziel-{target}",)
    current = [
        alert("r1", "UnerwarteterNeustart", receivers=to),
        alert("r2", "UnerwarteterNeustart", labels={"server_id": "77"}, receivers=to),
        alert("j1", "AutomicJobFehler", labels={"name": "JOBS.FEHLER"}, receivers=to),
    ]
    outbox = Outbox()
    monkeypatch.setattr(AlertmanagerClient, "alerts", lambda self: list(current))
    monkeypatch.setattr(AlertmanagerClient, "silences", lambda self: [])
    monkeypatch.setattr(hints, "send_digest", lambda settings: outbox)
    monkeypatch.setattr(hints, "_in_thread", lambda work: work())
    fill(settings)
    moment = (NOW - timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    events = [{"time": moment, "id": "41", "source": "Microsoft-Windows-Kernel-Power"}]
    with TestClient(
        create_app(settings, start_scheduler=False), base_url="https://portal.example.test"
    ) as client:
        data = report(name="web01", fqdn="web01.firma.example", events=events)
        assert client.post(REPORT, json=data, headers=AUTH).status_code < 300
        assert login(client).status_code == 303
        token = csrf_from(client.get("/account").text)
        post(
            client,
            "/systems/systems/1/clear",
            csrf_token=token,
            kind="restart",
            reason="Stromausfall im Haus",
        )
        post(client, "/automic/geklaert", csrf_token=token, name="JOBS.FEHLER", reason="")
    assert [(name, title) for name, title, _ in outbox.sent] == [
        ("Betrieb", "Geklärt: UnerwarteterNeustart auf app01"),
        ("Betrieb", "Geklärt: AutomicJobFehler auf app01"),
    ]
