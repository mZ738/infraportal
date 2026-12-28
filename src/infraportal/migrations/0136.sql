-- 136: Dokumentation, Texterkennung fuer gescannte PDF (docs/scan.py). doc_scans: je PDF, was
-- der stuendliche Lauf an seinen Seiten gefunden hat: wie viele Seiten, wie viele davon
-- gescannt sind (ein Bild statt Text), auf wie vielen Text erkannt wurde und welche Seiten
-- warum ohne Text blieben (note, vom Portal formuliert, nie Text aus dem Dokument). digest ist
-- der Stand der Datei, version der Stand des Lesers (scan.SCAN_VERSION): Aendert sich eins von
-- beiden, liest der Lauf das PDF neu; sonst nie wieder. Der erkannte Text selbst steht wie
-- jeder Dokumenttext in doc_texts (source 'pdf-ocr').
-- Die Tabelle haengt per Fremdschluessel an docs; die Einschraenkung nach Sachgebiet
-- (teamscope.py) gilt damit ohne weiteres Zutun.
-- Nach dem Update ist die Tabelle leer: Der stuendliche Lauf sieht alle PDF einmal durch, wenn
-- die Texterkennung eingerichtet ist. Bestehende Daten aendern sich nicht. Mit IF NOT EXISTS,
-- weil Tests aelterer Migrationen sie auf einer fertigen Datenbank erneut abspielen.
CREATE TABLE IF NOT EXISTS doc_scans (
    doc_id     INTEGER PRIMARY KEY REFERENCES docs(id) ON DELETE CASCADE,
    digest     TEXT    NOT NULL,
    version    INTEGER NOT NULL,
    pages      INTEGER NOT NULL DEFAULT 0,
    scanned    INTEGER NOT NULL DEFAULT 0,
    recognized INTEGER NOT NULL DEFAULT 0,
    note       TEXT    NOT NULL DEFAULT '',
    checked_at TEXT    NOT NULL
);
