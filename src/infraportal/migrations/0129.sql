-- 129: Aufgaben aus Ablaeufen (tasks/expiry.py). Laeuft ein Zertifikat, eine Lizenz oder ein
-- Zugang ab, legt das Portal eine Aufgabe an. Je Objekt und Ablaufdatum steht hier eine Zeile,
-- damit hoechstens eine Aufgabe entsteht, auch nach einem Neustart und auch dann, wenn ein
-- Mensch die Aufgabe erledigt oder geloescht hat. made_at ist leer, solange die Zeile nur
-- vorgemerkt ist und die Aufgabe noch fehlt. task_id hat keinen Fremdschluessel: Die Zeile
-- bleibt, wenn die Aufgabe geloescht wird, und die Nummern der Aufgaben, Zertifikate, Lizenzen
-- und Zugaenge vergibt SQLite seit Migration 95 nicht neu.
-- Nur neue Tabelle und Index, bestehende Daten aendern sich nicht. Mit IF NOT EXISTS, weil
-- Tests aelterer Migrationen sie auf einer fertigen Datenbank erneut abspielen.
CREATE TABLE IF NOT EXISTS task_expiry (
    id          INTEGER PRIMARY KEY,
    kind        TEXT    NOT NULL CHECK (kind IN ('certificate', 'license', 'credential')),
    object_id   INTEGER NOT NULL,
    expires_on  TEXT    NOT NULL,
    task_id     INTEGER,
    created_at  TEXT    NOT NULL,
    made_at     TEXT,
    UNIQUE (kind, object_id, expires_on)
);
CREATE INDEX IF NOT EXISTS idx_task_expiry_task ON task_expiry(task_id);
