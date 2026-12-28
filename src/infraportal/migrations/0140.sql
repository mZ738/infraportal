-- 140 (5.0.0): Das Wort fuer ein Team ist einstellbar (TEAM_TERM), Vorgabe Team. Bis 4.x hiess
-- es fest Sachgebiet. Damit sich im Bestand kein Text aendert, traegt diese Migration dort
-- sachgebiet ein. Bestand ist eine Installation mit mindestens einem Benutzer: In einer frischen
-- entsteht der erste erst nach den Migrationen (Einrichtung im Browser, BOOTSTRAP_ADMIN beim
-- Start oder Kommandozeile). Ein schon gesetzter Wert bleibt (OR IGNORE). Der Eintrag im
-- Aenderungsprotokoll entsteht nur zusammen mit der Einstellung und steht deshalb vor ihr.
-- Das Schema aendert sich nicht.
INSERT INTO audit_log (at, actor, ip, action, target, outcome)
SELECT strftime('%Y-%m-%dT%H:%M:%SZ', 'now'), 'Update auf 5.0.0', '',
       'Einstellung übernehmen', 'Bezeichnung für ein Team: Sachgebiet (wie bisher)', 'ok'
WHERE EXISTS (SELECT 1 FROM users)
  AND NOT EXISTS (SELECT 1 FROM app_settings WHERE key = 'TEAM_TERM');
INSERT OR IGNORE INTO app_settings (key, value, updated_at, updated_by)
SELECT 'TEAM_TERM', 'sachgebiet', strftime('%Y-%m-%dT%H:%M:%SZ', 'now'), 'Update auf 5.0.0'
WHERE EXISTS (SELECT 1 FROM users);
