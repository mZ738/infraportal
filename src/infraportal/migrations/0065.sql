-- 65 (3.45.0): Sachgebiet an Einträgen, die es bisher nicht hatten.
-- Leer = „Sachgebiet fehlt“; der Bestand bleibt
-- leer, bis ihn jemand pflegt oder eine Zuordnungsregel greift.

    ALTER TABLE software_products ADD COLUMN team TEXT NOT NULL DEFAULT '';
    ALTER TABLE adwatch_groups ADD COLUMN team TEXT NOT NULL DEFAULT '';
    ALTER TABLE ad_applications ADD COLUMN team TEXT NOT NULL DEFAULT '';
    ALTER TABLE sap_systems ADD COLUMN team TEXT NOT NULL DEFAULT '';
    ALTER TABLE push_checks ADD COLUMN team TEXT NOT NULL DEFAULT '';
    