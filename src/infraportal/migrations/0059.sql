-- 59 (3.42.0): Meldungen von Skripten per API.
-- - Lizenzen (POST /api/v1/licenses/report): ein Eintrag je (source, source_key); gekauft und
-- genutzt kommen dann aus der Meldung, der Rest wird im Portal gepflegt. Leere source = von
-- Hand wie bisher.
-- - Push-Prüfungen der Anwendung Monitoring (POST /api/v1/monitoring/checks): je Name der
-- letzte Stand (ok, warning, critical) mit Text und erwartetem Abstand.

    ALTER TABLE licenses ADD COLUMN source TEXT NOT NULL DEFAULT '';
    ALTER TABLE licenses ADD COLUMN source_key TEXT NOT NULL DEFAULT '';
    ALTER TABLE licenses ADD COLUMN reported_at TEXT;
    CREATE UNIQUE INDEX idx_licenses_source_key ON licenses (source, source_key)
        WHERE source <> '';
    CREATE TABLE push_checks (
        id INTEGER PRIMARY KEY,
        name TEXT NOT NULL UNIQUE COLLATE NOCASE,
        collector TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL CHECK (status IN ('ok', 'warning', 'critical')),
        message TEXT NOT NULL DEFAULT '',
        interval_minutes INTEGER CHECK (interval_minutes IS NULL OR interval_minutes > 0),
        reported_at TEXT NOT NULL,
        status_since TEXT NOT NULL,
        created_at TEXT NOT NULL
    );
    