-- 83 (3.59.0): Tickets als Punkte der Checkliste einer Aufgabe.
-- task_checklist.ticket ist die Nummer des Tickets in Azure DevOps, an das der Punkt gebunden
-- ist (leer bei Punkten von Hand). Das Portal hakt ihn ab, sobald das Ticket erledigt oder
-- geschlossen ist. tasks.after_tickets sagt, was geschieht, wenn ein Ticket den letzten offenen
-- Punkt abhakt: leer nichts weiter, erledigt setzt die Aufgabe auf Erledigt, pruefung hält den
-- Fortschritt bei 90 Prozent, bis jemand die Aufgabe erledigt.

    ALTER TABLE task_checklist ADD COLUMN ticket INTEGER;
    CREATE INDEX idx_task_checklist_ticket ON task_checklist(ticket) WHERE ticket IS NOT NULL;
    ALTER TABLE tasks ADD COLUMN after_tickets TEXT NOT NULL DEFAULT ''
        CHECK (after_tickets IN ('', 'erledigt', 'pruefung'));
