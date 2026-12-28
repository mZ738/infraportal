# Einstellungen für install.ps1 (Aufruf: .\install.ps1 -ConfigFile .\install.config.psd1).
# Direkt übergebene Parameter haben Vorrang vor dieser Datei.
@{
    # Eigene Website des Portals, z. B. https://apps.example.com
    HostName              = 'apps.example.com'
    # Fingerabdruck des Serverzertifikats (Lokaler Computer > Eigene Zertifikate) für HTTPS.
    CertificateThumbprint = ''

    # Ohne Apps laufen alle Anwendungen. Nur wer einschränken will, nennt sie hier, z. B.:
    # Apps                = @('firewall')

    # --- Optional ---------------------------------------------------------------------------
    Port             = 8090                # interner Port des Portals (nur 127.0.0.1)
    # InstallDirectory = 'C:\Program Files\infraportal'
    # DataRoot         = 'C:\ProgramData\infraportal'
    # SiteName         = 'infraportal'     # Name der Website bzw. des Anwendungspools
    # TLS 1.0 und TLS 1.1 für eingehende Verbindungen abschalten. Gilt für den ganzen Server
    # und wirkt nach einem Neustart; vorher prüfen, ob ein anderer Dienst sie braucht.
    # DisableLegacyTls = $true
    # Cipher-Suites mit SHA-1 abschalten (seit 3.72.0), also alle, deren Name auf _SHA endet.
    # Gilt für den ganzen Server, für ein- und ausgehende Verbindungen, und wirkt sicher erst
    # nach einem Neustart; vorher prüfen, ob ein anderer Dienst sie braucht. Den Stand vorher
    # und die Befehle für den Rückbau schreibt install.ps1 in den Protokollordner.
    # DisableSha1CipherSuites = $true
    # Neue Website ohne Zertifikat, nur über HTTP. Nur für einen Test: Anmeldung und Sitzung
    # gehen dann unverschlüsselt. Ohne diese Angabe bricht install.ps1 ohne Zertifikat ab.
    # AllowHttp        = $true
    # Prometheus über HTTPS für Grafana, mit dem Zertifikat des Portals auf einem eigenen Port.
    # Nur lesende Abfragen; Benutzer "token", Passwort das Lese-Token des Portals. Legt eine
    # Firewall-Regel für den Port an. Seit 3.4.1 ohne Angabe Port 9443; 0 schaltet es ab und
    # entfernt Website und Regel.
    # PrometheusPort   = 9443
    # Grafana aus dem Paket (seit 3.38.0), Anmeldung über das Portal. Ohne Angabe seit 3.39.0 als
    # Unterseite https://<HostName>/grafana/ des Portals (bis 3.38 Port 3443). Mit einem Port eine
    # eigene Website auf diesem Port mit dem Zertifikat des Portals und einer Firewall-Regel; 0
    # schaltet Grafana ab und entfernt Aufgabe, Website und Regel.
    # GrafanaPort      = 3443
    # Konto der Aufgaben (seit 3.45.0): ein gMSA statt "LOKALER DIENST". Der Server muss das
    # Kennwort abrufen dürfen (PrincipalsAllowedToRetrieveManagedPassword). "LocalService" führt
    # zurück; ohne Angabe behält ein Update das bisherige Konto.
    # ServiceAccount   = 'FIRMA\svc-portal$'
    # Texterkennung der Dokumentation: Ohne Angabe installiert install.ps1 die mitgelieferte
    # Bibliothek (tesserocr mit Tesseract und deutschen Sprachdaten, Ordner texterkennung).
    # Mit $true wird sie nicht installiert, und eine vorhandene wird samt DLLs und Sprachdaten
    # entfernt. Der alte Name SkipTesseract wird weiter angenommen.
    # SkipOcr          = $true
}
