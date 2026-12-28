-- 127: Aufgaben, Tagesuebersicht (tasks/notify.py). tickets = 1 heisst: Die Uebersicht nennt
-- auch die eigenen Tickets der Person aus Azure DevOps (ueberfaellig, heute faellig,
-- liegengeblieben). Ein eigener Schalter unter Mein Konto, Benachrichtigungen, unabhaengig von
-- der Wahl auf Meine Aufgaben (126). Vorgabe aus: Bestehende Zeilen aendern sich nicht.
ALTER TABLE task_notify_prefs ADD COLUMN tickets INTEGER NOT NULL DEFAULT 0
    CHECK (tickets IN (0, 1));
