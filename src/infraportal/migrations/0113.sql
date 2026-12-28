-- 113 (4.0.0): API-Tokens je Client. Bis 3.x
-- gab es zwei Tokens für das ganze Portal, als Einstellungen API_TOKEN und API_READ_TOKEN. Jetzt
-- hat jeder Client ein eigenes Token mit Art (read, write, read_write), einer Auswahl von
-- Anwendungen (api_token_apps) und optionalem Ablauf. Der Wert steht verschlüsselt in secret, wie
-- die Secrets der Einstellungen (enc:v1:…), damit Admins ihn wieder anzeigen können.
-- Die beiden vorhandenen Tokens werden übernommen, damit am Tag des Updates kein Skript ausfällt:
-- ihr Chiffrat wandert unverändert aus app_settings herüber, sie gelten für alle Anwendungen
-- (all_apps) und laufen nach 90 Tagen ab. Danach verschwinden die beiden Einstellungen.
-- Die Datei darf mehrfach laufen: Tabellen nur, wenn sie fehlen, und ein übernommenes Token nur,
-- wenn es noch keines mit dieser Herkunft gibt.
CREATE TABLE IF NOT EXISTS api_tokens (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    client TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('read', 'write', 'read_write')),
    all_apps INTEGER NOT NULL DEFAULT 0,
    secret TEXT NOT NULL,
    origin TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL,
    expires_at TEXT,
    revoked_at TEXT,
    revoked_by TEXT NOT NULL DEFAULT '',
    last_used_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS api_tokens_client ON api_tokens (client COLLATE NOCASE);
CREATE TABLE IF NOT EXISTS api_token_apps (
    token_id INTEGER NOT NULL REFERENCES api_tokens(id) ON DELETE CASCADE,
    app TEXT NOT NULL,
    PRIMARY KEY (token_id, app)
);
INSERT INTO audit_log (at, actor, ip, action, target, outcome)
SELECT strftime('%Y-%m-%dT%H:%M:%SZ', 'now'), 'Update auf 4.0.0', '', 'API-Token übernehmen',
       'übernommen (' || key || '), alle Anwendungen, Ablauf nach 90 Tagen', 'ok'
FROM app_settings
WHERE key IN ('API_TOKEN', 'API_READ_TOKEN') AND value LIKE 'enc:v1:%'
  AND NOT EXISTS (SELECT 1 FROM api_tokens WHERE origin = app_settings.key);
INSERT INTO api_tokens (client, kind, all_apps, secret, origin, created_at, created_by, expires_at)
SELECT 'übernommen (' || key || ')',
       CASE key WHEN 'API_TOKEN' THEN 'read_write' ELSE 'read' END,
       1, value, key,
       strftime('%Y-%m-%dT%H:%M:%SZ', 'now'), 'Update auf 4.0.0',
       strftime('%Y-%m-%dT%H:%M:%SZ', 'now', '+90 days')
FROM app_settings
WHERE key IN ('API_TOKEN', 'API_READ_TOKEN') AND value LIKE 'enc:v1:%'
  AND NOT EXISTS (SELECT 1 FROM api_tokens WHERE origin = app_settings.key);
DELETE FROM app_settings WHERE key IN ('API_TOKEN', 'API_READ_TOKEN');
