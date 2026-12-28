-- AD-Berechtigungen: Mandanten → Applikationen → AD-Gruppen, Aufträge, AD-Konto je Benutzer.

    CREATE TABLE ad_tenants (
        id     INTEGER PRIMARY KEY,
        name   TEXT NOT NULL UNIQUE COLLATE NOCASE,
        domain TEXT NOT NULL,
        number TEXT NOT NULL DEFAULT ''
    );
    CREATE TABLE ad_applications (
        id        INTEGER PRIMARY KEY,
        tenant_id INTEGER NOT NULL REFERENCES ad_tenants(id) ON DELETE CASCADE,
        name      TEXT NOT NULL,
        UNIQUE (tenant_id, name COLLATE NOCASE)
    );
    CREATE TABLE ad_groups (
        id             INTEGER PRIMARY KEY,
        application_id INTEGER NOT NULL REFERENCES ad_applications(id) ON DELETE CASCADE,
        name           TEXT NOT NULL,
        UNIQUE (application_id, name COLLATE NOCASE)
    );
    CREATE TABLE ad_orders (
        id            INTEGER PRIMARY KEY,
        created_at    TEXT NOT NULL,
        actor         TEXT NOT NULL,
        start_user    TEXT NOT NULL,
        tenant        TEXT NOT NULL,
        tenant_number TEXT NOT NULL,
        ad_group      TEXT NOT NULL,
        action        TEXT NOT NULL CHECK (action IN ('ADD', 'REMOVE')),
        username      TEXT NOT NULL,
        display_name  TEXT NOT NULL,
        csv_file      TEXT NOT NULL
    );
    CREATE INDEX idx_ad_orders_created ON ad_orders(created_at);
    ALTER TABLE users ADD COLUMN ad_account TEXT NOT NULL DEFAULT '';
    