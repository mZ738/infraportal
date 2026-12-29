"""Seit 3.65.0: Aufgaben nach dem Löschen eines Eintrags, auf den noch verwiesen wird.

Folgeaufgaben (followups.py): Die Bestätigungsseite zeigt vorher, was verweist. Danach
bekommt je zuständige Person eine Aufgabe mit einem Punkt je Dokument oder Notiz; ohne zuständige
Person und für Notizen die Person, die löscht. Offene Aufgaben, die verweisen, bekommen einen
Kommentar. Ein Dokument, dessen Datei sieben Tage fehlt, gilt als gelöscht.
"""

from __future__ import annotations

from datetime import timedelta
from zoneinfo import ZoneInfo

from infraportal.db import to_db_timestamp, utc_now
from infraportal.docs.repository import DocRepository
from infraportal.followups import Gone
from infraportal.repository import ROLE_USER
from infraportal.tasks.models import PORTAL_AUTHOR, STATUS_DONE, Task
from infraportal.web.followups import DeletionFollowups

from .helpers import add_task, as_user
from .test_verweise import world  # noqa: F401 - Fixture

STAMP = "2026-12-09T00:00:00Z"


def _doc(w, title: str, team: str = "Betrieb", owner: str | None = None, **links: int) -> int:
    """Ein Dokument; ``links`` als Art=Nummer, z. B. ``certmanager_certificates=3``."""
    with w.database.transaction() as conn:
        doc = conn.execute(
            "INSERT INTO docs (team, path, title, owner_id, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (team, f"{team}/{title}.md", title, w.ids[owner] if owner else None, STAMP, STAMP),
        ).lastrowid
        for kind, number in links.items():
            conn.execute(
                "INSERT INTO doc_links (doc_id, kind, target_id) VALUES (?, ?, ?)",
                (doc, kind.replace("_", "/"), number),
            )
    assert doc is not None
    return doc


def _docs_for(w, *names: str) -> None:
    for name in names:
        w.users.set_app_role(name, "docs", ROLE_USER)


def _logged_in(w, name: str) -> None:
    """dora war in ``build_world`` nie angemeldet und ist damit nirgends wählbar. Seit die
    Aufgaben nach dem Löschen die Regel des Formulars anwenden, bekäme sie keine."""
    with w.database.transaction() as conn:
        conn.execute(
            "UPDATE users SET last_login_at = ? WHERE id = ?",
            (to_db_timestamp(utc_now()), w.ids[name]),
        )


def _made(w, title: str) -> list[Task]:
    with w.database.connect() as conn:
        ids = [
            row[0]
            for row in conn.execute("SELECT id FROM tasks WHERE title = ? ORDER BY id", (title,))
        ]
    found = [w.tasks.get(task_id) for task_id in ids]
    return [task for task in found if task is not None]


def _items(w, task: Task) -> list[str]:
    return [item.text for item in w.tasks.checklist(task.id)]


def test_zertifikat_loeschen_zeigt_verweise_und_legt_aufgaben_an(world) -> None:  # noqa: F811
    client, w, ids = world
    _logged_in(w, "dora")
    cert = ids["cert"]
    owned = _doc(w, "Wiederanlauf", owner="dora", certmanager_certificates=cert)
    orphan = _doc(w, "Altes Handbuch", certmanager_certificates=cert)
    with w.database.transaction() as conn:
        conn.execute(
            "UPDATE licenses SET note = ? WHERE id = ?",
            (f"Zertifikat: #certmanager/certificates/{cert}", ids["license"]),
        )
    open_task = add_task(w, "Zertifikat tauschen", description=f"#certmanager/certificates/{cert}")
    done_task = add_task(w, "Erledigt", description=f"#certmanager/certificates/{cert}")
    _docs_for(w, "anna")
    w.tasks.set_status(w.tasks.get(done_task), STATUS_DONE, "", actor="admin", now=utc_now())  # type: ignore[arg-type]

    token = as_user(client, "anna")
    page = client.get(f"/certmanager/certificates/{cert}/delete").text
    assert "3 Einträge verweisen hierauf." in page
    assert f'href="/docs/{owned}">Wiederanlauf</a>' in page
    assert f'href="/docs/{orphan}">Altes Handbuch</a>' in page
    assert "Editor Pro" in page
    assert "1 offene Aufgabe verweist hierauf" in page

    answer = client.post(
        f"/certmanager/certificates/{cert}/delete",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert answer.status_code == 303

    made = _made(w, "Zertifikat portal.firma.example gelöscht: Verweise prüfen")
    by_owner = {task.assignee_id: task for task in made}
    assert set(by_owner) == {w.ids["dora"], w.ids["anna"]}
    dora = by_owner[w.ids["dora"]]
    assert dora.team == "Betrieb"
    assert _items(w, dora) == [
        f"Dokument „Wiederanlauf“ (#docs/{owned}): Verweis auf Zertifikat"
        " portal.firma.example anpassen"
    ]
    assert "wurde am" in dora.description
    assert "von anna gelöscht" in dora.description
    # Der gelöschte Eintrag steht nur mit Namen in der Aufgabe, nicht als neuer toter Verweis.
    assert f"#certmanager/certificates/{cert}" not in dora.description
    anna = by_owner[w.ids["anna"]]
    assert sorted(_items(w, anna)) == sorted(
        [
            f"Dokument „Altes Handbuch“ (#docs/{orphan}): Verweis auf Zertifikat"
            " portal.firma.example anpassen",
            f"Lizenz „Editor Pro“ (#licenses/licenses/{ids['license']}): Verweis auf Zertifikat"
            " portal.firma.example anpassen",
        ]
    )
    # Die offene Aufgabe bekommt einen Kommentar des Portals, die erledigte nicht.
    comments = w.tasks.comments(open_task)
    assert [c.author_name for c in comments] == [PORTAL_AUTHOR]
    assert "wurde am" in comments[0].text
    assert "führt nicht mehr weiter" in comments[0].text
    assert w.tasks.comments(done_task) == []


def test_server_nimmt_stammdaten_und_firewall_regeln_mit(world) -> None:  # noqa: F811
    client, w, ids = world
    rule = ids["rule"]
    with w.database.connect() as conn:
        query = "SELECT system_id FROM servers WHERE id = ?"
        system = conn.execute(query, (ids["fw-srv-app01"],)).fetchone()[0]
    _logged_in(w, "dora")
    doc = _doc(w, "Freigaben", owner="dora", firewall_rules=rule)
    _docs_for(w, "anna")
    token = as_user(client, "anna")
    page = client.get(f"/systems/systems/{system}/delete").text
    assert "1 Eintrag verweist hierauf." in page
    assert f'href="/docs/{doc}">Freigaben</a>' in page

    answer = client.post(
        f"/systems/systems/{system}/delete", data={"csrf_token": token}, follow_redirects=False
    )
    assert answer.status_code == 303
    (task,) = _made(w, "Server srv-app01 gelöscht: Verweise prüfen")
    assert task.assignee_id == w.ids["dora"]
    assert "Mit gelöscht: 2 weitere Einträge." in task.description
    assert _items(w, task) == [
        f"Dokument „Freigaben“ (#docs/{doc}): Verweis auf Firewall-Regel"
        " srv-app01 ↔ 10.0.20.7 (TCP 443) anpassen"
    ]


def test_eingeschraenkte_person_sieht_nur_die_zahl(world) -> None:  # noqa: F811
    client, w, ids = world
    licence = ids["license-netz"]
    _logged_in(w, "dora")
    doc = _doc(w, "Netzplan Betrieb", owner="dora", licenses_licenses=licence)
    _docs_for(w, "carla")
    token = as_user(client, "carla")
    page = client.get(f"/licenses/licenses/{licence}/delete").text
    assert "1 Eintrag verweist hierauf." in page
    assert "Diesen darfst du nicht öffnen." in page
    assert f"/docs/{doc}" not in page

    answer = client.post(
        f"/licenses/licenses/{licence}/delete", data={"csrf_token": token}, follow_redirects=False
    )
    assert answer.status_code == 303
    # Die Aufgabe entsteht im Sachgebiet des Dokuments, auch wenn carla es nicht sieht.
    (task,) = _made(w, "Lizenz Netzplaner gelöscht: Verweise prüfen")
    assert (task.assignee_id, task.team) == (w.ids["dora"], "Betrieb")


def test_ohne_verweise_kein_hinweis_und_keine_aufgabe(world) -> None:  # noqa: F811
    client, w, ids = world
    token = as_user(client, "anna")
    page = client.get(f"/licenses/pools/{ids['pool']}/delete").text
    assert "verweis" not in page.split("<main", 1)[-1].lower().split("</form>")[0]
    client.post(
        f"/licenses/pools/{ids['pool']}/delete", data={"csrf_token": token}, follow_redirects=False
    )
    assert _made(w, "Lizenzpool Pool Editor gelöscht: Verweise prüfen") == []


def test_fehlendes_dokument_nach_einer_woche(world) -> None:  # noqa: F811
    _, w, _ = world
    _logged_in(w, "dora")
    gone_doc = _doc(w, "Altes Konzept", owner="anna")
    referrer = _doc(w, "Übersicht", owner="dora", docs=gone_doc)
    docs = DocRepository(w.database)
    now = utc_now()
    with w.database.transaction() as conn:
        conn.execute(
            "UPDATE docs SET missing_since = ? WHERE id = ?",
            (to_db_timestamp(now - timedelta(days=8)), gone_doc),
        )
    # Erst nach sieben Tagen; gilt nur einmal.
    assert docs.lost(now - timedelta(days=9)) == []
    (lost,) = docs.lost(now - timedelta(days=7))
    followups = DeletionFollowups(
        w.database, w.tasks, docs, lambda app: True, ZoneInfo("Europe/Berlin")
    )
    made = followups.after_missing(Gone("docs", lost.id, lost.title, lost.team), lost.owner_id)
    docs.note_lost(lost.id, now)
    assert made == 1
    assert docs.lost(now) == []
    (task,) = _made(w, "Dokument Altes Konzept fehlt: Verweise prüfen")
    assert task.assignee_id == w.ids["dora"]
    assert _items(w, task) == [
        f"Dokument „Übersicht“ (#docs/{referrer}): Verweis auf Dokument Altes Konzept anpassen"
    ]
    assert "seit über einer Woche" in task.description


def test_server_ohne_sachgebiet_nimmt_das_der_notiz(world) -> None:  # noqa: F811
    """Ein Server ohne Firewall-Server hat kein Sachgebiet; die Aufgabe braucht eins und nimmt
    das des Eintrags, dessen Notiz verweist."""
    client, w, ids = world
    with w.database.transaction() as conn:
        system = conn.execute(
            "INSERT INTO systems (name, fqdn, first_report_at, last_report_at)"
            " VALUES ('srv-alt01', 'srv-alt01.firma.example', ?, ?)",
            (STAMP, STAMP),
        ).lastrowid
        conn.execute(
            "UPDATE credentials SET note = ? WHERE id = ?",
            (f"läuft auf #systems/{system}", ids["credential"]),
        )
    token = as_user(client, "admin")
    assert "1 Eintrag verweist hierauf." in client.get(f"/systems/systems/{system}/delete").text
    answer = client.post(
        f"/systems/systems/{system}/delete", data={"csrf_token": token}, follow_redirects=False
    )
    assert answer.status_code == 303
    (task,) = _made(w, "Server srv-alt01 gelöscht: Verweise prüfen")
    assert (task.assignee_id, task.team) == (w.ids["admin"], "Betrieb")
    assert _items(w, task) == [
        f"Zugang „svc-backup“ (#licenses/credentials/{ids['credential']}): Verweis auf Server"
        " srv-alt01 anpassen"
    ]
