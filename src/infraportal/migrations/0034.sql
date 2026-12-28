-- 34 (2.16.0): Abfrage von Linux-Servern über SSH. Je Server und Port der Hostschlüssel, den
-- das Portal bei der ersten Verbindung gesehen hat; ein anderer steht als pending_key, bis ein
-- Admin ihn annimmt. inv_method: über welchen Weg die letzte Abfrage lief (winrm, ssh).

    CREATE TABLE ssh_host_keys (
        host                TEXT    NOT NULL COLLATE NOCASE,
        port                INTEGER NOT NULL,
        host_key            TEXT    NOT NULL,
        fingerprint         TEXT    NOT NULL,
        first_seen          TEXT    NOT NULL,
        pending_key         TEXT    NOT NULL DEFAULT '',
        pending_fingerprint TEXT    NOT NULL DEFAULT '',
        pending_seen        TEXT,
        PRIMARY KEY (host, port)
    );
    ALTER TABLE systems ADD COLUMN inv_method TEXT NOT NULL DEFAULT '';
    