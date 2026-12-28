-- 37 (3.1.0): Verlauf der letzten Läufe je geplanter Aufgabe als JSON [[Zeit, Ergebnis], ...];
-- NULL = nicht gemeldet (Protokoll der Aufgabenplanung aus oder nicht lesbar).

    ALTER TABLE system_tasks ADD COLUMN runs TEXT;
    