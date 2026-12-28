-- 68 (3.46.0): Mandant und Lizenznummer an Lizenzen. Mandanten wie an Zertifikaten und Servern
-- aus der Vorschlagsliste „Mandant“, mehrere mit Komma. report_fields: die Felder, die eine
-- Meldung per API zuletzt geliefert hat (product, vendor, license_number, ends_on, mit Komma),
-- im Formular gesperrt. Bestehende Einträge bleiben leer.

    ALTER TABLE licenses ADD COLUMN tenants TEXT NOT NULL DEFAULT '';
    ALTER TABLE licenses ADD COLUMN license_number TEXT NOT NULL DEFAULT '';
    ALTER TABLE licenses ADD COLUMN report_fields TEXT NOT NULL DEFAULT '';
