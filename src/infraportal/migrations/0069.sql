-- 69 (3.47.0): Anwendung Aufgaben. Eine Aufgabe gehört
-- immer zu einem Sachgebiet (team, Pflicht) und höchstens einer Person (assignee_id, leer =
-- niemand). Status offen, in_arbeit, wartet, erledigt. due_on als JJJJ-MM-TT, done_at beim
-- Erledigen (Archiv nach 14 Tagen). Checkliste, Kommentare und Verlauf hängen per
-- Fremdschlüssel an der Aufgabe und werden mit ihr gelöscht. Wird ein Benutzer gelöscht, bleibt
-- die Aufgabe ohne Person, Kommentare und Verlauf behalten den gespeicherten Namen.

    CREATE TABLE tasks (
        id           INTEGER PRIMARY KEY,
        title        TEXT    NOT NULL,
        description  TEXT    NOT NULL DEFAULT '',
        team         TEXT    NOT NULL CHECK (team <> ''),
        assignee_id  INTEGER REFERENCES users(id) ON DELETE SET NULL,
        status       TEXT    NOT NULL DEFAULT 'offen'
                     CHECK (status IN ('offen', 'in_arbeit', 'wartet', 'erledigt')),
        waiting_for  TEXT    NOT NULL DEFAULT '',
        due_on       TEXT,
        priority     TEXT    NOT NULL DEFAULT 'normal' CHECK (priority IN ('normal', 'hoch')),
        tenants      TEXT    NOT NULL DEFAULT '',
        created_by   TEXT    NOT NULL DEFAULT '',
        created_at   TEXT    NOT NULL,
        updated_at   TEXT    NOT NULL,
        done_at      TEXT
    );
    CREATE INDEX idx_tasks_assignee ON tasks(assignee_id, status);
    CREATE INDEX idx_tasks_team ON tasks(team COLLATE NOCASE, status);
    CREATE TABLE task_checklist (
        id        INTEGER PRIMARY KEY,
        task_id   INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
        position  INTEGER NOT NULL DEFAULT 0,
        text      TEXT    NOT NULL,
        done      INTEGER NOT NULL DEFAULT 0 CHECK (done IN (0, 1))
    );
    CREATE INDEX idx_task_checklist_task ON task_checklist(task_id, position);
    CREATE TABLE task_comments (
        id          INTEGER PRIMARY KEY,
        task_id     INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
        author_id   INTEGER REFERENCES users(id) ON DELETE SET NULL,
        author_name TEXT    NOT NULL DEFAULT '',
        text        TEXT    NOT NULL,
        created_at  TEXT    NOT NULL
    );
    CREATE INDEX idx_task_comments_task ON task_comments(task_id, id);
    CREATE TABLE task_events (
        id        INTEGER PRIMARY KEY,
        task_id   INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
        at        TEXT    NOT NULL,
        actor     TEXT    NOT NULL DEFAULT '',
        field     TEXT    NOT NULL,
        old_value TEXT    NOT NULL DEFAULT '',
        new_value TEXT    NOT NULL DEFAULT ''
    );
    CREATE INDEX idx_task_events_task ON task_events(task_id, id);
