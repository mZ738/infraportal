-- 87 (3.60.0): Voraussetzungen für den automatischen Start eines Dienstes (systems/autostart.py).
-- service_requirements: Der Dienst name auf system_id wird erst automatisch gestartet, wenn der
-- Dienst req_name auf req_system_id läuft (derselbe oder ein anderer Server). Ohne Zeile gibt es
-- keine Voraussetzung. Das ist die Vorgabe für alle bestehenden Einstellungen. Kein
-- Fremdschlüssel auf system_services: Die Tabelle wird bei jeder Abfrage neu geschrieben.
-- service_autostart.require_any: 0 = alle Voraussetzungen müssen laufen (Vorgabe, auch für die
-- bestehenden Zeilen), 1 = eine genügt.

    ALTER TABLE service_autostart ADD COLUMN require_any INTEGER NOT NULL DEFAULT 0;

    CREATE TABLE service_requirements (
        system_id     INTEGER NOT NULL REFERENCES systems(id) ON DELETE CASCADE,
        name          TEXT    NOT NULL,
        req_system_id INTEGER NOT NULL REFERENCES systems(id) ON DELETE CASCADE,
        req_name      TEXT    NOT NULL,
        PRIMARY KEY (system_id, name, req_system_id, req_name)
    );

    CREATE INDEX service_requirements_target ON service_requirements (req_system_id);
