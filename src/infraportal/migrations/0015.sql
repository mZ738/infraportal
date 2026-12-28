-- 15 (1.27.0): Mehrere Adressen je Server, jede mit eigenem Netz und VLAN; jede Regel nennt
-- ihre Adresse (address_id). Die bisherige Adresse wird zur ersten (gleiche id wie der
-- Server, damit die Regeln sie ohne Nachschlagen bekommen). firewall_rules wird neu
-- aufgebaut, weil sich UNIQUE ändert; die Ticket-Verknüpfungen werden vorher gesichert.

    CREATE TABLE server_addresses (
        id          INTEGER PRIMARY KEY,
        server_id   INTEGER NOT NULL REFERENCES servers(id) ON DELETE CASCADE,
        position    INTEGER NOT NULL,
        ip_address  TEXT    NOT NULL,
        network     TEXT    NOT NULL DEFAULT '',
        vlan        INTEGER CHECK (vlan IS NULL OR vlan BETWEEN 1 AND 4094),
        UNIQUE (server_id, ip_address)
    );
    CREATE INDEX idx_server_addresses_ip_address ON server_addresses(ip_address);
    CREATE INDEX idx_server_addresses_vlan ON server_addresses(vlan);
    INSERT INTO server_addresses (id, server_id, position, ip_address, network, vlan)
        SELECT id, id, 0, ip_address, network, vlan FROM servers;
    CREATE TABLE firewall_rules_neu (
        id          INTEGER PRIMARY KEY,
        server_id   INTEGER NOT NULL REFERENCES servers(id) ON DELETE CASCADE,
        address_id  INTEGER NOT NULL REFERENCES server_addresses(id),
        server_role TEXT    NOT NULL CHECK (server_role IN ('source', 'destination')),
        peer        TEXT    NOT NULL,
        protocol    TEXT    NOT NULL CHECK (protocol IN ('tcp', 'udp')),
        ports       TEXT    NOT NULL CHECK (ports != ''),
        port_first  INTEGER NOT NULL CHECK (port_first BETWEEN 1 AND 65535),
        description TEXT    NOT NULL DEFAULT '',
        tenants     TEXT    NOT NULL DEFAULT '',
        tfs_number  TEXT    NOT NULL DEFAULT '',
        form_url    TEXT    NOT NULL DEFAULT '',
        created_by  INTEGER REFERENCES users(id) ON DELETE SET NULL,
        created_at  TEXT    NOT NULL,
        updated_at  TEXT    NOT NULL,
        UNIQUE (server_id, address_id, server_role, peer, protocol, ports)
    );
    INSERT INTO firewall_rules_neu
        (id, server_id, address_id, server_role, peer, protocol, ports, port_first, description,
         tenants, tfs_number, form_url, created_by, created_at, updated_at)
        SELECT id, server_id, server_id, server_role, peer, protocol, ports, port_first,
               description, tenants, tfs_number, form_url, created_by, created_at, updated_at
        FROM firewall_rules;
    CREATE TABLE firewall_rule_tickets_alt AS SELECT rule_id, ticket_id FROM firewall_rule_tickets;
    DROP TABLE firewall_rule_tickets;
    DROP TABLE firewall_rules;
    ALTER TABLE firewall_rules_neu RENAME TO firewall_rules;
    CREATE INDEX idx_firewall_rules_peer ON firewall_rules(peer);
    CREATE INDEX idx_firewall_rules_tfs_number ON firewall_rules(tfs_number);
    CREATE INDEX idx_firewall_rules_address ON firewall_rules(address_id);
    CREATE TABLE firewall_rule_tickets (
        rule_id   INTEGER NOT NULL REFERENCES firewall_rules(id) ON DELETE CASCADE,
        ticket_id INTEGER NOT NULL REFERENCES firewall_tickets(id) ON DELETE CASCADE,
        PRIMARY KEY (rule_id, ticket_id)
    );
    CREATE INDEX idx_firewall_rule_tickets_ticket ON firewall_rule_tickets(ticket_id);
    INSERT INTO firewall_rule_tickets SELECT rule_id, ticket_id FROM firewall_rule_tickets_alt;
    DROP TABLE firewall_rule_tickets_alt;
    DROP INDEX idx_servers_ip_address;
    DROP INDEX idx_servers_vlan;
    ALTER TABLE servers DROP COLUMN ip_address;
    ALTER TABLE servers DROP COLUMN network;
    ALTER TABLE servers DROP COLUMN vlan;
    