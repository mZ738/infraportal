-- 28 (2.5.0): Server anlegen und bearbeiten liegt in Server / Systeme. Wer im
-- Firewall-Management oder im Zertifikatsinventar „Benutzer“ ist, wird es dort auch
-- mit Eintrag im Änderungsprotokoll.

    INSERT INTO audit_log (at, actor, ip, action, target, outcome)
        SELECT strftime('%Y-%m-%dT%H:%M:%SZ', 'now'), 'System', '',
            'Rolle in Anwendung ändern',
            u.username || ': Server / Systeme Benutzer (Update auf 2.5.0, weil Benutzer im'
                || ' Firewall-Management oder Zertifikatsinventar)',
            'ok'
        FROM users u
        WHERE u.role <> 'admin'
          AND EXISTS (SELECT 1 FROM user_app_roles r WHERE r.user_id = u.id
                      AND r.app IN ('firewall', 'certmanager') AND r.role = 'user')
          AND NOT EXISTS (SELECT 1 FROM user_app_roles s WHERE s.user_id = u.id
                          AND s.app = 'systems' AND s.role = 'user')
        ORDER BY u.id;
    INSERT OR REPLACE INTO user_app_roles (user_id, app, role)
        SELECT DISTINCT r.user_id, 'systems', 'user' FROM user_app_roles r
        JOIN users u ON u.id = r.user_id
        WHERE u.role <> 'admin' AND r.app IN ('firewall', 'certmanager') AND r.role = 'user';
    