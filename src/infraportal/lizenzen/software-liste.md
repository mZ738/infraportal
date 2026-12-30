# Softwareliste

<!-- Erzeugt von deploy/software_liste.py aus deploy/software-liste.json und den
     Versionsdateien. Nicht von Hand ändern: Quelle anpassen, Skript laufen lassen. -->

Alle Software, die das Portal zum Laufen braucht und die mit dem Windows-Paket oder dem
Docker-Image kommt oder von der Installation eingerichtet wird. Das Portal lädt im
Betrieb nichts nach: Was hier steht, ist im Paket oder im Image enthalten. Ausnahme:
die beiden IIS-Erweiterungen von Microsoft lädt man vor der ersten Installation selbst.

Die Versionen gelten für genau den Stand des Portals, zu dem diese Liste gehört. Lizenzen
der Python-Pakete stammen aus den Angaben der Pakete selbst.

## Laufzeit

| Software | Version | Variante | Lizenz | Zweck im Portal | Hinweise | Quelle |
|---|---|---|---|---|---|---|
| Python (Embeddable Package) | 3.15.3 | Windows | PSF-2.0 | Laufzeit des Portals unter Windows: führt das Programm und alle Python-Pakete aus. | Auslieferung: im Paket. Offizielles Paket von python.org, beim Paketbau gegen den SHA-256 aus dem Manifest von python.org geprüft. Auf dem Server muss kein Python installiert sein. | [python.org/downloads/windows](https://www.python.org/downloads/windows/) |
| Python (Image python, Variante slim) | 3.15-slim (Digest sha256:0f67aa500f18…) | Docker | PSF-2.0; Debian-Pakete je eigene Lizenz | Laufzeit des Portals im Container: führt das Programm und alle Python-Pakete aus. | Auslieferung: Basis-Image. Offizielles Image auf Debian, mit Digest festgelegt. Beim Bau kommen die Sicherheitskorrekturen von Debian dazu (apt-get upgrade); pip wird aus dem fertigen Image entfernt. | [hub.docker.com/_/python](https://hub.docker.com/_/python) |
| SQLite | 3.55.0 | beide | Public Domain | Datenbank des Portals: alle Daten aller Anwendungen, Benutzer, Einstellungen und das Änderungsprotokoll in einer Datei. | Auslieferung: im Paket / im Image. Windows: offizielle DLL von sqlite.org ersetzt die aus dem Python-Paket. Docker: aus dem offiziellen Quellcode gebaut, die SQLite von Debian wird entfernt. Prüfsumme SHA3-256 in deploy/sqlite.json. | [sqlite.org](https://www.sqlite.org/) |
| tesserocr | 2.13.0 | beide | MIT | Texterkennung der Anwendung Dokumentation: macht Text in Fotos und Scans durchsuchbar. | Auslieferung: im Paket (Ordner texterkennung, abwählbar) / im Image. Python-Bibliothek als fertiges Wheel von PyPI, mit Prüfsummen installiert (deploy/texterkennung/requirements.txt). Kein Programm: Tesseract steckt als Bibliothek darin. Unter Windows lässt install.ps1 -SkipOcr den Ordner weg und entfernt einen vorhandenen; das Portal läuft ohne ihn und nimmt dann ein auf dem Server installiertes Programm Tesseract, sonst bleibt die Texterkennung aus. | [github.com/sirfz/tesserocr](https://github.com/sirfz/tesserocr) |
| Tesseract OCR als Programm mit deutschen Sprachdaten | Stand des Debian-Pakets | Docker | Apache-2.0 | Rückfall der Texterkennung: liest die Bilder, die die Bibliothek tesserocr nicht öffnen kann (unter Linux GIF). | Auslieferung: im Image. Debian-Pakete tesseract-ocr und tesseract-ocr-deu. Unter Windows nicht im Paket. | [github.com/tesseract-ocr/tesseract](https://github.com/tesseract-ocr/tesseract) |
| Tesseract OCR (in tesserocr enthalten) | Stand des Wheels von tesserocr | beide | Apache-2.0 | Die eigentliche Texterkennung, von tesserocr aufgerufen. | Auslieferung: im Wheel von tesserocr. Bei tesserocr 2.13.0: Tesseract 5.5.4 (Windows: tesseract55-*.dll, Linux: libtesseract-*.so.5.5.4). | [github.com/tesseract-ocr/tesseract](https://github.com/tesseract-ocr/tesseract) |
| Leptonica (in tesserocr enthalten) | Stand des Wheels von tesserocr | beide | BSD-2-Clause | Liest die Bilddateien für Tesseract. | Auslieferung: im Wheel von tesserocr. Bei tesserocr 2.13.0 unter Windows Leptonica 1.87.0. | [github.com/DanBloomberg/leptonica](https://github.com/DanBloomberg/leptonica) |
| Weitere Bibliotheken im Wheel von tesserocr | Stand des Wheels von tesserocr | beide | je Bibliothek eigene Lizenz | Von Tesseract und Leptonica gebraucht (Bildformate, Zeichensätze); das Portal ruft sie nicht selbst auf. | Auslieferung: im Wheel von tesserocr. Windows (tesserocr 2.13.0): 28 DLLs im Ordner tesserocr.libs, darunter Bildformate (libpng, libjpeg-turbo, libtiff, libwebp, giflib, OpenJPEG, LERC), Packformate (zlib, bzip2, liblzma, Zstandard, LZ4, libdeflate, libarchive), ICU, libxml2, libiconv, libcurl mit OpenSSL, libssh2 und libpsl sowie die C++-Laufzeit von Microsoft (msvcp140). Linux: 8 Bibliotheken (Tesseract, Leptonica, libpng, libjpeg-turbo, libtiff, libwebp, libwebpmux, libjbig). Liste und Lizenzen: THIRD_PARTY_NOTICES.md. | [pypi.org/project/tesserocr](https://pypi.org/project/tesserocr/) |
| PowerShell | 7.6.11 | Docker | MIT | Syntaxprüfung von PowerShell-Skripten im Editor der Anwendung Git: nur der Parser, Skripte werden nicht ausgeführt. | Auslieferung: im Image. Offizielles Archiv für Linux x64 (LTS-Linie) von GitHub, beim Bau gegen den SHA-256 aus deploy/pwsh.json geprüft. Unter Windows nimmt das Portal das vorhandene pwsh oder powershell.exe. | [github.com/PowerShell/PowerShell](https://github.com/PowerShell/PowerShell) |
| PSScriptAnalyzer | 1.25.0 | beide | MIT | Hinweise zu PowerShell-Skripten im Editor der Anwendung Git, nur als Warnung; Skripte werden nicht ausgeführt. | Auslieferung: im Image und im Windows-Paket (Ordner powershell-module). Paket der PowerShell Gallery, beim Bau gegen den SHA-256 aus deploy/psscriptanalyzer.json geprüft, ohne die Kompatibilitätsprofile. Nur Skripte und DLLs, kein eigenes Programm. | [github.com/PowerShell/PSScriptAnalyzer](https://github.com/PowerShell/PSScriptAnalyzer) |

## Python-Pakete

44 Pakete, in beiden Varianten dieselben Versionen. Sie werden beim Bau mit
Prüfsummen installiert (`requirements.txt`, `pip install --require-hashes`) und liegen
fertig im Paket und im Image.

### Vom Portal direkt genutzt (20)

| Paket | Version | Lizenz | Zweck im Portal | Hinweise | Quelle |
|---|---|---|---|---|---|
| asyncssh | 2.25.0 | EPL-2.0 OR GPL-2.0-or-later | Abfrage der Linux-Server über SSH (Server / Systeme). |  | [github.com/ronf/asyncssh](https://github.com/ronf/asyncssh) |
| bcrypt | 5.1.0 | Apache-2.0 | bcrypt-Hash für die Anmeldung an Prometheus (Monitoring). |  | [github.com/pyca/bcrypt](https://github.com/pyca/bcrypt/) |
| cryptography | 51.0.1 | Apache-2.0 OR BSD-3-Clause | Zertifikate lesen, Geheimnisse der Einstellungen verschlüsseln, TLS. | Enthält OpenSSL als fest eingebaute Bibliothek (Wheel von PyPI). | [github.com/pyca/cryptography](https://github.com/pyca/cryptography/) |
| dulwich | 1.2.22 | Apache-2.0 OR GPL-2.0-or-later | Git-Repositories lesen, schreiben und per HTTP ausliefern, ohne git-Programm (Git). |  | [dulwich.io/code](https://www.dulwich.io/code/) |
| fastapi | 0.170.6 | MIT | Web-Framework des Portals. |  | [github.com/fastapi/fastapi](https://github.com/fastapi/fastapi) |
| Jinja2 | 3.1.6 | BSD-3-Clause | Vorlagen aller Seiten. |  | [github.com/pallets/jinja](https://github.com/pallets/jinja/) |
| ldap3 | 2.9.1 | LGPL-3.0 | Zugriff auf das Active Directory über LDAPS (Anmeldung, AD-Anwendungen). | Letztes Release 2021, fest gepinnt. LGPL: unverändert als eigenes Paket ausgeliefert und austauschbar. | [github.com/cannatag/ldap3](https://github.com/cannatag/ldap3) |
| mammoth | 1.13.1 | BSD-2-Clause | Word-Dateien als Seite anzeigen (Dokumentation). |  | [github.com/mwilliamson/python-mammoth](https://github.com/mwilliamson/python-mammoth) |
| markdown-it-py | 4.4.0 | MIT | Markdown nach CommonMark (Dokumentation). |  | [github.com/executablebooks/markdown-it-py](https://github.com/executablebooks/markdown-it-py) |
| pefile | 2024.8.26 | MIT | Version aus EXE-Installern lesen (Software). |  | [github.com/erocarrera/pefile](https://github.com/erocarrera/pefile) |
| pydantic | 2.14.4 | MIT | Prüfung der Daten der API. |  | [github.com/pydantic/pydantic](https://github.com/pydantic/pydantic) |
| pyflakes | 4.1.0 | MIT | Hinweise zu Python-Skripten im Editor der Anwendung Git, nur als Warnung. |  | [github.com/PyCQA/pyflakes](https://github.com/PyCQA/pyflakes) |
| pymsi | 0.0.0rc1 | MIT | Version aus MSI-Installern lesen (Software). | Vorabversion, deshalb fest gepinnt. | [github.com/nightlark/pymsi](https://github.com/nightlark/pymsi) |
| pypdf | 7.4.2 | BSD-3-Clause | Text aus PDF für die Suche (Dokumentation). |  | [github.com/py-pdf/pypdf](https://github.com/py-pdf/pypdf) |
| pypsrp | 0.10.0 | MIT | Abfrage der Windows-Server über WinRM/PowerShell-Remoting (Server / Systeme). |  | [github.com/jborean93/pypsrp](https://github.com/jborean93/pypsrp) |
| python-multipart | 0.0.37 | Apache-2.0 | Formulare und Datei-Uploads lesen. |  | [github.com/Kludex/python-multipart](https://github.com/Kludex/python-multipart) |
| pyyaml | 6.0.5 | MIT | Syntaxprüfung von YAML im Editor der Anwendung Git. |  | [github.com/yaml/pyyaml](https://github.com/yaml/pyyaml) |
| smbprotocol | 1.18.0 | MIT | Windows-Freigaben über SMB 2/3 (AD-Aufträge, Backup-Kopie, Software, Dokumentation). |  | [github.com/jborean93/smbprotocol](https://github.com/jborean93/smbprotocol) |
| tzdata | 2026.6 | Apache-2.0 | Zeitzonendaten der IANA für die Anzeigezeitzone. |  | [github.com/python/tzdata](https://github.com/python/tzdata) |
| uvicorn | 0.58.0 | BSD-3-Clause | Webserver, der das Portal ausführt. |  | [github.com/Kludex/uvicorn](https://github.com/Kludex/uvicorn) |

### Von diesen Paketen mitgebracht (24)

| Paket | Version | Lizenz | Zweck im Portal | Hinweise | Quelle |
|---|---|---|---|---|---|
| annotated-doc | 0.0.7 | MIT | Beschreibungen an Typangaben; von fastapi gebraucht. |  | [github.com/fastapi/annotated-doc](https://github.com/fastapi/annotated-doc) |
| annotated-types | 0.9.0 | MIT | Typangaben mit Grenzen; von pydantic gebraucht. |  | [github.com/annotated-types/annotated-types](https://github.com/annotated-types/annotated-types) |
| anyio | 4.17.0 | MIT | Nebenläufigkeit; von fastapi und starlette gebraucht. |  | [github.com/agronholm/anyio](https://github.com/agronholm/anyio) |
| certifi | 2026.11.20 | MPL-2.0 | Stammzertifikate von Mozilla; von requests gebraucht. | Enthält die Liste der Zertifizierungsstellen als Daten. | [github.com/certifi/python-certifi](https://github.com/certifi/python-certifi) |
| cffi | 2.1.1 | MIT-0 | Aufruf von C-Bibliotheken; von cryptography gebraucht. |  | [github.com/python-cffi/cffi](https://github.com/python-cffi/cffi) |
| charset-normalizer | 3.5.3 | MIT | Zeichensatz erkennen; von requests gebraucht. |  | [github.com/jawah/charset_normalizer](https://github.com/jawah/charset_normalizer) |
| click | 8.5.1 | BSD-3-Clause | Kommandozeile; von uvicorn gebraucht. |  | [github.com/pallets/click](https://github.com/pallets/click/) |
| cobble | 0.1.4 | BSD (laut Paketangabe) | Datenklassen; von mammoth gebraucht. |  | [github.com/mwilliamson/python-cobble](http://github.com/mwilliamson/python-cobble) |
| h11 | 0.16.0 | MIT | HTTP/1.1; von uvicorn gebraucht. |  | [github.com/python-hyper/h11](https://github.com/python-hyper/h11) |
| idna | 3.22 | BSD-3-Clause | Internationale Domainnamen; von anyio und requests gebraucht. |  | [github.com/kjd/idna](https://github.com/kjd/idna) |
| MarkupSafe | 3.0.4 | BSD-3-Clause | HTML sicher maskieren; von Jinja2 gebraucht. |  | [github.com/pallets/markupsafe](https://github.com/pallets/markupsafe/) |
| mdurl | 0.1.2 | MIT | Adressen in Markdown; von markdown-it-py gebraucht. |  | [github.com/executablebooks/mdurl](https://github.com/executablebooks/mdurl) |
| olefile | 0.47 | BSD-2-Clause | OLE2-Dateien lesen; von pymsi gebraucht. |  | [decalage.info/python/olefileio](https://www.decalage.info/python/olefileio) |
| opentelemetry-api | 1.46.2 | Apache-2.0 | Schnittstelle für Ablaufverfolgung; von fastapi gebraucht. | Nur die Schnittstelle; das Portal sendet keine Telemetrie. | [github.com/open-telemetry/opentelemetry-python](https://github.com/open-telemetry/opentelemetry-python) |
| pyasn1 | 0.6.5 | BSD-2-Clause | ASN.1; von ldap3 gebraucht. |  | [github.com/pyasn1/pyasn1](https://github.com/pyasn1/pyasn1) |
| pycparser | 3.12 | BSD-3-Clause | C-Parser; von cffi gebraucht. |  | [github.com/eliben/pycparser](https://github.com/eliben/pycparser) |
| pydantic_core | 2.50.5 | MIT | Kern von pydantic. |  | [github.com/pydantic/pydantic/tree/main/pydantic-core](https://github.com/pydantic/pydantic/tree/main/pydantic-core) |
| pyspnego | 0.13.0 | MIT | Negotiate-Anmeldung (Kerberos/NTLM); von pypsrp und smbprotocol gebraucht. |  | [github.com/jborean93/pyspnego](https://github.com/jborean93/pyspnego) |
| requests | 2.34.2 | Apache-2.0 | HTTP-Client; von pypsrp gebraucht. |  | [github.com/psf/requests](https://github.com/psf/requests) |
| sspilib | 0.6.0 | MIT | Windows-Anmeldung über SSPI; von pyspnego gebraucht. | Nur unter Windows. | [github.com/jborean93/sspilib](https://github.com/jborean93/sspilib) |
| starlette | 1.11.2 | BSD-3-Clause | ASGI-Grundlage; von fastapi gebraucht. |  | [github.com/Kludex/starlette](https://github.com/Kludex/starlette) |
| typing-inspection | 0.4.5 | MIT | Typangaben auswerten; von fastapi und pydantic gebraucht. |  | [github.com/pydantic/typing-inspection](https://github.com/pydantic/typing-inspection) |
| typing_extensions | 4.16.0 | PSF-2.0 | Neuere Typangaben; von vielen Paketen gebraucht. |  | [github.com/python/typing_extensions](https://github.com/python/typing_extensions) |
| urllib3 | 2.8.1 | MIT | HTTP-Verbindungen; von dulwich und requests gebraucht. |  | [github.com/urllib3/urllib3](https://github.com/urllib3/urllib3) |

## Nur Windows: IIS

| Software | Version | Lizenz | Zweck im Portal | Hinweise | Quelle |
|---|---|---|---|---|---|
| IIS (Rollen Web-Server, Web-Mgmt-Console, Web-Scripting-Tools) | Stand des Windows Server | Bestandteil von Windows Server | Webserver vor dem Portal: nimmt HTTPS mit dem Zertifikat des Servers an und reicht die Anfragen an das Portal auf 127.0.0.1 weiter. | Auslieferung: install.ps1 schaltet die Windows-Features ein, wenn sie fehlen. Mit -SkipIis rührt install.ps1 IIS nicht an. | [learn.microsoft.com/iis](https://learn.microsoft.com/iis/) |
| IIS URL Rewrite Module 2 | 7.2.1993 | Microsoft-Lizenzbedingungen (iis\LIZENZ.txt im Paket) | Regeln der Website des Portals: Weiterleitung von HTTP auf HTTPS und Weitergabe aller Adressen an das Portal. | Auslieferung: nicht im Paket; iis\iis-module-laden.ps1 lädt es bei Microsoft, install.ps1 installiert es, wenn es fehlt. Unveränderte MSI von Microsoft, nach dem Laden auf SHA-256 und Signatur von Microsoft geprüft, vor der Installation noch einmal auf SHA-256. | [iis.net/downloads/microsoft/url-rewrite](https://www.iis.net/downloads/microsoft/url-rewrite) |
| Application Request Routing 3.0 | 3.0.05311 | Microsoft-Lizenzbedingungen (iis\LIZENZ.txt im Paket) | Reverse Proxy des IIS: stellt die Verbindung zum Portal (und zu Grafana) auf 127.0.0.1 her. | Auslieferung: nicht im Paket; geladen und installiert wie URL Rewrite. Unveränderte MSI von Microsoft, geprüft wie URL Rewrite. | [iis.net/downloads/microsoft/application-request-routing](https://www.iis.net/downloads/microsoft/application-request-routing) |

## Monitoring

Eigenständige Programme neben dem Portal. Windows: Ordner `monitoring` im Paket, als
geplante Aufgaben eingerichtet. Docker: eigene Container aus den offiziellen Images, in
`docker-compose.yml` mit Version und Digest festgelegt.

| Software | Version | Lizenz | Zweck im Portal | Hinweise | Quelle |
|---|---|---|---|---|---|
| Prometheus | 3.17.0 | Apache-2.0 | Anwendung Monitoring: sammelt die Messwerte, die das Portal bereitstellt, und wertet die Alarmregeln aus. | Konfiguration und Regeln schreibt das Portal; von Hand geänderte Dateien werden beim nächsten Abgleich überschrieben. | [github.com/prometheus/prometheus](https://github.com/prometheus/prometheus) |
| Alertmanager | 0.35.1 | Apache-2.0 | Anwendung Monitoring: verteilt Alarme an die Ziele, kennt Quittierungen und Wartungsfenster. | Konfiguration schreibt das Portal. | [github.com/prometheus/alertmanager](https://github.com/prometheus/alertmanager) |
| Blackbox Exporter | 0.30.0 | Apache-2.0 | Überwachung der Adressen: prüft von außen, ob Adressen erreichbar sind und ihr Zertifikat gilt. | Konfiguration schreibt das Portal. | [github.com/prometheus/blackbox_exporter](https://github.com/prometheus/blackbox_exporter) |
| Grafana OSS | 13.4.1 | AGPL-3.0 | Dashboards zu den Messwerten des Monitorings; Anmeldung über das Portal. | Wahlweise: mit -GrafanaPort 0 (Windows) bzw. ohne das Compose-Profil (Docker) bleibt Grafana aus. Unverändert neben dem Portal ausgeliefert; der Verweis auf den Quellcode steht im Paket in monitoring\grafana\QUELLCODE.txt. | [github.com/grafana/grafana](https://github.com/grafana/grafana) |

## Eingebettete Daten und Schriften

| Bestandteil | Version | Lizenz | Zweck im Portal | Hinweise | Quelle |
|---|---|---|---|---|---|
| ProseMirror (prosemirror-model, -state, -view, -transform, -commands, -keymap, -history, -inputrules, -schema-list, -tables, -gapcursor, -dropcursor, -markdown; dazu orderedmap, rope-sequence, w3c-keyname) | 1.46.0 | MIT | Formatierter Editor der Anwendung Dokumentation. | Unveränderte Module aus der npm-Registry unter docs/static/vendor, je Modul eine Datei; nur die Importe zeigen auf die Nachbardatei. Die Version nennt prosemirror-view; alle Versionen und Prüfsummen stehen in deploy/editor-vendor.json. Nichts wird nachgeladen. | [prosemirror.net](https://prosemirror.net/) |
| markdown-it | 15.3.0 | MIT | Liest Markdown im formatierten Editor der Anwendung Dokumentation, nach denselben Regeln wie markdown-it-py auf dem Server. | Unveränderte Browser-Fassung aus der npm-Registry unter docs/static/vendor; Prüfsumme in deploy/editor-vendor.json. | [github.com/markdown-it/markdown-it](https://github.com/markdown-it/markdown-it) |
| CodeMirror (@codemirror/state, -view, -commands, -language, -search, -lint, -streamparser, -legacy-modes; dazu @lezer/common, @lezer/highlight, style-mod, crelt, w3c-keyname, @marijn/find-cluster-break) | 6.44.5 | MIT | Code-Editor der Anwendung Git: Farben je Sprache, Zeilennummern, Suche, Syntaxfehler an der Zeile. | Unveränderte Module aus der npm-Registry unter git/static/vendor, je Modul eine Datei; nur die Importe zeigen auf die Nachbardatei. Die Version nennt @codemirror/view; alle Versionen und Prüfsummen stehen in deploy/codeeditor-vendor.json. Nichts wird nachgeladen. | [codemirror.net](https://codemirror.net/) |
| Deutsche Sprachdaten für Tesseract (tessdata_best, deu.traineddata) | 4.1.0 | Apache-2.0 | Trainiertes Modell für deutschen Text; ohne Sprachdaten erkennt Tesseract nichts. | Unverändert aus dem offiziellen Repository, beim Bau gegen den SHA-256 aus deploy/tessdata.json geprüft. Windows: texterkennung\tessdata (fällt mit -SkipOcr weg); Docker: /opt/tessdata. | [github.com/tesseract-ocr/tessdata_best](https://github.com/tesseract-ocr/tessdata_best) |
| draw.io | 33.0.9 | Apache-2.0, Symbole mit Zusatzbedingung | Zeichnungen in der Anwendung Dokumentation anlegen und ändern. | Unveränderte Browser-Dateien des Editors aus dem Quellarchiv auf GitHub, ohne Vorlagen, Cloud-Anbindungen und weitere Sprachen; beim Bau gegen den SHA-256 aus deploy/drawio.json geprüft. Windows: Ordner drawio; Docker: /opt/drawio. Nichts wird nachgeladen. | [github.com/jgraph/drawio](https://github.com/jgraph/drawio) |
| Phosphor Icons (@phosphor-icons/core) | 2.1.1 | MIT | Symbole der Anwendungen, Menüs und Schaltflächen. | Als SVG in den Vorlagen eingebettet; nichts wird nachgeladen. | [github.com/phosphor-icons/core](https://github.com/phosphor-icons/core) |
| Lucide (lucide-static) | 1.82.0 | ISC | Symbol der Anwendung Firewall-Management. | Angepasst, als SVG eingebettet. | [github.com/lucide-icons/lucide](https://github.com/lucide-icons/lucide) |
| SecLists, drei Passwortlisten | Release 2026.2 | MIT | Passwortprüfung: Das Portal lehnt beim Setzen eines Passworts häufige Passwörter ab. | Häufige Passwörter ab 15 Zeichen. Herkunft: haeufige-passwoerter-LIZENZ.txt. | [github.com/danielmiessler/SecLists](https://github.com/danielmiessler/SecLists) |
| DejaVu Sans und DejaVu Sans Mono | 2.37 | Bitstream-Vera-Lizenz, Änderungen gemeinfrei | Schrift des Betriebshandbuchs (PDF). | Als Teilmenge im PDF eingebettet. Lizenztext: deploy/handbuch/fonts/LICENSE-DejaVu.txt. | [github.com/dejavu-fonts/dejavu-fonts](https://github.com/dejavu-fonts/dejavu-fonts) |

## Nur beim Paketbau

Werkzeuge, die das Betriebshandbuch als PDF erzeugen. Sie laufen beim Bau des Pakets und
des Images und werden nicht ausgeliefert.

| Paket | Version | Lizenz | Zweck im Portal | Hinweise | Quelle |
|---|---|---|---|---|---|
| fpdf2 | 2.9.0 | LGPL-3.0-only | Setzt das Betriebshandbuch als PDF (deploy/handbuch.py). |  | [github.com/py-pdf/fpdf2](https://github.com/py-pdf/fpdf2) |
| pillow | 13.0.0 | MIT-CMU | Bildverarbeitung; von fpdf2 gebraucht. |  | [github.com/python-pillow/Pillow](https://github.com/python-pillow/Pillow) |
| fonttools | 4.69.1 | MIT | Liest die Schriftdateien und bettet nur die benutzten Zeichen ins PDF ein; von fpdf2 gebraucht. |  | [github.com/fonttools/fonttools](https://github.com/fonttools/fonttools) |

## Lizenzen im Einsatz

Von 73 Einträgen stehen 59 unter einer freizügigen Lizenz (MIT, BSD,
Apache-2.0, PSF, ISC, gemeinfrei): Nutzung auch im Unternehmen ohne Vertrag und ohne
Kosten, verlangt ist nur der Lizenzhinweis. Für keinen Eintrag ist ein eigener
kostenpflichtiger Vertrag nötig. Die übrigen haben Auflagen oder Voraussetzungen:

| Software | Lizenz | Was sie verlangt |
|---|---|---|
| asyncssh | EPL-2.0 OR GPL-2.0-or-later | Zwei Lizenzen zur Wahl; gewählt ist EPL-2.0 (schwaches Copyleft): Nur Änderungen an der Bibliothek selbst müssten offengelegt werden. Das Portal nutzt sie unverändert. |
| certifi | MPL-2.0 | Schwaches Copyleft je Datei: Nur Änderungen an den Dateien des Pakets müssten offengelegt werden. Unverändert genutzt. |
| cobble | BSD (laut Paketangabe) | Das Paket nennt nur „BSD License“ und bringt keinen Lizenztext mit; die genaue Fassung ist dem Quell-Repository zu entnehmen. BSD-Lizenzen sind freizügig. |
| dulwich | Apache-2.0 OR GPL-2.0-or-later | Zwei Lizenzen zur Wahl; gewählt ist Apache-2.0 (freizügig). Keine Auflage über den Lizenzhinweis hinaus. |
| ldap3 | LGPL-3.0 | Schwaches Copyleft: Die Bibliothek muss austauschbar bleiben, Änderungen an ihr müssten offengelegt werden. Unverändert als eigenes Paket genutzt; der eigene Code bleibt davon unberührt. |
| Python (Image python, Variante slim) | PSF-2.0; Debian-Pakete je eigene Lizenz | Das Basis-Image enthält Debian mit Paketen unter GPL und anderen freien Lizenzen. Unverändert genutzt; die Lizenztexte liegen im Image unter /usr/share/doc. |
| Weitere Bibliotheken im Wheel von tesserocr | je Bibliothek eigene Lizenz | Überwiegend freizügig (MIT, BSD, Apache-2.0, zlib, Unicode-Lizenz). Ausnahmen: libiconv steht unter LGPL-2.1-or-later (liegt als eigene DLL bei und ist austauschbar; unverändert genutzt), msvcp140 unter den Lizenzbedingungen von Microsoft für die Visual-C++-Laufzeit (Weitergabe erlaubt), libjbig im Linux-Wheel laut seinem Urheber unter der GNU General Public License (unverändert, nur vom mitgelieferten libtiff geladen). Die Lizenztexte liegen im Windows-Paket unter texterkennung\tesserocr-<Version>.dist-info\licenses. |
| IIS (Rollen Web-Server, Web-Mgmt-Console, Web-Scripting-Tools) | Bestandteil von Windows Server | Setzt einen lizenzierten Windows Server voraus. Darüber hinaus keine eigene Lizenz. |
| IIS URL Rewrite Module 2 | Microsoft-Lizenzbedingungen (iis\LIZENZ.txt im Paket) | Nutzung nur mit lizenziertem Windows, dann ohne weitere Lizenz oder Kosten. Das Portal gibt es nicht weiter. Wer die Datei lädt und install.ps1 ausführt, nimmt die Bedingungen an; wer sie selbst weitergibt, muss die Bedingungen für „Distributable Code“ einhalten. Wortlaut: iis\LIZENZ.txt. |
| Application Request Routing 3.0 | Microsoft-Lizenzbedingungen (iis\LIZENZ.txt im Paket) | Wie URL Rewrite: Nutzung nur mit lizenziertem Windows; das Portal gibt es nicht weiter. |
| Grafana OSS | AGPL-3.0 | Starkes Copyleft, auch bei Nutzung über das Netz: Wer Grafana verändert und anderen bereitstellt, muss den geänderten Quellcode anbieten. Hier unverändert und als eigenes Programm neben dem Portal; die interne Nutzung ist ohne Vertrag erlaubt. Abschaltbar. |
| draw.io | Apache-2.0, Symbole mit Zusatzbedingung | Die Symbolbibliotheken (img, shapes, stencils) dürfen nicht in Produkten für Atlassian verwendet werden; für fertige Zeichnungen gilt das nicht. Wortlaut: LICENSE in diesen Ordnern. draw.io ist eine Marke des Herstellers. |
| DejaVu Sans und DejaVu Sans Mono | Bitstream-Vera-Lizenz, Änderungen gemeinfrei | Frei nutzbar und einbettbar. Veränderte Schriften dürfen die Namen „Bitstream“ und „Vera“ nicht tragen; die Schriften dürfen nicht für sich allein verkauft werden. |
| fpdf2 | LGPL-3.0-only | Schwaches Copyleft. Läuft nur beim Paketbau, unverändert, und wird nicht ausgeliefert. |

Nicht in dieser Liste stehen die Systeme, an die das Portal angebunden wird (Active
Directory, Azure DevOps, Automic, Security Center, Mailserver): Sie werden nicht
mitgeliefert und brauchen ihre eigenen Lizenzen. Diese Einordnung ist eine technische
Übersicht und ersetzt keine rechtliche Prüfung.

## Pflege dieser Liste

Die Liste wird erzeugt, nicht geschrieben:

1. Neue oder entfallene Software in `deploy/software-liste.json` nachziehen: Zweck im
   Portal, Lizenz, Quelle und, wenn die Lizenz nicht freizügig ist, was sie verlangt
   (`auflage`). Versionen stehen dort nicht.
2. `python deploy/software_liste.py` schreibt diese Datei neu.
3. Die Tests in `tests/auslieferung/test_software_liste.py` scheitern, solange ein Paket
   aus `requirements.txt` fehlt, eine Lizenz nicht zu den Angaben des installierten
   Pakets passt oder diese Datei nicht dem erzeugten Stand entspricht.

Lizenztexte und Pflichtangaben zu den ausgelieferten Programmen stehen in
`THIRD_PARTY_NOTICES.md`.
