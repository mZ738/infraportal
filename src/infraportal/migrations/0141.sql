-- 141 (6.1.0): Server / Systeme, von Hand eingetragene Aenderungen im Verlauf (systems/journal.py).
-- Eine eigene Tabelle neben system_changes, weil die Bereinigung nach SYSTEMS_HISTORY_DAYS nur
-- gemeldete Aenderungen entfernt. happened_at ist der eingetragene Zeitpunkt der Aenderung (UTC).
-- author ist der Benutzername und bleibt, wenn das Konto geloescht wird, author_id entscheidet,
-- wer den Eintrag aendern darf. AUTOINCREMENT, damit eine alte Seite nach dem Loeschen nie einen
-- anderen Eintrag trifft. Der Fremdschluessel auf systems loescht die Eintraege mit dem Server und
-- schraenkt sie nach Team ein (teamscope.py).
-- Die Tabelle beginnt leer, bestehende Daten aendern sich nicht. Mit IF NOT EXISTS, weil Tests
-- aelterer Migrationen sie auf einer fertigen Datenbank erneut abspielen.
CREATE TABLE IF NOT EXISTS system_journal (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    system_id        INTEGER NOT NULL REFERENCES systems(id) ON DELETE CASCADE,
    happened_at      TEXT    NOT NULL,
    text             TEXT    NOT NULL CHECK (text <> ''),
    details          TEXT    NOT NULL DEFAULT '',
    ticket_reference TEXT    NOT NULL DEFAULT '',
    author_id        INTEGER REFERENCES users(id) ON DELETE SET NULL,
    author           TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_system_journal_system ON system_journal(system_id, happened_at);
