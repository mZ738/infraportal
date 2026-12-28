-- 139 (5.0.0): Azure DevOps, Vorgaben fuer neue Installationen. Was bis 4.14.x fest im Programm
-- stand oder als Vorgabe galt, traegt diese Migration im Bestand als Einstellung ein, damit sich
-- dort nichts aendert:
-- TICKETS_STORY_TASKS, die Aufgaben zur User Story (Tickets, Spezialfunktionen).
-- AZDO_WORK_ITEM_TYPE, der Typ der Arbeitselemente (Vorgabe war Aufgabe, jetzt Task).
-- TICKETS_TENANT_REQUIRED, Mandant ist Pflicht (Vorgabe war an, jetzt aus).
-- TASKS_TICKET_MIN_DIGITS und TASKS_TICKET_MAX_DIGITS, die Stellen einer von Hand an einer
-- Aufgabe vermerkten Ticketnummer (war fest 6, jetzt 1 bis 9). Hier zaehlt als Bestand auch, wer
-- schon eine Nummer vermerkt hat, denn das geht ohne Azure DevOps (Spalte vermerkt). Ist eine der
-- beiden Grenzen gesetzt, bleibt auch die andere, wie sie ist.
-- Bestand ist eine Installation, die Azure DevOps benutzt (Spalte azdo). Eines davon genuegt:
-- die Adresse steht in den Einstellungen, das Portal hat Tickets zu Zertifikaten (nicht von Hand
-- eingetragene, die gehen auch ohne Anbindung), Firewall-Regeln oder AD-Gruppen oder Aufgaben
-- angelegt, es gibt Importe, eigene Zugriffstoken oder gelesene Tickets der Uebersicht. Dazu
-- zaehlt eine Datenbank von vor 1.19.0 (Benutzer, aber kein Merker PORTAL_ENV_IMPORTED): Ihr
-- Azure DevOps kann noch in portal.env stehen, das hier niemand sieht. Das Portal uebernimmt
-- portal.env dort nach den Migrationen, und ein Wert von dort ersetzt den hier eingetragenen.
-- Eine frische Installation hat nichts davon und bekommt nichts.
-- Ein schon gesetzter Wert bleibt (OR IGNORE). Der Eintrag im Aenderungsprotokoll entsteht nur
-- zusammen mit der Einstellung und steht deshalb vor ihr. Das Schema aendert sich nicht.
CREATE TEMP TABLE bestand_139 AS
SELECT (EXISTS (SELECT 1 FROM app_settings WHERE key = 'AZDO_URL' AND value <> '')
        OR EXISTS (SELECT 1 FROM certificate_tickets WHERE source = 'auto')
        OR EXISTS (SELECT 1 FROM firewall_tickets)
        OR EXISTS (SELECT 1 FROM ad_target_requests WHERE work_item_id IS NOT NULL)
        OR EXISTS (SELECT 1 FROM ticket_orders)
        OR EXISTS (SELECT 1 FROM ticket_imports)
        OR EXISTS (SELECT 1 FROM user_devops_tokens)
        OR EXISTS (SELECT 1 FROM board_tickets)
        OR EXISTS (SELECT 1 FROM board_counts)
        OR (EXISTS (SELECT 1 FROM users)
            AND NOT EXISTS (SELECT 1 FROM app_settings WHERE key = 'PORTAL_ENV_IMPORTED'))) AS azdo,
       (EXISTS (SELECT 1 FROM task_tickets)
        OR EXISTS (SELECT 1 FROM audit_log WHERE action = 'Aufgabe: Ticket vermerken')) AS vermerkt;
INSERT INTO audit_log (at, actor, ip, action, target, outcome)
SELECT strftime('%Y-%m-%dT%H:%M:%SZ', 'now'), 'Update auf 5.0.0', '',
       'Einstellung übernehmen',
       'Tickets, Aufgaben zur User Story: Test, Umsetzung, Transport/Dokumentation (wie bisher)',
       'ok'
FROM bestand_139
WHERE azdo AND NOT EXISTS (SELECT 1 FROM app_settings WHERE key = 'TICKETS_STORY_TASKS');
INSERT OR IGNORE INTO app_settings (key, value, updated_at, updated_by)
SELECT 'TICKETS_STORY_TASKS', 'Test,Umsetzung,Transport/Dokumentation',
       strftime('%Y-%m-%dT%H:%M:%SZ', 'now'), 'Update auf 5.0.0'
FROM bestand_139 WHERE azdo;
INSERT INTO audit_log (at, actor, ip, action, target, outcome)
SELECT strftime('%Y-%m-%dT%H:%M:%SZ', 'now'), 'Update auf 5.0.0', '',
       'Einstellung übernehmen', 'Azure DevOps, Typ der Arbeitselemente: Aufgabe (wie bisher)', 'ok'
FROM bestand_139
WHERE azdo AND NOT EXISTS (SELECT 1 FROM app_settings WHERE key = 'AZDO_WORK_ITEM_TYPE');
INSERT OR IGNORE INTO app_settings (key, value, updated_at, updated_by)
SELECT 'AZDO_WORK_ITEM_TYPE', 'Aufgabe', strftime('%Y-%m-%dT%H:%M:%SZ', 'now'), 'Update auf 5.0.0'
FROM bestand_139 WHERE azdo;
INSERT INTO audit_log (at, actor, ip, action, target, outcome)
SELECT strftime('%Y-%m-%dT%H:%M:%SZ', 'now'), 'Update auf 5.0.0', '',
       'Einstellung übernehmen', 'Tickets, Mandant ist Pflicht: an (wie bisher)', 'ok'
FROM bestand_139
WHERE azdo AND NOT EXISTS (SELECT 1 FROM app_settings WHERE key = 'TICKETS_TENANT_REQUIRED');
INSERT OR IGNORE INTO app_settings (key, value, updated_at, updated_by)
SELECT 'TICKETS_TENANT_REQUIRED', 'true', strftime('%Y-%m-%dT%H:%M:%SZ', 'now'), 'Update auf 5.0.0'
FROM bestand_139 WHERE azdo;
INSERT INTO audit_log (at, actor, ip, action, target, outcome)
SELECT strftime('%Y-%m-%dT%H:%M:%SZ', 'now'), 'Update auf 5.0.0', '',
       'Einstellung übernehmen', 'Aufgaben, vermerkte Ticketnummer: 6 Stellen (wie bisher)', 'ok'
FROM bestand_139
WHERE (azdo OR vermerkt) AND NOT EXISTS (
    SELECT 1 FROM app_settings
    WHERE key IN ('TASKS_TICKET_MIN_DIGITS', 'TASKS_TICKET_MAX_DIGITS'));
INSERT INTO app_settings (key, value, updated_at, updated_by)
SELECT grenze.key, '6', strftime('%Y-%m-%dT%H:%M:%SZ', 'now'), 'Update auf 5.0.0'
FROM bestand_139
CROSS JOIN (SELECT 'TASKS_TICKET_MIN_DIGITS' AS key
            UNION ALL SELECT 'TASKS_TICKET_MAX_DIGITS') AS grenze
WHERE (azdo OR vermerkt) AND NOT EXISTS (
    SELECT 1 FROM app_settings
    WHERE key IN ('TASKS_TICKET_MIN_DIGITS', 'TASKS_TICKET_MAX_DIGITS'));
DROP TABLE bestand_139;
