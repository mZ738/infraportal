-- Letzter Lauf je regelmäßiger Aufgabe, für die Seite Info.

    CREATE TABLE job_runs (
        job         TEXT    PRIMARY KEY,
        finished_at TEXT    NOT NULL,
        ok          INTEGER NOT NULL,
        summary     TEXT    NOT NULL
    );
    