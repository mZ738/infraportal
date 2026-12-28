-- 64 (3.45.0): Installationsfenster. not_before = frühester Start in UTC (leer = sofort);
-- schedule = window (im nächsten Fenster des Servers), at (zum genannten Zeitpunkt) oder now
-- (sofort, nur Admins). Bisherige Aufträge liefen sofort.

    ALTER TABLE software_jobs ADD COLUMN not_before TEXT;
    ALTER TABLE software_jobs ADD COLUMN schedule TEXT NOT NULL DEFAULT 'now';
    