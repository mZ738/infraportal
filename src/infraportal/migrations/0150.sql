-- 150 (6.5.0): Hinweis „Du bekommst zu … keine Benachrichtigungen“ auf der Startseite einer
-- Anwendung, den eine Person ausgeblendet hat (notifications/quickchoice.py). Eine Zeile je
-- Person und Anwendung; ohne Zeile erscheint der Hinweis.
CREATE TABLE IF NOT EXISTS notification_hints_hidden (
    user_id   INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    app       TEXT    NOT NULL CHECK (app <> ''),
    hidden_at TEXT    NOT NULL,
    PRIMARY KEY (user_id, app)
);
