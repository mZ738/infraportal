-- 39 (3.5.0): Anwendung „Schwachstellen“ (Funde aus Tenable Security Center) und das
-- Kennzeichen „extern erreichbar“ am System, das die Frist eines Fundes verkürzt.

    ALTER TABLE systems ADD COLUMN external INTEGER NOT NULL DEFAULT 0 CHECK (external IN (0, 1));
    CREATE TABLE vuln_hosts (
        id           INTEGER PRIMARY KEY,
        key          TEXT    NOT NULL UNIQUE,
        name         TEXT    NOT NULL,
        dns_name     TEXT    NOT NULL DEFAULT '',
        netbios_name TEXT    NOT NULL DEFAULT '',
        ip           TEXT    NOT NULL DEFAULT '',
        os           TEXT    NOT NULL DEFAULT '',
        repository   TEXT    NOT NULL DEFAULT '',
        system_id    INTEGER REFERENCES systems(id) ON DELETE SET NULL,
        match        TEXT    NOT NULL DEFAULT ''
    );
    CREATE INDEX idx_vuln_hosts_system ON vuln_hosts(system_id);
    CREATE TABLE vuln_plugins (
        plugin_id    INTEGER PRIMARY KEY,
        name         TEXT    NOT NULL,
        family       TEXT    NOT NULL DEFAULT '',
        severity     INTEGER NOT NULL,
        cve          TEXT    NOT NULL DEFAULT '',
        cvss         REAL,
        cvss3        REAL,
        vpr          REAL,
        exploit      INTEGER NOT NULL DEFAULT 0 CHECK (exploit IN (0, 1)),
        synopsis     TEXT    NOT NULL DEFAULT '',
        solution     TEXT    NOT NULL DEFAULT '',
        automatic    INTEGER NOT NULL DEFAULT 0 CHECK (automatic IN (0, 1))
    );
    CREATE TABLE vuln_findings (
        id           INTEGER PRIMARY KEY,
        host_id      INTEGER NOT NULL REFERENCES vuln_hosts(id) ON DELETE CASCADE,
        plugin_id    INTEGER NOT NULL REFERENCES vuln_plugins(plugin_id) ON DELETE CASCADE,
        port         INTEGER NOT NULL DEFAULT 0,
        protocol     TEXT    NOT NULL DEFAULT '',
        severity     INTEGER NOT NULL,
        first_seen   TEXT,
        last_seen    TEXT,
        state        TEXT    NOT NULL CHECK (state IN ('open', 'fixed')),
        fixed_at     TEXT,
        accepted     INTEGER NOT NULL DEFAULT 0,
        recast       INTEGER NOT NULL DEFAULT 0,
        output       TEXT    NOT NULL DEFAULT '',
        output_cut   INTEGER NOT NULL DEFAULT 0,
        UNIQUE (host_id, plugin_id, port, protocol, state)
    );
    CREATE INDEX idx_vuln_findings_plugin ON vuln_findings(plugin_id);
    CREATE INDEX idx_vuln_findings_state ON vuln_findings(state, severity);
    CREATE TABLE vuln_runs (
        id           INTEGER PRIMARY KEY,
        started_at   TEXT    NOT NULL,
        finished_at  TEXT    NOT NULL,
        ok           INTEGER NOT NULL CHECK (ok IN (0, 1)),
        open_rows    INTEGER NOT NULL DEFAULT 0,
        fixed_rows   INTEGER NOT NULL DEFAULT 0,
        message      TEXT    NOT NULL DEFAULT ''
    );
    CREATE TABLE vuln_daily (
        day          TEXT    NOT NULL,
        severity     INTEGER NOT NULL,
        automatic    INTEGER NOT NULL CHECK (automatic IN (0, 1)),
        open_count   INTEGER NOT NULL,
        PRIMARY KEY (day, severity, automatic)
    );
    