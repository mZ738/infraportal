-- 90 (3.63.0): Befunde als geklärt markieren. check_cleared: je Server, bis zu welchem Zeitpunkt
-- ein Befund aus einem Ereignis als geklärt gilt. kind = 'restart' (name leer; cleared_until
-- ist der Zeitpunkt des jüngsten unerwarteten Neustarts beim Markieren) oder 'task' (name =
-- Pfad der Aufgabe; cleared_until ist ihre letzte Ausführung beim Markieren). Ereignisse bis
-- cleared_until zählen in den Prüfungen nicht mehr, spätere wieder. Ohne Zeile gilt nichts als
-- geklärt. Das ist die Vorgabe für alles Bestehende. Kein Fremdschlüssel auf system_tasks und
-- system_events: Beide Tabellen werden bei jeder Abfrage neu geschrieben.
-- Dazu alert_begin: der früheste Beginn eines Alarms, den das Portal gesehen hat, je Fingerabdruck
-- des Alertmanagers. Prometheus und Alertmanager lassen einen Alarm nach einem Neustart neu
-- beginnen. Die Spalte „Seit“ der Alarmliste nimmt deshalb diesen Wert. last_seen frischt ein
-- Lauf je Minute auf. Nach 60 Minuten ohne den Alarm wird die Zeile gelöscht.

    CREATE TABLE check_cleared (
        system_id     INTEGER NOT NULL REFERENCES systems(id) ON DELETE CASCADE,
        kind          TEXT    NOT NULL CHECK (kind IN ('restart', 'task')),
        name          TEXT    NOT NULL DEFAULT '',
        cleared_until TEXT    NOT NULL,
        reason        TEXT    NOT NULL DEFAULT '',
        set_at        TEXT    NOT NULL,
        set_by        TEXT    NOT NULL,
        PRIMARY KEY (system_id, kind, name)
    );

    CREATE TABLE alert_begin (
        fingerprint TEXT PRIMARY KEY,
        began_at    TEXT NOT NULL,
        last_seen   TEXT NOT NULL
    );
