-- 41 (3.9.0): aktive Prüfungen der Erreichbarkeit je Server (Blackbox Exporter) und der
-- Server, von dem ein Server abhängt (unterdrückt Alarme, wenn der ausfällt).

    CREATE TABLE system_checks (
        id         INTEGER PRIMARY KEY,
        system_id  INTEGER NOT NULL REFERENCES systems(id) ON DELETE CASCADE,
        kind       TEXT    NOT NULL CHECK (kind IN ('tcp', 'http', 'icmp')),
        target     TEXT    NOT NULL DEFAULT '',
        keyword    TEXT    NOT NULL DEFAULT '',
        created_at TEXT    NOT NULL,
        UNIQUE (system_id, kind, target)
    );
    ALTER TABLE systems ADD COLUMN parent_id INTEGER REFERENCES systems(id) ON DELETE SET NULL;
    