-- 151 (6.5.0): Von Hand gepflegte Verbindungen zwischen Servern (systems/connection_store.py).
-- system_id ist immer ein Server. inbound = 0: von ihm zur Gegenstelle, 1: von ihr zu ihm.
-- Die Gegenstelle ist genau eine von dreien: ein Server (peer_system_id, dann immer inbound = 0),
-- ein Client-Netz (peer_net_id) oder der freie Name eines Fremdsystems (peer_name).
-- protocol und ports leer = nicht angegeben. created_by ist der Benutzername und bleibt stehen,
-- wenn es das Konto nicht mehr gibt.
CREATE TABLE IF NOT EXISTS system_connections (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    system_id      INTEGER NOT NULL REFERENCES systems(id) ON DELETE CASCADE,
    inbound        INTEGER NOT NULL DEFAULT 0 CHECK (inbound IN (0, 1)),
    peer_system_id INTEGER REFERENCES systems(id) ON DELETE CASCADE,
    peer_net_id    INTEGER REFERENCES servers(id) ON DELETE CASCADE,
    peer_name      TEXT    NOT NULL DEFAULT '',
    protocol       TEXT    NOT NULL DEFAULT '' CHECK (protocol IN ('', 'tcp', 'udp')),
    ports          TEXT    NOT NULL DEFAULT '',
    purpose        TEXT    NOT NULL CHECK (purpose <> ''),
    created_by     TEXT    NOT NULL DEFAULT '',
    created_at     TEXT    NOT NULL,
    updated_at     TEXT    NOT NULL,
    CHECK ((peer_system_id IS NOT NULL) + (peer_net_id IS NOT NULL) + (peer_name <> '') = 1),
    CHECK (peer_system_id IS NULL OR (peer_system_id <> system_id AND inbound = 0)),
    CHECK (ports = '' OR protocol <> '')
);
CREATE INDEX IF NOT EXISTS idx_system_connections_system ON system_connections(system_id);
CREATE INDEX IF NOT EXISTS idx_system_connections_peer ON system_connections(peer_system_id);
CREATE INDEX IF NOT EXISTS idx_system_connections_net ON system_connections(peer_net_id);
