-- 120 (4.6.0): Standard-Berechtigungen je Sachgebiet (Verwaltung → Standard-Berechtigungen,
-- teamdefaults.py). Eine Zeile je Sachgebiet und Anwendung; fehlt sie, gibt das Sachgebiet dort
-- nichts vor. Die Rollen stehen danach wie von Hand vergeben in user_app_roles: Diese Tabelle ist
-- nur die Vorlage, aus ihr leitet das Portal zur Laufzeit keine Rechte ab.
CREATE TABLE IF NOT EXISTS team_default_roles (
    team TEXT NOT NULL COLLATE NOCASE,
    app  TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('viewer', 'user')),
    PRIMARY KEY (team, app)
);
