-- 144 (6.4.0): Formularvorlagen der Anwendung Tickets (tickets/formtemplates.py).
-- ticket_form_templates: Felder, mit denen eine Vorlage das Formular „Ticket anlegen“ fuellt,
-- ohne Personen. team leer = fuer alle, sonst folgt die Vorlage ihrem Team (teamscope.TEAM_TABLES
-- und SHARED_WHEN_EMPTY). due_days = faellig so viele Tage nach dem Anlegen, leer = ohne.
-- Dass der Name je Team nur einmal vorkommt, prueft das Formular. Ein eindeutiger Index stuende
-- dem Zusammenlegen zweier Teams in den Vorschlagslisten im Weg.
CREATE TABLE IF NOT EXISTS ticket_form_templates (
    id          INTEGER PRIMARY KEY,
    team        TEXT    NOT NULL DEFAULT '',
    name        TEXT    NOT NULL CHECK (name <> ''),
    title       TEXT    NOT NULL DEFAULT '',
    description TEXT    NOT NULL DEFAULT '',
    tenants     TEXT    NOT NULL DEFAULT '',
    due_days    INTEGER CHECK (due_days IS NULL OR due_days BETWEEN 0 AND 3650),
    created_by  TEXT    NOT NULL DEFAULT '',
    created_at  TEXT    NOT NULL,
    updated_at  TEXT    NOT NULL
);
