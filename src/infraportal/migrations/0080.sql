-- 80 (3.57.0): #-Verweise in Kommentaren von Ständen der Anwendung Git (docs/aufgaben.md).
-- git_commit_refs: je Stand und Verweis eine Zeile, gefüllt beim Push und beim Speichern im
-- Portal; nur ausgeschriebene Verweise (#tasks/12), nicht #12 allein. summary und at sind die
-- erste Zeile und die Zeit des Stands, damit die Rückverweise ohne das Repository auskommen.
-- git_commit_indexed: Repositories, deren Verlauf beim Start schon einmal ganz gelesen wurde.

    CREATE TABLE git_commit_refs (
        repo_id    INTEGER NOT NULL REFERENCES git_repos(id) ON DELETE CASCADE,
        sha        TEXT    NOT NULL,
        ref_prefix TEXT    NOT NULL,
        ref_id     INTEGER NOT NULL,
        summary    TEXT    NOT NULL DEFAULT '',
        at         TEXT    NOT NULL,
        PRIMARY KEY (repo_id, sha, ref_prefix, ref_id)
    );
    CREATE INDEX idx_git_commit_refs_ref ON git_commit_refs(ref_prefix, ref_id);
    CREATE TABLE git_commit_indexed (
        repo_id INTEGER PRIMARY KEY REFERENCES git_repos(id) ON DELETE CASCADE
    );
