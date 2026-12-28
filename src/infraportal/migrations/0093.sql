-- 93 (3.64.0): Bedingungen der HTTP(S)-Prüfung. status_codes: erwartete Statuscodes als
-- „200,401“ oder „2xx,301“; leer heißt 2xx wie bisher. absent: Text, der nicht in der Antwort
-- stehen darf. no_redirects: 1 = Weiterleitungen nicht folgen (dann lässt sich 301/302
-- erwarten). skip_tls: 1 = Zertifikat nicht prüfen (interne Seiten mit eigenem Zertifikat).
-- Die Vorgaben ergeben genau die Prüfung von vorher; bestehende Zeilen ändern sich nicht.

    ALTER TABLE system_checks ADD COLUMN status_codes TEXT NOT NULL DEFAULT '';
    ALTER TABLE system_checks ADD COLUMN absent TEXT NOT NULL DEFAULT '';
    ALTER TABLE system_checks ADD COLUMN no_redirects INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE system_checks ADD COLUMN skip_tls INTEGER NOT NULL DEFAULT 0;
