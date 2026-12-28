-- 109 (3.70.0): Eine Blockade kann auf ein Ticket in Azure DevOps warten (tasks/ticketsync.py).
-- Das Portal liest seinen Zustand und hebt die Blockade auf, sobald das Ticket erledigt oder
-- geschlossen ist und keine abhängige Aufgabe mehr offen ist.
ALTER TABLE tasks ADD COLUMN blocked_ticket INTEGER
    CHECK (blocked_ticket IS NULL OR blocked_ticket > 0);
