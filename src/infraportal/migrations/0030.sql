-- 30 (2.7.0): Eine Ablaufbenachrichtigung ist erst nach dem Versand fest. Bis dahin ist
-- sie reserviert (pending = 1). Eine alte Reservierung (Absturz mitten im Versand) wird
-- übernommen statt die Stufe für immer als gesendet zu führen.

    ALTER TABLE notification_log ADD COLUMN pending INTEGER NOT NULL DEFAULT 0;
    