-- 103 (3.68.0): Kalender-Abos. Je Benutzer und Kalender ein geheimer Schlüssel für den Link,
-- den Kalenderprogramme ohne Anmeldung abrufen. Gespeichert ist nur sein SHA-256; ein neuer
-- Schlüssel ersetzt den alten. used_at: letzter Abruf (höchstens stündlich nachgeführt).
CREATE TABLE calendar_feeds (
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    feed       TEXT    NOT NULL CHECK (feed IN ('zertifikate')),
    key_hash   TEXT    NOT NULL UNIQUE,
    created_at TEXT    NOT NULL,
    used_at    TEXT,
    PRIMARY KEY (user_id, feed)
);
