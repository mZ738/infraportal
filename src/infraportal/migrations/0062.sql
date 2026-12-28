-- 62 (3.44.0): Persönliche Benachrichtigungen. Eigene
-- Ziele je Benutzer (Secrets verschlüsselt wie bei monitor_receivers) und Abonnements, entweder
-- eines Benutzers an eines seiner Ziele oder an ein Ziel der Verwaltung (user_id leer).
-- objects: JSON-Liste ["lizenz:12", "pool:3", ...]; tenants: "A, B" wie überall.

    CREATE TABLE user_receivers (
        id         INTEGER PRIMARY KEY,
        user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        name       TEXT    NOT NULL COLLATE NOCASE,
        kind       TEXT    NOT NULL CHECK (kind IN ('email', 'teams', 'webhook')),
        address    TEXT    NOT NULL DEFAULT '',
        secret     TEXT    NOT NULL DEFAULT '',
        token      TEXT    NOT NULL DEFAULT '',
        is_default INTEGER NOT NULL DEFAULT 0 CHECK (is_default IN (0, 1)),
        enabled    INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
        created_at TEXT    NOT NULL,
        updated_at TEXT    NOT NULL,
        UNIQUE (user_id, name)
    );
    CREATE TABLE user_subscriptions (
        id                  INTEGER PRIMARY KEY,
        user_id             INTEGER REFERENCES users(id) ON DELETE CASCADE,
        user_receiver_id    INTEGER REFERENCES user_receivers(id) ON DELETE CASCADE,
        monitor_receiver_id INTEGER REFERENCES monitor_receivers(id) ON DELETE CASCADE,
        area                TEXT    NOT NULL,
        mode                TEXT    NOT NULL DEFAULT 'sofort'
                            CHECK (mode IN ('sofort', 'woechentlich')),
        min_severity        TEXT    NOT NULL DEFAULT 'warning'
                            CHECK (min_severity IN ('warning', 'critical')),
        objects             TEXT    NOT NULL DEFAULT '[]',
        tenants             TEXT    NOT NULL DEFAULT '',
        team                TEXT    NOT NULL DEFAULT '',
        enabled             INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
        created_by          TEXT    NOT NULL DEFAULT '',
        created_at          TEXT    NOT NULL,
        updated_at          TEXT    NOT NULL,
        CHECK ((user_receiver_id IS NULL) <> (monitor_receiver_id IS NULL)),
        CHECK ((user_id IS NULL) = (user_receiver_id IS NULL))
    );
    CREATE INDEX idx_user_subscriptions_user ON user_subscriptions(user_id);
    CREATE INDEX idx_user_subscriptions_receiver ON user_subscriptions(monitor_receiver_id);
    