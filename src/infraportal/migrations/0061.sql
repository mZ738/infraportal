-- 61 (3.44.0): Sachgebiet an Lizenzen, Pools und Zugängen.
-- Derselbe Wert wie an Servern und Zertifikaten, aus der
-- Vorschlagsliste „Sachgebiet“; leer = noch nicht gepflegt.

    ALTER TABLE licenses ADD COLUMN team TEXT NOT NULL DEFAULT '';
    ALTER TABLE license_pools ADD COLUMN team TEXT NOT NULL DEFAULT '';
    ALTER TABLE credentials ADD COLUMN team TEXT NOT NULL DEFAULT '';
    CREATE INDEX idx_licenses_team ON licenses(team);
    CREATE INDEX idx_credentials_team ON credentials(team);
    