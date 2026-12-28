-- 74 (3.50.0): Weitere Kennzahlen einer gemeldeten Lizenz. Die Meldung per API darf neben
-- „gekauft“ und „genutzt“ benannte Zahlen liefern (figures). Ein Punkt je Lizenz und Name bei
-- der ersten Meldung und bei jeder Änderung des Werts. Der aktuelle Wert ist der jüngste Punkt.
-- Bestehende Lizenzen haben keine Kennzahlen und bekommen keine Zeile.

    CREATE TABLE license_figures (
        id          INTEGER PRIMARY KEY,
        license_id  INTEGER NOT NULL REFERENCES licenses(id) ON DELETE CASCADE,
        name        TEXT    NOT NULL,
        value       INTEGER NOT NULL,
        recorded_at TEXT    NOT NULL
    );
    CREATE INDEX idx_license_figures ON license_figures(license_id, name, recorded_at)
;
