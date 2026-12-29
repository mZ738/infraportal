-- 149 (6.4.0): Formularvorlagen der Anwendung Tickets (tickets/formtemplates.py) und Durchlaufzeit
-- der Ticket-Übersicht (ticketboard/leadtime.py).
-- ticket_form_templates: Felder, mit denen eine Vorlage das Formular „Ticket anlegen“ fuellt,
-- ohne Personen. team leer = fuer alle, sonst folgt die Vorlage ihrem Team (teamscope.TEAM_TABLES
-- und SHARED_WHEN_EMPTY). due_days = faellig so viele Tage nach dem Anlegen, leer = ohne.
-- Dass der Name je Team nur einmal vorkommt, prueft das Formular. Ein eindeutiger Index stuende
-- dem Zusammenlegen zweier Teams in den Vorschlagslisten im Weg.
-- board_closed: je abgeschlossenem Ticket nur Nummer, Projekt, Tag des Abschlusses (Zeitzone des
-- Portals) und Dauer seit der Anlage in Tagen, bewusst ohne Titel und ohne Person. Was aelter ist
-- als zwoelf volle Monate, loescht der Abruf.
-- board_lead_spans: welche Tage je Projekt lueckenlos gelesen sind, und wonach (basis).
-- board_open_ages: offene Tickets je Projekt und Altersstufe, Stand des letzten Abrufs.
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

CREATE TABLE IF NOT EXISTS board_closed (
    id        INTEGER PRIMARY KEY,
    project   TEXT NOT NULL,
    closed_on TEXT NOT NULL,
    lead_days REAL NOT NULL CHECK (lead_days >= 0)
);
CREATE INDEX IF NOT EXISTS idx_board_closed ON board_closed (project, closed_on);

CREATE TABLE IF NOT EXISTS board_lead_spans (
    project TEXT    PRIMARY KEY,
    oldest  TEXT    NOT NULL,
    newest  TEXT    NOT NULL,
    basis   TEXT    NOT NULL,
    exact   INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS board_open_ages (
    project TEXT    NOT NULL,
    bucket  INTEGER NOT NULL,
    count   INTEGER NOT NULL,
    capped  INTEGER NOT NULL,
    PRIMARY KEY (project, bucket)
);
