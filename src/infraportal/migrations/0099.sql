-- 99 (3.66.0): Verantwortliche am Server. Je System eine verantwortliche Person und eine
-- Vertretung (Benutzer des Portals) und ein freier Text, etwa für eine Gruppe oder einen
-- Dienstleister. Die beiden Personen bekommen die Alarme des Servers an ihr Standardziel; wie
-- viel, legt jede Person selbst fest (owner_alert_levels, ohne Zeile: kritisch und Warnung).
CREATE TABLE system_owners (
    system_id       INTEGER PRIMARY KEY REFERENCES systems(id) ON DELETE CASCADE,
    owner_user_id   INTEGER REFERENCES users(id) ON DELETE SET NULL,
    deputy_user_id  INTEGER REFERENCES users(id) ON DELETE SET NULL,
    note            TEXT    NOT NULL DEFAULT '',
    updated_by      TEXT    NOT NULL,
    updated_at      TEXT    NOT NULL,
    CHECK (owner_user_id IS NULL OR deputy_user_id IS NULL OR owner_user_id <> deputy_user_id)
);
CREATE INDEX idx_system_owners_owner ON system_owners(owner_user_id);
CREATE INDEX idx_system_owners_deputy ON system_owners(deputy_user_id);
CREATE TABLE owner_alert_levels (
    user_id  INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    level    TEXT    NOT NULL CHECK (level IN ('warning', 'critical', 'off'))
);
