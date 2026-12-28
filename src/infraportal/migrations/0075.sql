-- 75 (3.51.0): Tickets, die von Hand an einer Aufgabe vermerkt werden. Bisher stand an einer
-- Aufgabe nur, was das Portal selbst angelegt hat (ticket_orders.task_id). Hier steht nur die
-- Nummer des Tickets: Es wurde außerhalb des Portals angelegt, das Portal kennt weder Titel noch
-- Projekt. Je Aufgabe jede Nummer einmal. Bestehende Aufgaben bekommen keine Zeile.
-- service_autostart: automatischer Start eines Dienstes je Server. attempts = so viele Versuche
-- (1 bis 3), wait_minutes = Abstand dazwischen. Ohne Zeile startet das Portal nichts. Das ist
-- die Vorgabe für alle Dienste, auch die bestehenden. tries zählt die fehlgeschlagenen Versuche
-- der laufenden Folge und steht wieder auf 0, sobald der Dienst läuft. Kein Fremdschlüssel auf
-- system_services: Die Tabelle wird bei jeder Abfrage neu geschrieben.
-- check_unwatched: was an einem Server von den Prüfungen „Dienst steht“ und „Aufgabe
-- fehlgeschlagen“ ausgenommen ist. kind = 'service' (name = Name des Dienstes) oder 'task'
-- (name = Pfad der Aufgabe). Ohne Zeile wird überwacht. Das ist die Vorgabe für alles, auch für
-- das Bestehende. Kein Fremdschlüssel auf system_services und system_tasks: Beide Tabellen
-- werden bei jeder Abfrage neu geschrieben.
-- user_teams.leads: Der Benutzer leitet dieses Sachgebiet (Verwaltung → Benutzer). Leitung sieht
-- in Aufgaben die Auslastung des Sachgebiets und darf dessen Aufgaben zuweisen und bearbeiten.
-- Vorgabe 0 für alle bestehenden Zeilen.
-- tasks.start_on: freiwilliger Beginn einer Aufgabe (Zeitstrahl). tasks.started_at: wann die
-- Aufgabe zum ersten Mal nicht mehr „Offen“ war; gilt als Beginn, wenn start_on leer ist.
-- Bestehende Aufgaben bekommen started_at aus dem Verlauf (erster Wechsel weg von „Offen“);
-- wer ohne solchen Eintrag schon nicht mehr offen ist, bekommt den Tag des Anlegens.

    CREATE TABLE task_tickets (
        task_id  INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
        number   INTEGER NOT NULL,
        added_at TEXT    NOT NULL,
        added_by TEXT    NOT NULL,
        PRIMARY KEY (task_id, number)
    );

    CREATE TABLE service_autostart (
        system_id    INTEGER NOT NULL REFERENCES systems(id) ON DELETE CASCADE,
        name         TEXT    NOT NULL,
        attempts     INTEGER NOT NULL,
        wait_minutes INTEGER NOT NULL,
        tries        INTEGER NOT NULL DEFAULT 0,
        last_try_at  TEXT,
        last_result  TEXT    NOT NULL DEFAULT '',
        PRIMARY KEY (system_id, name)
    );

    CREATE TABLE check_unwatched (
        system_id INTEGER NOT NULL REFERENCES systems(id) ON DELETE CASCADE,
        kind      TEXT    NOT NULL,
        name      TEXT    NOT NULL,
        set_at    TEXT    NOT NULL,
        set_by    TEXT    NOT NULL,
        PRIMARY KEY (system_id, kind, name)
    );

    ALTER TABLE user_teams ADD COLUMN leads INTEGER NOT NULL DEFAULT 0 CHECK (leads IN (0, 1));
    ALTER TABLE tasks ADD COLUMN start_on TEXT;
    ALTER TABLE tasks ADD COLUMN started_at TEXT;
    UPDATE tasks SET started_at = (
        SELECT MIN(e.at) FROM task_events e
        WHERE e.task_id = tasks.id AND e.field = 'status' AND e.old_value = 'Offen');
    UPDATE tasks SET started_at = created_at WHERE status <> 'offen' AND started_at IS NULL;
