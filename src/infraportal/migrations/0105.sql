-- 105 (3.68.0): Ergebnis der Portprüfung je Firewall-Regel (firewall/portcheck.py).
-- signature: Quelle, Ziel, Protokoll und Ports zum Zeitpunkt der Prüfung; passt sie nicht mehr
-- zur Regel, zählt das Ergebnis nicht mehr. confirmed_at: einmal als offen bestätigt, danach
-- prüft das Portal die Regel nicht mehr von selbst.
CREATE TABLE firewall_rule_checks (
    rule_id      INTEGER PRIMARY KEY REFERENCES firewall_rules(id) ON DELETE CASCADE,
    signature    TEXT    NOT NULL,
    result       TEXT    NOT NULL CHECK (result IN ('open', 'closed', 'error')),
    detail       TEXT    NOT NULL DEFAULT '',
    checked_at   TEXT    NOT NULL,
    confirmed_at TEXT
);
