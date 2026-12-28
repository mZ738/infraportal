-- 24 (1.39.0): Anwendung „Software“. Produkte sind Ordner mit Installern; die Inventarisierung
-- meldet dazu den Namen des Uninstall-Schlüssels und bei MSI den UpgradeCode, über die ein
-- Produkt der installierten Software zugeordnet wird. ``ignored``: ausgeblendetes Produkt aus
-- dem Stammordner, das sonst beim nächsten Lauf zurückkäme.

    ALTER TABLE system_software ADD COLUMN uninstall_key TEXT NOT NULL DEFAULT '';
    ALTER TABLE system_software ADD COLUMN upgrade_code TEXT NOT NULL DEFAULT '';
    CREATE INDEX idx_system_software_upgrade ON system_software(upgrade_code);
    CREATE TABLE software_products (
        id              INTEGER PRIMARY KEY,
        name            TEXT    NOT NULL,
        folder          TEXT    NOT NULL COLLATE NOCASE UNIQUE,
        origin          TEXT    NOT NULL DEFAULT 'manual' CHECK (origin IN ('manual', 'root')),
        ignored         INTEGER NOT NULL DEFAULT 0 CHECK (ignored IN (0, 1)),
        match_key       TEXT    NOT NULL DEFAULT '',
        match_name      TEXT    NOT NULL DEFAULT '',
        match_publisher TEXT    NOT NULL DEFAULT '',
        rule_confirmed  INTEGER NOT NULL DEFAULT 0 CHECK (rule_confirmed IN (0, 1)),
        created_at      TEXT    NOT NULL,
        scanned_at      TEXT,
        scan_error      TEXT    NOT NULL DEFAULT ''
    );
    CREATE TABLE software_files (
        id           INTEGER PRIMARY KEY,
        product_id   INTEGER NOT NULL REFERENCES software_products(id) ON DELETE CASCADE,
        file_name    TEXT    NOT NULL,
        size_bytes   INTEGER NOT NULL DEFAULT 0,
        modified_at  TEXT,
        sha256       TEXT    NOT NULL DEFAULT '',
        kind         TEXT    NOT NULL DEFAULT '',
        version      TEXT    NOT NULL DEFAULT '',
        product_name TEXT    NOT NULL DEFAULT '',
        publisher    TEXT    NOT NULL DEFAULT '',
        product_code TEXT    NOT NULL DEFAULT '',
        upgrade_code TEXT    NOT NULL DEFAULT '',
        error        TEXT    NOT NULL DEFAULT '',
        scanned_at   TEXT    NOT NULL,
        UNIQUE (product_id, file_name)
    );
    