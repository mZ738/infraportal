-- 125: Aufgaben, eigene Einstellungen je Benutzer (tasks/options.py). own_tickets = 1 zeigt in
-- Meine Aufgaben den Abschnitt mit den eigenen Tickets aus Azure DevOps. Ohne Zeile ist er aus.
-- Die Datei darf mehrfach laufen: Die Tabelle entsteht nur, wenn sie fehlt.
CREATE TABLE IF NOT EXISTS task_user_options (
    user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    own_tickets INTEGER NOT NULL DEFAULT 0 CHECK (own_tickets IN (0, 1)),
    updated_at TEXT NOT NULL
);
