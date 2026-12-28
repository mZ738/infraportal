-- 23 (1.38.0): Zertifikate im Computer-Speicher je System (Abgleich mit dem Zertifikatsinventar
-- über fingerprint_sha256 in derselben Schreibweise) und der Programmpfad je Dienst, an dem
-- Windows-eigene Dienste erkannt werden.

    ALTER TABLE system_services ADD COLUMN image_path TEXT NOT NULL DEFAULT '';
    CREATE TABLE system_certificates (
        id                 INTEGER PRIMARY KEY,
        system_id          INTEGER NOT NULL REFERENCES systems(id) ON DELETE CASCADE,
        store              TEXT    NOT NULL,
        fingerprint_sha256 TEXT    NOT NULL,
        subject            TEXT    NOT NULL DEFAULT '',
        issuer             TEXT    NOT NULL DEFAULT '',
        not_before         TEXT,
        not_after          TEXT,
        serial             TEXT    NOT NULL DEFAULT '',
        friendly_name      TEXT    NOT NULL DEFAULT '',
        private_key        INTEGER NOT NULL DEFAULT 0 CHECK (private_key IN (0, 1)),
        dns_names          TEXT    NOT NULL DEFAULT ''
    );
    CREATE INDEX idx_system_certificates_system ON system_certificates(system_id);
    CREATE INDEX idx_system_certificates_fingerprint ON system_certificates(fingerprint_sha256);
    