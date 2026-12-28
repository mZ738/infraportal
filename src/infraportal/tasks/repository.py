"""Aufgaben, ihre Checkliste, Kommentare und Verlauf.

Jede Aufgabe gehört zu einem Sachgebiet (``team``, Pflicht); die Einschränkung nach Sachgebiet
(``teamscope``) filtert ``tasks`` und alles, was per Fremdschlüssel daran hängt. Personen sind
die Benutzer des Portals; ``users`` filtert die Einschränkung nie.

Seit Stufe 3 hält ``task_links`` die ``#``-Verweise aus Titel, Beschreibung und Kommentaren
(``tasklinks.py``); die Tabelle wird bei jeder Änderung an diesen Texten neu berechnet und dient
nur der Rückrichtung „Aufgaben, die hierauf verweisen“.

Seit Stufe 4 kann eine Aufgabe wiederkehren (``recurrence.py``): Wird sie erledigt, entsteht
in derselben Transaktion genau eine Folgeaufgabe (``_recur`` in ``services/recurrence.py``).

Jede Aufgabe hat eine verantwortliche Person
(``assignee_id``; leer nur noch bei Altbestand und nach dem Löschen eines Benutzers, die
Oberfläche verlangt sie), beliebig viele Mitwirkende (``task_contributors``, nie die
verantwortliche Person) und einen Fortschritt in Prozent: aus der Checkliste gerechnet, ohne
Checkliste von Hand in Zehnerschritten (``tasks.progress``), erledigt immer 100.

Seit 3.59.0 kann ein Punkt der Checkliste an ein Ticket gebunden sein
(``task_checklist.ticket``): Das Portal hakt ihn ab, sobald das Ticket erledigt oder
geschlossen ist (``sync_ticket_items``), von Hand lässt er sich nicht abhaken.
``tasks.after_tickets`` sagt, was geschieht, wenn ein Ticket den letzten offenen Punkt abhakt.

Hier steht nur noch die Zusammensetzung. Konstanten, Fehler
und Datenklassen liegen in ``models.py``, die Bereiche unter ``repositories/`` (``queries``,
``tasks``, ``checklist``, ``tickets``, ``comments``; gemeinsam ``base``) und ``services/``
(``blocking``, ``recurrence``). Die Teilklassen sind Mixins derselben Klasse: Methoden rufen
einander über ``self`` und reichen die Verbindung einer Transaktion weiter wie zuvor.
"""

from __future__ import annotations

from .repositories.comments import TaskComments
from .repositories.tickets import TaskTickets


class TaskRepository(TaskTickets, TaskComments):
    """Lesen und Schreiben der Aufgaben, aus Teilklassen je Bereich zusammengesetzt.

    ``TaskTickets`` erbt Lesen (``TaskQueries``), Kern (``TaskCore`` mit ``TaskBlocking`` und
    ``TaskRecurrence``) und Checkliste (``TaskChecklist``), weil der Ticket-Abgleich alle drei in
    einer Transaktion braucht; dazu kommen die Kommentare. Alle teilen ``TaskRepositoryBase``.
    """
