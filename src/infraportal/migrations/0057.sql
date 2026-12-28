-- 57 (3.42.0): Verlauf der Nutzung je Lizenz („Anzahl gekauft“ und „Anzahl genutzt“). Ein Punkt
-- bei Anlage und bei jeder Änderung einer der beiden Zahlen. Bestehende Lizenzen bekommen beim
-- Migrieren einen Startpunkt mit dem heutigen Stand; sein Zeitpunkt ist der der Migration, nicht
-- der, zu dem die Zahlen wirklich galten (davor ist nichts bekannt).

    CREATE TABLE license_usage_history (
        id          INTEGER PRIMARY KEY,
        license_id  INTEGER NOT NULL REFERENCES licenses(id) ON DELETE CASCADE,
        recorded_at TEXT    NOT NULL,
        purchased   INTEGER,
        used        INTEGER
    );
    CREATE INDEX idx_license_usage_history ON license_usage_history(license_id, recorded_at);
    INSERT INTO license_usage_history (license_id, recorded_at, purchased, used)
        SELECT id, strftime('%Y-%m-%dT%H:%M:%SZ', 'now'), purchased, used FROM licenses;
    