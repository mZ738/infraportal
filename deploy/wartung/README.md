# Wartungsseite

Seit 4.6.0. Antwortet das Portal nicht, etwa während eines Updates oder Neustarts, zeigt der
Webserver davor statt seiner Fehlerseite [`wartung.html`](wartung.html): eine Seite im Aussehen des
Portals, die sich alle 15 Sekunden neu lädt und danach von selbst wieder das Portal zeigt. Sie
braucht keine Datei des Portals und keinen Zugriff ins Internet; Umlaute stehen als
HTML-Entitäten, damit sie ohne Zeichensatz-Angabe des Servers stimmen.

Die Seite erscheint nur, wenn das Portal **gar nicht** antwortet. Antworten des Portals selbst,
auch seine Fehlerseiten und die `503` mit `Retry-After` bei belegter Datenbank, bleiben
unverändert.

## Windows mit IIS

Nichts zu tun: `install.ps1` legt `wartung.html` in den Ordner der Website, und die `web.config`
zeigt sie bei HTTP 502 (`httpErrors`, `existingResponse="Auto"`). Der Pfad ist relativ, weil eine
Website in ihrer `web.config` keinen absoluten Pfad für Fehlerseiten setzen darf.

Beim Update von einer Version vor 4.6.0 schreibt der Installer die neue `web.config` erst, nachdem
er das Portal angehalten hat. Bei diesem einen Update erscheint die Seite deshalb noch nicht oder
nur kurz, ab dem nächsten immer.

## Docker hinter Traefik

Mit dem Docker-Provider verschwindet die Route des Portals, sobald der Container nicht läuft oder
noch nicht `healthy` ist. Traefik antwortet dann mit 404, eine Fehlerseiten-Middleware am Router
des Portals greift nicht. Deshalb eine zweite Route für denselben Namen mit Priorität 1 auf einen
kleinen nginx mit [`nginx.conf`](nginx.conf): Läuft das Portal, gewinnt seine Route; fehlt sie,
kommt die Wartungsseite mit **503** und `Retry-After: 30`.

```yaml
services:
  wartung:
    image: nginx:1.30.9-alpine@sha256:83cc137be6094da4a311e2882a048eb15d463ff06250f4c05dd611d27468bdce
    restart: unless-stopped
    read_only: true
    tmpfs:
      - /var/cache/nginx
      - /run
    # Der Master legt Temp-Ordner für den Nutzer nginx an und wechselt die Identität.
    cap_drop:
      - ALL
    cap_add:
      - CHOWN
      - SETGID
      - SETUID
    security_opt:
      - no-new-privileges:true
    volumes:
      # Ordner statt Datei: Eine ersetzte, einzeln eingebundene Datei bliebe im Container alt.
      - ./html:/usr/share/nginx/html:ro
      - ./nginx.conf:/etc/nginx/conf.d/default.conf:ro
    labels:
      - traefik.enable=true
      - traefik.http.routers.portal-wartung.rule=Host(`apps.example.com`)
      - traefik.http.routers.portal-wartung.entrypoints=web
      - traefik.http.routers.portal-wartung.priority=1
      - traefik.http.services.portal-wartung.loadbalancer.server.port=8080
```

`wartung.html` liegt dabei in `html/`. Name und Einstiegspunkt wie beim Router des Portals; das
Netz ist das, über das Traefik die Container erreicht. Die Route des Portals hat ohne eigene
Angabe die Länge ihrer Regel als Priorität und liegt damit über 1. So geprüft mit Traefik 3.8:
Ist das Portal angehalten oder startet es noch und ist nicht `healthy`, kommt die Seite, danach
wieder das Portal.

## Docker mit einem anderen Proxy

Das Prinzip ist dasselbe: Fehlt das Portal (Verbindung abgelehnt, 502), liefert der Proxy
`wartung.html`. Bei nginx etwa `error_page 502 = @wartung;` mit einer Location, die die Datei mit
Status 503 ausliefert.
