-- 32 (2.12.0): Warum eine Ordnergröße nur ein Mindestwert ist: time oder access.

    ALTER TABLE system_folders ADD COLUMN reason TEXT NOT NULL DEFAULT '';
    