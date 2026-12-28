-- 44 (3.13.0): Anwendung „SAP“. SAP-Systeme (SID) und ihre HANA-Datenbanken mit dem Stand
-- aus dem letzten Bericht des Skripts hana-abfrage.py, dazu Backups, Meldungen und Berichte.

    CREATE TABLE sap_systems (
        id          INTEGER PRIMARY KEY,
        sid         TEXT    NOT NULL UNIQUE,
        description TEXT    NOT NULL DEFAULT '',
        environment TEXT    NOT NULL DEFAULT '',
        created_at  TEXT    NOT NULL
    );
    CREATE TABLE sap_databases (
        id          INTEGER PRIMARY KEY,
        system_id   INTEGER NOT NULL REFERENCES sap_systems(id) ON DELETE CASCADE,
        kind        TEXT    NOT NULL CHECK (kind IN ('system', 'tenant')),
        label       TEXT    NOT NULL COLLATE NOCASE,
        collector   TEXT    NOT NULL,
        method      TEXT    NOT NULL DEFAULT '',
        reported_at TEXT    NOT NULL,
        reachable   INTEGER NOT NULL CHECK (reachable IN (0, 1)),
        reached_at  TEXT,
        db_name     TEXT    NOT NULL DEFAULT '',
        host        TEXT    NOT NULL DEFAULT '',
        version     TEXT    NOT NULL DEFAULT '',
        started_at  TEXT,
        active      TEXT    NOT NULL DEFAULT '',
        replication TEXT    NOT NULL DEFAULT '',
        blocked     INTEGER,
        locks       INTEGER,
        services    TEXT    NOT NULL DEFAULT '[]',
        license     TEXT    NOT NULL DEFAULT '[]',
        replication_details TEXT NOT NULL DEFAULT '[]',
        checkers    TEXT    NOT NULL DEFAULT '[]',
        tenants     TEXT    NOT NULL DEFAULT '[]',
        errors      TEXT    NOT NULL DEFAULT '{}',
        UNIQUE (system_id, label)
    );
    CREATE TABLE sap_db_backups (
        database_id INTEGER NOT NULL REFERENCES sap_databases(id) ON DELETE CASCADE,
        entry_type  TEXT    NOT NULL,
        started_at  TEXT,
        state       TEXT    NOT NULL,
        last_success_at TEXT,
        PRIMARY KEY (database_id, entry_type)
    );
    CREATE TABLE sap_db_alerts (
        id          INTEGER PRIMARY KEY,
        database_id INTEGER NOT NULL REFERENCES sap_databases(id) ON DELETE CASCADE,
        alert_time  TEXT    NOT NULL,
        host        TEXT    NOT NULL,
        name        TEXT    NOT NULL,
        details     TEXT    NOT NULL,
        rating      INTEGER NOT NULL,
        action      TEXT    NOT NULL
    );
    CREATE INDEX idx_sap_db_alerts_database ON sap_db_alerts(database_id);
    CREATE TABLE sap_reports (
        id             INTEGER PRIMARY KEY,
        received_at    TEXT    NOT NULL,
        collector      TEXT    NOT NULL,
        script_version TEXT    NOT NULL,
        databases      INTEGER NOT NULL,
        unreachable    INTEGER NOT NULL,
        query_errors   INTEGER NOT NULL
    );
    