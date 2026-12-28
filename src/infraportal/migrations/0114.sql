-- 114 (4.1.0): Anwendung „SAP Package Bereitstellung“ (docs/sap-packages.md).
-- sap_package_items: die Punkte der Checklisten. checklist = Schluessel der Liste. tenants =
-- Mandanten mit Komma getrennt wie in den uebrigen Anwendungen. due_on = finales Datum
-- (JJJJ-MM-TT). ticket_id = Nummer eines Tickets in Azure DevOps, task_id = Aufgabe des
-- Portals. Wird der Benutzer oder die Aufgabe geloescht, bleibt der Punkt ohne sie stehen.
-- Mit IF NOT EXISTS: Die Migration darf ein zweites Mal laufen.
-- Seit 5.0.0 legt schon diese Datei sap_package_lists an, mit einer neutralen Liste; 119 fuellt
-- sie mit Beispielpunkten. Bis 4.14.x hatte die Tabelle erst 119 angelegt, mit den Listen hr und
-- fi. Daran erkennt 119 eine Datenbank, die 114 schon vor 5.0.0 durchlaufen hat, und gibt ihr
-- weiter diese beiden Listen. Die Bedingung (hr, fi) unten faellt mit 119 weg.

    CREATE TABLE IF NOT EXISTS sap_package_items (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        checklist   TEXT    NOT NULL CHECK (checklist IN ('hr', 'fi')),
        title       TEXT    NOT NULL,
        description TEXT    NOT NULL DEFAULT '',
        tenants     TEXT    NOT NULL DEFAULT '',
        assignee_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
        due_on      TEXT,
        status      TEXT    NOT NULL DEFAULT 'offen'
                    CHECK (status IN ('offen', 'in_arbeit', 'erledigt')),
        ticket_id   INTEGER,
        task_id     INTEGER REFERENCES tasks(id) ON DELETE SET NULL,
        created_at  TEXT    NOT NULL,
        updated_at  TEXT    NOT NULL
    );
    CREATE TABLE IF NOT EXISTS sap_package_lists (
        key      TEXT    PRIMARY KEY,
        name     TEXT    NOT NULL UNIQUE COLLATE NOCASE,
        position INTEGER NOT NULL DEFAULT 0
    );
    INSERT INTO sap_package_lists (key, name, position)
        SELECT 'sap', 'SAP Support Packages', 1
        WHERE NOT EXISTS (SELECT 1 FROM sap_package_lists);
    CREATE INDEX IF NOT EXISTS idx_sap_package_items_list ON sap_package_items(checklist, due_on);
    CREATE INDEX IF NOT EXISTS idx_sap_package_items_task ON sap_package_items(task_id);
    CREATE INDEX IF NOT EXISTS idx_sap_package_items_assignee ON sap_package_items(assignee_id);
