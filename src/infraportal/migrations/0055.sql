-- 55 (3.40.0): Anwendung Automic. Läufe aus der AE REST API je run_id (die Zeile wird bei
-- jedem Abruf auf den neuesten Stand gebracht) und die Abrufe selbst; daraus entstehen die
-- Alarme (Fehler, Hänger, Stille, Ausbleiben, Erreichbarkeit). Zeiten in UTC wie überall.

    CREATE TABLE automic_runs (
        run_id            INTEGER PRIMARY KEY,
        name              TEXT    NOT NULL,
        type              TEXT    NOT NULL DEFAULT '',
        status            INTEGER NOT NULL DEFAULT 0,
        status_text       TEXT    NOT NULL DEFAULT '',
        activation_time   TEXT    NOT NULL,
        start_time        TEXT,
        end_time          TEXT,
        runtime           INTEGER NOT NULL DEFAULT 0,
        estimated_runtime INTEGER NOT NULL DEFAULT 0,
        agent             TEXT    NOT NULL DEFAULT '',
        queue             TEXT    NOT NULL DEFAULT '',
        run_user          TEXT    NOT NULL DEFAULT '',
        start_type        TEXT    NOT NULL DEFAULT '',
        return_code       INTEGER NOT NULL DEFAULT 0,
        parent            INTEGER NOT NULL DEFAULT 0,
        updated_at        TEXT    NOT NULL
    );
    CREATE INDEX idx_automic_runs_activation ON automic_runs(activation_time);
    CREATE INDEX idx_automic_runs_name ON automic_runs(name, activation_time);
    CREATE INDEX idx_automic_runs_end ON automic_runs(end_time);
    CREATE TABLE automic_fetches (
        id           INTEGER PRIMARY KEY,
        started_at   TEXT    NOT NULL,
        finished_at  TEXT    NOT NULL,
        ok           INTEGER NOT NULL CHECK (ok IN (0, 1)),
        auth_failed  INTEGER NOT NULL DEFAULT 0 CHECK (auth_failed IN (0, 1)),
        kind         TEXT    NOT NULL DEFAULT '',
        rows         INTEGER NOT NULL DEFAULT 0,
        message      TEXT    NOT NULL DEFAULT ''
    );
    