-- 143 (6.3.0): Firewall, Regel-Check und Bestaetigung (firewall/reviews.py, firewall/rulecheck.py).
-- firewall_rule_confirmations: wann zuletzt jemand bestaetigt hat, dass die Regel gebraucht wird.
-- firewall_rule_accepted: ein bewusst akzeptierter Befund mit Begruendung. signature haelt fest,
-- wofuer das galt; aendern sich Quelle, Ziel, Ports oder Befund, zaehlt er nicht mehr.
-- Beide haengen an der Regel, gehen mit ihr und folgen ihrem Team (teamscope.py). Der Benutzername
-- bleibt als Text, auch wenn das Konto geloescht wird.
-- task_expiry nimmt die Art 'rules' auf (eine Aufgabe je Server). SQLite aendert ein CHECK nicht
-- nachtraeglich, deshalb wird die Tabelle neu aufgebaut, alle Zeilen bleiben erhalten. An ihr
-- haengt keine andere Tabelle, die Migration laeuft trotzdem ohne Fremdschluessel
-- (db._WITHOUT_FOREIGN_KEYS), wie jeder Umbau mit DROP TABLE.
-- Mit IF NOT EXISTS, weil Tests aelterer Migrationen sie auf einer fertigen Datenbank erneut
-- abspielen, der Umbau laesst sich beliebig oft wiederholen.
CREATE TABLE IF NOT EXISTS firewall_rule_confirmations (
    rule_id      INTEGER PRIMARY KEY REFERENCES firewall_rules(id) ON DELETE CASCADE,
    confirmed_at TEXT    NOT NULL,
    confirmed_by TEXT    NOT NULL
);
CREATE TABLE IF NOT EXISTS firewall_rule_accepted (
    rule_id     INTEGER PRIMARY KEY REFERENCES firewall_rules(id) ON DELETE CASCADE,
    signature   TEXT    NOT NULL,
    reason      TEXT    NOT NULL CHECK (reason <> ''),
    accepted_at TEXT    NOT NULL,
    accepted_by TEXT    NOT NULL
);
CREATE TABLE task_expiry_new (
    id          INTEGER PRIMARY KEY,
    kind        TEXT    NOT NULL
                CHECK (kind IN ('certificate', 'license', 'credential', 'rules')),
    object_id   INTEGER NOT NULL,
    expires_on  TEXT    NOT NULL,
    task_id     INTEGER,
    created_at  TEXT    NOT NULL,
    made_at     TEXT,
    UNIQUE (kind, object_id, expires_on)
);
INSERT INTO task_expiry_new (id, kind, object_id, expires_on, task_id, created_at, made_at)
    SELECT id, kind, object_id, expires_on, task_id, created_at, made_at FROM task_expiry;
DROP TABLE task_expiry;
ALTER TABLE task_expiry_new RENAME TO task_expiry;
CREATE INDEX idx_task_expiry_task ON task_expiry(task_id);
