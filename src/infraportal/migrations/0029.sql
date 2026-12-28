-- 29 (2.6.0): Umgebung eines Servers mit Vorschlagsliste.

    ALTER TABLE servers ADD COLUMN environment TEXT NOT NULL DEFAULT '';
    INSERT OR IGNORE INTO suggestions (field, value) VALUES
        ('environment', 'Test'), ('environment', 'Entwicklung'),
        ('environment', 'Qualitätssicherung'), ('environment', 'Produktion');
    