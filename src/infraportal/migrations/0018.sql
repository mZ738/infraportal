-- 18 (1.32.0): Die Überwachung meldet einen Zertifikatswechsel. notified_state hält je Ziel,
-- was zuletzt gemeldet wurde ("" = nichts offen), damit jeder Wechsel genau einmal kommt.

    ALTER TABLE monitor_targets ADD COLUMN notified_state TEXT NOT NULL DEFAULT '';
    