-- 117 (4.4.0): SAP-System am Punkt einer Package-Checkliste (docs/sap-packages.md) und das
-- Sachgebiet eines Epics in der Anwendung Tickets (docs/tickets.md).
-- system: Name des Systems, leer = noch keinem zugeordnet (alle Punkte von vor 4.4.0).
-- ticket_imports.fields: weitere Felder je Typ als JSON (Typ, Referenzname, Wert).
-- ticket_epics.id = Nummer des Epics in Azure DevOps; ohne Zeile gilt das Epic fuer alle.
ALTER TABLE sap_package_items ADD COLUMN system TEXT NOT NULL DEFAULT '';
ALTER TABLE ticket_imports ADD COLUMN fields TEXT NOT NULL DEFAULT '{}';
CREATE TABLE IF NOT EXISTS ticket_epics (
    id   INTEGER PRIMARY KEY,
    team TEXT    NOT NULL
);
