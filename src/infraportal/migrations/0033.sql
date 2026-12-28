-- 33 (2.15.0): Weitere Prüfungen. Je Dienst, ob er über einen Auslöser startet (dann ist
-- „gestoppt“ normal); je Zertifikat der SHA-1-Fingerabdruck, über den IIS es bindet. Geplante
-- Aufgaben, unerwartete Neustarts und IIS-Bindungen ersetzt jede Meldung wie die Dienste.
-- *_reported = 1: Die Meldung enthielt den Teil; 0 heißt „nicht gemeldet“ (älteres Skript oder
-- fehlende Rechte), nicht „keine“. defender_state: '' nicht gemeldet, present, absent.
-- missing: was das Skript nicht lesen konnte, wie in der Meldung.

    ALTER TABLE system_services ADD COLUMN trigger_start INTEGER NOT NULL DEFAULT 0
        CHECK (trigger_start IN (0, 1));
    ALTER TABLE system_certificates ADD COLUMN thumbprint TEXT NOT NULL DEFAULT '';
    ALTER TABLE systems ADD COLUMN tasks_reported INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE systems ADD COLUMN events_reported INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE systems ADD COLUMN iis_reported INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE systems ADD COLUMN defender_state TEXT NOT NULL DEFAULT '';
    ALTER TABLE systems ADD COLUMN defender_mode TEXT NOT NULL DEFAULT '';
    ALTER TABLE systems ADD COLUMN defender_realtime INTEGER CHECK (defender_realtime IN (0, 1));
    ALTER TABLE systems ADD COLUMN defender_signature_at TEXT;
    ALTER TABLE systems ADD COLUMN defender_source TEXT NOT NULL DEFAULT '';
    ALTER TABLE systems ADD COLUMN missing TEXT NOT NULL DEFAULT '';
    CREATE TABLE system_tasks (
        id           INTEGER PRIMARY KEY,
        system_id    INTEGER NOT NULL REFERENCES systems(id) ON DELETE CASCADE,
        path         TEXT    NOT NULL,
        enabled      INTEGER NOT NULL CHECK (enabled IN (0, 1)),
        state        TEXT    NOT NULL DEFAULT '',
        last_run     TEXT,
        last_result  INTEGER,
        next_run     TEXT,
        missed_runs  INTEGER NOT NULL DEFAULT 0,
        account      TEXT    NOT NULL DEFAULT ''
    );
    CREATE INDEX idx_system_tasks_system ON system_tasks(system_id);
    CREATE TABLE system_events (
        id           INTEGER PRIMARY KEY,
        system_id    INTEGER NOT NULL REFERENCES systems(id) ON DELETE CASCADE,
        occurred_at  TEXT    NOT NULL,
        event_id     INTEGER NOT NULL,
        source       TEXT    NOT NULL DEFAULT ''
    );
    CREATE INDEX idx_system_events_system ON system_events(system_id, occurred_at);
    CREATE TABLE system_iis_bindings (
        id          INTEGER PRIMARY KEY,
        system_id   INTEGER NOT NULL REFERENCES systems(id) ON DELETE CASCADE,
        position    INTEGER NOT NULL,
        site        TEXT    NOT NULL,
        site_state  TEXT    NOT NULL DEFAULT '',
        protocol    TEXT    NOT NULL DEFAULT '',
        binding     TEXT    NOT NULL DEFAULT '',
        host        TEXT    NOT NULL DEFAULT '',
        thumbprint  TEXT    NOT NULL DEFAULT '',
        store       TEXT    NOT NULL DEFAULT ''
    );
    CREATE INDEX idx_system_iis_bindings_system ON system_iis_bindings(system_id);
    CREATE INDEX idx_system_iis_bindings_thumbprint ON system_iis_bindings(thumbprint);
    