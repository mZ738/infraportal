-- 134: Einschraenkung je Sachgebiet statt je Benutzer (teamrestrictions.py). Eine Zeile je
-- eingeschraenktem Sachgebiet; ein Sachgebiet ohne Zeile ist offen. Ein Benutzer sieht nur
-- noch die Eintraege seiner Sachgebiete, wenn er mindestens eines hat und alle seine
-- Sachgebiete eingeschraenkt sind; ein offenes Sachgebiet oeffnet alles. Admins nie.
-- Nach dem Update ist die Tabelle leer: ALLE Sachgebiete sind offen, auch fuer Benutzer, die
-- bisher eingeschraenkt waren. Ein Admin schraenkt die Sachgebiete
-- unter Verwaltung -> Sachgebiete ein. Die Spalte users.teams_restricted (Migration 66) bleibt
-- stehen und wird nicht mehr gelesen und nicht mehr geschrieben: Aeltere Migrationen nennen
-- sie, und SQLite entfernt keine Spalte mit CHECK ohne Umbau der Tabelle users.
-- Nur eine neue Tabelle, bestehende Daten aendern sich nicht. Mit IF NOT EXISTS, weil Tests
-- aelterer Migrationen sie auf einer fertigen Datenbank erneut abspielen.
CREATE TABLE IF NOT EXISTS team_restrictions (
    team   TEXT NOT NULL COLLATE NOCASE PRIMARY KEY,
    set_at TEXT NOT NULL,
    set_by TEXT NOT NULL DEFAULT ''
);
