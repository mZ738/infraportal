-- 128: Kalender des Portals (web/calendar_all.py). Neben dem Abo der Zertifikate gibt es ein
-- Abo fuer alle Quellen des Kalenders: calendar_feeds.feed darf jetzt auch 'alle' sein. SQLite
-- aendert ein CHECK nicht nachtraeglich, deshalb wird die Tabelle neu aufgebaut. Bestehende
-- Abos bleiben mit Schluessel, Datum und letztem Abruf erhalten. An der Tabelle haengt keine
-- andere, die Migration laeuft trotzdem ohne Fremdschluessel (db._WITHOUT_FOREIGN_KEYS), wie
-- jeder Umbau mit DROP TABLE.
CREATE TABLE calendar_feeds_new (
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    feed       TEXT    NOT NULL CHECK (feed IN ('zertifikate', 'alle')),
    key_hash   TEXT    NOT NULL UNIQUE,
    created_at TEXT    NOT NULL,
    used_at    TEXT,
    PRIMARY KEY (user_id, feed)
);
INSERT INTO calendar_feeds_new (user_id, feed, key_hash, created_at, used_at)
    SELECT user_id, feed, key_hash, created_at, used_at FROM calendar_feeds;
DROP TABLE calendar_feeds;
ALTER TABLE calendar_feeds_new RENAME TO calendar_feeds;
