-- 31 (2.11.0): Größe ausgewählter Ordner je System. Jede Meldung ersetzt die Zeilen wie bei
-- den Datenträgern; present = 0 heißt, den Ordner gibt es auf dem Server nicht.

    CREATE TABLE system_folders (
        id          INTEGER PRIMARY KEY,
        system_id   INTEGER NOT NULL REFERENCES systems(id) ON DELETE CASCADE,
        position    INTEGER NOT NULL,
        path        TEXT    NOT NULL,
        present     INTEGER NOT NULL CHECK (present IN (0, 1)),
        size_bytes  INTEGER NOT NULL CHECK (size_bytes >= 0),
        file_count  INTEGER NOT NULL CHECK (file_count >= 0),
        complete    INTEGER NOT NULL CHECK (complete IN (0, 1))
    );
    CREATE INDEX idx_system_folders_system ON system_folders(system_id);
    