-- 60 (3.43.0): Lizenzpools. Mehrere Lizenzen teilen sich einen Bestand: gekauft gilt für alle
-- gemeinsam, genutzt wird zusammengezählt (licenses/evaluate.py). Eine Lizenz gehört höchstens
-- einem Pool; wird der Pool gelöscht, bleiben die Lizenzen ohne Pool. usage_warn_percent leer =
-- Vorgabe LICENSES_USAGE_WARN_PERCENT. Der Verlauf eines Pools wird aus dem der Mitglieder
-- berechnet, daher keine eigene Tabelle.

    CREATE TABLE license_pools (
        id                 INTEGER PRIMARY KEY,
        name               TEXT    NOT NULL,
        responsible        TEXT    NOT NULL DEFAULT '',
        note               TEXT    NOT NULL DEFAULT '',
        usage_warn_percent INTEGER
                           CHECK (usage_warn_percent IS NULL
                                  OR usage_warn_percent BETWEEN 1 AND 100),
        created_at         TEXT    NOT NULL,
        updated_at         TEXT    NOT NULL
    );
    ALTER TABLE licenses ADD COLUMN pool_id INTEGER
        REFERENCES license_pools(id) ON DELETE SET NULL;
    CREATE INDEX idx_licenses_pool ON licenses(pool_id);
    