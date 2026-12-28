-- 53 (3.30.0): Die Berichte sind eine eigene Anwendung mit eigenem Recht. Bis dahin sah sie
-- jeder Angemeldete; damit niemand sie durch das Update verliert, bekommt jeder Benutzer mit
-- mindestens einer Anwendung dort „Nur-Lesen“, mit Eintrag im Änderungsprotokoll. Der Bericht
-- zeigt weiterhin nur Anwendungen, die der Benutzer öffnen darf.

    INSERT INTO audit_log (at, actor, ip, action, target, outcome)
        SELECT strftime('%Y-%m-%dT%H:%M:%SZ', 'now'), 'System', '',
            'Rolle in Anwendung ändern',
            u.username || ': Berichte Nur-Lesen (Update auf 3.30.0, die Berichte sind jetzt'
                || ' eine eigene Anwendung)',
            'ok'
        FROM users u
        WHERE u.role <> 'admin'
          AND EXISTS (SELECT 1 FROM user_app_roles r WHERE r.user_id = u.id)
          AND NOT EXISTS (SELECT 1 FROM user_app_roles s WHERE s.user_id = u.id
                          AND s.app = 'reports')
        ORDER BY u.id;
    INSERT OR IGNORE INTO user_app_roles (user_id, app, role)
        SELECT DISTINCT r.user_id, 'reports', 'viewer' FROM user_app_roles r
        JOIN users u ON u.id = r.user_id
        WHERE u.role <> 'admin';
    