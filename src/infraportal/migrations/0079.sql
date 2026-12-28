-- 79 (3.56.0): Merge Requests der Anwendung Git (docs/git.md). Ziel ist immer main.
-- git_merge_requests: number zählt je Repository ab 1; source ist der Name des Branches.
-- state open, merged oder closed; closed_by/closed_at: wer ihn gemergt oder geschlossen hat.
-- source_head: Spitze des Branches beim Mergen oder Schließen (der Branch kann danach
-- gelöscht werden); merge_commit: der Stand auf main, den das Mergen angelegt hat.
-- git_mr_comments: Kommentare in der Reihenfolge ihres Eingangs.

    CREATE TABLE git_merge_requests (
        id           INTEGER PRIMARY KEY,
        repo_id      INTEGER NOT NULL REFERENCES git_repos(id) ON DELETE CASCADE,
        number       INTEGER NOT NULL,
        source       TEXT    NOT NULL CHECK (source <> ''),
        title        TEXT    NOT NULL CHECK (title <> ''),
        description  TEXT    NOT NULL DEFAULT '',
        author       TEXT    NOT NULL,
        state        TEXT    NOT NULL DEFAULT 'open' CHECK (state IN ('open', 'merged', 'closed')),
        created_at   TEXT    NOT NULL,
        updated_at   TEXT    NOT NULL,
        closed_by    TEXT    NOT NULL DEFAULT '',
        closed_at    TEXT,
        source_head  TEXT    NOT NULL DEFAULT '',
        merge_commit TEXT    NOT NULL DEFAULT '',
        UNIQUE (repo_id, number)
    );
    CREATE INDEX idx_git_mr_repo_state ON git_merge_requests(repo_id, state, number);
    CREATE TABLE git_mr_comments (
        id       INTEGER PRIMARY KEY,
        mr_id    INTEGER NOT NULL REFERENCES git_merge_requests(id) ON DELETE CASCADE,
        username TEXT    NOT NULL,
        body     TEXT    NOT NULL CHECK (body <> ''),
        at       TEXT    NOT NULL
    );
    CREATE INDEX idx_git_mr_comments_mr ON git_mr_comments(mr_id, id);
