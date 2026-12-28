-- 119 (4.6.0): Die Checklisten der Anwendung SAP Package Bereitstellung sind frei benennbar
-- und beliebig viele (docs/sap-packages.md). sap_package_lists: key = Schluessel in Adresse und
-- Punkten (die bisherigen heissen hr und fi), name = Anzeige, position = Reihenfolge.
-- SQLite aendert eine CHECK-Bedingung nicht nachtraeglich, deshalb werden sap_package_items
-- und sap_package_systems wie in 85 neu aufgebaut: statt CHECK (hr, fi) ein Verweis auf die
-- Liste. Eine Liste mit Punkten laesst sich nicht loeschen; ihre Zuordnungen von Systemen
-- verschwinden mit ihr. Die Migration darf ein zweites Mal laufen.
-- Seit 5.0.0: Die Listen hr und fi bekommt nur, wer 114 schon vorher durchlaufen hat (dort fehlt
-- die Tabelle noch). Sonst gibt es seit 114 die Liste sap; sie bekommt Beispielpunkte ohne System.

CREATE TABLE IF NOT EXISTS sap_package_lists (
    key      TEXT    PRIMARY KEY,
    name     TEXT    NOT NULL UNIQUE COLLATE NOCASE,
    position INTEGER NOT NULL DEFAULT 0
);
INSERT INTO sap_package_lists (key, name, position)
    SELECT column1, column2, column3
    FROM (VALUES ('hr', 'SAP HR Support Packages', 1), ('fi', 'SAP FI Support Packages', 2))
    WHERE NOT EXISTS (SELECT 1 FROM sap_package_lists);

CREATE TABLE sap_package_items_new (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    checklist   TEXT    NOT NULL REFERENCES sap_package_lists(key),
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
    updated_at  TEXT    NOT NULL,
    system      TEXT    NOT NULL DEFAULT ''
);
INSERT INTO sap_package_items_new (id, checklist, title, description, tenants, assignee_id,
    due_on, status, ticket_id, task_id, created_at, updated_at, system)
    SELECT id, checklist, title, description, tenants, assignee_id, due_on, status, ticket_id,
    task_id, created_at, updated_at, system FROM sap_package_items;
DROP TABLE sap_package_items;
ALTER TABLE sap_package_items_new RENAME TO sap_package_items;
CREATE INDEX idx_sap_package_items_list ON sap_package_items(checklist, due_on);
CREATE INDEX idx_sap_package_items_task ON sap_package_items(task_id);
CREATE INDEX idx_sap_package_items_assignee ON sap_package_items(assignee_id);

CREATE TABLE sap_package_systems_new (
    id        INTEGER PRIMARY KEY,
    name      TEXT    NOT NULL UNIQUE COLLATE NOCASE,
    checklist TEXT    NOT NULL REFERENCES sap_package_lists(key) ON DELETE CASCADE
);
INSERT INTO sap_package_systems_new (id, name, checklist)
    SELECT id, name, checklist FROM sap_package_systems;
DROP TABLE sap_package_systems;
ALTER TABLE sap_package_systems_new RENAME TO sap_package_systems;

INSERT INTO sap_package_items (checklist, title, description, created_at, updated_at)
SELECT 'sap', column2, column3, strftime('%Y-%m-%dT%H:%M:%SZ', 'now'),
       strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
FROM (VALUES
    (1, 'Hinweise und Voraussetzungen prüfen',
     'SAP-Hinweise zu den Support Packages lesen, Abhängigkeiten zu installierten Add-ons und den freien Platz in Datenbank und Transportverzeichnis prüfen.'),
    (2, 'SPAM/SAINT-Update einspielen',
     'Das Werkzeug zuerst auf den neuesten Stand bringen.'),
    (3, 'Support Packages bereitstellen',
     'Die Pakete herunterladen und im Transportverzeichnis des Systems ablegen.'),
    (4, 'Wartungsfenster und Datensicherung',
     'Den Termin mit den Fachbereichen abstimmen und vor dem Einspielen die Datenbank sichern.'),
    (5, 'Support Packages einspielen',
     'Die Queue in der Transaktion SPAM festlegen und einspielen. Eigene Modifikationen mit SPDD und SPAU abgleichen.'),
    (6, 'Kontrolle und Abnahme',
     'Laufzeitfehler (ST22) und Systemprotokoll (SM21) durchsehen, die wichtigsten Abläufe testen und das System freigeben.'))
WHERE EXISTS (SELECT 1 FROM sap_package_lists WHERE key = 'sap')
  AND NOT EXISTS (SELECT 1 FROM sap_package_items)
ORDER BY column1;
