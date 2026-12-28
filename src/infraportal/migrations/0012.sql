-- 12 (1.18.0): Passwortänderung verlangen, Konten sperren, letzte Anmeldung, Sitzungen mit
-- Herkunft für die Übersicht.

    ALTER TABLE users ADD COLUMN must_change_password INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE users ADD COLUMN last_login_at TEXT;
    ALTER TABLE users ADD COLUMN disabled_at TEXT;
    ALTER TABLE users ADD COLUMN disabled_reason TEXT NOT NULL DEFAULT '';
    ALTER TABLE users ADD COLUMN reactivated_at TEXT;
    ALTER TABLE sessions ADD COLUMN ip TEXT NOT NULL DEFAULT '';
    ALTER TABLE sessions ADD COLUMN user_agent TEXT NOT NULL DEFAULT '';
    ALTER TABLE sessions ADD COLUMN ad_checked_at TEXT;
    ALTER TABLE users ADD COLUMN ad_sid TEXT;
    ALTER TABLE users ADD COLUMN ad_domain TEXT NOT NULL DEFAULT '';
    CREATE UNIQUE INDEX idx_users_ad_sid ON users(ad_sid) WHERE ad_sid IS NOT NULL;
    UPDATE users SET reactivated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now');
    