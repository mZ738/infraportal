-- 89 (3.63.0): Vorlagen in der Anwendung Aufgaben (tasks/presets.py), je Sachgebiet.
-- task_checklist_templates: eine benannte Liste von Punkten (task_checklist_template_items,
-- gelöscht mit ihrer Vorlage). task_templates: Felder, die „Aufgabe anlegen“ vorbelegt, ohne
-- Personen und feste Termine; due_days = fällig so viele Tage nach dem Anlegen (leer = ohne
-- Fälligkeit); checklist_id verweist auf eine Checklisten-Vorlage desselben Sachgebiets, deren
-- Punkte beim Anlegen mitkommen (wird die gelöscht, bleibt die Aufgabenvorlage ohne Checkliste).
-- Der Name ist je Sachgebiet und Art eindeutig, ohne Rücksicht auf Groß- und Kleinschreibung.
-- Beide Tabellen tragen ein eigenes Sachgebiet (teamscope.TEAM_TABLES).

    CREATE TABLE task_checklist_templates (
        id          INTEGER PRIMARY KEY,
        team        TEXT    NOT NULL CHECK (team <> ''),
        name        TEXT    NOT NULL CHECK (name <> ''),
        created_by  TEXT    NOT NULL DEFAULT '',
        created_at  TEXT    NOT NULL,
        updated_at  TEXT    NOT NULL
    );
    CREATE UNIQUE INDEX idx_task_checklist_templates_name
        ON task_checklist_templates(team COLLATE NOCASE, name COLLATE NOCASE);
    CREATE TABLE task_checklist_template_items (
        id           INTEGER PRIMARY KEY,
        template_id  INTEGER NOT NULL REFERENCES task_checklist_templates(id) ON DELETE CASCADE,
        position     INTEGER NOT NULL DEFAULT 0,
        text         TEXT    NOT NULL
    );
    CREATE INDEX idx_task_checklist_template_items
        ON task_checklist_template_items(template_id, position);
    CREATE TABLE task_templates (
        id            INTEGER PRIMARY KEY,
        team          TEXT    NOT NULL CHECK (team <> ''),
        name          TEXT    NOT NULL CHECK (name <> ''),
        title         TEXT    NOT NULL DEFAULT '',
        description   TEXT    NOT NULL DEFAULT '',
        priority      TEXT    NOT NULL DEFAULT 'normal' CHECK (priority IN ('normal', 'hoch')),
        tenants       TEXT    NOT NULL DEFAULT '',
        recurrence    TEXT    NOT NULL DEFAULT ''
                      CHECK (recurrence IN ('', 'taeglich', 'woechentlich', 'monatlich')),
        due_days      INTEGER CHECK (due_days IS NULL OR due_days BETWEEN 0 AND 3650),
        checklist_id  INTEGER REFERENCES task_checklist_templates(id) ON DELETE SET NULL,
        created_by    TEXT    NOT NULL DEFAULT '',
        created_at    TEXT    NOT NULL,
        updated_at    TEXT    NOT NULL
    );
    CREATE UNIQUE INDEX idx_task_templates_name
        ON task_templates(team COLLATE NOCASE, name COLLATE NOCASE);
