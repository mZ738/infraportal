-- 77 (3.53.0): Anwendung Git. Die Repositories selbst liegen als
-- Ordner <id>.git im Datenordner; git_repos hält, was nicht im Repository steht: Sachgebiet,
-- Name (in der Adresse, über alle Sachgebiete eindeutig), Beschreibung. head ist die Spitze
-- von main nach dem letzten Stand, changed_at dessen Zeitpunkt. archived_at: nur noch lesbar.
-- git_pushes: wer wann welchen Branch von old nach new gesetzt hat, über das Portal oder per
-- git; forced = der alte Stand liegt nicht mehr im Verlauf des neuen (überschrieben).
-- Leeres old: Branch neu, leeres new: Branch gelöscht.
-- git_watchers: wer ein Repository beobachtet.
-- git_tokens: persönliche Zugriffstoken für git. Gespeichert ist nur der SHA-256 des Tokens;
-- hint sind seine letzten vier Zeichen zur Wiedererkennung. can_write: darf pushen.
-- expires_at leer: läuft nicht ab.

    CREATE TABLE git_repos (
        id          INTEGER PRIMARY KEY,
        team        TEXT    NOT NULL CHECK (team <> ''),
        name        TEXT    NOT NULL COLLATE NOCASE UNIQUE,
        description TEXT    NOT NULL DEFAULT '',
        head        TEXT    NOT NULL DEFAULT '',
        changed_at  TEXT,
        created_by  TEXT    NOT NULL DEFAULT '',
        created_at  TEXT    NOT NULL,
        archived_at TEXT
    );
    CREATE INDEX idx_git_repos_team ON git_repos(team COLLATE NOCASE, name COLLATE NOCASE);
    CREATE TABLE git_pushes (
        id       INTEGER PRIMARY KEY,
        repo_id  INTEGER NOT NULL REFERENCES git_repos(id) ON DELETE CASCADE,
        at       TEXT    NOT NULL,
        username TEXT    NOT NULL,
        via      TEXT    NOT NULL CHECK (via IN ('portal', 'git')),
        ref      TEXT    NOT NULL,
        old      TEXT    NOT NULL DEFAULT '',
        new      TEXT    NOT NULL DEFAULT '',
        forced   INTEGER NOT NULL DEFAULT 0
    );
    CREATE INDEX idx_git_pushes_repo ON git_pushes(repo_id, id);
    CREATE TABLE git_watchers (
        repo_id    INTEGER NOT NULL REFERENCES git_repos(id) ON DELETE CASCADE,
        user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        created_at TEXT    NOT NULL,
        PRIMARY KEY (repo_id, user_id)
    );
    CREATE INDEX idx_git_watchers_user ON git_watchers(user_id);
    CREATE TABLE git_tokens (
        id           INTEGER PRIMARY KEY,
        user_id      INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        name         TEXT    NOT NULL,
        token_hash   TEXT    NOT NULL UNIQUE,
        hint         TEXT    NOT NULL,
        can_write    INTEGER NOT NULL DEFAULT 0,
        created_at   TEXT    NOT NULL,
        expires_at   TEXT,
        last_used_at TEXT,
        revoked_at   TEXT
    );
    CREATE INDEX idx_git_tokens_user ON git_tokens(user_id);
