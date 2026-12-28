-- 102 (3.68.0): Wie wird ein Zertifikat erneuert? ACME und ADCS (Autoenrollment) erneuern
-- selbst; steht ein solches Zertifikat 14 Tage vor Ablauf noch im Inventar, meldet das
-- Monitoring „Erneuerung ausgeblieben“. Leer = nicht angegeben.
ALTER TABLE certificates ADD COLUMN renewal TEXT NOT NULL DEFAULT ''
    CHECK (renewal IN ('', 'ACME', 'ADCS', 'manuell'));
