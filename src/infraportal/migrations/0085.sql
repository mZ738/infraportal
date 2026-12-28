-- 85 (3.59.0): Updates über den SCCM-Client als Auftrag (software/patchdeploy.py). Neu ist der
-- Zustand „started“: angestoßen, das Ende steht aus (der Client arbeitet nach der Zeitgrenze
-- weiter oder wartet selbst). SQLite ändert eine CHECK-Bedingung nicht nachträglich, deshalb
-- wird die Tabelle wie in 27 neu aufgebaut.

    CREATE TABLE software_jobs_new (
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
        state           TEXT    NOT NULL
            CHECK (state IN ('queued', 'running', 'ok', 'reboot', 'failed', 'skipped', 'started')),
        exit_code       INTEGER,
        message         TEXT    NOT NULL DEFAULT '',
        version_before  TEXT    NOT NULL DEFAULT '',
        version_after   TEXT    NOT NULL DEFAULT '',
        started_at      TEXT    NOT NULL,
        finished_at     TEXT,
        batch_id        INTEGER,
        not_before      TEXT,
        schedule        TEXT    NOT NULL DEFAULT 'now'
    );
    INSERT INTO software_jobs_new (id, product_id, product_name, file_name, version, kind,
        arguments, system_id, system_name, actor, account, state, exit_code, message,
        version_before, version_after, started_at, finished_at, batch_id, not_before, schedule)
        SELECT id, product_id, product_name, file_name, version, kind, arguments, system_id,
        system_name, actor, account, state, exit_code, message, version_before, version_after,
        started_at, finished_at, batch_id, not_before, schedule FROM software_jobs;
    DROP TABLE software_jobs;
    ALTER TABLE software_jobs_new RENAME TO software_jobs;
    CREATE INDEX idx_software_jobs_system ON software_jobs(system_id, state);
    CREATE INDEX idx_software_jobs_batch ON software_jobs(batch_id);
