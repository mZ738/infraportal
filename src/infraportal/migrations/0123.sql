-- 123 (4.7.1): Client-Netze gehoeren keinem Sachgebiet. Ein Eintrag,
-- den 3.37.0 aus einem Server umgestellt hat, konnte sein altes Sachgebiet behalten. Es zaehlte
-- beim Lesen nicht, liess den Eintrag aber auf der Ebene der Datenbank fuer Benutzer schreibbar,
-- die auf dieses Sachgebiet eingeschraenkt sind. Das Portal selbst setzt bei einem Client-Netz
-- kein Sachgebiet (firewall/repositories/servers.py, firewall/bulk.py).
UPDATE servers SET team = '' WHERE kind = 'client_net' AND team <> '';
