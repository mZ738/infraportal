# Zu diesem Handbuch

## Zweck und Geltungsbereich

Dieses Handbuch beschreibt, wie das Infrastruktur-Portal installiert, eingerichtet, betrieben,
gesichert, aktualisiert und im Störungsfall wieder in Gang gebracht wird. Es gilt für genau die
Version, die auf der Titelseite steht, und wird mit ihr ausgeliefert: im Windows-Paket und im
Docker-Image. Im Portal öffnet es die Seite **Info** (Menü **Mehr → Info**).

Nach einem Update gilt das Handbuch der neuen Version. Ein ausgedrucktes oder abgelegtes Exemplar
ist danach überholt.

## Für wen

| Wer | Was er hier findet |
|---|---|
| Betrieb (Administration des Servers) | Installation, Update, Sicherung, Wiederanlauf: Teil B für Docker, Teil C für Windows Server mit IIS |
| Fachliche Administration (Admins im Portal) | Benutzer, Rollen, Einstellungen, Anbindungen: Teil D und der Anhang „Einstellungen“ |
| Anwender mit Fragen zu einer Anwendung | Teil E, je Anwendung ein Kapitel |
| Revision, Informationssicherheit | Sicherheitsmodell (Teil D), Softwareliste und Lizenzen (Anhang) |

## Aufbau

- **Teil A** ordnet ein: dieses Kapitel, der Überblick über das System und wer wofür zuständig
  ist, mit dem Betreiberblatt zum Ausfüllen.
- **Teil B** und **Teil C** beschreiben Installation, Update und die Betriebsaufgaben getrennt
  nach Variante. Wer Docker betreibt, braucht Teil C nicht, und umgekehrt.
- **Teil D** gilt für beide Varianten: Einrichtung, Konfiguration, Sicherheit, Regelbetrieb,
  Störungsbehebung, Notfall und Außerbetriebnahme.
- **Teil E** beschreibt die Anwendungen. Sie sind in beiden Varianten dieselben.
- **Anhang:** alle Einstellungen mit der Seite der Verwaltung, auf der sie stehen, die
  Softwareliste und die Lizenzhinweise.

## Wie das Handbuch entsteht

Das Handbuch hat keinen eigenen Text neben der Dokumentation. Jedes Kapitel ist eine Datei aus dem
Repository des Portals; die Liste der Einstellungen und die Softwareliste werden aus dem Programm
und aus den Dateien erzeugt, nach denen die Pakete gebaut werden. Beim Bau eines Pakets entsteht
daraus dieses PDF. Eine Beschreibung, die im Repository korrigiert wird, steht damit im Handbuch
der nächsten Version.

Tests im Repository halten zwei Dinge fest, die sonst unbemerkt veralten:

- Jede Angabe eines Wegs in die Verwaltung nennt eine Seite, die es in der Verwaltung dieser Version gibt.
- Die Softwareliste nennt jedes ausgelieferte Paket in der ausgelieferten Version.

## Schreibweisen

- `apps.example.com` steht für die Adresse des Portals, `alice` für einen Benutzernamen.
- **Verwaltung → Anbindungen** heißt: im Portal das Menü **Mehr → Verwaltung** öffnen und in der
  Seitenleiste **Anbindungen** wählen. Ein Zusatz wie „Abschnitt „Mailserver““ nennt die
  aufklappbare Gruppe auf dieser Seite.
- Namen in Großbuchstaben wie `BACKUP_DIR` sind die Schlüssel der Einstellungen. Die Suche in der
  Seitenleiste der Verwaltung findet eine Einstellung auch über ihren Schlüssel.
- „seit 3.45.0“ nennt die Version, mit der etwas dazukam. Für den Betrieb dieser Version ist das
  nur von Belang, wenn von einer älteren Version aktualisiert wird.

## Was nicht in diesem Handbuch steht

Zugangsdaten, Servernamen, Adressen und Namen von Personen eines Betreibers stehen hier nicht.
Sie gehören in das Betreiberblatt (Kapitel „Rollen und Zuständigkeiten“), das der Betreiber selbst
führt, und Zugangsdaten in dessen Passwortablage.

Die Entwicklung des Portals (Tests, Bau der Pakete) steht
im Repository unter `docs/entwicklung.md`.

## Orientierung

Die Gliederung folgt den Themen, die der IT-Grundschutz des BSI (Edition 2023) für den
ordnungsgemäßen IT-Betrieb und für Webanwendungen nennt: Dokumentation des Betriebs und
Dokumentation (OPS.1.1.2), Patch- und Änderungsmanagement (OPS.1.1.3),
Datensicherung (CON.3), Notfallmanagement (DER.4) sowie Webanwendungen und Webserver (APP.3.1,
APP.3.2). Das Handbuch liefert dafür die technischen Angaben des Produkts. Die Festlegungen des
Betreibers (Verantwortliche, Wartungsfenster, Sicherungsziel, Wiederanlaufzeit) ersetzt es nicht;
sie stehen im Betreiberblatt.
