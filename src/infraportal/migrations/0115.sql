-- 115 (4.2.0): eigenes Zugriffstoken je Benutzer für Azure DevOps und Import von Tickets
-- (docs/azure-devops.md, docs/tickets.md).
-- user_devops_tokens: secret steht verschlüsselt wie die Secrets der Einstellungen (enc:v1:…);
-- url = Adresse, für die es eingetragen wurde: An eine andere geht es nicht.
-- ticket_imports: eine hochgeladene JSON-Datei. state: draft (Vorschau), running, stopping
-- (Anhalten verlangt), stopped (angehalten oder gescheitert, lässt sich fortsetzen), done.
-- ticket_import_items: ihre Elemente, Eltern vor Kindern (id aufsteigend). state sending = an
-- Azure DevOps geschickt, Antwort noch offen: Beim Fortsetzen sucht das Portal dort zuerst nach.
-- Mit IF NOT EXISTS: Die Migration darf ein zweites Mal laufen.
CREATE TABLE IF NOT EXISTS user_devops_tokens (
    user_id    INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    secret     TEXT NOT NULL,
    url        TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ticket_imports (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at   TEXT NOT NULL,
    user_id      INTEGER REFERENCES users(id) ON DELETE SET NULL,
    username     TEXT NOT NULL,
    file_name    TEXT NOT NULL DEFAULT '',
    project      TEXT NOT NULL,
    parent_id    INTEGER NOT NULL,
    parent_type  TEXT NOT NULL DEFAULT '',
    parent_title TEXT NOT NULL DEFAULT '',
    area         TEXT NOT NULL DEFAULT '',
    iteration    TEXT NOT NULL DEFAULT '',
    tenants      TEXT NOT NULL DEFAULT '',
    assigned_to  TEXT NOT NULL DEFAULT '',
    due_on       TEXT,
    state        TEXT NOT NULL DEFAULT 'draft'
                 CHECK (state IN ('draft', 'running', 'stopping', 'stopped', 'done')),
    message      TEXT NOT NULL DEFAULT '',
    finished_at  TEXT
);
CREATE TABLE IF NOT EXISTS ticket_import_items (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    import_id      INTEGER NOT NULL REFERENCES ticket_imports(id) ON DELETE CASCADE,
    parent_item_id INTEGER REFERENCES ticket_import_items(id) ON DELETE CASCADE,
    depth          INTEGER NOT NULL,
    type           TEXT NOT NULL,
    title          TEXT NOT NULL,
    description    TEXT NOT NULL DEFAULT '',
    state          TEXT NOT NULL DEFAULT 'open' CHECK (state IN ('open', 'sending', 'done')),
    work_item_id   INTEGER
);
CREATE INDEX IF NOT EXISTS idx_ticket_import_items_import ON ticket_import_items(import_id, id);
CREATE INDEX IF NOT EXISTS idx_ticket_import_items_parent ON ticket_import_items(parent_item_id);
CREATE INDEX IF NOT EXISTS idx_ticket_imports_user ON ticket_imports(user_id);
