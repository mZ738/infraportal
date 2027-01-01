-- 153: Wer einen Eintrag zuletzt über sein Formular gespeichert hat (edits.py), für den Hinweis
-- „inzwischen geändert von …“. state ist eine Prüfsumme des gespeicherten Stands: Passt sie nicht
-- mehr, kam die letzte Änderung auf anderem Weg, und der Hinweis nennt niemanden.
CREATE TABLE IF NOT EXISTS form_saves (
    item     TEXT NOT NULL PRIMARY KEY CHECK (item <> ''),
    state    TEXT NOT NULL,
    username TEXT NOT NULL,
    saved_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_form_saves_saved_at ON form_saves(saved_at);
