-- 48 (3.22.0): „Zertifikatswechsel melden“ kennt nur noch aus und ein. Die Wahl zwischen
-- E-Mail und Webhook wirkt seit 3.0.0 nicht mehr (der Alertmanager meldet an die Ziele des
-- Monitorings); jeder der alten Werte hieß schon „ein“.

    UPDATE app_settings SET value = 'on'
     WHERE key = 'MONITOR_NOTIFY' AND lower(value) IN ('email', 'webhook', 'all');
    