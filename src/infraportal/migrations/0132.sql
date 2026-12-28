-- 132: Eigene Startseite (web/home_layout.py). Je Benutzer und Baustein eine Zeile: Platz in
-- der Reihenfolge, Breite (half oder full), bei "Laeuft bald ab" der Zeitraum in Tagen und ob
-- der Baustein entfernt ist. Hat ein Benutzer keine Zeile, gilt die Vorgabe (alle Bausteine,
-- fuer die er das Recht hat, in fester Reihenfolge). Die erste eigene Aenderung schreibt alle
-- Bausteine fest, ein entfernter bleibt als Zeile mit hidden = 1 stehen: So heisst "keine
-- Zeile" immer Vorgabe und nie "alles entfernt".
-- Nur eine neue Tabelle, bestehende Daten aendern sich nicht. Mit IF NOT EXISTS, weil Tests
-- aelterer Migrationen sie auf einer fertigen Datenbank erneut abspielen.
CREATE TABLE IF NOT EXISTS user_home_widgets (
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    widget     TEXT    NOT NULL,
    position   INTEGER NOT NULL,
    width      TEXT    NOT NULL DEFAULT 'half' CHECK (width IN ('half', 'full')),
    days       INTEGER CHECK (days IS NULL OR days IN (7, 14, 30)),
    hidden     INTEGER NOT NULL DEFAULT 0 CHECK (hidden IN (0, 1)),
    updated_at TEXT    NOT NULL,
    PRIMARY KEY (user_id, widget)
);
