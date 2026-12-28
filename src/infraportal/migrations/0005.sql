-- Ports einer Regel als Liste ("22, 443, 8000-8100"). Neuaufbau der Tabelle, weil UNIQUE sonst
-- nicht geändert werden kann; die Verknüpfungen werden zuerst gesichert, weil DROP TABLE bei
-- aktiven Fremdschlüsseln sonst ihre Zeilen mitlöscht.

    CREATE TABLE firewall_rules_neu (
        id          INTEGER PRIMARY KEY,
        server_id   INTEGER NOT NULL REFERENCES servers(id) ON DELETE CASCADE,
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
        UNIQUE (server_id, server_role, peer, protocol, ports)
    );
    INSERT INTO firewall_rules_neu
        (id, server_id, server_role, peer, protocol, ports, port_first, description, tenants,
         tfs_number, form_url, created_by, created_at, updated_at)
        SELECT id, server_id, server_role, peer, protocol,
               CASE WHEN port_from = port_to THEN CAST(port_from AS TEXT)
                    ELSE port_from || '-' || port_to END,
               port_from, description, tenants, tfs_number, form_url, created_by, created_at,
               updated_at
        FROM firewall_rules;
    CREATE TABLE firewall_rule_tickets_alt AS SELECT rule_id, ticket_id FROM firewall_rule_tickets;
    DROP TABLE firewall_rule_tickets;
    DROP TABLE firewall_rules;
    ALTER TABLE firewall_rules_neu RENAME TO firewall_rules;
    CREATE INDEX idx_firewall_rules_peer ON firewall_rules(peer);
    CREATE INDEX idx_firewall_rules_tfs_number ON firewall_rules(tfs_number);
    CREATE TABLE firewall_rule_tickets (
        rule_id   INTEGER NOT NULL REFERENCES firewall_rules(id) ON DELETE CASCADE,
        ticket_id INTEGER NOT NULL REFERENCES firewall_tickets(id) ON DELETE CASCADE,
        PRIMARY KEY (rule_id, ticket_id)
    );
    CREATE INDEX idx_firewall_rule_tickets_ticket ON firewall_rule_tickets(ticket_id);
    INSERT INTO firewall_rule_tickets SELECT rule_id, ticket_id FROM firewall_rule_tickets_alt;
    DROP TABLE firewall_rule_tickets_alt;
    