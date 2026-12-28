-- 122 (4.7.0): Standardseite je Benutzer (web/start_page.py, docs/konfiguration.md). Jeder
-- waehlt unter Konto eine Anwendung oder eine ihrer Unterseiten, zu der die Anmeldung fuehrt,
-- wenn kein Ziel verlangt war. users.start_page nennt den Pfad aus der Auswahl, leer heisst
-- Startseite wie bisher. Bestehende Konten bleiben damit unveraendert.
ALTER TABLE users ADD COLUMN start_page TEXT NOT NULL DEFAULT '';
