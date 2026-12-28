-- 98 (3.66.0): Runbook-Link je Alarmart, wahlweise je Server abweichend. Ziel ist ein Dokument
-- des Portals (#docs/12, auch mit Anker) oder eine https-Adresse. Das Portal schreibt daraus die
-- Annotation runbook_url in die Regeln (monitoring/runbooks.py).
CREATE TABLE runbook_defaults (
    alertname   TEXT PRIMARY KEY,
    target      TEXT NOT NULL,
    updated_by  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
CREATE TABLE runbook_servers (
    system_id   INTEGER NOT NULL REFERENCES systems(id) ON DELETE CASCADE,
    alertname   TEXT    NOT NULL,
    target      TEXT    NOT NULL,
    updated_by  TEXT    NOT NULL,
    updated_at  TEXT    NOT NULL,
    PRIMARY KEY (system_id, alertname)
);
