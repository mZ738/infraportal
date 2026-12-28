-- 130: Einrichtungs-Dialog nach der Anmeldung (setupsteps.py, web/setup_wizard.py). Je
-- Benutzer und Schritt eine Zeile: run ist der Lauf, in dem das Portal den Schritt zuletzt
-- angeboten hat (alle Schritte einer Anmeldung tragen dieselbe Nummer, der Dialog zeigt den
-- juengsten Lauf), offered_at dessen Zeitpunkt, shown_at der Zeitpunkt, an dem die Seite des
-- Schritts gezeigt wurde. Ein gezeigter Schritt wird nicht von selbst erneut angeboten.
-- Schritte: welcome, design, target (Benachrichtigungsziel), token (Zugriffstoken fuer Azure
-- DevOps).
-- Vorhandene Benutzer kennen das Portal: Begruessung und Design gelten fuer sie als gezeigt
-- (Lauf 0). Ziel und Token bietet die naechste Anmeldung an, wenn sie fehlen. Sonst aendert
-- sich an bestehenden Daten nichts. Mit IF NOT EXISTS und OR IGNORE, weil Tests aelterer
-- Migrationen sie auf einer fertigen Datenbank erneut abspielen.
CREATE TABLE IF NOT EXISTS user_setup_steps (
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    step       TEXT    NOT NULL CHECK (step IN ('welcome', 'design', 'target', 'token')),
    run        INTEGER NOT NULL DEFAULT 0,
    offered_at TEXT    NOT NULL,
    shown_at   TEXT,
    PRIMARY KEY (user_id, step)
);
INSERT OR IGNORE INTO user_setup_steps (user_id, step, run, offered_at, shown_at)
    SELECT id, 'welcome', 0, strftime('%Y-%m-%dT%H:%M:%SZ', 'now'),
           strftime('%Y-%m-%dT%H:%M:%SZ', 'now') FROM users;
INSERT OR IGNORE INTO user_setup_steps (user_id, step, run, offered_at, shown_at)
    SELECT id, 'design', 0, strftime('%Y-%m-%dT%H:%M:%SZ', 'now'),
           strftime('%Y-%m-%dT%H:%M:%SZ', 'now') FROM users;
