-- 152 (6.8.0): Feste Nummern für Dateien der Git-Repositories (git/files.py) und die Dateien, auf
-- die ein Dokument verweist (docs/codewatch.py).
-- git_files: jede Datei auf main. blob ist die Kennung ihres Inhalts; gone_at steht, wenn es sie
-- auf main nicht mehr gibt. Die Zeile bleibt, damit ein Verweis nie auf eine andere Datei zeigt.
-- git_file_heads: der Stand von main, zu dem git_files passt.
-- doc_code_refs.blob: der Inhalt, den die Prüfung des Dokuments zuletzt kannte; changed_at steht,
-- wenn er sich seitdem geändert hat. Bewusst ohne Fremdschlüssel auf git_files: Das Repository
-- kann einem anderen Sachgebiet gehören, und sein Löschen soll als Änderung zählen.
-- doc_code_tasks: die Aufgabe dazu, je Dokument höchstens eine.
CREATE TABLE IF NOT EXISTS git_files (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    repo_id INTEGER NOT NULL REFERENCES git_repos(id) ON DELETE CASCADE,
    path    TEXT    NOT NULL,
    blob    TEXT    NOT NULL,
    gone_at TEXT,
    UNIQUE (repo_id, path)
);
CREATE TABLE IF NOT EXISTS git_file_heads (
    repo_id INTEGER PRIMARY KEY REFERENCES git_repos(id) ON DELETE CASCADE,
    head    TEXT    NOT NULL
);
CREATE TABLE IF NOT EXISTS doc_code_refs (
    doc_id     INTEGER NOT NULL REFERENCES docs(id) ON DELETE CASCADE,
    file_id    INTEGER NOT NULL,
    blob       TEXT    NOT NULL DEFAULT '',
    changed_at TEXT,
    PRIMARY KEY (doc_id, file_id)
);
CREATE TABLE IF NOT EXISTS doc_code_tasks (
    doc_id     INTEGER PRIMARY KEY REFERENCES docs(id) ON DELETE CASCADE,
    task_id    INTEGER NOT NULL,
    owner_id   INTEGER NOT NULL,
    created_at TEXT    NOT NULL
);
