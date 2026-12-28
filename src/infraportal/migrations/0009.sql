-- Überwachung: welches Zertifikat liefert eine Adresse tatsächlich aus.
-- origin 'auto' = aus den DNS-Namen eines Zertifikats, 'manual' = von Hand eingetragen.
-- result: '' (noch nie geprüft), 'ok', 'unreachable', 'blocked' (Adresse nicht erlaubt).

    CREATE TABLE monitor_targets (
        id                   INTEGER PRIMARY KEY,
        host                 TEXT    NOT NULL COLLATE NOCASE,
        port                 INTEGER NOT NULL CHECK (port BETWEEN 1 AND 65535),
        origin               TEXT    NOT NULL CHECK (origin IN ('auto', 'manual')),
        certificate_id       INTEGER REFERENCES certificates(id) ON DELETE SET NULL,
        created_at           TEXT    NOT NULL,
        created_by           TEXT    NOT NULL DEFAULT '',
        result               TEXT    NOT NULL DEFAULT ''
            CHECK (result IN ('', 'ok', 'unreachable', 'blocked')),
        error                TEXT    NOT NULL DEFAULT '',
        address              TEXT    NOT NULL DEFAULT '',
        served_fingerprint   TEXT    NOT NULL DEFAULT '',
        served_subject       TEXT    NOT NULL DEFAULT '',
        served_not_after     TEXT,
        last_check_at        TEXT,
        last_success_at      TEXT,
        failing_since        TEXT,
        paused_at            TEXT,
        paused_by            TEXT    NOT NULL DEFAULT '',
        UNIQUE (host, port)
    );
    CREATE INDEX idx_monitor_targets_fingerprint ON monitor_targets(served_fingerprint);
    