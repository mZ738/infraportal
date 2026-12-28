-- 17 (1.30.0): Anwendung Systeme. Ein System entsteht mit seiner ersten Meldung über die API;
-- jede Meldung ersetzt Adressen und Software, Unterschiede stehen in system_changes.

    CREATE TABLE systems (
        id              INTEGER PRIMARY KEY,
        name            TEXT    NOT NULL UNIQUE COLLATE NOCASE,
        fqdn            TEXT    NOT NULL DEFAULT '',
        os_family       TEXT    NOT NULL DEFAULT 'other',
        os_name         TEXT    NOT NULL DEFAULT '',
        os_version      TEXT    NOT NULL DEFAULT '',
        os_build        TEXT    NOT NULL DEFAULT '',
        last_boot       TEXT,
        last_update     TEXT    NOT NULL DEFAULT '',
        first_report_at TEXT    NOT NULL,
        last_report_at  TEXT    NOT NULL,
        report_count    INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE system_addresses (
        id         INTEGER PRIMARY KEY,
        system_id  INTEGER NOT NULL REFERENCES systems(id) ON DELETE CASCADE,
        position   INTEGER NOT NULL,
        ip_address TEXT    NOT NULL,
        prefix     INTEGER,
        network    TEXT    NOT NULL DEFAULT ''
    );
    CREATE INDEX idx_system_addresses_system ON system_addresses(system_id);
    CREATE INDEX idx_system_addresses_ip ON system_addresses(ip_address);
    CREATE TABLE system_software (
        id        INTEGER PRIMARY KEY,
        system_id INTEGER NOT NULL REFERENCES systems(id) ON DELETE CASCADE,
        name      TEXT    NOT NULL COLLATE NOCASE,
        version   TEXT    NOT NULL DEFAULT '',
        publisher TEXT    NOT NULL DEFAULT '',
        installed TEXT    NOT NULL DEFAULT ''
    );
    CREATE INDEX idx_system_software_system ON system_software(system_id);
    CREATE INDEX idx_system_software_name ON system_software(name);
    CREATE TABLE system_changes (
        id          INTEGER PRIMARY KEY,
        system_id   INTEGER NOT NULL REFERENCES systems(id) ON DELETE CASCADE,
        changed_at  TEXT    NOT NULL,
        kind        TEXT    NOT NULL CHECK (kind IN ('added', 'removed', 'version', 'os')),
        name        TEXT    NOT NULL,
        old_version TEXT    NOT NULL DEFAULT '',
        new_version TEXT    NOT NULL DEFAULT ''
    );
    CREATE INDEX idx_system_changes_system ON system_changes(system_id, changed_at);
    