-- 131 (4.10.0): Darstellung je Benutzer (appearance.py). Jeder
-- waehlt unter Konto den Stil der Startseite (A Karten, B Lichtschein, D Kompakt), eine von
-- sechs Akzentfarben und ob sich etwas bewegt. Leer heisst Vorgabe (Stil A, Blau, Bewegung wie
-- das System). Bestehende Konten bekommen damit den neuen Stil A und bleiben sonst unveraendert.
ALTER TABLE users ADD COLUMN home_style TEXT NOT NULL DEFAULT '';
ALTER TABLE users ADD COLUMN accent TEXT NOT NULL DEFAULT '';
ALTER TABLE users ADD COLUMN motion TEXT NOT NULL DEFAULT '';
