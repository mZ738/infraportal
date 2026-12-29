# Changelog

Format nach [Keep a Changelog](https://keepachangelog.com/de/1.1.0/), Versionen nach
[Semantic Versioning](https://semver.org/lang/de/).

Ältere Hauptversionen stehen unverändert in [changelog-archiv/](changelog-archiv/); das Portal
zeigt sie unter Info > Release-Notizen weiter mit an.

## [6.0.0] - 2026-12-29

Aufgeräumt: Was nur für den Umstieg von Versionen vor 4.14 da war, ist entfernt. Oberfläche, API
und Anleitungen beschreiben nur noch den aktuellen Funktionsumfang.

### Hinweis zum Update

- **Direkt aktualisieren lässt sich ab 4.14.** Eine ältere Installation zuerst auf 5.0.0 bringen und
  das Portal einmal starten, danach auf 6.0.0. Zu alte Stände lehnt das Portal beim Start ab, unter
  Windows schon `install.ps1`; geändert wird dabei nichts.
- Das Schema der Datenbank bleibt 140. Wer von 4.14 kommt, liest auch den Hinweis zu 5.0.0.
- **Zugriffstoken für Azure DevOps:** Ein persönliches Token, das vor 4.10 eingetragen und seitdem
  nie benutzt wurde, gilt nicht mehr. Das Portal bittet dann, es unter „Konto“ neu einzutragen.

### Neu

- **Automatisches Update (Windows):** Liegen ein neues Paket und seine Prüfsumme im eingerichteten
  Ordner, installiert der Server es zur eingestellten Uhrzeit selbst (Vorgabe 20:00 Uhr). Alle
  Benutzer sehen es mindestens 24 Stunden vorher auf der Anmeldeseite und im Portal. Admins können es
  unter Verwaltung → Allgemein aussetzen, sofort starten oder nach einem Fehler wiederholen.
  Misslingt das Update, läuft die vorherige Version weiter.

### Geändert

- **Texte:** Seiten, Einstellungen, API-Beschreibung, Skripte und Anleitungen nennen nicht mehr,
  seit oder bis zu welcher Version etwas gilt. Versionen stehen nur noch in den Release-Notizen.
- **Grafana:** Meldet sich das Admin-Konto des Portals nicht an, nennt die Seite Zustand das. Ein
  Konto `admin` aus 3.38.0 benennt das Portal nicht mehr um.

### Sicherheit

- **`hana-abfrage.py`:** Die Adresse des Portals muss mit `https://` beginnen, wie bei den anderen
  Skripten; `http://` geht nur noch zum eigenen Rechner. Vorher ging das API-Token bei einer Adresse
  mit `http://` unverschlüsselt durchs Netz.
- **API:** Steuerzeichen im aufgerufenen Pfad stehen im Protokoll nur noch maskiert.

### Entfernt

- **Info:** die Zeile „Benachrichtigungen (bis 2.17)“ unter den Hintergrundaufgaben.
- **Adressen:** die Weiterleitung von `/report` auf die Anwendung Berichte (`/reports/`).
- **Einstellungen:** die Übernahme von `ENABLED_APPS` und `LICENSES_AUTOMIC_EXPIRES` aus
  `portal.env`. Welche Anwendungen eingeschaltet sind, steht unter Verwaltung → Anwendungen.
- **`install.ps1`:** der Parameter `-Apps`, der keine Wirkung mehr hatte. Steht er noch in einer
  `install.config.psd1`, die Zeile dort löschen; sonst bricht das Skript ab, bevor es etwas ändert.
- **Übernahmen beim Start**, die Stände vor 4.14 angepasst haben: Schreibweise von Servernamen,
  gespeicherte AD-Kennungen, Token der Automic-Anbindung.
