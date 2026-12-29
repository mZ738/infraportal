"""Aufgaben aus Abläufen: Läuft ein Zertifikat, eine Lizenz oder ein
Zugang ab, legt das Portal eine Aufgabe an und erledigt sie selbst (``tasks/expiry.py``).

Geprüft je Art: anlegen, Vorlauf und Schalter, kein Duplikat beim zweiten Lauf, Zuweisung und
Rückfall auf „ohne verantwortliche Person“, selbst erledigen nach Verlängern, Ersetzen und
Löschen, von Menschen erledigte und gelöschte Aufgaben, ACME und ADCS erst nach ausgebliebener
Erneuerung, Kündigungstermin der Lizenz.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal.certificates.certparse import parse_certificate_file
from infraportal.certificates.expiry import CertificateExpiry
from infraportal.certificates.repository import CertificateMetadata
from infraportal.certificates.repository import Repository as CertRepo
from infraportal.config import load_settings
from infraportal.db import _MIGRATIONS, Database, _split_statements, to_db_timestamp, utc_now
from infraportal.env import ConfigError
from infraportal.expirytasks import (
    KIND_CERTIFICATE,
    KIND_CREDENTIAL,
    KIND_LICENSE,
    KIND_RULES,
    ExpiryRule,
    ExpiryTaskSettings,
)
from infraportal.host import PortalHost
from infraportal.jobs import JOB_EXPIRY_TASKS, last_runs
from infraportal.licenses.expiry import CredentialExpiry, LicenseExpiry, notice_day
from infraportal.licenses.models import CredentialInput, LicenseInput
from infraportal.licenses.repository import LicenseRepository
from infraportal.repository import Repository
from infraportal.runtime_settings import DEFINITIONS, resolve_settings
from infraportal.tasks.expiry import ACTOR, ExpiryTasks
from infraportal.tasks.models import (
    FIELD_AUTO,
    FIELD_STATUS,
    STATUS_DONE,
    STATUS_OPEN,
    Task,
    TaskInput,
)
from infraportal.tasks.repository import TaskRepository
from infraportal.web.expiry_tasks import expiry_job

from ..certificates.conftest import make_bundle
from ..conftest import TEST_PASSWORD, base_env, csrf_from, login
from .helpers import World, build_world

TODAY = date(2027, 3, 1)
NOON = datetime.combine(TODAY, time(12, 0), tzinfo=UTC)
MISSING_DAYS = 14
ON = ExpiryRule(enabled=True)


def _world(tmp_path: Path) -> World:
    """Die Benutzer aus ``build_world``; den Admin legt sonst der Start des Portals an."""
    settings = load_settings(base_env(tmp_path))
    database = Database(settings.database_path)
    database.migrate()
    Repository(database).create_user("admin", TEST_PASSWORD)
    return build_world(settings)


def _job(world: World, **rules: ExpiryRule) -> tuple[ExpiryTasks, list[tuple[str, str]]]:
    """Der Lauf mit allen drei Quellen, alle eingeschaltet (die Vorgabe ist aus);
    ``rules`` ersetzt die Regel je Art."""
    licenses = LicenseRepository(world.database)
    zone = world.settings.display_timezone
    audit: list[tuple[str, str]] = []
    job = ExpiryTasks(
        world.database,
        world.tasks,
        [
            CertificateExpiry(
                CertRepo(world.database),
                world.settings.certificates,
                zone,
                missing_days=MISSING_DAYS,
            ),
            LicenseExpiry(licenses),
            CredentialExpiry(licenses),
        ],
        replace(ExpiryTaskSettings(ON, ON, ON), **rules),
        zone,
        lambda action, target: audit.append((action, target)),
    )
    return job, audit


def _all(world: World) -> list[Task]:
    with world.database.connect() as conn:
        ids = [row[0] for row in conn.execute("SELECT id FROM tasks ORDER BY id")]
    found = [world.tasks.get(task_id) for task_id in ids]
    return [task for task in found if task is not None]


def _only(world: World) -> Task:
    tasks = _all(world)
    assert len(tasks) == 1, [task.title for task in tasks]
    return tasks[0]


def _rows(world: World) -> list[tuple[str, int, str, int | None, bool]]:
    with world.database.connect() as conn:
        return [
            (r["kind"], r["object_id"], r["expires_on"], r["task_id"], bool(r["made_at"]))
            for r in conn.execute("SELECT * FROM task_expiry ORDER BY id")
        ]


def _auto_notes(world: World, task_id: int) -> list[str]:
    """Vermerke des Portals im Verlauf, älteste zuerst."""
    events = reversed(world.tasks.events(task_id))
    return [e.new_value for e in events if e.field == FIELD_AUTO]


def _certificate(
    world: World,
    name: str,
    days: int,
    *,
    renewal: str = "manuell",
    team: str = "Betrieb",
    system: str = "",
    serial: int = 0x200,
    replaces_id: int | None = None,
) -> int:
    creator = world.users.active_user(world.ids["admin"])
    assert creator is not None
    not_after = datetime.combine(TODAY + timedelta(days=days), time(10, 0), tzinfo=UTC)
    parsed = parse_certificate_file(make_bundle(name, not_after=not_after, serial=serial).leaf_pem)
    return CertRepo(world.database).add_certificate(
        parsed.certificate,
        metadata=CertificateMetadata(team=team, renewal=renewal, system=system),
        source_filename=f"{name}.pem",
        created_by=creator,
        replaces_id=replaces_id,
    )


def _own_server(world: World, name: str, owner: str, deputy: str | None = None) -> None:
    """Verantwortliche Person (und Vertretung) am Server, wie die Seite des Servers sie setzt."""
    with world.database.transaction() as conn:
        system_id = conn.execute("SELECT id FROM systems WHERE name = ?", (name,)).fetchone()[0]
        conn.execute(
            "INSERT INTO system_owners (system_id, owner_user_id, deputy_user_id, updated_by,"
            " updated_at) VALUES (?, ?, ?, 'admin', ?)",
            (
                system_id,
                world.ids[owner],
                world.ids[deputy] if deputy else None,
                to_db_timestamp(utc_now()),
            ),
        )


def _license(world: World, days: int | None, **fields: object) -> int:
    data: dict[str, object] = {
        "product": "Editor Pro",
        "vendor": "Beispiel GmbH",
        "team": "Betrieb",
        "ends_on": TODAY + timedelta(days=days) if days is not None else None,
    }
    data.update(fields)
    return LicenseRepository(world.database).save_license(LicenseInput(**data))  # type: ignore[arg-type]


def _credential(world: World, days: int | None, **fields: object) -> int:
    data: dict[str, object] = {
        "name": "svc-backup",
        "team": "Netz",
        "expires_on": TODAY + timedelta(days=days) if days is not None else None,
    }
    data.update(fields)
    return LicenseRepository(world.database).save_credential(CredentialInput(**data))  # type: ignore[arg-type]


# --- Zertifikate --------------------------------------------------------------------------------


def test_manual_certificate_gets_one_task_for_the_owner_of_its_server(tmp_path: Path) -> None:
    world = _world(tmp_path)
    cert_id = _certificate(world, "app.firma.example", 20, system="srv-app-01.firma.example")
    # Die verantwortliche Person ist wählbar: sie bekommt die Aufgabe, nicht die Vertretung.
    _own_server(world, "srv-app-01.firma.example", "anna", deputy="bert")
    job, audit = _job(world)

    result = job.run(TODAY, NOON)

    assert (result.created, result.closed, result.unassigned) == (1, 0, 0)
    task = _only(world)
    day = TODAY + timedelta(days=20)
    assert task.title == f"Zertifikat app.firma.example läuft am {day:%d.%m.%Y} ab"
    assert (task.team, task.due_on, task.status) == ("Betrieb", day, STATUS_OPEN)
    assert task.assignee_id == world.ids["anna"]
    assert task.created_by == ACTOR
    assert (task.auto_kind, task.automatic) == (KIND_CERTIFICATE, True)
    assert task.description.startswith(f"#certmanager/certificates/{cert_id} läuft am")
    assert "Erneuerung: manuell" in task.description
    assert "Server / System: srv-app-01.firma.example" in task.description
    assert "erledigt sie selbst" in task.description
    assert "Vertretung" not in task.description
    # Der Verweis zählt für „Aufgaben, die hierauf verweisen“ auf der Seite des Zertifikats.
    assert [t.id for t in world.tasks.referring([("certmanager/certificates", cert_id)])] == [
        task.id
    ]
    assert _rows(world) == [(KIND_CERTIFICATE, cert_id, day.isoformat(), task.id, True)]
    notes = _auto_notes(world, task.id)
    assert notes == [
        f"angelegt: Ablauf am {day:%d.%m.%Y}, zugewiesen an anna"
        " (verantwortliche Person des Servers)"
    ]
    assert audit == [("Aufgabe anlegen", f"#{task.id} (Betrieb), automatisch: Zertifikat läuft ab")]

    # Zweiter Lauf, auch mit einem neuen Objekt wie nach einem Neustart: keine zweite Aufgabe.
    assert job.run(TODAY, NOON).created == 0
    assert _job(world)[0].run(TODAY + timedelta(days=1), NOON).created == 0
    assert len(_all(world)) == 1


def test_certificate_lead_switch_and_renewal_without_a_value(tmp_path: Path) -> None:
    world = _world(tmp_path)
    _certificate(world, "spaet.firma.example", 40, serial=0x201)
    _certificate(world, "ohne.firma.example", 10, renewal="", serial=0x202)
    _certificate(world, "abgelaufen.firma.example", -3, serial=0x203)

    # 40 Tage: außerhalb der Vorgabe von 30. Ohne Angabe zur Erneuerung und abgelaufen: nie.
    assert _job(world)[0].run(TODAY, NOON).created == 0
    # Abgeschaltet entsteht auch mit längerem Vorlauf nichts.
    off = ExpiryRule(enabled=False, days=45)
    assert _job(world, certificates=off)[0].run(TODAY, NOON).created == 0
    assert _all(world) == []

    assert (
        _job(world, certificates=ExpiryRule(enabled=True, days=45))[0].run(TODAY, NOON).created == 1
    )
    task = _only(world)
    assert task.title.startswith("Zertifikat spaet.firma.example läuft am")
    # Ohne Server und damit ohne verantwortliche Person: im Sachgebiet, niemandem zugewiesen.
    assert (task.team, task.assignee_id) == ("Betrieb", None)
    assert "ohne verantwortliche Person" in _auto_notes(world, task.id)[0]


@pytest.mark.parametrize("renewal", ["ACME", "ADCS"])
def test_automatic_renewal_only_once_it_is_missing(tmp_path: Path, renewal: str) -> None:
    world = _world(tmp_path)
    _certificate(world, "auto.firma.example", 20, renewal=renewal)
    job, _ = _job(world)

    # 20 Tage vor Ablauf: im Vorlauf von 30 Tagen, aber die Erneuerung ist noch nicht ausgeblieben.
    assert job.run(TODAY, NOON).created == 0
    assert job.run(TODAY + timedelta(days=5), NOON).created == 0
    # 14 Tage vor Ablauf steht das alte Zertifikat noch da: Erneuerung ausgeblieben.
    assert job.run(TODAY + timedelta(days=6), NOON).created == 1
    task = _only(world)
    assert f"Erneuerung ({renewal}) ausgeblieben" in task.title
    assert "automatische Erneuerung" in task.description
    assert task.due_on == TODAY + timedelta(days=20)
    # Ein kürzerer Vorlauf als 14 Tage ändert daran nichts, ein abgeschalteter Schalter schon.
    world2 = _world(tmp_path / "zwei")
    _certificate(world2, "auto.firma.example", 10, renewal=renewal)
    assert _job(world2, certificates=ExpiryRule(enabled=False))[0].run(TODAY, NOON).created == 0
    assert (
        _job(world2, certificates=ExpiryRule(enabled=True, days=3))[0].run(TODAY, NOON).created == 1
    )


def test_replaced_archived_and_deleted_certificates_close_their_task(tmp_path: Path) -> None:
    world = _world(tmp_path)
    certs = CertRepo(world.database)
    old = _certificate(world, "ersetzt.firma.example", 10, serial=0x210)
    shelved = _certificate(world, "archiv.firma.example", 12, serial=0x211)
    gone = _certificate(world, "weg.firma.example", 14, serial=0x212)
    job, audit = _job(world)
    assert job.run(TODAY, NOON).created == 3
    by_object = {row[1]: row[3] for row in _rows(world)}

    new = _certificate(world, "ersetzt.firma.example", 400, serial=0x213, replaces_id=old)
    assert certs.set_archived(shelved, True)
    assert certs.delete_certificate(gone)
    audit.clear()
    later = NOON + timedelta(days=1)
    result = job.run(TODAY + timedelta(days=1), later)

    assert (result.created, result.closed) == (0, 3)
    reasons = {
        old: f"erledigt: Zertifikat ersetzt durch #certmanager/certificates/{new}",
        shelved: "erledigt: Zertifikat archiviert",
        gone: "erledigt: Zertifikat gelöscht",
    }
    for object_id, reason in reasons.items():
        task_id = by_object[object_id]
        assert task_id is not None
        task = world.tasks.get(task_id)
        assert task is not None
        assert task.is_done
        assert task.auto_kind == KIND_CERTIFICATE
        assert _auto_notes(world, task.id)[-1] == reason
        status = [e for e in world.tasks.events(task.id) if e.field == FIELD_STATUS]
        assert [(e.actor, e.old_value, e.new_value) for e in status] == [
            (ACTOR, "Offen", "Erledigt")
        ]
    assert sorted(action for action, _ in audit) == ["Aufgabe: Status ändern"] * 3
    # Danach ist nichts mehr zu tun; das neue Zertifikat liegt weit außerhalb des Vorlaufs.
    again = job.run(TODAY + timedelta(days=2), later)
    assert (again.created, again.closed) == (0, 0)


def test_deputy_of_the_server_steps_in_when_the_owner_cannot_be_chosen(tmp_path: Path) -> None:
    world = _world(tmp_path)
    # emil ist gesperrt, anna im Sachgebiet wählbar: Die Vertretung bekommt die Aufgabe.
    _certificate(world, "eins.firma.example", 20, system="srv-app-01.firma.example", serial=0x211)
    _own_server(world, "srv-app-01.firma.example", "emil", deputy="anna")
    # emil gesperrt, carla nicht im Sachgebiet Betrieb: niemand.
    _certificate(world, "zwei.firma.example", 20, system="srv-app-02.firma.example", serial=0x212)
    _own_server(world, "srv-app-02.firma.example", "emil", deputy="carla")
    # Zwei Server: Erst alle verantwortlichen Personen, dann die Vertretungen. bert vertritt am
    # ersten Server und wäre wählbar, anna ist am zweiten verantwortlich und geht vor.
    _certificate(
        world,
        "drei.firma.example",
        20,
        system="srv-app-03.firma.example, srv-app-04.firma.example",
        serial=0x213,
    )
    _own_server(world, "srv-app-03.firma.example", "emil", deputy="bert")
    _own_server(world, "srv-app-04.firma.example", "anna")
    # Beide Vertretungen wählbar: die des ersten Servers im Feld.
    _certificate(
        world,
        "vier.firma.example",
        20,
        system="srv-app-05.firma.example, srv-app-06.firma.example",
        serial=0x214,
    )
    _own_server(world, "srv-app-05.firma.example", "emil", deputy="bert")
    _own_server(world, "srv-app-06.firma.example", "dora", deputy="anna")
    job, _ = _job(world)

    result = job.run(TODAY, NOON)

    assert (result.created, result.unassigned) == (4, 1)
    tasks = {task.title.split()[1]: task for task in _all(world)}
    day = f"{TODAY + timedelta(days=20):%d.%m.%Y}"

    one = tasks["eins.firma.example"]
    assert one.assignee_id == world.ids["anna"]
    assert _auto_notes(world, one.id) == [
        f"angelegt: Ablauf am {day}, zugewiesen an anna (Vertretung des Servers)"
    ]
    assert (
        "Zugewiesen an die Vertretung des Servers: verantwortliche Person des Servers fehlt"
        " oder ist im Sachgebiet nicht wählbar." in one.description
    )

    two = tasks["zwei.firma.example"]
    assert (two.team, two.assignee_id) == ("Betrieb", None)
    assert _auto_notes(world, two.id) == [
        f"angelegt: Ablauf am {day}, ohne verantwortliche Person: verantwortliche Person des"
        " Servers und Vertretung des Servers fehlen oder sind im Sachgebiet nicht wählbar"
    ]
    assert "Vertretung" not in two.description

    three = tasks["drei.firma.example"]
    assert three.assignee_id == world.ids["anna"]
    assert _auto_notes(world, three.id) == [
        f"angelegt: Ablauf am {day}, zugewiesen an anna (verantwortliche Person des Servers)"
    ]
    assert "Vertretung" not in three.description

    four = tasks["vier.firma.example"]
    assert four.assignee_id == world.ids["bert"]
    assert "(Vertretung des Servers)" in _auto_notes(world, four.id)[0]


# --- Lizenzen -----------------------------------------------------------------------------------


def test_license_goes_to_the_responsible_person_or_stays_unassigned(tmp_path: Path) -> None:
    world = _world(tmp_path)
    with world.database.transaction() as conn:
        conn.execute("UPDATE users SET display_name = 'Bert Beispiel' WHERE username = 'bert'")
    cases = {
        "Anna": "anna",  # Benutzername, Groß- und Kleinschreibung egal
        "bert beispiel": "bert",  # Anzeigename
        "carla": None,  # Benutzerin, aber nicht im Sachgebiet Betrieb
        "dora": None,  # noch nie angemeldet
        "emil": None,  # gesperrt
        "Team Einkauf": None,  # kein Benutzer des Portals
        "": None,  # niemand eingetragen
    }
    ids = {
        _license(world, 20, product=f"Produkt {index}", responsible=name): owner
        for index, (name, owner) in enumerate(cases.items())
    }
    # Zugang zur Anwendung Aufgaben fehlt: bleibt ohne verantwortliche Person.
    world.users.create_user("frank", "Ein-anderes-Passwort-2026!", "user", apps=["licenses"])
    world.users.set_teams("frank", ("Betrieb",), restricted=True)
    with world.database.connect() as conn:
        frank_id = conn.execute("SELECT id FROM users WHERE username = 'frank'").fetchone()[0]
    frank = world.users.active_user(frank_id)
    assert frank is not None
    world.users.record_login(frank)
    ids[_license(world, 20, product="Produkt Frank", responsible="frank")] = None
    job, _ = _job(world)

    result = job.run(TODAY, NOON)

    assert (result.created, result.unassigned) == (len(ids), 6)
    assert result.summary == "8 angelegt (davon 6 ohne verantwortliche Person), 0 erledigt"
    by_object = {row[1]: row[3] for row in _rows(world)}
    for license_id, owner in ids.items():
        task_id = by_object[license_id]
        assert task_id is not None
        task = world.tasks.get(task_id)
        assert task is not None
        assert task.team == "Betrieb"
        assert task.auto_kind == KIND_LICENSE
        assert task.assignee_id == (world.ids[owner] if owner else None), task.title
        assert f"#licenses/licenses/{license_id} läuft am" in task.description
    first = world.tasks.get(by_object[next(iter(ids))] or 0)
    assert first is not None
    day = TODAY + timedelta(days=20)
    assert first.title == f"Lizenz Produkt 0 (Beispiel GmbH) läuft am {day:%d.%m.%Y} ab"
    assert first.due_on == day
    assert _auto_notes(world, first.id) == [
        f"angelegt: Ablauf am {day:%d.%m.%Y}, zugewiesen an anna (Zuständig)"
    ]


def test_license_lead_switch_team_and_expired(tmp_path: Path) -> None:
    world = _world(tmp_path)
    _license(world, 45, product="Später")
    _license(world, None, product="Ohne Ablauf")
    _license(world, -1, product="Abgelaufen")
    _license(world, 10, product="Ohne Sachgebiet", team="")

    result = _job(world)[0].run(TODAY, NOON)
    assert (result.created, result.without_team) == (0, 1)
    assert result.summary == "0 angelegt, 0 erledigt, 1 ohne Sachgebiet übersprungen"
    off = ExpiryRule(enabled=False, days=60)
    assert _job(world, licenses=off)[0].run(TODAY, NOON).created == 0
    assert _all(world) == []
    assert _job(world, licenses=ExpiryRule(enabled=True, days=60))[0].run(TODAY, NOON).created == 1
    assert _only(world).title.startswith("Lizenz Später (Beispiel GmbH) läuft am")


def test_notice_period_makes_the_cancellation_day_the_due_date(tmp_path: Path) -> None:
    assert notice_day("3 Monate zum Laufzeitende", date(2027, 5, 31)) == date(2027, 2, 28)
    assert notice_day("6 Wochen", date(2027, 5, 31)) == date(2027, 4, 19)
    assert notice_day("30 Tage vor Ablauf", date(2027, 5, 31)) == date(2027, 5, 1)
    assert notice_day("1 Jahr", date(2028, 2, 29)) == date(2027, 2, 28)
    assert notice_day("3-monatig", date(2027, 5, 31)) == date(2027, 2, 28)
    # Keine oder mehr als eine Dauer: Das Portal rät nicht.
    for text in ("", "zum Quartalsende", "3 Monate, frühestens nach 12 Monaten", "0 Tage"):
        assert notice_day(text, date(2027, 5, 31)) is None, text

    world = _world(tmp_path)
    ends = TODAY + timedelta(days=100)
    cancel = notice_day("3 Monate zum Laufzeitende", ends)
    assert cancel is not None
    assert 0 < (cancel - TODAY).days <= 30
    with_notice = _license(world, 100, product="Mit Frist", notice="3 Monate zum Laufzeitende")
    # Dieselbe Laufzeit ohne berechenbaren Termin: noch 100 Tage, keine Aufgabe.
    _license(world, 100, product="Unklar", notice="zum Quartalsende")
    _license(world, 100, product="Ohne Frist")
    # Kündigungstermin verstrichen: fällig am Ablauftag.
    late = _license(world, 20, product="Verstrichen", notice="2 Monate")
    job, _ = _job(world)

    assert job.run(TODAY, NOON).created == 2
    by_object = {row[1]: row for row in _rows(world)}
    task = world.tasks.get(by_object[with_notice][3] or 0)
    assert task is not None
    assert task.due_on == cancel
    assert task.title == (
        f"Lizenz Mit Frist (Beispiel GmbH): Kündigung bis {cancel:%d.%m.%Y},"
        f" Ablauf am {ends:%d.%m.%Y}"
    )
    assert f"Kündigungstermin ist der {cancel:%d.%m.%Y}" in task.description
    # Der Schlüssel bleibt das Ablaufdatum, nicht der Kündigungstermin.
    assert by_object[with_notice][2] == ends.isoformat()
    other = world.tasks.get(by_object[late][3] or 0)
    assert other is not None
    assert other.due_on == TODAY + timedelta(days=20)
    assert "ist verstrichen" in other.description
    # Am Tag nach dem Kündigungstermin entsteht keine zweite Aufgabe für dieselbe Lizenz.
    assert job.run(cancel + timedelta(days=1), NOON).created == 0


def test_extended_license_closes_its_task_and_a_new_date_makes_a_new_one(tmp_path: Path) -> None:
    world = _world(tmp_path)
    licenses = LicenseRepository(world.database)
    license_id = _license(world, 20, responsible="anna")
    job, audit = _job(world)
    assert job.run(TODAY, NOON).created == 1
    first = _only(world)

    item = licenses.license(license_id)
    assert item is not None
    new_end = TODAY + timedelta(days=385)
    licenses.save_license(
        LicenseInput(product=item.product, vendor=item.vendor, team=item.team, ends_on=new_end,
                     responsible=item.responsible),
        license_id,
    )  # fmt: skip
    audit.clear()
    result = job.run(TODAY + timedelta(days=1), NOON + timedelta(days=1))

    assert (result.created, result.closed) == (0, 1)
    closed = world.tasks.get(first.id)
    assert closed is not None
    assert closed.is_done
    assert _auto_notes(world, first.id)[-1] == (
        f"erledigt: Lizenz verlängert, neues Ablaufdatum {new_end:%d.%m.%Y}"
    )
    assert audit == [
        (
            "Aufgabe: Status ändern",
            f"#{first.id}: Offen → Erledigt (automatisch: Lizenz verlängert, neues Ablaufdatum"
            f" {new_end:%d.%m.%Y})",
        )
    ]
    # Ein Jahr später läuft sie wieder ab: neues Ablaufdatum, neue Aufgabe, die alte bleibt.
    next_year = new_end - timedelta(days=25)
    assert job.run(next_year, NOON + timedelta(days=360)).created == 1
    tasks = _all(world)
    assert [task.is_done for task in tasks] == [True, False]
    assert tasks[1].due_on == new_end
    assert [(row[1], row[2]) for row in _rows(world)] == [
        (license_id, (TODAY + timedelta(days=20)).isoformat()),
        (license_id, new_end.isoformat()),
    ]


def test_tasks_closed_or_deleted_by_people_stay_as_they_are(tmp_path: Path) -> None:
    world = _world(tmp_path)
    licenses = LicenseRepository(world.database)
    done_id = _license(world, 20, product="A von Hand erledigt")
    deleted_id = _license(world, 20, product="B Aufgabe gelöscht")
    job, _ = _job(world)
    assert job.run(TODAY, NOON).created == 2
    by_object = {row[1]: row[3] for row in _rows(world)}
    done_task = world.tasks.get(by_object[done_id] or 0)
    assert done_task is not None
    world.tasks.set_status(done_task, STATUS_DONE, "", actor="anna", now=NOON)
    world.tasks.delete(by_object[deleted_id] or 0)

    # Dasselbe Ablaufdatum: weder neu angelegt noch angefasst, an keinem der nächsten Tage.
    for offset in (1, 2, 19):
        result = job.run(TODAY + timedelta(days=offset), NOON + timedelta(days=offset))
        assert (result.created, result.closed) == (0, 0)
    assert [task.id for task in _all(world)] == [done_task.id]
    # Die Zeilen bleiben, auch die der gelöschten Aufgabe: Sie sperren das Ablaufdatum.
    assert {row[1]: row[3] for row in _rows(world)} == by_object

    # Auch die Verlängerung fasst die von Hand erledigte Aufgabe nicht an.
    licenses.save_license(
        LicenseInput(
            product="A von Hand erledigt", team="Betrieb", ends_on=TODAY + timedelta(days=400)
        ),
        done_id,
    )
    assert licenses.delete_license(deleted_id)
    result = job.run(TODAY + timedelta(days=20), NOON + timedelta(days=20))
    assert (result.created, result.closed) == (0, 0)
    events = world.tasks.events(done_task.id)
    assert [e.actor for e in events if e.field == FIELD_STATUS] == ["anna"]
    assert [e.new_value for e in events if e.field == FIELD_AUTO] == [
        f"angelegt: Ablauf am {TODAY + timedelta(days=20):%d.%m.%Y},"
        " ohne verantwortliche Person: Zuständig fehlt oder ist im Sachgebiet nicht wählbar"
    ]
    # Eine von Hand angelegte Aufgabe trägt die Marke nicht.
    fresh = world.tasks.create(TaskInput(title="Von Hand", team="Betrieb"), actor="anna", now=NOON)
    plain = world.tasks.get(fresh)
    assert plain is not None
    assert not plain.automatic


# --- Zugänge ------------------------------------------------------------------------------------


def test_credential_goes_to_its_owner_and_closes_when_renewed_or_deleted(tmp_path: Path) -> None:
    world = _world(tmp_path)
    licenses = LicenseRepository(world.database)
    renewed = _credential(world, 10, name="svc-backup", owner="carla", service="Sicherung")
    deleted = _credential(world, 12, name="svc-report", owner="niemand hier")
    _credential(world, 45, name="svc-spaet")
    _credential(world, None, name="svc-ohne-ablauf")
    _credential(world, -2, name="svc-abgelaufen")
    for name, flag in (("svc-aus", (1, 0)), ("svc-fehlt", (0, 1))):
        credential_id = _credential(world, 10, name=name)
        with world.database.transaction() as conn:
            conn.execute(
                "UPDATE credentials SET disabled = ?, missing = ? WHERE id = ?",
                (*flag, credential_id),
            )
    off = ExpiryRule(enabled=False)
    assert _job(world, credentials=off)[0].run(TODAY, NOON).created == 0
    job, _ = _job(world)

    result = job.run(TODAY, NOON)

    assert (result.created, result.unassigned) == (2, 1)
    by_object = {row[1]: row[3] for row in _rows(world)}
    assert set(by_object) == {renewed, deleted}
    task = world.tasks.get(by_object[renewed] or 0)
    assert task is not None
    day = TODAY + timedelta(days=10)
    assert task.title == f"Zugang svc-backup läuft am {day:%d.%m.%Y} ab"
    assert (task.team, task.due_on, task.auto_kind) == ("Netz", day, KIND_CREDENTIAL)
    assert task.assignee_id == world.ids["carla"]
    assert task.description.startswith(f"#licenses/credentials/{renewed} läuft am")
    assert "Besitzer: carla" in task.description
    assert "Dienst: Sicherung" in task.description
    assert _auto_notes(world, task.id)[0].endswith("zugewiesen an carla (Besitzer)")
    assert job.run(TODAY, NOON).created == 0

    licenses.set_expiry(renewed, TODAY + timedelta(days=190), "Ablauf von Hand eingetragen")
    assert licenses.delete_credential(deleted)
    result = job.run(TODAY + timedelta(days=1), NOON + timedelta(days=1))
    assert (result.created, result.closed) == (0, 2)
    notes = {
        object_id: _auto_notes(world, task_id or 0)[-1] for object_id, task_id in by_object.items()
    }
    assert notes == {
        renewed: f"erledigt: Zugang verlängert, neues Ablaufdatum"
        f" {TODAY + timedelta(days=190):%d.%m.%Y}",
        deleted: "erledigt: Zugang gelöscht",
    }
    assert all(task.is_done for task in _all(world))


# --- Zeitplan, Zusammensetzen, Einstellungen ----------------------------------------------------


def test_run_due_works_once_a_day_and_records_the_job(tmp_path: Path) -> None:
    world = _world(tmp_path)
    _license(world, None, ends_on=utc_now().date() + timedelta(days=5))
    job, _ = _job(world)
    now = utc_now()

    first = job.run_due(now)
    assert first is not None
    assert first.created == 1
    run = last_runs(world.database)[JOB_EXPIRY_TASKS]
    assert run.ok
    assert run.summary.endswith(": 1 angelegt (davon 1 ohne verantwortliche Person), 0 erledigt")
    # Am selben Tag kein zweiter Lauf, auch nicht mit einem neuen Objekt (Neustart).
    assert job.run_due(now) is None
    assert _job(world)[0].run_due(now) is None
    # Am nächsten Tag wieder; angelegt wird nichts Zweites.
    again = job.run_due(now + timedelta(days=1))
    assert again is not None
    assert again.created == 0
    assert len(_all(world)) == 1


def test_switches_are_off_by_default_and_the_run_says_so(tmp_path: Path) -> None:
    world = _world(tmp_path)
    license_id = _license(world, None, ends_on=utc_now().date() + timedelta(days=5))
    _credential(world, None, expires_on=utc_now().date() + timedelta(days=5))
    settings = load_settings(base_env(tmp_path))
    job = expiry_job(settings, world.database)
    assert job is not None

    # Vorgabe: Nach einem Update entsteht nichts von selbst; unter Info steht, warum.
    result = job.run_due()
    assert result is not None
    assert (result.created, result.off) == (0, ("Zertifikate", "Lizenzen", "Zugänge"))
    assert _all(world) == []
    assert _rows(world) == []
    run = last_runs(world.database)[JOB_EXPIRY_TASKS]
    assert run.ok
    assert run.summary.endswith(
        ": 0 angelegt, 0 erledigt; ausgeschaltet: Zertifikate, Lizenzen, Zugänge"
        " (Verwaltung → Aufgaben)"
    )

    # Nur eine Art eingeschaltet: Die anderen bleiben genannt.
    one, _ = _job(world, certificates=ExpiryRule(), credentials=ExpiryRule())
    partly = one.run(utc_now().date(), utc_now())
    assert partly.off == ("Zertifikate", "Zugänge")
    assert partly.summary == (
        "1 angelegt (davon 1 ohne verantwortliche Person), 0 erledigt;"
        " ausgeschaltet: Zertifikate, Zugänge (Verwaltung → Aufgaben)"
    )
    assert [row[:2] for row in _rows(world)] == [(KIND_LICENSE, license_id)]


def test_failed_run_is_recorded_and_retried(tmp_path: Path) -> None:
    world = _world(tmp_path)
    _license(world, None, ends_on=utc_now().date() + timedelta(days=5))
    job, _ = _job(world)
    now = utc_now()
    with world.database.transaction() as conn:
        conn.execute("ALTER TABLE task_expiry RENAME TO task_expiry_weg")
    with pytest.raises(sqlite3.OperationalError):
        job.run_due(now)
    run = last_runs(world.database)[JOB_EXPIRY_TASKS]
    assert (run.ok, run.summary) == (False, "OperationalError")
    with world.database.transaction() as conn:
        conn.execute("ALTER TABLE task_expiry_weg RENAME TO task_expiry")
    retried = job.run_due(now)
    assert retried is not None
    assert retried.created == 1


def test_job_needs_tasks_and_a_source_application(tmp_path: Path) -> None:
    def kinds(**env: str) -> list[str] | None:
        settings = load_settings({**base_env(tmp_path), **env})
        database = Database(settings.database_path)
        database.migrate()
        job = expiry_job(settings, database)
        return None if job is None else [source.kind for source in job._sources]

    assert kinds() == [KIND_CERTIFICATE, KIND_LICENSE, KIND_CREDENTIAL, KIND_RULES]
    assert kinds(APPS_DISABLED="tasks") is None
    assert kinds(APPS_DISABLED="certmanager") == [KIND_LICENSE, KIND_CREDENTIAL, KIND_RULES]
    assert kinds(APPS_DISABLED="licenses") == [KIND_CERTIFICATE, KIND_RULES]
    assert kinds(APPS_DISABLED="licenses,certmanager") == [KIND_RULES]
    assert kinds(APPS_DISABLED="licenses,certmanager,firewall") is None


def test_settings_default_bounds_and_definitions(tmp_path: Path) -> None:
    settings = load_settings(base_env(tmp_path))
    assert settings.tasks_expiry == ExpiryTaskSettings()
    for kind in (KIND_CERTIFICATE, KIND_LICENSE, KIND_CREDENTIAL):
        assert settings.tasks_expiry.rule(kind) == ExpiryRule(enabled=False, days=30)
    changed = load_settings(
        {
            **base_env(tmp_path),
            "TASKS_EXPIRY_CERTIFICATES": "true",
            "TASKS_EXPIRY_LICENSES_DAYS": "90",
            "TASKS_EXPIRY_CREDENTIALS_DAYS": "7",
        }
    ).tasks_expiry
    assert changed.certificates == ExpiryRule(enabled=True, days=30)
    assert not changed.licenses.enabled
    assert (changed.licenses.days, changed.credentials.days) == (90, 7)
    for raw in ("0", "366", "bald"):
        with pytest.raises(ConfigError, match="TASKS_EXPIRY_LICENSES_DAYS"):
            load_settings({**base_env(tmp_path), "TASKS_EXPIRY_LICENSES_DAYS": raw})
    found = [d for d in DEFINITIONS if d.key.startswith("TASKS_EXPIRY_")]
    assert [d.key for d in found] == [
        "TASKS_EXPIRY_CERTIFICATES",
        "TASKS_EXPIRY_CERTIFICATES_DAYS",
        "TASKS_EXPIRY_LICENSES",
        "TASKS_EXPIRY_LICENSES_DAYS",
        "TASKS_EXPIRY_CREDENTIALS",
        "TASKS_EXPIRY_CREDENTIALS_DAYS",
    ]
    assert {d.group for d in found} == {"Aufgaben aus Abläufen"}
    assert all(d.app == "tasks" and d.gui_only for d in found)
    assert [(d.kind, d.default) for d in found] == [("bool", "false"), ("int", "30")] * 3


def test_pages_show_settings_mark_and_backlink(tmp_path: Path) -> None:
    env = base_env(tmp_path)
    host = PortalHost(env, start_scheduler=False)
    with TestClient(host, base_url="https://portal.example.test") as client:
        assert login(client).status_code == 303
        page = client.get("/admin/settings?app=tasks").text
        assert "Aufgaben aus Abläufen" in page
        for key in ("CERTIFICATES", "LICENSES", "CREDENTIALS"):
            assert f'name="TASKS_EXPIRY_{key}"' in page
            assert f'name="TASKS_EXPIRY_{key}_DAYS"' in page
        assert page.count("Vorgabe: aus. Eingeschaltet legt das Portal") == 3
        token = csrf_from(page)
        answer = client.post(
            "/admin/settings",
            data={"csrf_token": token, "app": "tasks", "TASKS_EXPIRY_LICENSES_DAYS": "400"},
            follow_redirects=False,
        )
        assert answer.status_code == 400
        answer = client.post(
            "/admin/settings",
            data={
                "csrf_token": token,
                "app": "tasks",
                "TASKS_DAILY_TIME": "07:00",
                "TASKS_TICKET_STATES": "Neu=Offen\nNew=Offen\nTo Do=Offen",
                "TASKS_TICKET_MIN_DIGITS": "1",
                "TASKS_TICKET_MAX_DIGITS": "9",
                "TASKS_EXPIRY_CERTIFICATES": "true",
                "TASKS_EXPIRY_CERTIFICATES_DAYS": "30",
                "TASKS_EXPIRY_LICENSES": "true",
                "TASKS_EXPIRY_LICENSES_DAYS": "60",
                "TASKS_EXPIRY_CREDENTIALS": "false",
                "TASKS_EXPIRY_CREDENTIALS_DAYS": "30",
            },
            follow_redirects=False,
        )
        assert answer.status_code == 303
        settings, _ = resolve_settings(env)
        assert settings.tasks_expiry.licenses == ExpiryRule(enabled=True, days=60)
        assert settings.tasks_expiry.credentials == ExpiryRule(enabled=False, days=30)

        database = Database(settings.database_path)
        license_id = LicenseRepository(database).save_license(
            LicenseInput(
                product="Editor Pro",
                team="Betrieb",
                ends_on=utc_now().date() + timedelta(days=50),
            )
        )
        job = expiry_job(settings, database)
        assert job is not None
        result = job.run_due()
        assert result is not None
        assert result.created == 1
        with database.connect() as conn:
            task_id = conn.execute("SELECT task_id FROM task_expiry").fetchone()[0]
            logged = conn.execute(
                "SELECT actor, action, target FROM audit_log WHERE actor = ?", (ACTOR,)
            ).fetchall()
        assert [tuple(row) for row in logged] == [
            (ACTOR, "Aufgabe anlegen", f"#{task_id} (Betrieb), automatisch: Lizenz läuft ab")
        ]

        task_page = client.get(f"/tasks/{task_id}").text
        assert "automatisch angelegt</span>" in task_page
        assert "Automatisch angelegt: Lizenz läuft ab." in task_page
        assert f"von {ACTOR}" in task_page
        assert f'href="/licenses/licenses/{license_id}"' in task_page
        license_page = client.get(f"/licenses/licenses/{license_id}").text
        assert "Aufgaben, die hierauf verweisen" in license_page
        assert f'href="/tasks/{task_id}"' in license_page
        assert "Lizenz Editor Pro läuft am" in license_page
        info = client.get("/info").text
        assert "Aufgaben aus Abläufen" in info
        assert "ausgeschaltet: Zugänge (Verwaltung → Aufgaben)" in info


# --- Migration ----------------------------------------------------------------------------------


def test_migration_129_keeps_tasks_and_may_run_twice(tmp_path: Path) -> None:
    path = tmp_path / "portal.sqlite3"
    stamp = "2026-12-01T00:00:00Z"
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("PRAGMA foreign_keys = ON")
        for script in _MIGRATIONS[:128]:
            for statement in _split_statements(script):
                conn.execute(statement)
        conn.execute("PRAGMA user_version = 128")
        conn.execute(
            "INSERT INTO users (username, password_hash, role, created_at)"
            " VALUES ('anna', 'x', 'user', ?)",
            (stamp,),
        )
        conn.execute(
            "INSERT INTO tasks (title, team, assignee_id, created_by, created_at, updated_at)"
            " VALUES ('Prüfen', 'Betrieb', 1, 'anna', ?, ?)",
            (stamp, stamp),
        )
        conn.execute(
            "INSERT INTO task_events (task_id, at, actor, field) VALUES (1, ?, 'anna', 'created')",
            (stamp,),
        )

    database = Database(path)
    database.migrate()

    assert database.schema_version() == len(_MIGRATIONS) >= 129
    tasks = TaskRepository(database)
    task = tasks.get(1)
    assert task is not None
    assert (task.title, task.team, task.assignee_id, task.auto_kind) == ("Prüfen", "Betrieb", 1, "")
    assert len(tasks.events(1)) == 1
    with closing(sqlite3.connect(path)) as conn, conn:
        assert conn.execute("SELECT COUNT(*) FROM task_expiry").fetchone()[0] == 0
        # Je Objekt und Ablaufdatum eine Zeile.
        row = (
            "INSERT INTO task_expiry (kind, object_id, expires_on, created_at) VALUES (?, 7, ?, ?)"
        )
        conn.execute(row, ("license", "2027-03-21", stamp))
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(row, ("license", "2027-03-21", stamp))
        conn.execute(row, ("license", "2028-03-21", stamp))
        conn.execute(row, ("credential", "2027-03-21", stamp))
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(row, ("server", "2027-03-21", stamp))
        # Ein zweiter Lauf (Tests anderer Migrationen spielen sie erneut ab) lässt alles stehen.
        for statement in _split_statements(_MIGRATIONS[128]):
            conn.execute(statement)
        assert conn.execute("SELECT COUNT(*) FROM task_expiry").fetchone()[0] == 3
        assert conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 1
