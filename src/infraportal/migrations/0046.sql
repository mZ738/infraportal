-- 46 (3.16.0): Design je Konto. Leer = dem System folgen (hell oder dunkel).

    ALTER TABLE users ADD COLUMN theme TEXT NOT NULL DEFAULT '';
    