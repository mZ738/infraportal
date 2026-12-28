-- 13 (1.21.0): Vor- und Nachname aus dem AD, bei jeder AD-Anmeldung aufgefrischt.

    ALTER TABLE users ADD COLUMN display_name TEXT NOT NULL DEFAULT '';
    