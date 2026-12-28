-- 116 (4.3.0): Ablauf des eigenen Zugriffstokens für Azure DevOps und die Erinnerung daran
-- (devopsreminder.py). expires_on: letzter Tag (JJJJ-MM-TT), leer = nicht angegeben.
-- reminded: zuletzt verschickte Stufe (Tage vor dem Ablauf); ein neues Datum setzt sie zurück.
ALTER TABLE user_devops_tokens ADD COLUMN expires_on TEXT;
ALTER TABLE user_devops_tokens ADD COLUMN reminded INTEGER;
