-- 142 (6.2.0): Automic, geloeschte Jobs (automic/jobs.py). Der Abruf liest die Laeufe der letzten
-- 24 Stunden jedes Mal neu; ohne diese Zeile kaeme ein geloeschter Job sofort zurueck. Laeufe,
-- die bis deleted_until aktiviert wurden, uebergeht der Abruf, spaetere legen den Job wieder an.
-- last_activation ist die juengste Aktivierung eines uebergangenen Laufs: Sie zaehlt weiter fuer
-- die Stille im Mandanten. Nach der Aufbewahrung der Laeufe faellt die Zeile weg.
-- Die Tabelle beginnt leer, bestehende Daten aendern sich nicht. Mit IF NOT EXISTS, weil Tests
-- aelterer Migrationen sie auf einer fertigen Datenbank erneut abspielen.
CREATE TABLE IF NOT EXISTS automic_deleted (
    name            TEXT PRIMARY KEY,
    deleted_until   TEXT NOT NULL,
    last_activation TEXT NOT NULL
);
