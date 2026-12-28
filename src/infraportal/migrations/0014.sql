-- 14 (1.26.0): Zugangsgruppen eines AD-Benutzers (JSON-Liste), aufgefrischt bei Anmeldung
-- und Nachprüfung der Sitzung, angezeigt unter Verwaltung → Benutzer.

    ALTER TABLE users ADD COLUMN ad_groups TEXT NOT NULL DEFAULT '[]';
    