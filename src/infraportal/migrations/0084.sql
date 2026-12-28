-- 84 (3.59.0): Updates aus dem Client des Configuration Manager (SCCM) je Server und die
-- Patch-Suche über alle Server (systems/updates.py, systems/patchsearch.py). Jede vollständige
-- Meldung ersetzt die Listen wie bei den IIS-Bindungen.
-- system_updates: bereitgestellte Updates, die noch fehlen (Klasse CCM_SoftwareUpdate); state ist
-- ihr EvaluationState, error_code ihr ErrorCode.
-- system_patches: je Server die Patches aus zwei Quellen. source 'sccm' ist die Bewertung des
-- letzten Scans des Clients (Klasse CCM_UpdateStatus), installed 1 = installiert, 0 = fehlt;
-- source 'hotfix' ist die Liste von Windows (Get-HotFix), dort immer installed 1. article ist die
-- Nummer des KB-Artikels ohne „KB“.
-- *_reported = 1: Die Meldung enthielt den Teil; 0 heißt „nicht gemeldet“ (kein Client, älteres
-- Skript oder fehlende Rechte), nicht „keine“.

    ALTER TABLE systems ADD COLUMN updates_reported INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE systems ADD COLUMN patches_reported INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE systems ADD COLUMN hotfixes_reported INTEGER NOT NULL DEFAULT 0;
    CREATE TABLE system_updates (
        id               INTEGER PRIMARY KEY,
        system_id        INTEGER NOT NULL REFERENCES systems(id) ON DELETE CASCADE,
        position         INTEGER NOT NULL,
        update_id        TEXT    NOT NULL DEFAULT '',
        article          TEXT    NOT NULL DEFAULT '',
        name             TEXT    NOT NULL,
        state            INTEGER,
        deadline         TEXT,
        available_at     TEXT,
        restart_deadline TEXT,
        error_code       INTEGER,
        percent          INTEGER,
        url              TEXT    NOT NULL DEFAULT ''
    );
    CREATE INDEX idx_system_updates_system ON system_updates(system_id);
    CREATE INDEX idx_system_updates_article ON system_updates(article);
    CREATE TABLE system_patches (
        id           INTEGER PRIMARY KEY,
        system_id    INTEGER NOT NULL REFERENCES systems(id) ON DELETE CASCADE,
        source       TEXT    NOT NULL CHECK (source IN ('sccm', 'hotfix')),
        article      TEXT    NOT NULL DEFAULT '',
        title        TEXT    NOT NULL DEFAULT '',
        installed    INTEGER NOT NULL CHECK (installed IN (0, 1)),
        installed_on TEXT    NOT NULL DEFAULT '',
        scanned_at   TEXT
    );
    CREATE INDEX idx_system_patches_system ON system_patches(system_id);
    CREATE INDEX idx_system_patches_article ON system_patches(article);
