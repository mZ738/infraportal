-- 36 (3.0.0): Ziele der Benachrichtigung des Monitorings (Alertmanager). Adresse oder
-- Workflow-URL und Token liegen verschlüsselt wie die Secrets der Einstellungen (enc:v1:).

    CREATE TABLE monitor_receivers (
        id           INTEGER PRIMARY KEY,
        name         TEXT    NOT NULL UNIQUE COLLATE NOCASE,
        kind         TEXT    NOT NULL CHECK (kind IN ('email', 'teams', 'webhook')),
        address      TEXT    NOT NULL DEFAULT '',
        secret       TEXT    NOT NULL DEFAULT '',
        token        TEXT    NOT NULL DEFAULT '',
        min_severity TEXT    NOT NULL DEFAULT 'warning'
                     CHECK (min_severity IN ('warning', 'critical')),
        watchdog     INTEGER NOT NULL DEFAULT 0,
        enabled      INTEGER NOT NULL DEFAULT 1,
        created_at   TEXT    NOT NULL,
        updated_at   TEXT    NOT NULL
    );
    