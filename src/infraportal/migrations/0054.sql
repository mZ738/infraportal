-- 54 (3.37.0): Client-Netze im Firewall-Management. Freischaltungen gelten oft für ganze
-- Netze, deren Bereich niemand kennt; bis 3.36 standen sie als Server mit 0.0.0.0 da und damit
-- auch in Server / Systeme. Ein Client-Netz hat einen freien Namen, höchstens eine Adresse (IP
-- oder Netz, leer = unbekannt), Art, Verantwortlich und Mandant, und kein System.
-- Umgestellt wird jeder Server, dessen einzige Adresse 0.0.0.0 ist. Sein System entfällt, wenn
-- es nur vom Firewall-Management stammt und nichts daran hängt (keine Meldung, keine
-- Abfrage, kein Zertifikat, kein Unter-Server); sonst bleibt es und verliert nur die
-- Verknüpfung. Jede Umstellung steht im Änderungsprotokoll.

    ALTER TABLE servers ADD COLUMN kind TEXT NOT NULL DEFAULT 'server'
        CHECK (kind IN ('server', 'client_net'));
    ALTER TABLE servers ADD COLUMN net_type TEXT NOT NULL DEFAULT '';
    ALTER TABLE servers ADD COLUMN owner TEXT NOT NULL DEFAULT '';
    ALTER TABLE servers ADD COLUMN tenants TEXT NOT NULL DEFAULT '';
    INSERT OR IGNORE INTO suggestions (field, value) VALUES
        ('net_type', 'Clients intern'), ('net_type', 'VPN'),
        ('net_type', 'Dienstleister / Partner'), ('net_type', 'Extern');
    UPDATE servers SET kind = 'client_net'
        WHERE id IN (SELECT server_id FROM server_addresses GROUP BY server_id
                     HAVING COUNT(*) = 1 AND MAX(ip_address) = '0.0.0.0');
    UPDATE server_addresses
        SET ip_address = CASE WHEN network NOT IN ('', '0.0.0.0/0') THEN network ELSE '' END,
            network = '', vlan = NULL
        WHERE server_id IN (SELECT id FROM servers WHERE kind = 'client_net');
    INSERT INTO audit_log (at, actor, ip, action, target, outcome)
        SELECT strftime('%Y-%m-%dT%H:%M:%SZ', 'now'), 'System', '', 'Server zu Client-Netz',
            s.name || ': IP 0.0.0.0, umgestellt beim Update auf 3.37.0', 'ok'
        FROM servers s WHERE s.kind = 'client_net' ORDER BY s.id;
    CREATE TEMP TABLE client_net_systems AS
        SELECT system_id AS id FROM servers WHERE kind = 'client_net' AND system_id IS NOT NULL;
    UPDATE servers SET system_id = NULL WHERE kind = 'client_net';
    DELETE FROM systems
        WHERE id IN (SELECT id FROM client_net_systems)
          AND origin = 'firewall' AND report_count = 0 AND inv_last_success_at IS NULL
          AND NOT EXISTS (SELECT 1 FROM certificate_systems c WHERE c.system_id = systems.id)
          AND NOT EXISTS (SELECT 1 FROM servers v WHERE v.system_id = systems.id)
          AND NOT EXISTS (SELECT 1 FROM systems p WHERE p.parent_id = systems.id);
    DROP TABLE client_net_systems;
    