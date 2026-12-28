-- 118 (4.5.0): Checkliste je SAP-System in der Anwendung SAP Package Bereitstellung
-- (docs/sap-packages.md). Ein System ohne Zeile gilt für beide Checklisten.
CREATE TABLE IF NOT EXISTS sap_package_systems (
    id        INTEGER PRIMARY KEY,
    name      TEXT    NOT NULL UNIQUE COLLATE NOCASE,
    checklist TEXT    NOT NULL CHECK (checklist IN ('hr', 'fi'))
);
