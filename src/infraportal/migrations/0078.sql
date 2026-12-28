-- 78 (3.53.0): Hintergrundbild je Design (backgrounds.py). backgrounds: die Festlegung der
-- Verwaltung je Design light, grey oder dark; keine Zeile = kein Bild. source bundled = das
-- mitgelieferte Bild (data leer), custom = hochgeladen (data, kind png/jpg/webp).
-- users.background: leer = Bild der Verwaltung (Vorgabe), none = kein Bild.

    CREATE TABLE backgrounds (
        theme       TEXT    PRIMARY KEY CHECK (theme IN ('light', 'grey', 'dark')),
        source      TEXT    NOT NULL CHECK (source IN ('bundled', 'custom')),
        data        BLOB,
        kind        TEXT    NOT NULL DEFAULT '',
        updated_at  TEXT    NOT NULL,
        updated_by  TEXT    NOT NULL DEFAULT ''
    );
    ALTER TABLE users ADD COLUMN background TEXT NOT NULL DEFAULT '';
