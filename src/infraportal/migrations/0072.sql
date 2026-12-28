-- 72 (3.47.0): Anwendung Aufgaben: wiederkehrende Aufgaben.
-- recurrence: leer = keine, sonst taeglich, woechentlich oder monatlich. recurrence_day: der Tag
-- im Monat, an dem eine monatliche Aufgabe fällig sein soll (31 bleibt 31, auch wenn der Februar
-- auf den 28. kürzt). follows_id: die Aufgabe, auf die diese folgt; wird die Vorgängerin
-- gelöscht, bleibt die Folgeaufgabe ohne Verweis. recurred_at: wann aus dieser Aufgabe die
-- Folgeaufgabe entstand; steht dort ein Wert, legt erneutes Erledigen keine zweite an.
-- Bestehende Aufgaben bleiben ohne Wiederholung.

    ALTER TABLE tasks ADD COLUMN recurrence TEXT NOT NULL DEFAULT ''
        CHECK (recurrence IN ('', 'taeglich', 'woechentlich', 'monatlich'));
    ALTER TABLE tasks ADD COLUMN recurrence_day INTEGER;
    ALTER TABLE tasks ADD COLUMN follows_id INTEGER REFERENCES tasks(id) ON DELETE SET NULL;
    ALTER TABLE tasks ADD COLUMN recurred_at TEXT;
    CREATE INDEX idx_tasks_follows ON tasks(follows_id);
