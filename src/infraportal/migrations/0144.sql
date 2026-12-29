-- 144 (6.4.0): Berichte.
-- report_daily: Bestandszahlen je Tag (reports/stock.py). team leer: alle Eintraege
-- zusammen, eigens gezaehlt und nicht aus den Teams summiert. Sonst die Zahlen eines Teams, so wie
-- jemand sie sieht, der nur dieses Team sehen darf. Die Tabelle beginnt leer: Fuer fruehere Tage
-- gibt es keinen Stand, und der Bericht sagt das.
-- report_subscriptions bekommt die Art des Berichts (reports/kinds.py). Bestehende Abos bleiben
-- unveraendert und sind Abos der Management-Summary. Eine Spalte laesst sich nicht wiederholbar
-- anfuegen, deshalb wird die Tabelle neu aufgebaut. An ihr haengt keine andere Tabelle, die
-- Migration laeuft trotzdem ohne Fremdschluessel (db._WITHOUT_FOREIGN_KEYS), wie jeder Umbau mit
-- DROP TABLE. Mit IF NOT EXISTS, weil Tests aelterer
-- Migrationen sie auf einer fertigen Datenbank erneut abspielen.
-- report_notes: Anmerkung je Bericht, Zeitraum und Team (reports/notes.py). team leer: gilt dem
-- Bericht ueber alle Teams.
CREATE TABLE IF NOT EXISTS report_daily (
    day   TEXT    NOT NULL,
    team  TEXT    NOT NULL DEFAULT '' COLLATE NOCASE,
    name  TEXT    NOT NULL,
    value INTEGER NOT NULL,
    PRIMARY KEY (day, team, name)
) WITHOUT ROWID;
CREATE TABLE report_subscriptions_new (
    id               INTEGER PRIMARY KEY,
    user_id          INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    user_receiver_id INTEGER NOT NULL REFERENCES user_receivers(id) ON DELETE CASCADE,
    report           TEXT    NOT NULL DEFAULT 'zusammenfassung'
                     CHECK (report IN ('zusammenfassung', 'uebersicht', 'schwachstellen', 'tickets')),
    cadence          TEXT    NOT NULL CHECK (cadence IN ('woche', 'monat')),
    team             TEXT    NOT NULL DEFAULT '',
    enabled          INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    created_at       TEXT    NOT NULL,
    last_period      TEXT    NOT NULL DEFAULT '',
    last_attempt_at  TEXT,
    last_ok          INTEGER NOT NULL DEFAULT 1 CHECK (last_ok IN (0, 1)),
    last_result      TEXT    NOT NULL DEFAULT ''
);
INSERT INTO report_subscriptions_new (id, user_id, user_receiver_id, cadence, team, enabled,
                                      created_at, last_period, last_attempt_at, last_ok, last_result)
    SELECT id, user_id, user_receiver_id, cadence, team, enabled, created_at, last_period,
           last_attempt_at, last_ok, last_result FROM report_subscriptions;
DROP TABLE report_subscriptions;
ALTER TABLE report_subscriptions_new RENAME TO report_subscriptions;
CREATE INDEX idx_report_subscriptions_user ON report_subscriptions(user_id);
CREATE TABLE IF NOT EXISTS report_notes (
    id         INTEGER PRIMARY KEY,
    report     TEXT NOT NULL
               CHECK (report IN ('zusammenfassung', 'uebersicht', 'schwachstellen', 'tickets')),
    period     TEXT NOT NULL,
    team       TEXT NOT NULL DEFAULT '' COLLATE NOCASE,
    text       TEXT NOT NULL CHECK (length(text) BETWEEN 1 AND 1000),
    updated_at TEXT NOT NULL,
    updated_by TEXT NOT NULL,
    UNIQUE (report, period, team)
);
