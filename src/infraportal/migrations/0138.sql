-- 138 (5.0.0): Firewall-Regeln. Die von Hand eingetragene Ticketnummer heisst ueberall
-- "Ticket-Nr.", die Spalte dafuer ticket_reference. Ihr alter Name stammte von einem bestimmten
-- Ticketsystem. RENAME COLUMN laesst alle Werte stehen und zieht den Index mit, nur dessen Name
-- bliebe alt, deshalb wird er neu angelegt. Tickets, die das Portal selbst anlegt, stehen weiter
-- in firewall_rule_tickets. Gespeicherte JSON-Staende (firewall_tickets.payload_json) enthalten
-- das Feld nicht.
ALTER TABLE firewall_rules RENAME COLUMN tfs_number TO ticket_reference;
DROP INDEX idx_firewall_rules_tfs_number;
CREATE INDEX idx_firewall_rules_ticket_reference ON firewall_rules(ticket_reference);
