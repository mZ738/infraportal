-- 21 (1.36.0): Das Portal fragt Systeme selbst ab. Je System das Ergebnis der letzten Abfrage
-- (inv_result ok/failed), Grund und gekürzte Meldung, Zeitpunkte und die automatische Pause
-- nach anhaltendem Fehler (wie monitor_targets.failing_since/paused_at).

    ALTER TABLE systems ADD COLUMN inv_result TEXT NOT NULL DEFAULT ''
        CHECK (inv_result IN ('', 'ok', 'failed'));
    ALTER TABLE systems ADD COLUMN inv_reason TEXT NOT NULL DEFAULT '';
    ALTER TABLE systems ADD COLUMN inv_error TEXT NOT NULL DEFAULT '';
    ALTER TABLE systems ADD COLUMN inv_last_check_at TEXT;
    ALTER TABLE systems ADD COLUMN inv_last_success_at TEXT;
    ALTER TABLE systems ADD COLUMN inv_failing_since TEXT;
    ALTER TABLE systems ADD COLUMN inv_paused_at TEXT;
    