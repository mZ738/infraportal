-- 121 (4.6.0): Wartung fuer alle Server oder fuer die Server eines Sachgebiets
-- (monitoring/maintenance_scope.py, docs/monitoring.md). maintenance_plans.scope sagt, wofuer ein
-- Wartungsfenster gilt: server (wie bisher, mit system_id), all (alle Server) oder team (ein
-- Sachgebiet, Name in scope_team); system_id ist dafuer nicht mehr Pflicht. SQLite aendert
-- NOT NULL nicht nachtraeglich, deshalb wird die Tabelle neu aufgebaut. An ihr haengen
-- maintenance_plan_skips und maintenance_plan_silences mit ON DELETE CASCADE: Die Migration
-- laeuft ohne Fremdschluessel (db._WITHOUT_FOREIGN_KEYS), sonst loeschte DROP TABLE deren Zeilen.
-- maintenance_plan_silences.target merkt sich, wofuer eine Stummschaltung angelegt wurde, damit
-- der Abgleich sie nach dem Umbenennen eines Sachgebiets oder Servers ersetzt. maintenance (die
-- gespiegelten Wartungen fuer den Verfuegbarkeitsbericht) bekommt dieselben beiden Angaben.
CREATE TABLE maintenance_plans_new (
    id           INTEGER PRIMARY KEY,
    system_id    INTEGER REFERENCES systems(id) ON DELETE CASCADE,
    scope        TEXT    NOT NULL DEFAULT 'server' CHECK (scope IN ('server', 'all', 'team')),
    scope_team   TEXT    NOT NULL DEFAULT '',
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
    updated_at   TEXT    NOT NULL,
    CHECK ((scope = 'server') = (system_id IS NOT NULL)),
    CHECK ((scope = 'team') = (scope_team <> ''))
);
INSERT INTO maintenance_plans_new (id, system_id, rhythm, weekdays, nth, weekday, offset_days,
    start_time, minutes, valid_from, valid_until, comment, created_by, created_at, updated_at)
    SELECT id, system_id, rhythm, weekdays, nth, weekday, offset_days, start_time, minutes,
    valid_from, valid_until, comment, created_by, created_at, updated_at FROM maintenance_plans;
DROP TABLE maintenance_plans;
ALTER TABLE maintenance_plans_new RENAME TO maintenance_plans;
CREATE INDEX idx_maintenance_plans_system ON maintenance_plans(system_id);
ALTER TABLE maintenance_plan_silences ADD COLUMN target TEXT NOT NULL DEFAULT '';
ALTER TABLE maintenance ADD COLUMN scope TEXT NOT NULL DEFAULT 'server';
ALTER TABLE maintenance ADD COLUMN scope_team TEXT NOT NULL DEFAULT '';
