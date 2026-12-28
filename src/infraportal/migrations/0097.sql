-- 97 (3.66.0): Wiederkehrende Wartung, das Wartungsfenster eines Servers. Ein Plan beschreibt
-- Rhythmus, Beginn (Ortszeit der Anzeige) und Dauer; das Portal legt daraus die Stummschaltungen
-- der nächsten Tage im Alertmanager an (monitoring/plans.py). Ausgesetzte Termine und die schon
-- angelegten Stummschaltungen stehen je Tag in eigenen Tabellen.
CREATE TABLE maintenance_plans (
    id           INTEGER PRIMARY KEY,
    system_id    INTEGER NOT NULL REFERENCES systems(id) ON DELETE CASCADE,
    rhythm       TEXT    NOT NULL CHECK (rhythm IN ('daily', 'weekly', 'monthly', 'patchday')),
    weekdays     TEXT    NOT NULL DEFAULT '',
    nth          INTEGER NOT NULL DEFAULT 0 CHECK (nth BETWEEN 0 AND 5),
    weekday      INTEGER NOT NULL DEFAULT 0 CHECK (weekday BETWEEN 0 AND 6),
    offset_days  INTEGER NOT NULL DEFAULT 0 CHECK (offset_days BETWEEN 0 AND 27),
    start_time   TEXT    NOT NULL,
    minutes      INTEGER NOT NULL CHECK (minutes BETWEEN 15 AND 1440 AND minutes % 15 = 0),
    valid_from   TEXT    NOT NULL,
    valid_until  TEXT,
    comment      TEXT    NOT NULL,
    created_by   TEXT    NOT NULL,
    created_at   TEXT    NOT NULL,
    updated_at   TEXT    NOT NULL
);
CREATE INDEX idx_maintenance_plans_system ON maintenance_plans(system_id);
CREATE TABLE maintenance_plan_skips (
    plan_id  INTEGER NOT NULL REFERENCES maintenance_plans(id) ON DELETE CASCADE,
    day      TEXT    NOT NULL,
    PRIMARY KEY (plan_id, day)
);
CREATE TABLE maintenance_plan_silences (
    plan_id     INTEGER NOT NULL REFERENCES maintenance_plans(id) ON DELETE CASCADE,
    day         TEXT    NOT NULL,
    silence_id  TEXT    NOT NULL,
    starts_at   TEXT    NOT NULL,
    PRIMARY KEY (plan_id, day)
);
