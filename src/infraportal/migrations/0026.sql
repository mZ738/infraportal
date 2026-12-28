-- 26: Software (2.2.0). Aufträge der Installation und eigene Parameter je Produkt.
-- Ein Auftrag überlebt sein Produkt und seinen Server (Namen stehen als Text dabei). Das
-- Passwort des Kontos steht nirgends.

    ALTER TABLE software_products ADD COLUMN install_args TEXT NOT NULL DEFAULT '';
    CREATE TABLE software_jobs (
        id              INTEGER PRIMARY KEY,
        product_id      INTEGER REFERENCES software_products(id) ON DELETE SET NULL,
        product_name    TEXT    NOT NULL,
        file_name       TEXT    NOT NULL,
        version         TEXT    NOT NULL DEFAULT '',
        kind            TEXT    NOT NULL DEFAULT '',
        arguments       TEXT    NOT NULL DEFAULT '',
        system_id       INTEGER REFERENCES systems(id) ON DELETE SET NULL,
        system_name     TEXT    NOT NULL,
        actor           TEXT    NOT NULL,
        account         TEXT    NOT NULL,
        state           TEXT    NOT NULL CHECK (state IN ('running', 'ok', 'reboot', 'failed')),
        exit_code       INTEGER,
        message         TEXT    NOT NULL DEFAULT '',
        version_before  TEXT    NOT NULL DEFAULT '',
        version_after   TEXT    NOT NULL DEFAULT '',
        started_at      TEXT    NOT NULL,
        finished_at     TEXT
    );
    CREATE INDEX idx_software_jobs_system ON software_jobs(system_id, state);
    