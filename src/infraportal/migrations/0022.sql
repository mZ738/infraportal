-- 22 (1.37.0): Hardware, Patchstand, Datenträger und Dienste je System. system_disks und
-- system_services ersetzt jede Meldung wie die Software; system_disk_samples hält die Belegung
-- je Meldung für den Verlauf und fällt mit dem Verlauf der Änderungen weg (history_days).

    ALTER TABLE systems ADD COLUMN cpu_name TEXT NOT NULL DEFAULT '';
    ALTER TABLE systems ADD COLUMN cpu_cores INTEGER;
    ALTER TABLE systems ADD COLUMN cpu_logical INTEGER;
    ALTER TABLE systems ADD COLUMN memory_bytes INTEGER;
    ALTER TABLE systems ADD COLUMN os_display_version TEXT NOT NULL DEFAULT '';
    ALTER TABLE systems ADD COLUMN os_revision TEXT NOT NULL DEFAULT '';
    ALTER TABLE systems ADD COLUMN reboot_pending INTEGER CHECK (reboot_pending IN (0, 1));
    CREATE TABLE system_disks (
        id          INTEGER PRIMARY KEY,
        system_id   INTEGER NOT NULL REFERENCES systems(id) ON DELETE CASCADE,
        position    INTEGER NOT NULL,
        name        TEXT    NOT NULL,
        label       TEXT    NOT NULL DEFAULT '',
        filesystem  TEXT    NOT NULL DEFAULT '',
        size_bytes  INTEGER NOT NULL CHECK (size_bytes >= 0),
        free_bytes  INTEGER NOT NULL CHECK (free_bytes >= 0)
    );
    CREATE INDEX idx_system_disks_system ON system_disks(system_id);
    CREATE TABLE system_disk_samples (
        id          INTEGER PRIMARY KEY,
        system_id   INTEGER NOT NULL REFERENCES systems(id) ON DELETE CASCADE,
        name        TEXT    NOT NULL,
        sampled_at  TEXT    NOT NULL,
        size_bytes  INTEGER NOT NULL,
        free_bytes  INTEGER NOT NULL
    );
    CREATE INDEX idx_system_disk_samples ON system_disk_samples(system_id, name, sampled_at);
    CREATE TABLE system_services (
        id           INTEGER PRIMARY KEY,
        system_id    INTEGER NOT NULL REFERENCES systems(id) ON DELETE CASCADE,
        name         TEXT    NOT NULL,
        display_name TEXT    NOT NULL DEFAULT '',
        status       TEXT    NOT NULL DEFAULT '',
        start_type   TEXT    NOT NULL DEFAULT '',
        account      TEXT    NOT NULL DEFAULT ''
    );
    CREATE INDEX idx_system_services_system ON system_services(system_id);
    