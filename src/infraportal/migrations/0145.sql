-- 145 (6.4.0): Automic, Tageswerte je Objekt (automic/history.py). Die Laeufe selbst fallen nach
-- der Aufbewahrung weg, fuer Trends bleiben je Tag die Zahl der beendeten Laeufe, die gelungenen,
-- die gescheiterten und der Median der Laufzeit der gelungenen. Jeder Abruf rechnet die Tage, die
-- er beruehrt, aus den gespeicherten Laeufen neu, deshalb zaehlt kein Lauf doppelt. day ist der Tag
-- der Aktivierung in der Zeitzone des Portals. Das Team folgt aus dem Namen wie bei den Laeufen
-- (teamscope.py). Die Tabelle beginnt leer, der erste Abruf fuellt sie aus den gespeicherten
-- Laeufen. Mit IF NOT EXISTS, weil Tests aelterer Migrationen sie erneut abspielen.
CREATE TABLE IF NOT EXISTS automic_job_days (
    name           TEXT    NOT NULL,
    day            TEXT    NOT NULL,
    type           TEXT    NOT NULL DEFAULT '',
    runs           INTEGER NOT NULL,
    ok             INTEGER NOT NULL,
    failed         INTEGER NOT NULL,
    median_seconds REAL,
    PRIMARY KEY (name, day)
);
CREATE INDEX IF NOT EXISTS idx_automic_job_days_day ON automic_job_days(day);
