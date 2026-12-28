-- Vorschlagslisten aller Anwendungen (mit Vorgaben für Art, Status und Mandant),
-- Zertifikatsinventar, Firewall-Management.

    CREATE TABLE suggestions (
        id    INTEGER PRIMARY KEY,
        field TEXT    NOT NULL,
        value TEXT    NOT NULL,
        UNIQUE (field, value COLLATE NOCASE)
    );
    INSERT INTO suggestions (field, value) VALUES
        ('kind', 'Intern'), ('kind', 'Extern'), ('kind', 'Sonstige'),
        ('status', 'Angelegt'), ('status', 'In Verwendung'), ('status', 'Abgelaufen'),
        ('status', 'Gelöscht'), ('status', 'Sonstige'), ('status', 'Ersetzt');
    INSERT INTO suggestions (field, value) VALUES
        ('tenants', 'Mandant A-01'), ('tenants', 'Mandant B-02');

    CREATE TABLE certificates (
        id                      INTEGER PRIMARY KEY,
        fingerprint_sha256      TEXT    NOT NULL UNIQUE,
        subject                 TEXT    NOT NULL,
        common_name             TEXT,
        issuer                  TEXT    NOT NULL,
        issuer_common_name      TEXT,
        serial_number           TEXT    NOT NULL,
        not_before              TEXT    NOT NULL,
        not_after               TEXT    NOT NULL,
        subject_alt_names_json  TEXT    NOT NULL,
        key_description         TEXT    NOT NULL,
        signature_algorithm     TEXT    NOT NULL,
        key_usage_json          TEXT    NOT NULL,
        extended_key_usage_json TEXT    NOT NULL,
        is_ca                   INTEGER NOT NULL CHECK (is_ca IN (0, 1)),
        is_self_signed          INTEGER NOT NULL CHECK (is_self_signed IN (0, 1)),
        pem                     TEXT    NOT NULL,
        source_filename         TEXT,
        label                   TEXT    NOT NULL DEFAULT '',
        kind                    TEXT    NOT NULL DEFAULT '',
        team                    TEXT    NOT NULL DEFAULT '',
        products                TEXT    NOT NULL DEFAULT '',
        tenants                 TEXT    NOT NULL DEFAULT '',
        status                  TEXT    NOT NULL DEFAULT '',
        purpose                 TEXT    NOT NULL DEFAULT '',
        system                  TEXT    NOT NULL DEFAULT '',
        owner                   TEXT    NOT NULL DEFAULT '',
        notes                   TEXT    NOT NULL DEFAULT '',
        workflow                TEXT    NOT NULL DEFAULT '',
        external_dependency     INTEGER NOT NULL DEFAULT 0 CHECK (external_dependency IN (0, 1)),
        archived                INTEGER NOT NULL DEFAULT 0 CHECK (archived IN (0, 1)),
        replaced_by_id          INTEGER REFERENCES certificates(id) ON DELETE SET NULL,
        created_by              INTEGER REFERENCES users(id) ON DELETE SET NULL,
        created_at              TEXT    NOT NULL,
        updated_at              TEXT    NOT NULL
    );
    CREATE INDEX idx_certificates_not_after ON certificates(not_after);
    CREATE INDEX idx_certificates_replaced_by ON certificates(replaced_by_id);
    CREATE INDEX idx_certificates_team ON certificates(team);
    CREATE INDEX idx_certificates_status ON certificates(status);

    CREATE TABLE notification_log (
        certificate_id INTEGER NOT NULL REFERENCES certificates(id) ON DELETE CASCADE,
        stage          INTEGER NOT NULL,
        channel        TEXT    NOT NULL,
        sent_at        TEXT    NOT NULL,
        PRIMARY KEY (certificate_id, stage, channel)
    );

    CREATE TABLE pending_uploads (
        token_hash            TEXT    PRIMARY KEY,
        user_id               INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        pem                   TEXT    NOT NULL,
        source_filename       TEXT,
        chain_count           INTEGER NOT NULL,
        replaces_id           INTEGER REFERENCES certificates(id) ON DELETE CASCADE,
        private_key_discarded INTEGER NOT NULL DEFAULT 0 CHECK (private_key_discarded IN (0, 1)),
        created_at            TEXT    NOT NULL,
        expires_at            TEXT    NOT NULL
    );
    CREATE INDEX idx_pending_uploads_expires_at ON pending_uploads(expires_at);

    CREATE TABLE servers (
        id          INTEGER PRIMARY KEY,
        name        TEXT    NOT NULL UNIQUE COLLATE NOCASE,
        ip_address  TEXT    NOT NULL,
        network     TEXT    NOT NULL,
        vlan        INTEGER CHECK (vlan IS NULL OR vlan BETWEEN 1 AND 4094),
        products    TEXT    NOT NULL DEFAULT '',
        team        TEXT    NOT NULL DEFAULT '',
        description TEXT    NOT NULL DEFAULT '',
        created_by  INTEGER REFERENCES users(id) ON DELETE SET NULL,
        created_at  TEXT    NOT NULL,
        updated_at  TEXT    NOT NULL
    );
    CREATE INDEX idx_servers_ip_address ON servers(ip_address);
    CREATE INDEX idx_servers_vlan ON servers(vlan);
    CREATE INDEX idx_servers_team ON servers(team);

    CREATE TABLE firewall_rules (
        id          INTEGER PRIMARY KEY,
        server_id   INTEGER NOT NULL REFERENCES servers(id) ON DELETE CASCADE,
        server_role TEXT    NOT NULL CHECK (server_role IN ('source', 'destination')),
        peer        TEXT    NOT NULL,
        protocol    TEXT    NOT NULL CHECK (protocol IN ('tcp', 'udp')),
        port_from   INTEGER NOT NULL CHECK (port_from BETWEEN 1 AND 65535),
        port_to     INTEGER NOT NULL CHECK (port_to BETWEEN port_from AND 65535),
        description TEXT    NOT NULL DEFAULT '',
        tenants     TEXT    NOT NULL DEFAULT '',
        tfs_number  TEXT    NOT NULL DEFAULT '',
        form_url    TEXT    NOT NULL DEFAULT '',
        created_by  INTEGER REFERENCES users(id) ON DELETE SET NULL,
        created_at  TEXT    NOT NULL,
        updated_at  TEXT    NOT NULL,
        UNIQUE (server_id, server_role, peer, protocol, port_from, port_to)
    );
    CREATE INDEX idx_firewall_rules_peer ON firewall_rules(peer);
    CREATE INDEX idx_firewall_rules_tfs_number ON firewall_rules(tfs_number);
    