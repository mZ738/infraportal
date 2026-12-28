-- Ticket je Zertifikat (Azure DevOps). work_item_id NULL: Anlage läuft gerade (Reservierung).
-- Die Zeile hängt am Zertifikat, für das sie entstand, und wandert beim Ersetzen nicht mit.

    CREATE TABLE certificate_tickets (
        certificate_id INTEGER PRIMARY KEY REFERENCES certificates(id) ON DELETE CASCADE,
        work_item_id   INTEGER CHECK (work_item_id IS NULL OR work_item_id > 0),
        source         TEXT    NOT NULL CHECK (source IN ('auto', 'manual')),
        created_at     TEXT    NOT NULL
    );
    