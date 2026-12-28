-- 71 (3.47.0): Anwendung Aufgaben: #-Verweise und Tickets.
-- task_links: die Verweise aus Titel, Beschreibung und Kommentaren einer Aufgabe (kind = Teil
-- zwischen # und Nummer, z. B. systems oder firewall/servers). Wird bei jeder Änderung an diesen
-- Texten neu berechnet und dient nur der Rückrichtung „Aufgaben, die hierauf verweisen“. Kein
-- Fremdschlüssel auf das Ziel: Der Verweis ist Text und darf auf einen gelöschten Eintrag zeigen.
-- ticket_orders.task_id: die Aufgabe, aus der heraus ein Ticket angelegt wurde. Bestehende
-- Zeilen bleiben ohne Wert. Wird die Aufgabe gelöscht, bleibt der Eintrag ohne Aufgabe.

    CREATE TABLE task_links (
        task_id   INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
        kind      TEXT    NOT NULL,
        target_id INTEGER NOT NULL,
        PRIMARY KEY (task_id, kind, target_id)
    );
    CREATE INDEX idx_task_links_target ON task_links(kind, target_id);
    ALTER TABLE ticket_orders ADD COLUMN task_id INTEGER REFERENCES tasks(id) ON DELETE SET NULL;
    CREATE INDEX idx_ticket_orders_task ON ticket_orders(task_id);
