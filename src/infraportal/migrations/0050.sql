-- 50 (3.25.0): AD-Gruppen-Wächter. Mitglieder der beobachteten Gruppen und was sich daran
-- geändert hat; mit der Gruppe verschwinden ihre Mitglieder und Änderungen.

    CREATE TABLE adwatch_groups (
        id          INTEGER PRIMARY KEY,
        domain      TEXT    NOT NULL,
        name        TEXT    NOT NULL COLLATE NOCASE,
        checked_at  TEXT,
        ok          INTEGER NOT NULL DEFAULT 1 CHECK (ok IN (0, 1)),
        error       TEXT    NOT NULL DEFAULT '',
        baseline_at TEXT,
        UNIQUE (domain, name)
    );
    CREATE TABLE adwatch_members (
        group_id     INTEGER NOT NULL REFERENCES adwatch_groups(id) ON DELETE CASCADE,
        sam          TEXT    NOT NULL COLLATE NOCASE,
        display_name TEXT    NOT NULL DEFAULT '',
        via          TEXT    NOT NULL DEFAULT '',
        PRIMARY KEY (group_id, sam)
    );
    CREATE TABLE adwatch_changes (
        id           INTEGER PRIMARY KEY,
        group_id     INTEGER NOT NULL REFERENCES adwatch_groups(id) ON DELETE CASCADE,
        at           TEXT    NOT NULL,
        kind         TEXT    NOT NULL CHECK (kind IN ('added', 'removed')),
        sam          TEXT    NOT NULL,
        display_name TEXT    NOT NULL DEFAULT '',
        via          TEXT    NOT NULL DEFAULT ''
    );
    CREATE INDEX adwatch_changes_at ON adwatch_changes (at);
    