-- 38 (3.2.0): Zeitpunkt des letzten kurzen Laufs (Zustand) je System.

    ALTER TABLE systems ADD COLUMN state_checked_at TEXT;
    