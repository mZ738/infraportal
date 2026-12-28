-- 73 (3.47.0): Anwendung Aufgaben:
-- Verantwortlicher ist Pflicht, Mitwirkende, Fortschritt in Prozent.
-- Aufgaben ohne Person bekommen, wer sie angelegt hat (created_by), wenn es den Benutzer noch
-- gibt und er im Sachgebiet der Aufgabe wählbar ist: schon angemeldet, nicht gesperrt, Zugriff
-- auf die Anwendung, Sachgebiet passt oder keine Einschränkung. Dazu ein Eintrag im Verlauf.
-- Alle anderen bleiben ohne Person, die Anwendung zeigt sie als „ohne Verantwortlichen“, bis
-- jemand sie zuweist. assigned_at bleibt leer: Die Tagesübersicht meldet sie nicht als neu.
-- task_contributors: Mitwirkende je Aufgabe (mehrere, nie die verantwortliche Person, das prüft
-- die Anwendung). Hängt per Fremdschlüssel an der Aufgabe (Einschränkung nach Sachgebiet) und
-- am Benutzer: Wird er gelöscht, verschwinden seine Zeilen. added_at und added_by_id für
-- „neu als Mitwirkender“ in der Tagesübersicht.
-- tasks.progress: von Hand gesetzter Fortschritt in Zehnerschritten. Hat die Aufgabe eine
-- Checkliste, rechnet die Anwendung den Fortschritt daraus und zeigt diesen Wert nicht.

    INSERT INTO task_events (task_id, at, actor, field, old_value, new_value)
        SELECT t.id, strftime('%Y-%m-%dT%H:%M:%SZ', 'now'), 'Portal', 'assignee', 'niemand',
               COALESCE(NULLIF(u.display_name, ''), u.username)
        FROM tasks t JOIN users u ON u.username = t.created_by
        WHERE t.assignee_id IS NULL
          AND u.last_login_at IS NOT NULL AND u.disabled_at IS NULL
          AND (u.role = 'admin' OR EXISTS (
                SELECT 1 FROM user_app_roles r
                WHERE r.user_id = u.id AND r.app = 'tasks' AND r.role IN ('user', 'viewer')))
          AND (u.role = 'admin' OR u.teams_restricted = 0 OR EXISTS (
                SELECT 1 FROM user_teams ut
                WHERE ut.user_id = u.id AND ut.team = t.team COLLATE NOCASE));
    UPDATE tasks SET assignee_id = (
            SELECT u.id FROM users u
            WHERE u.username = tasks.created_by
              AND u.last_login_at IS NOT NULL AND u.disabled_at IS NULL
              AND (u.role = 'admin' OR EXISTS (
                    SELECT 1 FROM user_app_roles r
                    WHERE r.user_id = u.id AND r.app = 'tasks' AND r.role IN ('user', 'viewer')))
              AND (u.role = 'admin' OR u.teams_restricted = 0 OR EXISTS (
                    SELECT 1 FROM user_teams ut
                    WHERE ut.user_id = u.id AND ut.team = tasks.team COLLATE NOCASE)))
        WHERE assignee_id IS NULL;
    ALTER TABLE tasks ADD COLUMN progress INTEGER NOT NULL DEFAULT 0
        CHECK (progress BETWEEN 0 AND 100 AND progress % 10 = 0);
    CREATE TABLE task_contributors (
        task_id     INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
        user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        added_at    TEXT    NOT NULL,
        added_by_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
        PRIMARY KEY (task_id, user_id)
    );
    CREATE INDEX idx_task_contributors_user ON task_contributors(user_id);
