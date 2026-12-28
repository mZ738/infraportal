-- 91 (3.63.0): „Als geklärt markieren“ für Automic und den AD-Gruppen-Wächter. Je Objekt
-- (automic_cleared, name wie in automic_runs) und je Gruppe (adwatch_cleared) steht, bis zu
-- welchem Zeitpunkt ein Fehllauf bzw. eine Änderung geklärt ist. Bis dahin meldet das Monitoring
-- nichts mehr, ein späterer Fehllauf oder eine spätere Änderung wieder. Ohne Zeile gilt nichts
-- als geklärt. Kein Fremdschlüssel auf automic_runs, weil die Läufe nach ihrer Frist gelöscht
-- werden und das Objekt bleibt.

    CREATE TABLE automic_cleared (
        name          TEXT PRIMARY KEY,
        cleared_until TEXT NOT NULL,
        reason        TEXT NOT NULL DEFAULT '',
        set_at        TEXT NOT NULL,
        set_by        TEXT NOT NULL
    );

    CREATE TABLE adwatch_cleared (
        group_id      INTEGER PRIMARY KEY REFERENCES adwatch_groups(id) ON DELETE CASCADE,
        cleared_until TEXT NOT NULL,
        reason        TEXT NOT NULL DEFAULT '',
        set_at        TEXT NOT NULL,
        set_by        TEXT NOT NULL
    );
