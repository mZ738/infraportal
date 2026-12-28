-- 106 (3.68.0): Abos der Management-Summary (notifications/report_abo.py). Je Abo ein eigenes Ziel
-- des Benutzers, Takt Woche oder Monat und wahlweise ein Sachgebiet. last_period: zuletzt
-- erfolgreich versandter Zeitraum (``JJJJ-Www`` bzw. ``JJJJ-MM``); last_attempt_at und
-- last_result halten den letzten Versuch fest, auch einen gescheiterten.
CREATE TABLE report_subscriptions (
    id               INTEGER PRIMARY KEY,
    user_id          INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    user_receiver_id INTEGER NOT NULL REFERENCES user_receivers(id) ON DELETE CASCADE,
    cadence          TEXT    NOT NULL CHECK (cadence IN ('woche', 'monat')),
    team             TEXT    NOT NULL DEFAULT '',
    enabled          INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    created_at       TEXT    NOT NULL,
    last_period      TEXT    NOT NULL DEFAULT '',
    last_attempt_at  TEXT,
    last_ok          INTEGER NOT NULL DEFAULT 1 CHECK (last_ok IN (0, 1)),
    last_result      TEXT    NOT NULL DEFAULT ''
);
CREATE INDEX idx_report_subscriptions_user ON report_subscriptions(user_id);
