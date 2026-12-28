-- 70 (3.47.0): Anwendung Aufgaben: Benachrichtigungen.
-- assigned_at und assigned_by_id merken, wann und von wem die Person zuletzt gesetzt wurde, die
-- Tagesübersicht zeigt daraus „Neu zugewiesen“ (nicht, wenn man sich selbst zugewiesen hat).
-- Bestehende Aufgaben bleiben ohne Wert und zählen deshalb nie als neu zugewiesen.
-- task_notify_prefs: Abschalten je Benutzer unter Mein Konto → Benachrichtigungen, ohne Zeile
-- ist beides an. task_digests: je Werktag und Person ein Eintrag der Tagesübersicht (Doppelt-
-- versand verhindern, erneuter Versuch nach einem Fehler, „seit der letzten Übersicht“).

    ALTER TABLE tasks ADD COLUMN assigned_at TEXT;
    ALTER TABLE tasks ADD COLUMN assigned_by_id INTEGER REFERENCES users(id) ON DELETE SET NULL;
    CREATE TABLE task_notify_prefs (
        user_id    INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
        daily      INTEGER NOT NULL DEFAULT 1 CHECK (daily IN (0, 1)),
        assign     INTEGER NOT NULL DEFAULT 1 CHECK (assign IN (0, 1)),
        updated_at TEXT    NOT NULL
    );
    CREATE TABLE task_digests (
        id       INTEGER PRIMARY KEY,
        day      TEXT    NOT NULL,
        user_id  INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        attempts INTEGER NOT NULL DEFAULT 1,
        ok       INTEGER NOT NULL DEFAULT 0 CHECK (ok IN (0, 1)),
        summary  TEXT    NOT NULL DEFAULT '',
        sent_at  TEXT    NOT NULL,
        UNIQUE (day, user_id)
    );
    CREATE INDEX idx_task_digests_user ON task_digests(user_id, ok, sent_at);
