-- 47 (3.21.0): Einstellungen ohne Wirkung entfernen. Empfänger, Webhook und Token der
-- Benachrichtigung des Zertifikatsinventars (bis 2.17) wirken seit 3.0.0 nicht mehr, weil der
-- Alertmanager verschickt; die einmalige Übernahme als Ziele des Monitorings lief beim ersten
-- Start von 3.0.0 bis 3.20. Das Token soll nicht ungenutzt in der Datenbank liegen bleiben.

    DELETE FROM app_settings
     WHERE key IN (
         'SMTP_TO', 'WEBHOOK_URL', 'WEBHOOK_BEARER_TOKEN', 'MONITORING_RECEIVERS_IMPORTED'
     );
    