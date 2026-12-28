-- 20 (1.34.0): Zertifikate verweisen auf ihre Systeme (certificate_systems, Reihenfolge wie im
-- Feld). certificates.system bleibt als Kopie der Namen, wie servers.name. Jeder Eintrag im
-- Feld und jeder gepflegte Vorschlag des Felds „Server / System“ wird ein System; die
-- Vorschläge entfallen danach, die Liste speist sich aus systems. Das Feld ist als „A, B“
-- gespeichert (lists.py) und wird mit einer rekursiven Abfrage zerlegt.

    CREATE TABLE certificate_systems (
        certificate_id INTEGER NOT NULL REFERENCES certificates(id) ON DELETE CASCADE,
        system_id      INTEGER NOT NULL REFERENCES systems(id),
        position       INTEGER NOT NULL,
        PRIMARY KEY (certificate_id, system_id)
    );
    CREATE INDEX idx_certificate_systems_system ON certificate_systems(system_id);
    CREATE TABLE migration_20_namen AS
        WITH RECURSIVE parts(certificate_id, position, item, rest) AS (
            SELECT id, -1, '', system || ', ' FROM certificates WHERE system <> ''
            UNION ALL
            SELECT certificate_id, position + 1, substr(rest, 1, instr(rest, ', ') - 1),
                   substr(rest, instr(rest, ', ') + 2)
            FROM parts WHERE rest <> ''
        )
        SELECT certificate_id, position, item FROM parts WHERE item <> '';
    INSERT OR IGNORE INTO systems
        (name, first_report_at, last_report_at, report_count, inventory, origin)
        SELECT item, strftime('%Y-%m-%dT%H:%M:%SZ', 'now'), strftime('%Y-%m-%dT%H:%M:%SZ', 'now'),
               0, 'auto', 'certificate'
        FROM migration_20_namen GROUP BY item COLLATE NOCASE;
    INSERT OR IGNORE INTO certificate_systems (certificate_id, system_id, position)
        SELECT m.certificate_id, y.id, m.position
        FROM migration_20_namen m JOIN systems y ON y.name = m.item;
    DROP TABLE migration_20_namen;
    INSERT OR IGNORE INTO systems
        (name, first_report_at, last_report_at, report_count, inventory, origin)
        SELECT value, strftime('%Y-%m-%dT%H:%M:%SZ', 'now'), strftime('%Y-%m-%dT%H:%M:%SZ', 'now'),
               0, 'auto', 'suggestion'
        FROM suggestions WHERE field = 'system';
    DELETE FROM suggestions WHERE field = 'system';
    