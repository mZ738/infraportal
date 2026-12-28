-- 42 (3.10.0): Erreichbarkeit im Modus „extern“. Der Zulieferer (Verwaltungsrechner mit dem
-- Sammelskript) je Server, seine Lebenszeichen und die zuletzt gemeldeten Ergebnisse.

    ALTER TABLE systems ADD COLUMN collector TEXT NOT NULL DEFAULT '';
    CREATE TABLE collectors (
        name      TEXT    PRIMARY KEY,
        last_seen TEXT    NOT NULL,
        results   INTEGER NOT NULL DEFAULT 0,
        servers   INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE probe_results (
        system_id  INTEGER NOT NULL REFERENCES systems(id) ON DELETE CASCADE,
        check_kind TEXT    NOT NULL,
        probe      TEXT    NOT NULL,
        success    INTEGER NOT NULL CHECK (success IN (0, 1)),
        duration   REAL,
        checked_at TEXT    NOT NULL,
        collector  TEXT    NOT NULL,
        PRIMARY KEY (system_id, check_kind, probe)
    );
    