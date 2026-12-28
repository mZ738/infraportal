-- 88 (3.62.0): Der automatische Start eines Dienstes kann seine Abhängigkeiten ignorieren
-- (systems/autostart.py). service_autostart.ignore_requirements: 0 = der Start wartet, bis die
-- Abhängigkeiten laufen (Vorgabe, auch für die bestehenden Zeilen), 1 = er wartet nicht. Die
-- Abhängigkeiten selbst (service_requirements) bleiben und stehen weiter im Baum.

    ALTER TABLE service_autostart ADD COLUMN ignore_requirements INTEGER NOT NULL DEFAULT 0;
