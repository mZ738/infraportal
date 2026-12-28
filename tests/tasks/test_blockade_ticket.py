"""Seit 3.70.0: Blockade mit Suche und Vorschau und mit einem Ticket aus Azure DevOps.

„blockiert durch“ als Auswahl mit Vorschau statt Nummern, dazu
ein Feld nur für die Nummer eines Tickets in Azure DevOps. Das Portal holt den Zustand selbst und
hebt die Blockade auf, sobald das Ticket erledigt oder geschlossen ist.
"""

from __future__ import annotations

from infraportal.db import utc_now
from infraportal.tasks.models import PORTAL_AUTHOR, STATUS_DONE
from infraportal.tasks.ticketsync import TicketSync
from infraportal.tickets.facts import TicketFactsCache

from .helpers import add_task, as_user
from .test_ticket_checkliste import Azure, azure, close, world  # noqa: F401 (Fixtures)


def _block(client, token: str, task_id: int, **fields: str) -> str:
    answer = client.post(
        f"/tasks/{task_id}/blocked",
        data={"csrf_token": token, "reason": "", "blockers": "", "ticket": "", **fields},
        follow_redirects=False,
    )
    assert answer.status_code == 303, answer.text
    return answer.headers["location"]


def _sync(w, azure: Azure) -> TicketSync:  # noqa: F811
    return TicketSync(
        w.tasks, TicketFactsCache(azure, lambda: []), utc_now, lambda: utc_now().date()
    )


def test_formular_hat_suche_und_ticketfeld(world) -> None:  # noqa: F811
    client, w = world
    other = add_task(w, "Netzteile liefern", assignee_id=w.ids["anna"])
    task = add_task(w, "Server tauschen", assignee_id=w.ids["anna"])
    token = as_user(client, "anna")
    _block(client, token, task, reason="Teile fehlen", blockers=str(other))
    page = client.get(f"/tasks/{task}").text
    assert 'data-blocker-picker="/refs?target=tasks"' in page
    assert f'<li data-id="{other}"' in page
    assert "Netzteile liefern</li>" in page
    assert 'name="ticket"' in page
    assert "/tasks/static/blockers.js" in page
    # Die Vorschläge kommen aus der Suche des Portals, nur Aufgaben.
    found = client.get("/refs", params={"target": "tasks", "q": "Netzteile"}).json()
    assert f"#tasks/{other}" in [hit["token"] for hit in found["items"]]


def test_ticket_hebt_blockade_auf(world, azure: Azure) -> None:  # noqa: F811
    client, w = world
    task = add_task(w, "Firewall-Regel nutzen", assignee_id=w.ids["anna"])
    token = as_user(client, "anna")
    assert "msg=blocked_ticket" in _block(client, token, task, reason="Antrag", ticket="abc")
    _block(client, token, task, reason="Antrag läuft", ticket="#123456")
    blocked = w.tasks.get(task)
    assert (blocked.blocked, blocked.blocked_ticket) == (True, 123456)
    page = client.get(f"/tasks/{task}").text
    assert '<p class="blocked-ticket">Wartet auf Ticket' in page
    assert "Drucker im Lager" in page
    assert "Antrag läuft (wartet auf Ticket 123456)" in [e.new_value for e in w.tasks.events(task)]

    sync = _sync(w, azure)
    assert sync.run() == []
    close(azure, 123456)
    assert sync.run() == [task]
    freed = w.tasks.get(task)
    assert (freed.blocked, freed.blocked_ticket) == (False, None)
    comment = w.tasks.comments(task)[-1]
    assert comment.author_name == PORTAL_AUTHOR
    assert (
        comment.text == "Blockade aufgehoben: Ticket 123456 ist erledigt. Grund war: Antrag läuft"
    )


def test_ticket_und_aufgabe_beide_muessen_fertig_sein(world, azure: Azure) -> None:  # noqa: F811
    client, w = world
    other = add_task(w, "Kabel verlegen", assignee_id=w.ids["anna"])
    task = add_task(w, "Switch tauschen", assignee_id=w.ids["anna"])
    token = as_user(client, "anna")
    _block(client, token, task, reason="Material", blockers=str(other), ticket="234567")
    # Erst die Aufgabe: Die Blockade wartet weiter auf das Ticket.
    w.tasks.set_status(w.tasks.get(other), STATUS_DONE, "", actor="anna", now=utc_now())
    assert w.tasks.get(task).blocked
    # Dann das Ticket: aufgehoben.
    close(azure, 234567, "Done")
    assert _sync(w, azure).run() == [task]
    assert not w.tasks.get(task).blocked


def test_ticket_zuerst_dann_wartet_es_auf_die_aufgabe(world, azure: Azure) -> None:  # noqa: F811
    client, w = world
    other = add_task(w, "Kabel verlegen", assignee_id=w.ids["anna"])
    task = add_task(w, "Switch tauschen", assignee_id=w.ids["anna"])
    token = as_user(client, "anna")
    _block(client, token, task, reason="Material", blockers=str(other), ticket="234567")
    close(azure, 234567)
    # Beim Öffnen der Aufgabe gleicht die Seite selbst ab.
    page = client.get(f"/tasks/{task}").text
    still = w.tasks.get(task)
    assert (still.blocked, still.blocked_ticket) == (True, None)
    assert '<p class="blocked-ticket">' not in page
    assert w.tasks.comments(task)[-1].text == (
        f"Ticket 234567 ist erledigt. Die Blockade wartet noch auf #tasks/{other}."
    )
    w.tasks.set_status(w.tasks.get(other), STATUS_DONE, "", actor="anna", now=utc_now())
    assert not w.tasks.get(task).blocked


def test_aufheben_loescht_das_ticket(world) -> None:  # noqa: F811
    client, w = world
    task = add_task(w, "Zertifikat tauschen", assignee_id=w.ids["anna"])
    token = as_user(client, "anna")
    _block(client, token, task, reason="CA", ticket="123456")
    _block(client, token, task, action="unblock")
    assert w.tasks.get(task).blocked_ticket is None
