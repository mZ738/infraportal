-- 56 (3.41.0): Anwendung „Lizenzen und Zugänge“. Lizenzen (Anzahl, Ablauf) und Zugänge
-- (Token, Schlüssel, Dienstkonten; nur Angaben, nie ein Wert), je mit Servern aus dem Inventar
-- (verschwindet ein Server, verschwindet die Zuordnung). Zugänge aus dem AD und das PAT der
-- Azure-DevOps-Anbindung kommen automatisch (source, source_key); was von Hand dazukommt
-- (Server, Bemerkung, Fristen), überlebt jeden Abruf. Datumsangaben als JJJJ-MM-TT.

    CREATE TABLE licenses (
        id            INTEGER PRIMARY KEY,
        product       TEXT    NOT NULL,
        vendor        TEXT    NOT NULL DEFAULT '',
        kind          TEXT    NOT NULL DEFAULT 'other'
                      CHECK (kind IN ('subscription', 'maintenance', 'other')),
        purchased     INTEGER,
        used          INTEGER,
        starts_on     TEXT,
        ends_on       TEXT,
        contract      TEXT    NOT NULL DEFAULT '',
        notice        TEXT    NOT NULL DEFAULT '',
        responsible   TEXT    NOT NULL DEFAULT '',
        note          TEXT    NOT NULL DEFAULT '',
        warn_days     INTEGER,
        critical_days INTEGER,
        created_at    TEXT    NOT NULL,
        updated_at    TEXT    NOT NULL
    );
    CREATE TABLE license_systems (
        license_id INTEGER NOT NULL REFERENCES licenses(id) ON DELETE CASCADE,
        system_id  INTEGER NOT NULL REFERENCES systems(id) ON DELETE CASCADE,
        PRIMARY KEY (license_id, system_id)
    );
    CREATE INDEX idx_license_systems_system ON license_systems(system_id);
    CREATE TABLE credentials (
        id            INTEGER PRIMARY KEY,
        name          TEXT    NOT NULL,
        kind          TEXT    NOT NULL DEFAULT 'token'
                      CHECK (kind IN ('token', 'apikey', 'service', 'password')),
        service       TEXT    NOT NULL DEFAULT '',
        owner         TEXT    NOT NULL DEFAULT '',
        expires_on    TEXT,
        source        TEXT    NOT NULL DEFAULT 'manual'
                      CHECK (source IN ('manual', 'ad', 'azdo', 'automic')),
        source_key    TEXT    NOT NULL DEFAULT '',
        detail        TEXT    NOT NULL DEFAULT '',
        disabled      INTEGER NOT NULL DEFAULT 0 CHECK (disabled IN (0, 1)),
        missing       INTEGER NOT NULL DEFAULT 0 CHECK (missing IN (0, 1)),
        last_seen_at  TEXT,
        note          TEXT    NOT NULL DEFAULT '',
        warn_days     INTEGER,
        critical_days INTEGER,
        created_at    TEXT    NOT NULL,
        updated_at    TEXT    NOT NULL
    );
    CREATE UNIQUE INDEX idx_credentials_source ON credentials(source, source_key)
        WHERE source <> 'manual';
    CREATE TABLE credential_systems (
        credential_id INTEGER NOT NULL REFERENCES credentials(id) ON DELETE CASCADE,
        system_id     INTEGER NOT NULL REFERENCES systems(id) ON DELETE CASCADE,
        PRIMARY KEY (credential_id, system_id)
    );
    CREATE INDEX idx_credential_systems_system ON credential_systems(system_id);
    CREATE TABLE license_fetches (
        id          INTEGER PRIMARY KEY,
        source      TEXT    NOT NULL,
        started_at  TEXT    NOT NULL,
        finished_at TEXT    NOT NULL,
        ok          INTEGER NOT NULL CHECK (ok IN (0, 1)),
        rows        INTEGER NOT NULL DEFAULT 0,
        message     TEXT    NOT NULL DEFAULT ''
    );
    CREATE INDEX idx_license_fetches_source ON license_fetches(source, id);
    