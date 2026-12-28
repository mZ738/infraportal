-- Rollen, Änderungsprotokoll, Inaktivität von Sitzungen. Der älteste Benutzer wird Admin.

    ALTER TABLE users ADD COLUMN role TEXT NOT NULL DEFAULT 'user'
        CHECK (role IN ('admin', 'user', 'viewer'));
    UPDATE users SET role = 'admin' WHERE id = (SELECT MIN(id) FROM users);
    ALTER TABLE sessions ADD COLUMN last_seen_at TEXT;
    CREATE TABLE audit_log (
        id      INTEGER PRIMARY KEY,
        at      TEXT NOT NULL,
        actor   TEXT NOT NULL,
        ip      TEXT NOT NULL,
        action  TEXT NOT NULL,
        target  TEXT NOT NULL,
        outcome TEXT NOT NULL
    );
    CREATE INDEX idx_audit_log_at ON audit_log(at);
    