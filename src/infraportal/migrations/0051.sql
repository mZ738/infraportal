-- 51 (3.26.0): Reifegrad je Server, ein Zählerstand je Tag für den Verlauf. Nur Zahlen.

    CREATE TABLE maturity_daily (
        day     TEXT    PRIMARY KEY,
        servers INTEGER NOT NULL,
        rated   INTEGER NOT NULL,
        average INTEGER,
        good    INTEGER NOT NULL,
        fair    INTEGER NOT NULL,
        weak    INTEGER NOT NULL
    );
    