-- 43 (3.11.0): Verfügbarkeitsbericht. Wartungen aus dem Alertmanager gespiegelt (er löscht
-- abgelaufene), je Server und Tag die Minuten, dazu die Tage, die schon berechnet sind.

    CREATE TABLE maintenance (
        silence_id TEXT PRIMARY KEY,
        server     TEXT NOT NULL,
        starts_at  TEXT NOT NULL,
        ends_at    TEXT NOT NULL
    );
    CREATE TABLE availability_daily (
        day         TEXT    NOT NULL,
        system_id   INTEGER NOT NULL REFERENCES systems(id) ON DELETE CASCADE,
        samples     INTEGER NOT NULL,
        up          INTEGER NOT NULL,
        maintenance INTEGER NOT NULL,
        PRIMARY KEY (day, system_id)
    );
    CREATE INDEX idx_availability_system ON availability_daily(system_id);
    CREATE TABLE availability_days (day TEXT PRIMARY KEY);
    