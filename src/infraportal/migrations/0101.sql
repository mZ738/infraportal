-- 101 (3.67.0): Belegung von Data und Log der HANA je Stunde (SYS.M_DISKS über das Skript
-- hana-abfrage.py) für die Prognose „voll in X Tagen“. Das Portal behält 60 Tage.
CREATE TABLE sap_disk_samples (
    database_id  INTEGER NOT NULL REFERENCES sap_databases(id) ON DELETE CASCADE,
    usage        TEXT    NOT NULL CHECK (usage IN ('DATA', 'LOG')),
    path         TEXT    NOT NULL,
    at           TEXT    NOT NULL,
    total_bytes  INTEGER NOT NULL CHECK (total_bytes > 0),
    used_bytes   INTEGER NOT NULL CHECK (used_bytes >= 0),
    PRIMARY KEY (database_id, usage, path, at)
);
CREATE INDEX idx_sap_disk_samples_at ON sap_disk_samples(at);
