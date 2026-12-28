-- 40 (3.7.0): je Tag und Schweregrad, wie viele Funde ein Abruf neu gebracht und wie viele er
-- nicht mehr als offen geführt hat (Tagesbalken im Grafana-Dashboard).

    CREATE TABLE vuln_changes (
        day          TEXT    NOT NULL,
        severity     INTEGER NOT NULL,
        new_count    INTEGER NOT NULL DEFAULT 0,
        closed_count INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (day, severity)
    );
    