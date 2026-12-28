-- 67 (3.45.0): SAP-Tagescheck. Je System und Tag die schlechteste Stufe aus den Berichten und
-- die Prüfungen mit Befund (JSON-Liste „Datenbank: Prüfung“), 90 Tage.

    CREATE TABLE sap_daily (
        system_id  INTEGER NOT NULL REFERENCES sap_systems(id) ON DELETE CASCADE,
        day        TEXT    NOT NULL,
        level      TEXT    NOT NULL,
        problems   TEXT    NOT NULL DEFAULT '[]',
        updated_at TEXT    NOT NULL,
        PRIMARY KEY (system_id, day)
    );
    -- Ergebnisse der Abfragen von Skript-Version 2 je Datenbank: {Abfrage: Zeilen}.
    ALTER TABLE sap_databases ADD COLUMN extra TEXT NOT NULL DEFAULT '{}';
    -- Jobs des ABAP-Systems: Zahl je Tag, Mandant und Status, abgebrochene Jobs (90 Tage).
    CREATE TABLE sap_jobs_daily (
        system_id INTEGER NOT NULL REFERENCES sap_systems(id) ON DELETE CASCADE,
        day       TEXT    NOT NULL,
        client    TEXT    NOT NULL,
        status    TEXT    NOT NULL,
        count     INTEGER NOT NULL,
        PRIMARY KEY (system_id, day, client, status)
    );
    CREATE TABLE sap_job_failures (
        id        INTEGER PRIMARY KEY,
        system_id INTEGER NOT NULL REFERENCES sap_systems(id) ON DELETE CASCADE,
        client    TEXT    NOT NULL,
        job_name  TEXT    NOT NULL,
        job_count TEXT    NOT NULL,
        ended     TEXT    NOT NULL,
        job_user  TEXT    NOT NULL DEFAULT '',
        seen_at   TEXT    NOT NULL,
        UNIQUE (system_id, client, job_name, job_count)
    );
    CREATE INDEX idx_sap_job_failures_system ON sap_job_failures(system_id, ended);
    