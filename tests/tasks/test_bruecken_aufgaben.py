"""Aufgaben aus anderen Anwendungen gehen einen Weg (``tasks/automatic.py``).

Die Brücken „Aufgaben nach dem Löschen“ (``web/followups.py``) und „Dokument prüfen“
(``web/doc_bridge.py``) legten Aufgaben ohne Eintrag im Änderungsprotokoll an und wiesen sie
Personen zu, die im Sachgebiet der Aufgabe nicht wählbar sind (nie angemeldet, anderes
Sachgebiet). Jetzt gilt dieselbe Regel wie im Formular und bei den Aufgaben aus Abläufen.
"""

from __future__ import annotations

from datetime import date, timedelta
from zoneinfo import ZoneInfo

from infraportal.audit import AuditLog
from infraportal.db import to_db_timestamp, utc_now
from infraportal.docs.repository import DocRepository
from infraportal.docs.review import ReviewTask
from infraportal.followups import Gone
from infraportal.tasks.automatic import ACTION_CREATE, create_task, people_by_id, selectable
from infraportal.tasks.models import FIELD_AUTO, TaskInput
from infraportal.web.doc_bridge import DocTaskBridge
from infraportal.web.followups import DeletionFollowups

from .helpers import World, as_user
from .test_folgeaufgaben import _doc, _docs_for, _made
from .test_verweise import world  # noqa: F401 - Fixture

CERT_TITLE = "Zertifikat portal.firma.example gelöscht: Verweise prüfen"


def _logged_in(w: World, name: str) -> None:
    with w.database.transaction() as conn:
        conn.execute(
            "UPDATE users SET last_login_at = ? WHERE id = ?",
            (to_db_timestamp(utc_now()), w.ids[name]),
        )


def _created(w: World) -> list[tuple[str, str, str]]:
    """(Akteur, Aktion, Ziel) der Einträge „Aufgabe anlegen“ im Änderungsprotokoll."""
    with w.database.connect() as conn:
        return [
            (row["actor"], row["action"], row["target"])
            for row in conn.execute(
                "SELECT actor, action, target FROM audit_log WHERE action = ? ORDER BY id",
                (ACTION_CREATE,),
            )
        ]


def _delete_cert(client, cert: int, user: str) -> None:
    token = as_user(client, user)
    answer = client.post(
        f"/certmanager/certificates/{cert}/delete",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert answer.status_code == 303


# --- Wählbarkeit --------------------------------------------------------------------------------


def test_regel_ist_die_des_formulars(world) -> None:  # noqa: F811
    _, w, _ = world
    people = people_by_id(w.tasks)
    ids = w.ids
    assert selectable(people, ids["anna"], "Betrieb") == ids["anna"]
    assert selectable(people, ids["anna"], " betrieb ") == ids["anna"]
    assert selectable(people, ids["dora"], "Betrieb") is None  # nie angemeldet
    assert selectable(people, ids["emil"], "Betrieb") is None  # gesperrt
    assert selectable(people, ids["carla"], "Betrieb") is None  # anderes Sachgebiet
    assert selectable(people, ids["anna"], "") is None
    assert selectable(people, 9999, "Betrieb") is None
    assert selectable(people, None, "Betrieb") is None
    for person in people.values():
        for team in ("Betrieb", "Netz", "Stab", ""):
            assert (selectable(people, person.id, team) is not None) == person.selectable_in(team)


def test_loeschen_nie_angemeldete_person_wird_nicht_verantwortlich(world) -> None:  # noqa: F811
    """dora war nie angemeldet und ist im Formular nicht wählbar; carla löscht und gehört nicht
    zum Sachgebiet des Dokuments. Die Aufgabe bleibt ohne verantwortliche Person in Betrieb."""
    client, w, ids = world
    licence = ids["license-netz"]
    _doc(w, "Netzplan Betrieb", owner="dora", licenses_licenses=licence)
    _docs_for(w, "carla")
    token = as_user(client, "carla")
    answer = client.post(
        f"/licenses/licenses/{licence}/delete", data={"csrf_token": token}, follow_redirects=False
    )
    assert answer.status_code == 303
    (task,) = _made(w, "Lizenz Netzplaner gelöscht: Verweise prüfen")
    assert (task.assignee_id, task.team) == (None, "Betrieb")
    assert task.created_by == "carla"


def test_loeschen_person_ausserhalb_des_sachgebiets_wird_ersetzt(world) -> None:  # noqa: F811
    """carla ist zuständig für ein Dokument in Betrieb, gehört aber nur zu Netz: Die Aufgabe
    bekommt anna, die löscht und in Betrieb wählbar ist."""
    client, w, ids = world
    _doc(w, "Fremdes Dokument", owner="carla", certmanager_certificates=ids["cert"])
    _docs_for(w, "anna")
    _delete_cert(client, ids["cert"], "anna")
    (task,) = _made(w, CERT_TITLE)
    assert (task.assignee_id, task.team) == (w.ids["anna"], "Betrieb")


def test_loeschen_gesperrte_person_wird_ersetzt(world) -> None:  # noqa: F811
    client, w, ids = world
    _doc(w, "Altbestand", owner="emil", certmanager_certificates=ids["cert"])
    _docs_for(w, "anna")
    _delete_cert(client, ids["cert"], "anna")
    (task,) = _made(w, CERT_TITLE)
    assert task.assignee_id == w.ids["anna"]


# --- Änderungsprotokoll -------------------------------------------------------------------------


def test_loeschen_schreibt_jede_aufgabe_ins_protokoll(world) -> None:  # noqa: F811
    client, w, ids = world
    _logged_in(w, "dora")
    _doc(w, "Wiederanlauf", owner="dora", certmanager_certificates=ids["cert"])
    _doc(w, "Altes Handbuch", certmanager_certificates=ids["cert"])
    _docs_for(w, "anna")
    _delete_cert(client, ids["cert"], "anna")
    made = _made(w, CERT_TITLE)
    assert {task.assignee_id for task in made} == {w.ids["dora"], w.ids["anna"]}
    assert _created(w) == [
        (
            "anna",
            "Aufgabe anlegen",
            f"#{task.id} (Betrieb), automatisch: Zertifikat portal.firma.example gelöscht",
        )
        for task in made
    ]
    # Die Löschung selbst steht weiter genau einmal im Protokoll.
    with w.database.connect() as conn:
        deleted = conn.execute(
            "SELECT COUNT(*) FROM audit_log WHERE action LIKE 'Zertifikat%löschen%'"
        ).fetchone()[0]
    assert deleted == 1


def test_fehlendes_dokument_schreibt_die_aufgabe_ins_protokoll(world) -> None:  # noqa: F811
    _, w, _ = world
    _logged_in(w, "dora")
    gone_doc = _doc(w, "Altes Konzept", owner="anna")
    _doc(w, "Übersicht", owner="dora", docs=gone_doc)
    docs = DocRepository(w.database)
    now = utc_now()
    with w.database.transaction() as conn:
        conn.execute(
            "UPDATE docs SET missing_since = ? WHERE id = ?",
            (to_db_timestamp(now - timedelta(days=8)), gone_doc),
        )
    (lost,) = docs.lost(now - timedelta(days=7))
    followups = DeletionFollowups(
        w.database,
        w.tasks,
        docs,
        lambda app: True,
        ZoneInfo("Europe/Berlin"),
        AuditLog(w.database),
    )
    assert followups.after_missing(Gone("docs", lost.id, lost.title, lost.team), lost.owner_id) == 1
    (task,) = _made(w, "Dokument Altes Konzept fehlt: Verweise prüfen")
    assert task.assignee_id == w.ids["dora"]
    assert _created(w) == [
        (
            "Dokumentation",
            "Aufgabe anlegen",
            f"#{task.id} (Betrieb), automatisch: Dokument Altes Konzept fehlt",
        )
    ]


def test_fehlendes_dokument_ohne_waehlbare_person_bleibt_unzugewiesen_im_sachgebiet(
    world,  # noqa: F811
) -> None:
    """Die Aufgabe entsteht ohne Person im Sachgebiet des fehlenden Dokuments; bis 4.11.0 legte
    der Lauf dann keine an."""
    _, w, _ = world
    gone_doc = _doc(w, "Altes Konzept", owner="emil")
    _doc(w, "Übersicht", owner="dora", docs=gone_doc)
    docs = DocRepository(w.database)
    followups = DeletionFollowups(
        w.database,
        w.tasks,
        docs,
        lambda app: True,
        ZoneInfo("Europe/Berlin"),
        AuditLog(w.database),
    )
    gone = Gone("docs", gone_doc, "Altes Konzept", "Betrieb")
    assert followups.after_missing(gone, w.ids["emil"]) == 1
    (task,) = _made(w, "Dokument Altes Konzept fehlt: Verweise prüfen")
    assert (task.assignee_id, task.team) == (None, "Betrieb")
    assert len(_created(w)) == 1


# --- Dokument prüfen ----------------------------------------------------------------------------


def _review(owner_id: int, team: str = "Betrieb") -> ReviewTask:
    return ReviewTask(7, "Wiederanlauf", team, owner_id, date(2027, 1, 20), date(2027, 1, 6))


def test_dokument_pruefen_waehlbare_person_und_protokoll(world) -> None:  # noqa: F811
    _, w, _ = world
    bridge = DocTaskBridge(w.tasks, AuditLog(w.database))
    task = w.tasks.get(bridge.create(_review(w.ids["anna"])))
    assert task is not None
    assert (task.assignee_id, task.team, task.created_by) == (
        w.ids["anna"],
        "Betrieb",
        "Dokumentation",
    )
    assert [event for event in w.tasks.events(task.id) if event.field == FIELD_AUTO] == []
    assert _created(w) == [
        (
            "Dokumentation",
            "Aufgabe anlegen",
            f"#{task.id} (Betrieb), automatisch: Dokument #docs/7 prüfen",
        )
    ]


def test_dokument_pruefen_nicht_waehlbare_person_bleibt_im_sachgebiet(world) -> None:  # noqa: F811
    _, w, _ = world
    bridge = DocTaskBridge(w.tasks, AuditLog(w.database))
    for name in ("dora", "emil", "carla"):  # nie angemeldet, gesperrt, anderes Sachgebiet
        task = w.tasks.get(bridge.create(_review(w.ids[name])))
        assert task is not None
        assert (task.assignee_id, task.team) == (None, "Betrieb"), name
        notes = [e.new_value for e in w.tasks.events(task.id) if e.field == FIELD_AUTO]
        assert notes == [f"ohne verantwortliche Person: {name} ist im Sachgebiet nicht wählbar"], (
            name
        )
        assert task.due_on == date(2027, 1, 20)
    assert len(_created(w)) == 3
    # Ein Benutzer, den es nicht mehr gibt.
    task = w.tasks.get(bridge.create(_review(9999)))
    assert task is not None
    assert task.assignee_id is None


def test_bruecke_ohne_protokoll_legt_trotzdem_an(world) -> None:  # noqa: F811
    _, w, _ = world
    number = DocTaskBridge(w.tasks).create(_review(w.ids["anna"]))
    assert w.tasks.get(number) is not None
    assert _created(w) == []


def test_huelle_reicht_checkliste_und_anlegende_person_durch(world) -> None:  # noqa: F811
    _, w, _ = world
    seen: list[tuple[str, str]] = []
    number = create_task(
        w.tasks,
        TaskInput(title="Verweise prüfen", team="Netz", assignee_id=w.ids["carla"]),
        actor="anna",
        actor_id=w.ids["anna"],
        now=utc_now(),
        origin="Probe",
        audit=lambda action, target: seen.append((action, target)),
        items=("eins", "zwei"),
    )
    task = w.tasks.get(number)
    assert task is not None
    assert (task.assignee_id, task.assigned_by_id, task.created_by) == (
        w.ids["carla"],
        w.ids["anna"],
        "anna",
    )
    assert [item.text for item in w.tasks.checklist(number)] == ["eins", "zwei"]
    assert seen == [("Aufgabe anlegen", f"#{number} (Netz), automatisch: Probe")]
