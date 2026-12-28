-- 58 (3.42.0): Sperre der AD-Konten (nach zu vielen falschen Kennwörtern). Eigener kurzer
-- Prüflauf; gespeichert wird der letzte Stand je Zugang. Eigene Migration statt Änderung an 57:
-- Ein bestehender Eintrag wird nie geändert.

    ALTER TABLE credentials ADD COLUMN locked INTEGER NOT NULL DEFAULT 0 CHECK (locked IN (0, 1));
    ALTER TABLE credentials ADD COLUMN locked_since TEXT;
    ALTER TABLE credentials ADD COLUMN lock_checked_at TEXT;
    