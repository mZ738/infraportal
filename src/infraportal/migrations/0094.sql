-- 94 (3.65.0): Aufgaben nach dem Löschen eines Eintrags (followups.py). docs.gone_task_at: wann
-- der Lauf der Dokumentation die Aufgaben „Dokument … fehlt: Verweise prüfen“ angelegt hat, weil
-- die Datei seit sieben Tagen fehlt. Taucht die Datei wieder auf, wird der Wert geleert.
-- Dokumente, die schon vor dem Update fehlen, gelten als erledigt: Sonst entstünden beim ersten
-- Lauf Aufgaben für längst bekannte Lücken (die Pflegeliste zeigt sie weiter).

    ALTER TABLE docs ADD COLUMN gone_task_at TEXT;
    UPDATE docs SET gone_task_at = missing_since WHERE missing_since IS NOT NULL;
