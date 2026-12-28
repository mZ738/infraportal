-- 133: Sachgebiet bei der Erstanmeldung anfragen (teamrequests.py, web/team_requests.py).
-- team_requests: je Anfrage eine Zeile. status ist open, approved, rejected, withdrawn oder
-- expired (das Sachgebiet gibt es nicht mehr, oder die Person hat inzwischen eines). Je Person
-- gibt es hoechstens eine offene Anfrage (eindeutiger Teilindex). decided_by ist der
-- Benutzername dessen, der entschieden hat, als Text: Er bleibt lesbar, wenn das Konto geloescht
-- wird. seen_at steht, sobald die Person das Ergebnis einmal gesehen hat.
-- user_setup_steps: Der Einrichtungs-Dialog bekommt den Schritt 'team'. SQLite aendert ein CHECK
-- nicht nachtraeglich, deshalb wird die Tabelle neu aufgebaut; alle Zeilen bleiben erhalten. An
-- der Tabelle haengt keine andere, die Migration laeuft trotzdem ohne Fremdschluessel
-- (db._WITHOUT_FOREIGN_KEYS), wie jeder Umbau mit DROP TABLE.
-- Bestehende Daten aendern sich nicht. Mit IF NOT EXISTS, weil Tests aelterer Migrationen sie
-- auf einer fertigen Datenbank erneut abspielen; der Umbau laesst sich beliebig oft wiederholen.
CREATE TABLE IF NOT EXISTS team_requests (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    team       TEXT    NOT NULL,
    status     TEXT    NOT NULL DEFAULT 'open'
               CHECK (status IN ('open', 'approved', 'rejected', 'withdrawn', 'expired')),
    created_at TEXT    NOT NULL,
    decided_at TEXT,
    decided_by TEXT    NOT NULL DEFAULT '',
    reason     TEXT    NOT NULL DEFAULT '',
    seen_at    TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS team_requests_one_open
    ON team_requests (user_id) WHERE status = 'open';
CREATE INDEX IF NOT EXISTS team_requests_status ON team_requests (status);
CREATE TABLE user_setup_steps_new (
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    step       TEXT    NOT NULL
               CHECK (step IN ('welcome', 'team', 'design', 'target', 'token')),
    run        INTEGER NOT NULL DEFAULT 0,
    offered_at TEXT    NOT NULL,
    shown_at   TEXT,
    PRIMARY KEY (user_id, step)
);
INSERT INTO user_setup_steps_new (user_id, step, run, offered_at, shown_at)
    SELECT user_id, step, run, offered_at, shown_at FROM user_setup_steps;
DROP TABLE user_setup_steps;
ALTER TABLE user_setup_steps_new RENAME TO user_setup_steps;
