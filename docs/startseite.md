# Startseite und eigene Bausteine

Die Startseite (`/`, „Portal“ oben links) zeigt die Kacheln der freigegebenen Anwendungen.
Seit 4.10.0 steht darüber der Block **„Für mich“**: Bausteine, die aus den Anwendungen
zusammentragen, was den angemeldeten Benutzer heute betrifft. Welche Bausteine dort stehen, in
welcher Reihenfolge und wie breit, legt jeder für sein Konto selbst fest.

## Bausteine

| Baustein | Braucht | Zeigt | Verweis |
|---|---|---|---|
| Meine Aufgaben | Aufgaben | die eigenen, nicht erledigten Aufgaben: Zahl, Marken „überfällig“, „heute“, „diese Woche“, die drei dringendsten, „und n weitere“ | Alle meine Aufgaben |
| Läuft bald ab | Zertifikatsinventar oder Lizenzen und Zugänge | Zertifikate, Lizenzen und Zugänge, die im gewählten Zeitraum ablaufen (7, 14 oder 30 Tage, Vorgabe 14) | Kalender des Portals, nur mit diesen Quellen |
| Alarme meiner Server | Monitoring, Bündel eingerichtet | offene Alarme der Server, bei denen der Benutzer verantwortliche Person oder Vertretung ist; kritische zuerst; dazu „Stand hh:mm Uhr“ | Alle Alarme |
| Wartung heute | Monitoring | Wartungsfenster und einmalige Wartungen von heute mit Uhrzeit; ohne Wartung heute der nächste Termin der kommenden 90 Tage | Wartung |

- **Recht:** Einen Baustein gibt es nur, wenn seine Anwendung eingeschaltet ist und das Konto
  sie öffnen darf. Das Portal prüft das bei jedem Aufruf der Startseite, nicht nur beim
  Speichern der Anordnung: Verliert ein Konto das Recht, verschwindet der Baustein; bekommt es
  das Recht zurück, steht er wieder an seinem Platz. Hat ein Konto keines der Rechte, entfällt
  der Block.
- **Teams:** Ein Baustein zeigt, was der Benutzer in der Anwendung selbst sieht. Wer auf
  Teams eingeschränkt ist, sieht in „Läuft bald ab“ nur die Einträge seiner Teams;
  der Baustein nennt das („meine Teams“). In „Wartung heute“ sieht er die Wartungen
  seiner Server und, wie auf der Seite „Wartung“ und im Kalender, die Wartungsfenster für alle
  Server und für ganze Teams, auch fremde.
- **Leer:** Ein Baustein ohne Einträge bleibt stehen und sagt es („Nichts fällig.“, „Heute ist
  keine Wartung geplant. Nächste: …“).
- **Länge:** In halber Breite stehen drei Aufgaben oder vier andere Einträge, in ganzer Breite
  doppelt so viele in zwei Spalten. Der Rest steht als „und n weitere“ da.
- **Quellen:** „Läuft bald ab“ und „Wartung heute“ lesen dieselben Einträge wie der Kalender
  des Portals ([kalender.md](kalender.md)). Die Aufgaben kommen aus „Meine Aufgaben“
  ([aufgaben.md](aufgaben.md)); Aufgaben, an denen jemand nur mitwirkt, und Tickets aus Azure
  DevOps zeigt der Baustein nicht.

### Alarme meiner Server

- **Zuordnung:** Ein Alarm gehört über sein Label `server_id` zu einem Server. Der Baustein
  zeigt die Alarme der Server, bei denen der Benutzer als verantwortliche Person oder als
  Vertretung eingetragen ist ([systeme.md](systeme.md)). Über dasselbe Label stellt das Portal
  die Alarme an das Standardziel dieser Personen zu. Alarme ohne dieses Label (etwa der
  Zustand des Bündels selbst) zeigt der Baustein nicht.
- **Teams:** Für einen auf Teams Eingeschränkten gilt zusätzlich die Regel der
  Anwendung Monitoring: nur Alarme, deren Label `sachgebiet` ein eigenes Team nennt.
- **Offen** heißt: nicht quittiert, nicht durch eine Wartung stummgeschaltet und nicht von
  einem anderen Alarm unterdrückt. Den Watchdog und Testnachrichten zeigt der Baustein nie.
- **Zwischenspeicher:** Die Startseite fragt den Alertmanager höchstens einmal je Minute, für
  alle Benutzer gemeinsam, und wartet dabei höchstens 2 Sekunden. Dazwischen kommt der Stand
  aus dem Speicher des Prozesses; der Baustein nennt die Uhrzeit („Stand 09:44 Uhr“). Ein
  eben ausgelöster oder quittierter Alarm erscheint dort also bis zu eine Minute später als
  auf den Seiten des Monitorings, die weiter bei jedem Aufruf selbst fragen.
- **Fehler:** Antwortet der Alertmanager nicht oder zu langsam, zeigt der Baustein den letzten
  gelesenen Stand mit dessen Uhrzeit und einen Hinweis, der nur Art und HTTP-Status nennt
  („Alertmanager antwortet mit HTTP 503. Gezeigt wird der Stand von 09:12 Uhr.“). Gab es seit
  dem Start noch keinen Stand, steht nur der Hinweis da, keine leere Liste. Auch ein
  Fehlversuch gilt eine Minute: Ein ausgefallener Alertmanager verzögert höchstens einen
  Aufruf je Minute um die 2 Sekunden. Nach einem Neustart des Portals ist der Speicher leer.

Scheitert ein Baustein an einem anderen Fehler, bleibt die Startseite stehen: Der Baustein
meldet „lässt sich gerade nicht laden“ mit dem Typ des Fehlers, die übrigen und die Kacheln
erscheinen wie sonst, und der Fehler steht im Protokoll des Portals.

## Bausteine anpassen

Knopf **Bausteine anpassen** auf der Startseite oder **Konto → Startseite**, Abschnitt
„Bausteine der Startseite“ (`/account#bausteine`). Auch Konten, die nur lesen dürfen, stellen
das für sich ein. Die Liste nennt die Bausteine in ihrer Reihenfolge:

- **Hoch** und **Runter** tauschen den Baustein mit seinem Nachbarn.
- **Breite:** „Halb“ (zwei Bausteine nebeneinander) oder „Ganz“; unter 760 px Breite stehen
  alle untereinander.
- **Zeitraum** (nur „Läuft bald ab“): 7, 14 oder 30 Tage.
- **Entfernen** nimmt den Baustein von der Startseite; **Baustein hinzufügen** stellt ihn ans
  Ende zurück.
- **Auf Vorgabe zurücksetzen** erscheint, sobald etwas geändert ist.

Alles geht ohne JavaScript: Jeder Knopf ist ein eigenes Formular. Nach „Hoch“, „Runter“ und
„Speichern“ steht die Seite wieder beim selben Baustein.

**Vorgabe:** Ein Konto ohne eigene Anordnung bekommt alle Bausteine, die es haben darf, in der
Reihenfolge Meine Aufgaben, Läuft bald ab, Alarme meiner Server, Wartung heute, jeweils in
halber Breite. Eine Vorgabe je Team gibt es nicht.

Die Anordnung gilt für das Konto auf jedem Gerät. Sie ist eine Einstellung der Darstellung wie
das Design und steht nicht im Änderungsprotokoll.

## Verhältnis zur Standardseite

Die Standardseite (derselbe Reiter, [konfiguration.md](konfiguration.md), „Standardseite je
Konto“) bestimmt, wohin die Anmeldung führt. Die Bausteine sieht, wer auf der Startseite
landet: nach der Anmeldung ohne gewählte Standardseite oder über „Portal“ oben links.

## Technik

- `web/home_widgets.py`: die Bausteine als Liste `WIDGETS` (Schlüssel, Titel, Symbol,
  Anwendungen, Lade-Funktion, Zeitgrenze) und der Zwischenspeicher der Alarme. Ein weiterer
  Baustein ist ein weiterer Eintrag dort.
- `web/home_layout.py`: Anordnung je Benutzer in der Tabelle `user_home_widgets` (Migration
  132). Ohne Zeile gilt die Vorgabe; die erste Änderung schreibt alle Bausteine fest, ein
  entfernter bleibt als ausgeblendete Zeile stehen.
- `web/home_page.py`: die Seite `/` und die Formulare unter `/account/startseite/…`.
- Die Zeitgrenze bricht nur beim Baustein der Alarme ab (Zeitlimit der Verbindung). Die
  übrigen lesen die Datenbank; braucht einer deutlich länger als seine Grenze, steht das im
  Protokoll.
