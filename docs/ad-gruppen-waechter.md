# AD-Gruppen-Wächter

Anwendung unter `/adwatch/`: beobachtet eingetragene AD-Gruppen und hält fest,
wer dazukam und wer wegfiel. Nur lesend gegenüber dem AD.

## Wie er arbeitet

1. In der Verwaltung stehen die Gruppen, je Zeile `Domäne\Gruppe`.
2. Die Prüfung (Vorgabe einmal am Tag, dazu „Jetzt prüfen“) liest die Mitglieder jeder Gruppe.
   Auch „Jetzt prüfen“ läuft im Hintergrund; das Ergebnis steht beim nächsten Laden der Seite
   unter „Letzte Prüfung“.
3. **Die erste gelungene Prüfung ist der Ausgangsstand.** Ab der zweiten hält der Wächter jede
   Abweichung als Änderung fest: Zeitpunkt, Gruppe, hinzugekommen oder entfernt, Konto, Name.
4. **Scheitert eine Prüfung** (Gruppe nicht gefunden, AD nicht erreichbar), bleibt der letzte
   Stand stehen. Niemand gilt deshalb als entfernt; die Gruppe steht als „nicht prüfbar“ da.

Der Zeitpunkt einer Änderung ist der Zeitpunkt der Prüfung, die sie bemerkt hat, nicht der
Zeitpunkt im AD. Wer zwischen zwei Prüfungen aufgenommen und wieder entfernt wurde, fällt
nicht auf; ein kürzerer Abstand macht das Fenster kleiner. Wer die Änderung vorgenommen hat,
weiß der Wächter nicht.

## Deaktivierte und lange nicht angemeldete Konten

Die Seite einer Gruppe zeigt an jedem Mitglied, was das AD über das Konto sagt, und filtert danach:

| Anzeige | Bedeutung |
|---|---|
| deaktiviert | das Konto ist im AD gesperrt (`userAccountControl`, Bit 0x2) |
| über 90 Tage nicht angemeldet | die letzte Anmeldung liegt weiter zurück als die eingestellte Grenze (`ADWATCH_IDLE_DAYS`) |
| Kontostand unbekannt, Anmeldung unbekannt | das AD nennt keinen Wert. Bei der Anmeldung heißt das auch: noch nie angemeldet. Als aktiv gibt der Wächter so ein Konto nie aus |

- Es ist nur eine Anzeige: keine Frist, kein Alarm, keine Nachricht. Ein deaktiviertes Konto ist
  auch keine Änderung der Gruppe.
- **Der Zeitpunkt der Anmeldung ist ungenau.** Er stammt aus `lastLogonTimestamp`. Diesen Wert
  schreibt der Domänencontroller nur fort, wenn der alte älter als etwa 14 Tage ist
  ([Microsoft](https://learn.microsoft.com/en-us/windows/win32/adschema/a-lastlogontimestamp)).
  Die Markierung kommt deshalb erst 14 Tage nach der Grenze: Bei 90 Tagen ist der Wert dann
  älter als 104 Tage. Ist das Intervall der Domäne (`msDS-LogonTimeSyncInterval`) größer
  eingestellt, reicht dieser Abstand nicht.
- Gelesen wird der Stand mit den Mitgliedern bei jeder Prüfung.

## Was gespeichert wird

Der Wächter speichert **Personendaten**: Konto und Name der Mitglieder der beobachteten
Gruppen und ihre Änderungen, dazu ob das Konto deaktiviert ist und den Tag der letzten bekannten
Anmeldung (nur den jeweils letzten Stand, ohne Verlauf).

- Nur für Gruppen aus der Liste. Nimmt man eine Gruppe heraus, löscht die nächste Prüfung ihre
  Mitglieder und Änderungen.
- Änderungen bleiben 400 Tage (einstellbar).

## Wer was sieht

| Rolle in der Anwendung | Sieht |
|---|---|
| Nur-Lesen | Gruppen, Zahl der Mitglieder, Zahl der Änderungen, Zustand der Prüfung |
| Benutzer | zusätzlich Namen: die Änderungen, die Mitglieder je Gruppe mit dem Stand ihrer Konten, CSV-Export, „Jetzt prüfen“; setzt das Team einer Gruppe |

Der Aufruf einer Gruppe, der Export, „Jetzt prüfen“ und das Setzen des Teams stehen im
Änderungsprotokoll.

## Team

Jede Gruppe hat ein **Team** aus der gemeinsamen Vorschlagsliste
([vorschlagslisten.md](vorschlagslisten.md)). Es bestimmt, wer die Gruppe sieht, wenn Benutzer
auf Teams eingeschränkt sind. Weil die Gruppen
aus der Liste unter Verwaltung kommen, setzt man es auf der Seite der Gruppe; dort ist es Pflicht.
Eine neu in die Liste aufgenommene Gruppe hat zunächst keines, die Übersicht zeigt dann „fehlt“.

## Suche und Verweise

Die [Suche](suche.md) findet eine beobachtete Gruppe nach Name, Domäne und Team;
durchsucht wird die gespeicherte Zeile der Gruppe, nicht das AD und nicht Mitglieder oder
Änderungen. In Aufgaben und Notizen verweist `#adwatch/gruppen/12` auf die Gruppe
([aufgaben.md](aufgaben.md#verweise-mit-)), angezeigt als `Gruppe@Domäne`. Die Seite der
Gruppe zeigt „Aufgaben, die hierauf verweisen“ mit dem Knopf „Aufgabe anlegen“. Treffer und
Verweis folgen dem Team der Gruppe. Weil nur die Rolle „Benutzer“ die Seite einer
Gruppe öffnet, führt der Link für „Nur-Lesen“ zu „Zugriff verweigert“. Nimmt man eine Gruppe
aus der Liste der Verwaltung, verschwindet ihre Zeile; kommt sie wieder hinein, hat sie eine
neue Nummer, und alte Verweise bleiben Text.

## Warnung über das Monitoring

Mit „Änderungen als Warnung an das Monitoring melden“ (Vorgabe: an) entstehen zwei Regeln:

| Regel | Wann | Text |
|---|---|---|
| `AdGruppeGeaendert` | in den letzten 24 Stunden (einstellbar) hat sich die Gruppe geändert | Gruppe, Domäne, Zahl der Änderungen |
| `AdGruppeNichtPruefbar` | die letzte Prüfung der Gruppe ist seit zwei Stunden gescheitert | Gruppe, Domäne |

Die Warnung nennt **keine Personen**. Wohin sie geht, bestimmen die Ziele der Anwendung
Monitoring; ohne das Monitoring im Lieferumfang gibt es keine Warnung, die Seite zeigt die
Änderungen trotzdem. Nach einer Änderung an Gruppen oder Warnung schreibt der Abgleich des
Monitorings die Regeln neu.

**Änderungen als geklärt markieren:** Die Warnung `AdGruppeGeaendert` endet von selbst erst, wenn
das Fenster abgelaufen ist. In der Übersicht (Spalte „Warnung“) und in der Alarmliste des
Monitorings gibt es deshalb „Als geklärt markieren“, mit freiwilligem Grund (höchstens 300 Zeichen).

- Geklärt wird **je Gruppe** bis zur jüngsten Änderung im Fenster der Warnung. Eine spätere
  Änderung meldet sich wieder.
- Die Spalte zeigt „N offen · zuletzt …“ oder wer wann geklärt hat; „Wieder öffnen“ nimmt die
  Markierung zurück.
- Die Listen der Änderungen zeigen weiter alles; die Markierung wirkt nur auf die Warnung und
  auf `portal_ad_group_changes`, das nur offene Änderungen zählt.
- Steht die Warnung gerade, bekommen ihre Ziele einen Hinweis „Geklärt: …“ mit Benutzer und
  Grund ([monitoring.md](monitoring.md), „Ich kümmere mich und Hinweise an die Ziele“).
- Markieren darf die Rolle „Benutzer“. Im Änderungsprotokoll stehen „AD-Gruppe: Änderungen als
  geklärt markieren“ und „AD-Gruppe: Änderungen wieder öffnen“.

Die Warnung trägt die Annotation `occurred` (jüngste offene Änderung), aus der die Spalte „Seit“
der Alarmliste stammt.

Messwerte: `portal_ad_group_changes{domain,group}`,
`portal_ad_group_last_change_timestamp_seconds{domain,group}` (Unixzeit) und
`portal_ad_group_check_failed{domain,group}`, mit `sachgebiet`, wenn die Gruppe eines
hat (für Abonnements und eingeschränkte Benutzer).

## Einstellungen (Verwaltung → AD-Gruppen-Wächter)

| Einstellung | Vorgabe | Bedeutung |
|---|---|---|
| Gruppen (`ADWATCH_GROUPS`) | leer | `Domäne\Gruppe`, eine je Zeile; höchstens 200 |
| Mitglieder verschachtelter Gruppen mitzählen (`ADWATCH_NESTED`) | an | aus: nur direkte Mitglieder |
| Prüfung im Hintergrund (`ADWATCH_INTERVAL_MINUTES`) | 1440 | 0 = nur von Hand |
| Änderungen als Warnung melden (`ADWATCH_ALERT`) | an | |
| Warnung bleibt stehen (`ADWATCH_ALERT_HOURS`) | 24 | Stunden |
| Änderungen aufbewahren (`ADWATCH_KEEP_DAYS`) | 400 | Tage |
| Konto gilt als lange nicht angemeldet nach (`ADWATCH_IDLE_DAYS`) | 90 | Tage, 1 bis 3650; nur Anzeige |

Der Zugang zum AD ist der unter Verwaltung → Anbindungen, Abschnitt „AD-Zugang“. Ein Name mit
Komma lässt sich nicht eintragen, weil das Portal Listen mit Komma speichert.

## Bekannte Grenzen

Die Tests laufen gegen ein nachgebautes Verzeichnis. Die Abfragen (Gruppe suchen, Mitglieder lesen)
sind dieselben wie im AD-Vergleich und in den AD-Berechtigungen. Von Aufbau und Konfiguration des
Verzeichnisses hängt ab und ist nach der Einrichtung zu prüfen:

- Findet die Prüfung jede eingetragene Gruppe, auch in einer anderen Domäne des Forests?
- Stimmt die Zahl der Mitglieder mit der AD-Verwaltung überein (Benutzerkonten, mit bzw. ohne
  verschachtelte Gruppen)?
- Wie lange dauert die Prüfung bei großen Gruppen?
- Liefert das AD `userAccountControl` und `lastLogonTimestamp`? Steht überall „unbekannt“, fehlt dem
  Dienstkonto das Leserecht auf diese Attribute.
- Kommt nach einer Probeänderung die Warnung bei den Zielen des Monitorings an?
