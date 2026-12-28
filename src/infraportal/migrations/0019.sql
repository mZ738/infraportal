-- 19 (1.33.0): „Server / Systeme“ wird die Stammtabelle. Jedes System trägt, wie es
-- inventarisiert wird (inventory) und woher der Eintrag stammt (origin). Jeder Server des
-- Firewall-Managements verweist auf sein System (system_id); für Server ohne System entsteht
-- eines ohne Meldung (report_count 0). servers.name bleibt als Kopie des Systemnamens: SQLite
-- kann eine UNIQUE-Spalte nicht entfernen, ohne servers und die Tabellen, die darauf
-- verweisen, neu aufzubauen. Bisherige Systeme stammen alle aus Meldungen, also extern.

    ALTER TABLE systems ADD COLUMN inventory TEXT NOT NULL DEFAULT 'auto'
        CHECK (inventory IN ('auto', 'extern', 'none'));
    ALTER TABLE systems ADD COLUMN origin TEXT NOT NULL DEFAULT 'report';
    UPDATE systems SET inventory = 'extern';
    ALTER TABLE servers ADD COLUMN system_id INTEGER REFERENCES systems(id);
    INSERT INTO systems (name, first_report_at, last_report_at, report_count, inventory, origin)
        SELECT s.name, s.created_at, s.created_at, 0, 'auto', 'firewall' FROM servers s
        WHERE NOT EXISTS (SELECT 1 FROM systems y WHERE y.name = s.name);
    UPDATE servers SET system_id = (SELECT y.id FROM systems y WHERE y.name = servers.name);
    CREATE UNIQUE INDEX idx_servers_system ON servers(system_id);
    