-- 137 (5.0.0): Automic, Agent und Server. Fuer den Servernamen im Namen des Agenten galt
-- bisher eine feste Regel (Trennzeichen _, 2 Teile). Seit 5.0.0 sagen das zwei Einstellungen
-- (AUTOMIC_AGENT_SEPARATOR, AUTOMIC_AGENT_PARTS), und die Vorgabe ist 0 Teile: der ganze Name
-- des Agenten. Damit sich eine bestehende Installation nach dem Update gleich verhaelt, traegt
-- diese Migration die bisher feste Regel (Trennzeichen _, 2 Teile) als Einstellung ein, wenn Automic
-- dort benutzt wird: Es gibt gespeicherte Laeufe, oder die Adresse der REST API ist gesetzt.
-- Eine frische Installation hat beides nicht und bekommt nichts. Ein schon gesetzter Wert
-- bleibt (OR IGNORE). Der Eintrag im Aenderungsprotokoll entsteht nur zusammen mit der
-- Einstellung und steht deshalb vor ihr. Das Schema aendert sich nicht.
INSERT INTO audit_log (at, actor, ip, action, target, outcome)
SELECT strftime('%Y-%m-%dT%H:%M:%SZ', 'now'), 'Update auf 5.0.0', '',
       'Einstellung übernehmen',
       'Automic, Agent und Server: Trennzeichen _, 2 Teile vor dem Servernamen (wie bisher)', 'ok'
WHERE NOT EXISTS (SELECT 1 FROM app_settings WHERE key = 'AUTOMIC_AGENT_PARTS')
  AND (EXISTS (SELECT 1 FROM automic_runs)
       OR EXISTS (SELECT 1 FROM app_settings WHERE key = 'AUTOMIC_URL' AND value <> ''));
INSERT OR IGNORE INTO app_settings (key, value, updated_at, updated_by)
SELECT 'AUTOMIC_AGENT_SEPARATOR', '_', strftime('%Y-%m-%dT%H:%M:%SZ', 'now'), 'Update auf 5.0.0'
WHERE NOT EXISTS (SELECT 1 FROM app_settings WHERE key = 'AUTOMIC_AGENT_PARTS')
  AND (EXISTS (SELECT 1 FROM automic_runs)
       OR EXISTS (SELECT 1 FROM app_settings WHERE key = 'AUTOMIC_URL' AND value <> ''));
INSERT OR IGNORE INTO app_settings (key, value, updated_at, updated_by)
SELECT 'AUTOMIC_AGENT_PARTS', '2', strftime('%Y-%m-%dT%H:%M:%SZ', 'now'), 'Update auf 5.0.0'
WHERE EXISTS (SELECT 1 FROM automic_runs)
   OR EXISTS (SELECT 1 FROM app_settings WHERE key = 'AUTOMIC_URL' AND value <> '');
