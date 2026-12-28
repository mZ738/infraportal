-- 108 (3.69.0): AD-Sollvorlagen im AD-Vergleich (adcompare/targets.py). Eine Vorlage ist eine
-- Liste von Gruppen, die ein Benutzer einer Aufgabe haben soll; fehlende Gruppen werden als ein
-- Ticket beantragt. Das Portal schreibt nichts ins AD.
CREATE TABLE ad_target_templates (
    id          INTEGER PRIMARY KEY,
    name        TEXT    NOT NULL COLLATE NOCASE UNIQUE,
    description TEXT    NOT NULL DEFAULT '',
    groups      TEXT    NOT NULL DEFAULT '',
    created_at  TEXT    NOT NULL,
    updated_at  TEXT    NOT NULL
);
CREATE TABLE ad_target_requests (
    id            INTEGER PRIMARY KEY,
    template_id   INTEGER REFERENCES ad_target_templates(id) ON DELETE SET NULL,
    template_name TEXT    NOT NULL,
    account       TEXT    NOT NULL,
    domain        TEXT    NOT NULL,
    groups        TEXT    NOT NULL,
    work_item_id  INTEGER,
    created_by    TEXT    NOT NULL,
    created_at    TEXT    NOT NULL
);
CREATE INDEX ad_target_requests_account ON ad_target_requests (account COLLATE NOCASE, domain);
