-- 144 (6.4.0): Berichte, Bestandszahlen je Tag (reports/stock.py). team leer: alle Eintraege
-- zusammen, eigens gezaehlt und nicht aus den Teams summiert. Sonst die Zahlen eines Teams, so wie
-- jemand sie sieht, der nur dieses Team sehen darf. Die Tabelle beginnt leer: Fuer fruehere Tage
-- gibt es keinen Stand, und der Bericht sagt das. Mit IF NOT EXISTS, weil Tests aelterer
-- Migrationen sie auf einer fertigen Datenbank erneut abspielen.
CREATE TABLE IF NOT EXISTS report_daily (
    day   TEXT    NOT NULL,
    team  TEXT    NOT NULL DEFAULT '' COLLATE NOCASE,
    name  TEXT    NOT NULL,
    value INTEGER NOT NULL,
    PRIMARY KEY (day, team, name)
) WITHOUT ROWID;
