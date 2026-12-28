-- 45 (3.15.0): Anwendung „Tickets“. Die über das Portal in Azure DevOps angelegten Aufgaben,
-- zum Nachlesen; der heutige Stand einer Aufgabe steht in Azure DevOps.

    CREATE TABLE ticket_orders (
        id           INTEGER PRIMARY KEY,
        created_at   TEXT    NOT NULL,
        username     TEXT    NOT NULL,
        work_item_id INTEGER NOT NULL,
        project      TEXT    NOT NULL,
        parent_id    INTEGER NOT NULL,
        path         TEXT    NOT NULL,
        title        TEXT    NOT NULL,
        tenants      TEXT    NOT NULL DEFAULT '',
        assigned_to  TEXT    NOT NULL DEFAULT ''
    );
    