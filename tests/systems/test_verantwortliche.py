"""Seit 3.66.0: Verantwortliche am Server (Person, Vertretung, Freitext) und ihre Alarme."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.config import load_settings
from infraportal.db import Database
from infraportal.monitoring.config import MonitoringSettings
from infraportal.monitoring.generate import ALERTMANAGER_FILE, GenerateInputs, render_all
from infraportal.monitoring.receivers import KIND_WEBHOOK, ReceiverInput, ReceiverStore
from infraportal.monitoring.rules import RuleInputs
from infraportal.notifications import owner_levels
from infraportal.notifications.routing import Personal
from infraportal.notifications.store import UserReceiverStore
from infraportal.repository import ROLE_ADMIN, ROLE_USER, ROLE_VIEWER, Repository
from infraportal.secretstore import SecretBox
from infraportal.systems.owners import OwnerStore
from infraportal.systems.report_parse import parse_report
from infraportal.systems.repositories import SystemRepository
from infraportal.web import create_app

from ..conftest import base_env, csrf_from, login

OTHER = "Anderes-Passwort-123!"
HOOK = "https://hook.example.test/verantwortlich"


def _user(database: Database, name: str, role: str = ROLE_USER, apps=("systems",)) -> int:
    Repository(database).create_user(name, OTHER, role, apps=list(apps))
    with database.connect() as conn:
        return int(conn.execute("SELECT id FROM users WHERE username = ?", (name,)).fetchone()[0])


def _system(database: Database, name: str = "web01.example.test", team: str = "") -> int:
    report = parse_report(
        {"name": name, "fqdn": name, "os": {"family": "windows", "name": "Test"}, "software": []}
    )
    number = SystemRepository(database).store_report(report).system_id
    if team:
        with database.transaction() as conn:
            conn.execute(
                "INSERT INTO servers (system_id, name, team, created_at, updated_at)"
                " VALUES (?, ?, ?, '2026-12-01T00:00:00Z', '2026-12-01T00:00:00Z')",
                (number, name, team),
            )
    return number


@pytest.fixture
def database(tmp_path: Path) -> Database:
    db = Database(tmp_path / "portal.sqlite3")
    db.migrate()
    return db


def test_store_saves_reads_and_clears(database: Database) -> None:
    system = _system(database)
    anna = _user(database, "anna")
    ben = _user(database, "ben")
    store = OwnerStore(database)
    assert store.get(system).empty
    store.save(system, owner_id=anna, deputy_id=ben, note="Dienstleister X", by="admin")
    saved = store.get(system)
    assert (saved.owner, saved.deputy, saved.note) == ("anna", "ben", "Dienstleister X")
    assert saved.involves(ben)
    assert not saved.involves(999)
    assert store.systems_of(ben) == {system}
    assert store.all()[system].owner == "anna"
    with pytest.raises(ValueError, match="verschieden"):
        store.save(system, owner_id=anna, deputy_id=anna, note="", by="admin")
    with pytest.raises(ValueError, match="200"):
        store.save(system, owner_id=anna, deputy_id=None, note="x" * 201, by="admin")
    store.save(system, owner_id=None, deputy_id=None, note="", by="admin")
    assert store.get(system).empty
    with database.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM system_owners").fetchone()[0] == 0


def test_deleting_a_user_or_system_keeps_the_rest_consistent(database: Database) -> None:
    system = _system(database)
    anna = _user(database, "anna")
    ben = _user(database, "ben")
    store = OwnerStore(database)
    store.save(system, owner_id=anna, deputy_id=ben, note="", by="admin")
    Repository(database).delete_user("ben")
    assert store.get(system).deputy_id is None
    assert store.get(system).owner == "anna"
    with database.transaction() as conn:
        conn.execute("DELETE FROM systems WHERE id = ?", (system,))
    assert store.all() == {}


def test_only_users_who_see_the_server_can_be_chosen(database: Database) -> None:
    system = _system(database, team="Betrieb")
    admin = _user(database, "chefin", ROLE_ADMIN, apps=())
    free = _user(database, "frei")
    same = _user(database, "betrieb")
    other = _user(database, "fremd")
    _user(database, "lizenzen", apps=("licenses",))  # ohne Anwendung Systeme
    locked = _user(database, "gesperrt")
    users = Repository(database)
    users.set_teams("betrieb", ("Betrieb",), restricted=True)
    users.set_teams("fremd", ("Einkauf",), restricted=True)
    with database.transaction() as conn:
        conn.execute(
            "UPDATE users SET disabled_at = '2026-12-01T00:00:00Z' WHERE id = ?", (locked,)
        )
    store = OwnerStore(database)
    chosen = {uid for uid, _ in store.candidates(system)}
    assert chosen == {admin, free, same}
    with pytest.raises(ValueError, match="sehen"):
        store.save(system, owner_id=other, deputy_id=None, note="", by="admin")
    store.save(system, owner_id=same, deputy_id=free, note="", by="admin")
    # Später eingeschränkt: Die Route entfällt, der Eintrag bleibt sichtbar.
    users.set_teams("frei", ("Einkauf",), restricted=True)
    assert [(r.user_id, r.level) for r in store.routes()] == [(same, "warning")]


def test_levels_per_person(database: Database) -> None:
    system = _system(database)
    anna = _user(database, "anna")
    ben = _user(database, "ben")
    OwnerStore(database).save(system, owner_id=anna, deputy_id=ben, note="", by="admin")
    assert owner_levels.level(database, anna) == owner_levels.LEVEL_WARNING
    owner_levels.set_level(database, anna, owner_levels.LEVEL_CRITICAL)
    owner_levels.set_level(database, ben, owner_levels.LEVEL_OFF)
    assert [(r.user_id, r.level) for r in OwnerStore(database).routes()] == [(anna, "critical")]
    owner_levels.set_level(database, anna, owner_levels.LEVEL_WARNING)
    with database.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM owner_alert_levels").fetchone()[0] == 1
    with pytest.raises(ValueError, match="Stufe"):
        owner_levels.set_level(database, anna, "alles")


def test_alertmanager_routes_to_the_default_receiver(tmp_path: Path, database: Database) -> None:
    system = _system(database)
    anna = _user(database, "anna")
    ben = _user(database, "ben")
    nobody = _user(database, "ohne-ziel")
    box = SecretBox(tmp_path / "portal.key")
    receivers = UserReceiverStore(database, lambda: box)
    hook = receivers.add_for(anna, ReceiverInput("Hook", KIND_WEBHOOK, url=HOOK))
    off = receivers.add_for(ben, ReceiverInput("Aus", KIND_WEBHOOK, url=HOOK, enabled=False))
    store = OwnerStore(database)
    store.save(system, owner_id=anna, deputy_id=ben, note="", by="admin")
    other = _system(database, "db01.example.test")
    store.save(other, owner_id=nobody, deputy_id=anna, note="", by="admin")
    owner_levels.set_level(database, anna, owner_levels.LEVEL_CRITICAL)
    settings = MonitoringSettings(
        config_dir=str(tmp_path / "monitoring"),
        prometheus_url="http://prometheus:9090",
        alertmanager_url="http://alertmanager:9093",
        scrape_url="http://portal:8080/api/v1/monitoring/metrics",
    )
    personal = Personal(
        receivers=receivers.everything(),
        owners=[(r.server_id, r.user_id, r.level) for r in store.routes()],
    )
    rendered = render_all(
        GenerateInputs(
            settings=settings,
            rules=RuleInputs(settings, "https://portal.example.test", 30, True, False, False),
            receivers=ReceiverStore(database, lambda: box).list(),
            receiver_secrets=ReceiverStore(database, lambda: box).secrets,
            smtp=None,
            base_url="https://portal.example.test",
            personal=personal,
            user_receiver_secrets=receivers.secrets,
        )
    )
    data = json.loads(rendered.files[ALERTMANAGER_FILE].split("\n", 2)[2])
    routes = data["route"]["routes"]
    [block] = [r for r in routes if "routes" in r]
    mine = block["routes"]
    # Nur kritisch, je Server eine Route in einem Block, der weitere Empfänger zulässt.
    assert {r["receiver"] for r in mine} == {f"benutzer-{anna}-ziel-{hook}"}
    assert [r["matchers"] for r in mine] == [
        ['source="portal"', f'server_id="{system}"', 'severity="critical"'],
        ['source="portal"', f'server_id="{other}"', 'severity="critical"'],
    ]
    assert block["continue"] is True
    # Ausgeschaltetes Ziel und Person ohne Ziel: keine Route.
    assert not [r for r in routes if r["receiver"] == f"benutzer-{ben}-ziel-{off}"]
    assert not [r for r in routes if str(r["receiver"]).startswith(f"benutzer-{nobody}-")]
    # Hinweise betreffen höchstens die fehlenden Ziele der Verwaltung, nie die Benutzer.
    assert not [p for p in rendered.problems if "benutzer" in p.casefold()]


# --- Seiten ----------------------------------------------------------------------------------


@pytest.fixture
def portal(tmp_path: Path):
    settings = load_settings(base_env(tmp_path))
    with TestClient(create_app(settings, start_scheduler=False)) as client:
        database = Database(settings.database_path)
        database.migrate()
        yield client, database


def test_server_page_sets_owners_and_logs_it(portal) -> None:
    client, database = portal
    system = _system(database)
    anna = _user(database, "anna")
    ben = _user(database, "ben")
    assert login(client, "anna", OTHER).status_code == 303
    token = csrf_from(client.get("/account").text)
    page = client.get(f"/systems/systems/{system}").text
    assert "Verantwortliche ändern" in page
    assert '<option value="' + str(ben) + '">ben</option>' in page
    answer = client.post(
        f"/systems/systems/{system}/owners",
        data={"csrf_token": token, "owner": str(anna), "deputy": str(ben), "note": "  Team  X "},
        follow_redirects=False,
    )
    assert answer.status_code == 303
    assert "owners_saved" in answer.headers["location"]
    saved = OwnerStore(database).get(system)
    assert (saved.owner, saved.deputy, saved.note, saved.updated_by) == (
        "anna",
        "ben",
        "Team X",
        "anna",
    )
    page = client.get(f"/systems/systems/{system}?msg=owners_saved").text
    assert "Vertretung: ben" in page
    for bad in (
        {"owner": str(anna), "deputy": str(anna)},
        {"owner": "", "deputy": str(ben)},
        {"owner": "abc", "deputy": ""},
        {"owner": "99999", "deputy": ""},
    ):
        answer = client.post(
            f"/systems/systems/{system}/owners",
            data={"csrf_token": token, "note": "", **bad},
            follow_redirects=False,
        )
        assert "owners_invalid" in answer.headers["location"], bad
    assert OwnerStore(database).get(system).deputy == "ben"
    with database.connect() as conn:
        actions = [r["action"] for r in conn.execute("SELECT action FROM audit_log")]
    assert "Verantwortliche ändern" in actions


def test_readers_see_owners_but_cannot_change_them(portal) -> None:
    client, database = portal
    system = _system(database)
    anna = _user(database, "anna")
    OwnerStore(database).save(system, owner_id=anna, deputy_id=None, note="", by="admin")
    _user(database, "leser", ROLE_VIEWER)
    assert login(client, "leser", OTHER).status_code == 303
    token = csrf_from(client.get("/account").text)
    page = client.get(f"/systems/systems/{system}").text
    assert "anna" in page
    assert "Verantwortliche ändern" not in page
    answer = client.post(
        f"/systems/systems/{system}/owners",
        data={"csrf_token": token, "owner": "", "deputy": "", "note": ""},
        follow_redirects=False,
    )
    assert answer.status_code == 403
    assert OwnerStore(database).get(system).owner == "anna"


def test_list_filters_my_servers(portal) -> None:
    client, database = portal
    mine = _system(database, "web01.example.test")
    _system(database, "db01.example.test")
    anna = _user(database, "anna")
    OwnerStore(database).save(mine, owner_id=anna, deputy_id=None, note="", by="admin")
    assert login(client, "anna", OTHER).status_code == 303
    page = client.get("/systems/").text
    assert "db01.example.test" in page
    assert "Verantwortlich: anna" in page
    page = client.get("/systems/?mine=1").text
    assert "web01.example.test" in page
    assert "db01.example.test" not in page
    export = client.get("/systems/systems.csv?mine=1").text
    assert "web01.example.test" in export
    assert "db01.example.test" not in export
    assert "Verantwortlich" in export.splitlines()[0]


def test_notifications_page_sets_the_level(portal) -> None:
    client, database = portal
    anna = _user(database, "anna")
    _user(database, "nur-lizenzen", apps=("licenses",))
    assert login(client, "anna", OTHER).status_code == 303
    token = csrf_from(client.get("/account").text)
    page = client.get("/account/notifications").text
    assert "Alarme meiner Server" in page
    answer = client.post(
        "/account/notifications/servers",
        data={"csrf_token": token, "level": "critical"},
        follow_redirects=False,
    )
    assert answer.status_code == 303
    assert "notif_servers_saved" in answer.headers["location"]
    assert owner_levels.level(database, anna) == "critical"
    bad = client.post(
        "/account/notifications/servers",
        data={"csrf_token": token, "level": "alles"},
        follow_redirects=False,
    )
    assert bad.status_code == 400
    client.cookies.clear()
    assert login(client, "nur-lizenzen", OTHER).status_code == 303
    token = csrf_from(client.get("/account").text)
    assert "Alarme meiner Server" not in client.get("/account/notifications").text
    answer = client.post(
        "/account/notifications/servers",
        data={"csrf_token": token, "level": "off"},
        follow_redirects=False,
    )
    assert answer.status_code == 404


# --- Seit 4.13.0: Name aus dem AD, Serverformular, Sammelbearbeitung ---------------------------


def _named(database: Database, user_id: int, name: str) -> None:
    with database.transaction() as conn:
        conn.execute("UPDATE users SET display_name = ? WHERE id = ?", (name, user_id))


def _server(client: TestClient, system: int) -> int:
    """Stammdaten zum gemeldeten System anlegen; liefert die Nummer des Servers."""
    page = client.get(f"/systems/servers/new?system={system}")
    answer = client.post(
        f"/systems/servers/new?system={system}",
        data={
            "csrf_token": csrf_from(page.text),
            "name": "web01.example.test",
            "ip_address": "192.0.2.10",
            "team": "Betrieb",
            "inventory": "",
            "external": "",
        },
        follow_redirects=False,
    )
    assert answer.status_code == 303, answer.text[:400]
    database = Database(client.app.state.systems.state.repository._db.path)
    with database.connect() as conn:
        return int(conn.execute("SELECT id FROM servers").fetchone()[0])


def test_names_come_from_the_directory(database: Database) -> None:
    system = _system(database)
    anna = _user(database, "a.muster")
    ben = _user(database, "b.muster")
    carl = _user(database, "c.muster")
    _named(database, anna, "Anna Muster")
    _named(database, ben, "Anna Muster")
    store = OwnerStore(database)
    store.save(system, owner_id=anna, deputy_id=carl, note="", by="admin")
    saved = store.get(system)
    # Mit Anzeigename der Name, ohne der Benutzername.
    assert (saved.owner, saved.deputy) == ("Anna Muster", "c.muster")
    labels = dict(store.candidates(system))
    # Gleicher Name bei zwei Konten: der Benutzername steht dabei.
    assert labels[anna] == "Anna Muster (a.muster)"
    assert labels[ben] == "Anna Muster (b.muster)"
    assert labels[carl] == "c.muster"
    assert store.find_person("anna muster (B.MUSTER)") == (ben, "Anna Muster (b.muster)")
    assert store.find_person("a.muster") == (anna, "Anna Muster (a.muster)")
    assert store.find_person("Anna Muster") is None
    assert store.find_person("niemand") is None


def test_server_form_sets_owners_under_more(portal) -> None:
    client, database = portal
    system = _system(database)
    anna = _user(database, "anna")
    ben = _user(database, "ben")
    _named(database, anna, "Anna Muster")
    assert login(client, "anna", OTHER).status_code == 303
    server = _server(client, system)
    path = f"/systems/servers/{server}/edit"
    page = client.get(path).text
    assert f'<option value="{anna}">Anna Muster</option>' in page
    assert 'name="resp_deputy"' in page
    assert 'name="resp_note"' in page
    base = {
        "csrf_token": csrf_from(page),
        "name": "web01.example.test",
        "ip_address": "192.0.2.10",
        "team": "Betrieb",
        "inventory": "",
        "external": "",
    }
    answer = client.post(
        path,
        data={**base, "resp_owner": str(anna), "resp_deputy": str(ben), "resp_note": " Team  X "},
        follow_redirects=False,
    )
    assert answer.status_code == 303, answer.text[:400]
    saved = OwnerStore(database).get(system)
    assert (saved.owner, saved.deputy, saved.note, saved.updated_by) == (
        "Anna Muster",
        "ben",
        "Team X",
        "anna",
    )
    page = client.get(path).text
    assert f'<option value="{anna}" selected>Anna Muster</option>' in page
    # Die Person ist Pflicht und steht oben; Vertretung und Text unter „Weitere Angaben“, das
    # mit eingetragenen Werten offen ist.
    assert 'name="resp_owner" required' in page
    assert "<details" not in page.split("<main")[1].split('name="resp_owner"')[0]
    assert "open" in page.split('name="resp_deputy"')[0].rsplit("<details", 1)[1]
    with database.connect() as conn:
        count = conn.execute(
            "SELECT COUNT(*) FROM audit_log WHERE action = 'Verantwortliche ändern'"
        ).fetchone()[0]
    assert count == 1
    # Unverändert gespeichert: kein weiterer Protokolleintrag.
    same = {**base, "resp_owner": str(anna), "resp_deputy": str(ben), "resp_note": "Team X"}
    assert client.post(path, data=same, follow_redirects=False).status_code == 303
    with database.connect() as conn:
        again = conn.execute(
            "SELECT COUNT(*) FROM audit_log WHERE action = 'Verantwortliche ändern'"
        ).fetchone()[0]
    assert again == 1
    # Fehler stehen am Feld, und nichts wird gespeichert (auch der Server nicht).
    for bad, text in (
        ({"resp_owner": "", "resp_deputy": str(ben)}, "Bitte eine verantwortliche Person wählen"),
        ({"resp_owner": "", "resp_deputy": ""}, "Bitte eine verantwortliche Person wählen"),
        ({"resp_owner": str(anna), "resp_deputy": str(anna)}, "müssen verschieden sein"),
        ({"resp_owner": "99999", "resp_deputy": ""}, "darf den Server nicht sehen"),
    ):
        answer = client.post(
            path,
            data={**base, "resp_note": "", "description": "geändert", **bad},
            follow_redirects=False,
        )
        assert answer.status_code == 400, bad
        assert text in answer.text, bad
    assert OwnerStore(database).get(system).deputy == "ben"
    with database.connect() as conn:
        assert conn.execute("SELECT description FROM servers").fetchone()[0] == ""
    # Ohne die Felder (altes Formular, Skript): Verantwortliche bleiben.
    assert client.post(path, data=base, follow_redirects=False).status_code == 303
    assert OwnerStore(database).get(system).owner == "Anna Muster"


def _bulk(client: TestClient, ids: list[int], **data: str):
    form: dict[str, object] = {
        "csrf_token": csrf_from(client.get("/systems/").text),
        "id": [str(number) for number in ids],
        **data,
    }
    return client.post("/systems/bulk", data=form, follow_redirects=False)


def test_bulk_edit_sets_owner_and_deputy(portal) -> None:
    client, database = portal
    first = _system(database, "web01.example.test")
    second = _system(database, "web02.example.test")
    third = _system(database, "web03.example.test")
    anna = _user(database, "anna")
    ben = _user(database, "ben")
    _named(database, anna, "Anna Muster")
    store = OwnerStore(database)
    store.save(third, owner_id=ben, deputy_id=anna, note="Text", by="admin")
    assert login(client, "anna", OTHER).status_code == 303
    page = client.get("/systems/").text
    assert '<option value="resp_owner"' in page
    assert '<option value="resp_deputy"' in page
    assert '<option value="Anna Muster"></option>' in page
    ids = [first, second, third]

    def apply(field: str, value: str):
        preview = _bulk(client, ids, field=field, mode="add", value=value)
        assert preview.status_code == 200, preview.text[:300]
        signature = preview.text.split('name="signature" value="')[1].split('"')[0]
        done = _bulk(
            client, ids, field=field, mode="add", value=value, step="apply", signature=signature
        )
        assert done.status_code == 303
        return preview.text

    # Unbekannter Name: Fehler am Feld, keine Vorschau.
    unknown = _bulk(client, ids, field="resp_owner", mode="add", value="Niemand")
    assert unknown.status_code == 400
    assert "Vorschlagsliste" in unknown.text
    # Verantwortlich: Systeme ohne Stammdaten gehen auch; wo Anna Vertretung ist, nicht.
    text = apply("resp_owner", "Anna Muster")
    assert "Anna Muster ist hier die Vertretung" in text
    assert store.get(first).owner == store.get(second).owner == "Anna Muster"
    assert (store.get(third).owner, store.get(third).deputy) == ("ben", "Anna Muster")
    assert store.get(first).updated_by == "anna"
    # Vertretung: nicht, wo dieselbe Person verantwortlich ist; Text und Person bleiben.
    text = apply("resp_deputy", "ben")
    assert "ben ist hier verantwortlich" in text
    assert store.get(first).deputy == store.get(second).deputy == "ben"
    assert (store.get(third).owner, store.get(third).deputy, store.get(third).note) == (
        "ben",
        "Anna Muster",
        "Text",
    )
    # Die Person lässt sich ersetzen, aber nicht entfernen; die Vertretung schon.
    removal = _bulk(client, ids, field="resp_owner", mode="add", value="")
    assert removal.status_code == 400
    assert "Bitte eine verantwortliche Person wählen" in removal.text
    assert store.get(first).owner == "Anna Muster"
    apply("resp_deputy", "")
    assert [store.get(n).deputy_id for n in ids] == [None, None, None]
    assert [store.get(n).owner for n in ids] == ["Anna Muster", "Anna Muster", "ben"]
    assert store.get(third).note == "Text"
    with database.connect() as conn:
        targets = [
            r["target"]
            for r in conn.execute(
                "SELECT target FROM audit_log"
                " WHERE action = 'Server / Systeme: Sammeländerung' ORDER BY id"
            )
        ]
    assert targets[0] == (
        "Verantwortlich: Anna Muster (2): web01.example.test, web02.example.test; 1 übersprungen"
    )


def test_bulk_edit_skips_servers_the_person_cannot_see(portal) -> None:
    client, database = portal
    seen = _system(database, "web01.example.test", team="Betrieb")
    hidden = _system(database, "web02.example.test", team="Netz")
    ben = _user(database, "ben")
    Repository(database).set_teams("ben", ("Betrieb",), restricted=True)
    assert seen in OwnerStore(database).visible_systems(ben)
    assert hidden not in OwnerStore(database).visible_systems(ben)
    _user(database, "chef", ROLE_ADMIN)
    assert login(client, "chef", OTHER).status_code == 303
    preview = _bulk(client, [seen, hidden], field="resp_owner", mode="add", value="ben")
    assert preview.status_code == 200
    assert "ben darf den Server nicht sehen" in preview.text
    signature = preview.text.split('name="signature" value="')[1].split('"')[0]
    done = _bulk(
        client,
        [seen, hidden],
        field="resp_owner",
        mode="add",
        value="ben",
        step="apply",
        signature=signature,
    )
    assert done.status_code == 303
    store = OwnerStore(database)
    assert (store.get(seen).owner, store.get(hidden).owner) == ("ben", "")


def test_new_server_needs_an_owner_and_the_list_finds_the_gaps(portal) -> None:
    client, database = portal
    reported = _system(database, "alt01.example.test")
    anna = _user(database, "anna")
    assert login(client, "anna", OTHER).status_code == 303
    page = client.get("/systems/servers/new").text
    assert 'name="resp_owner" required' in page
    base = {
        "csrf_token": csrf_from(page),
        "name": "neu01.example.test",
        "ip_address": "192.0.2.20",
        "team": "Betrieb",
        "inventory": "",
        "external": "",
        "resp_deputy": "",
        "resp_note": "",
    }
    missing = client.post(
        "/systems/servers/new", data={**base, "resp_owner": ""}, follow_redirects=False
    )
    assert missing.status_code == 400
    assert "Bitte eine verantwortliche Person wählen" in missing.text
    with database.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM servers").fetchone()[0] == 0
    created = client.post(
        "/systems/servers/new", data={**base, "resp_owner": str(anna)}, follow_redirects=False
    )
    assert created.status_code == 303, created.text[:400]
    with database.connect() as conn:
        system = conn.execute("SELECT system_id FROM servers").fetchone()[0]
    assert system is not None
    store = OwnerStore(database)
    assert store.get(system).owner == "anna"
    assert store.owned() == {system}
    # Auf der Seite des Servers lässt sich die Person nicht mehr entfernen.
    answer = client.post(
        f"/systems/systems/{system}/owners",
        data={"csrf_token": base["csrf_token"], "owner": "", "deputy": "", "note": ""},
        follow_redirects=False,
    )
    assert "owners_invalid" in answer.headers["location"]
    assert store.get(system).owner == "anna"
    # Filter „Ohne Verantwortliche“ mit Zähler; gilt auch für den Export.
    page = client.get("/systems/").text
    assert '<option value="none">Ohne Verantwortliche (1)</option>' in page
    gaps = client.get("/systems/?mine=none").text
    assert "alt01.example.test" in gaps
    assert "neu01.example.test" not in gaps.split('id="results"')[1]
    export = client.get("/systems/systems.csv?mine=none").text
    assert "alt01.example.test" in export
    assert "neu01.example.test" not in export
    assert reported not in store.owned()
