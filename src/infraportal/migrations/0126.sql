-- 126: Aufgaben, eigene Einstellungen je Benutzer (tasks/options.py). mine_content nennt, was
-- Meine Aufgaben zeigt: aufgaben (Vorgabe), tickets (die eigenen aus Azure DevOps) oder beides.
-- Wer den Haken aus 125 gesetzt hatte (own_tickets = 1), sieht beides, wie bisher untereinander.
-- Der Haken selbst entfaellt: Die Wahl sagt dasselbe, zwei Spalten dafuer koennten sich
-- widersprechen.
ALTER TABLE task_user_options ADD COLUMN mine_content TEXT NOT NULL DEFAULT 'aufgaben'
    CHECK (mine_content IN ('aufgaben', 'tickets', 'beides'));
UPDATE task_user_options SET mine_content = 'beides' WHERE own_tickets = 1;
ALTER TABLE task_user_options DROP COLUMN own_tickets;
