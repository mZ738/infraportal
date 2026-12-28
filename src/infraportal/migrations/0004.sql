-- Tickets zu Firewall-Regeln: je Vorgang ein Ticket, je Regel ein Verlauf. work_item_id NULL:
-- noch nicht in Azure DevOps angelegt; payload_json hält den Inhalt für den erneuten Versuch.

    CREATE TABLE firewall_tickets (
        id           INTEGER PRIMARY KEY,
        server_id    INTEGER NOT NULL REFERENCES servers(id) ON DELETE CASCADE,
        work_item_id INTEGER CHECK (work_item_id IS NULL OR work_item_id > 0),
        payload_json TEXT    NOT NULL,
        created_by   INTEGER REFERENCES users(id) ON DELETE SET NULL,
        created_at   TEXT    NOT NULL
    );
    CREATE INDEX idx_firewall_tickets_server ON firewall_tickets(server_id);

    CREATE TABLE firewall_rule_tickets (
        rule_id   INTEGER NOT NULL REFERENCES firewall_rules(id) ON DELETE CASCADE,
        ticket_id INTEGER NOT NULL REFERENCES firewall_tickets(id) ON DELETE CASCADE,
        PRIMARY KEY (rule_id, ticket_id)
    );
    CREATE INDEX idx_firewall_rule_tickets_ticket ON firewall_rule_tickets(ticket_id);
    