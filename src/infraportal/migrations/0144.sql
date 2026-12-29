-- 144: Monitoring, Verlauf der Alarme und Zustand der Hintergrundlaeufe.
-- alert_history (monitoring/alerthistory.py): eine Zeile je Alarm. Solange er aktiv ist, fehlt
-- ended_at. Festgehalten sind nur Alarmart, Stufe, Ziel und Team, keine Person. reported = 0
-- heisst, der Alarm war bisher nur in einer Wartung oder unterdrueckt, endet er so, verschwindet
-- die Zeile. team schraenkt sie ein (teamscope.py).
-- job_health (jobs.py): je Hintergrundlauf die Fehlschlaege in Folge, das letzte Ende, der letzte
-- gelungene Lauf und since, ab wann das Portal ihn beobachtet.
-- Alle Tabellen beginnen leer, bestehende Daten aendern sich nicht. Mit IF NOT EXISTS, weil Tests
-- aelterer Migrationen sie auf einer fertigen Datenbank erneut abspielen.
CREATE TABLE IF NOT EXISTS alert_history (
    id          INTEGER PRIMARY KEY,
    fingerprint TEXT    NOT NULL,
    alertname   TEXT    NOT NULL,
    severity    TEXT    NOT NULL,
    target_kind TEXT    NOT NULL DEFAULT '',
    target      TEXT    NOT NULL DEFAULT '',
    team        TEXT    NOT NULL DEFAULT '',
    started_at  TEXT    NOT NULL,
    last_seen   TEXT    NOT NULL,
    ended_at    TEXT,
    reported    INTEGER NOT NULL DEFAULT 0
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_alert_history_open
    ON alert_history(fingerprint) WHERE ended_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_alert_history_ended ON alert_history(ended_at);

CREATE TABLE IF NOT EXISTS job_health (
    job        TEXT    PRIMARY KEY,
    failures   INTEGER NOT NULL DEFAULT 0,
    last_at    TEXT,
    last_ok_at TEXT,
    since      TEXT    NOT NULL
);
