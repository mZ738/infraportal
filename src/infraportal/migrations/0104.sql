-- 104 (3.68.0): Zertifikatsanforderungen, die das Portal per certreq auf einem Windows-Server
-- erzeugt hat. Der private Schlüssel liegt nur auf dem Server; hier stehen die CSR (öffentlich)
-- und der SHA-256 ihres öffentlichen Schlüssels, um das ausgestellte Zertifikat zuzuordnen.
-- team: Sachgebiet wie bei Zertifikaten (teamscope.py). replaces_id: das Zertifikat, das damit
-- erneuert wird. status: offen, angenommen (certreq -accept gelungen) oder verworfen.
CREATE TABLE certificate_requests (
    id                 INTEGER PRIMARY KEY,
    team               TEXT    NOT NULL DEFAULT '',
    system             TEXT    NOT NULL CHECK (system <> ''),
    common_name        TEXT    NOT NULL,
    csr_pem            TEXT    NOT NULL,
    public_key_sha256  TEXT    NOT NULL,
    replaces_id        INTEGER REFERENCES certificates(id) ON DELETE SET NULL,
    status             TEXT    NOT NULL DEFAULT 'offen'
                       CHECK (status IN ('offen', 'angenommen', 'verworfen')),
    created_by         TEXT    NOT NULL,
    created_at         TEXT    NOT NULL,
    closed_by          TEXT,
    closed_at          TEXT,
    fingerprint_sha256 TEXT
);
CREATE INDEX certificate_requests_status ON certificate_requests (status, created_at);
