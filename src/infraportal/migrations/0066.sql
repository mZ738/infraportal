-- 66 (3.45.0): Benutzer auf Sachgebiete einschränken (teamscope.py). Eingeschränkt sieht ein
-- Benutzer nur Einträge der Sachgebiete in user_teams; Admins nie eingeschränkt.

    ALTER TABLE users ADD COLUMN teams_restricted INTEGER NOT NULL DEFAULT 0
        CHECK (teams_restricted IN (0, 1));
    CREATE TABLE user_teams (
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        team    TEXT    NOT NULL COLLATE NOCASE,
        PRIMARY KEY (user_id, team)
    );
    