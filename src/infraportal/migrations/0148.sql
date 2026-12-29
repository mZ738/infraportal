-- 148: Aufgaben, weitere Takte und Erwähnungen.
-- Die Takte vierteljaehrlich, halbjaehrlich, wochentag:<n>:<Tag> und patchday:<Tage> lässt die
-- Bedingung an tasks.recurrence und task_templates.recurrence bisher nicht zu. SQLite ändert ein
-- CHECK nicht nachträglich, deshalb baut db._add_recurrence_rules beide Tabellen wie in
-- Migration 111 neu auf (ohne Fremdschlüssel, db._WITHOUT_FOREIGN_KEYS). Alle Zeilen, Indizes
-- und Nummern bleiben, ein zweiter Lauf ändert nichts.
-- task_comment_mentions: wer in einem Kommentar mit @ erwähnt ist und wo das im Text steht
-- (Anfang und Länge in Zeichen). Der Text bleibt, wie er geschrieben wurde. Die Zeilen folgen
-- ihrem Kommentar (teamscope.py) und gehen mit ihm oder mit dem Benutzer.
CREATE TABLE IF NOT EXISTS task_comment_mentions (
    comment_id INTEGER NOT NULL REFERENCES task_comments(id) ON DELETE CASCADE,
    start      INTEGER NOT NULL CHECK (start >= 0),
    length     INTEGER NOT NULL CHECK (length > 1),
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    PRIMARY KEY (comment_id, start)
);
CREATE INDEX IF NOT EXISTS idx_task_comment_mentions_user ON task_comment_mentions(user_id);
