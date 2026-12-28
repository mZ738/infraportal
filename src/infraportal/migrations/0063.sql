-- 63 (3.44.0): Versand der Wochenübersicht, je Woche und Ziel eine Zeile (Wiederholung zählt
-- attempts hoch). week = ISO-Woche (2026-W49) oder manuell:<Zeit> für „Jetzt senden“.
-- receiver = Name wie im Alertmanager (ziel-<n>, benutzer-<n>-ziel-<n>); title zur Anzeige.
-- Nie eine Adresse oder ein Token.

    CREATE TABLE notification_digests (
        id       INTEGER PRIMARY KEY,
        week     TEXT    NOT NULL,
        receiver TEXT    NOT NULL,
        title    TEXT    NOT NULL DEFAULT '',
        attempts INTEGER NOT NULL DEFAULT 1,
        ok       INTEGER NOT NULL CHECK (ok IN (0, 1)),
        summary  TEXT    NOT NULL DEFAULT '',
        sent_at  TEXT    NOT NULL,
        UNIQUE (week, receiver)
    );
    CREATE INDEX idx_notification_digests_sent ON notification_digests(sent_at);
    