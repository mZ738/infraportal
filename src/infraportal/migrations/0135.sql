-- 135: Dokumentation, Pruefung "maschinenlesbar" (docs/readability.py). doc_readability: je
-- Dokument die Befunde zum Inhalt seiner Datei, damit keine Seite Dateien liest. digest ist
-- der Stand der Datei, zu dem die Befunde gehoeren, rules der Stand der Regeln
-- (readability.RULES_VERSION): Aendert sich eins von beiden, prueft der stuendliche Lauf neu.
-- findings ist eine JSON-Liste aus Regel und Zahlen, nie Text aus dem Dokument. Befunde aus
-- den Angaben (Schlagwoerter, zustaendige Person, "geprueft bis", Verweise) stehen nicht hier:
-- Sie werden beim Anzeigen aus docs gelesen.
-- Die Tabelle haengt per Fremdschluessel an docs; die Einschraenkung nach Sachgebiet
-- (teamscope.py) gilt damit ohne weiteres Zutun.
-- Nach dem Update ist die Tabelle leer: Bestehende Dokumente gelten als "noch nicht geprueft",
-- bis der stuendliche Lauf sie gelesen hat. Bestehende Daten aendern sich nicht. Mit IF NOT
-- EXISTS, weil Tests aelterer Migrationen sie auf einer fertigen Datenbank erneut abspielen.
CREATE TABLE IF NOT EXISTS doc_readability (
    doc_id     INTEGER PRIMARY KEY REFERENCES docs(id) ON DELETE CASCADE,
    digest     TEXT    NOT NULL,
    rules      INTEGER NOT NULL,
    findings   TEXT    NOT NULL DEFAULT '[]',
    checked_at TEXT    NOT NULL
);
