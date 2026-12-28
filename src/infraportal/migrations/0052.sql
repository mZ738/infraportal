-- 52 (3.28.0): Ticket-Übersicht, Tickets je Status und Projekt. Je Tag der Bestand je
-- Zustand (Name und Kategorie aus Azure DevOps) und die Zahl der an diesem Tag
-- abgeschlossenen Tickets; ``exact`` = über das Datum des Zustandswechsels gezählt.

    CREATE TABLE board_state_counts (
        day      TEXT    NOT NULL,
        project  TEXT    NOT NULL,
        state    TEXT    NOT NULL,
        category TEXT    NOT NULL DEFAULT '',
        count    INTEGER NOT NULL,
        capped   INTEGER NOT NULL DEFAULT 0 CHECK (capped IN (0, 1)),
        PRIMARY KEY (day, project, state)
    );
    CREATE TABLE board_done (
        day     TEXT    NOT NULL,
        project TEXT    NOT NULL,
        count   INTEGER NOT NULL,
        exact   INTEGER NOT NULL DEFAULT 1 CHECK (exact IN (0, 1)),
        PRIMARY KEY (day, project)
    );
    