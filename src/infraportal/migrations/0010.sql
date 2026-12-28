-- Rolle je Benutzer und Anwendung; keine Zeile = kein Zugriff. Admins brauchen keine Zeilen.
-- Bestehende Benutzer behalten ihre bisherige Rolle in den beiden bisherigen Anwendungen.

    CREATE TABLE user_app_roles (
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        app     TEXT    NOT NULL,
        role    TEXT    NOT NULL CHECK (role IN ('user', 'viewer')),
        PRIMARY KEY (user_id, app)
    );
    INSERT INTO user_app_roles (user_id, app, role)
        SELECT u.id, a.app, u.role FROM users u
        CROSS JOIN (SELECT 'certmanager' AS app UNION ALL SELECT 'firewall') a
        WHERE u.role IN ('user', 'viewer');
    