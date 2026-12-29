# AD-Berechtigungen

Anwendung des Portals unter `/adperm/`: Mitgliedschaften in AD-Gruppen beantragen. Das
Portal legt jeden Auftrag als CSV-Datei ab. Umsetzen muss ihn ein eigenes Skript oder eine andere
Anwendung, die diese Dateien abholt; sie gehört nicht zum Portal. Am AD selbst ändert das Portal
nichts, es liest nur.

Einstellungen: [konfiguration.md](konfiguration.md), Rollen: [betrieb.md](betrieb.md).

## Einrichten

1. **AD-Zugang** unter Verwaltung > Portal > Anbindungen, Abschnitt „AD-Zugang“: `AD_BIND_USER` (als
   UPN, `benutzer@firma.example`, oder `DOMÄNE\Benutzer`) und `AD_BIND_PASSWORD`. Der Benutzer
   braucht nur Leserechte in allen Mandanten-Domänen. Angemeldet wird ausschließlich über LDAPS:
   Port 636 für die Domäne, 3269 für den Global Catalog. Verfahren ist als Vorgabe Negotiate
   (`AD_BIND_METHOD=negotiate`): Kerberos, sonst NTLM, jeweils mit Channel Binding. Das geht auch in
   Domänen, die dem Benutzer nur über eine Vertrauensstellung trauen, und bei Domänencontrollern,
   die LDAP Channel Binding verlangen. Der Simple Bind (`AD_BIND_METHOD=simple`) klappt nur in der
   eigenen Domäne des Benutzers; andere lehnen ihn mit `LDAPInvalidCredentialsResult` ab, in der
   Antwort des Domänencontrollers steht `data 52e`. Der Server des Portals muss beide Ports der
   Domänencontroller erreichen und deren Zertifikat vertrauen. Sonst die ausstellende CA als PEM in
   `AD_CA_FILE` angeben.
2. **Ablage**: `AD_CSV_PATH_ADD` und `AD_CSV_PATH_REMOVE` nennen je
   eine `.csv`-Datei als Vorlage für den Dateinamen (siehe „Ablauf“, Schritt 4).
   - **Auf einer Freigabe** (`\\server\freigabe\…`) schreibt das Portal per SMB 2/3 **mit dem
     AD-Benutzer** aus Schritt 1, nicht mit dem Konto, unter dem es läuft. Der AD-Benutzer braucht
     dort Schreibrecht. Signieren ist Pflicht, verschlüsselt wird, sobald Server oder Freigabe es
     verlangen. `AD_BIND_USER` muss dafür ein UPN oder `DOMÄNE\Benutzer` sein, kein `CN=…`. Der
     Server des Portals muss Port 445 des Dateiservers erreichen. Jede Ablage baut eine eigene
     Verbindung auf und schließt sie wieder.
   - **DFS-Pfade** (`\\domäne\namensraum\…`) gehen auch: Die Anmeldedaten gehen dann auch an den
     Dateiserver, auf den der Namensraum weiterleitet. Rechte auf den Ordnern über dem Zielordner
     braucht der AD-Benutzer nicht.
   - **Ein lokaler Pfad** wird direkt geschrieben; dafür braucht das Konto des Portals Schreibrecht.
3. **Konfiguration** im Portal: **Verwaltung → AD-Berechtigungen** (nur Admins).
   Dort stehen Mandanten (Name, Domäne, Mandant-Nr), je Mandant Applikationen und je Applikation
   AD-Gruppen. „AD prüfen“ testet je
   Mandant die Anmeldung. Der Name eines Mandanten kommt aus der gemeinsamen
   [Vorschlagsliste Mandant](vorschlagslisten.md); neue Namen werden dort
   ergänzt, und Umbenennen in der Liste zieht die AD-Mandanten mit. Kommas sind im Namen nicht
   erlaubt. Mandanten und Applikationen sind zugeklappt und nennen im Kopf, wie viele
   Applikationen und AD-Gruppen sie haben; „Alle aufklappen“ öffnet alles. Nach einer Änderung
   bleibt der bearbeitete Eintrag offen. Jede Applikation hat ein **Team** aus
   der gemeinsamen Vorschlagsliste: Pflicht beim Hinzufügen, änderbar an der aufgeklappten
   Applikation. Es bestimmt, wer die Applikation und ihre Aufträge sieht, wenn Benutzer auf
   Teams eingeschränkt sind.
   Hat eine ältere Applikation noch keins, zeigt ihr Kopf „Team fehlt“.
4. **AD-Kontoname je Benutzer** unter Verwaltung → Benutzer, Spalte „Anwendungen“, Feld „AD-Konto“.
   Er steht als `StartUser` in der CSV. Ohne ihn kann ein Benutzer keine Aufträge senden.
5. **Rechte** je Benutzer unter Verwaltung → Benutzer: Benutzer (darf beantragen), Nur-Lesen (sieht
   Gruppen, Mitglieder und Aufträge) oder kein Zugriff.

## Ablauf

1. Mandant → Applikation → AD-Gruppe wählen. Die Mitglieder der Gruppe erscheinen rekursiv über
   verschachtelte Gruppen, auch Konten aus vertrauten Domänen (Foreign Security Principals, über
   ihre SID im Global Catalog). Rechnerkonten zählen nicht. Mitglieder, die nur über eine
   verschachtelte Gruppe drin sind, stehen orange; beim Darüberfahren erscheinen Gruppe und
   Domäne.
2. Hinzufügen oder Entfernen wählen, Benutzer eingeben, einen pro Zeile, als Kontoname oder
   „Vorname Nachname“ bzw. „Nachname, Vorname“. Mit JavaScript prüft die Seite die Eingabe beim
   Tippen und zeigt schon dort, wenn sich nichts ändern würde: „schon Mitglied“ beim Hinzufügen,
   „kein Mitglied“ beim Entfernen. Die Mitglieder dafür werden bis zu 60 Sekunden
   zwischengespeichert; beim Senden fragt das Portal das AD immer frisch. Ohne JavaScript prüft der
   Server beim Senden und nennt dasselbe im Ergebnis.
3. **Senden**: Jede Zeile wird aufgelöst – exakter Kontoname zuerst in der Domäne, dann im Global
   Catalog, sonst über Vor-/Nachname. **Mehrdeutige Treffer werden nie automatisch gewählt**, sie
   erscheinen mit den Kandidaten. Abgelegt wird nur, was sich ändert: beim Hinzufügen nur
   Nicht-Mitglieder, beim Entfernen nur direkte Mitglieder. Wer nur über eine verschachtelte
   Gruppe Mitglied ist, steht unter „Nicht entfernbar“ und kommt nicht in die CSV: Entfernen
   wirkt nur in der Gruppe, in der das Konto direkt steht. Die Prüfung beim Tippen zeigt das
   schon vorher.
4. Die CSV entsteht als `<Name>_JJJJMMTT_hhmmss.csv` neben dem konfigurierten Dateinamen, in
   UTF-8 mit BOM, alle Werte in Anführungszeichen, Zeilenende CRLF, mit den Spalten `UserName`,
   `Mandant`, `Mandant-Nr`, `ADGroup`, `Action`, `StartUser`. Das ist das
   Format, das das abnehmende Skript liest; `Import-Csv` der PowerShell liest es ohne Angaben.
5. Jeder Auftrag steht unter **Aufträge**, per API unter `GET /api/v1/adperm/orders` und mit
   Benutzer und Adresse im Änderungsprotokoll.

## Ist der Auftrag umgesetzt?

Die Spalte **Stand im AD** der Liste „Aufträge“ zeigt, ob das AD schon hergibt, was beantragt
wurde. Ein Hintergrundlauf fragt dafür alle 30 Minuten die Mitglieder der Gruppen ab, zu denen es
offene Aufträge gibt:

| Anzeige | Bedeutung |
|---|---|
| offen | noch nicht im AD zu sehen |
| umgesetzt am … | hinzugefügt: das Konto ist direktes Mitglied; entfernt: es ist keins mehr. Der Zeitpunkt ist der der Feststellung, nicht der der Änderung |
| nach … Stunden nicht umgesetzt | eine Prüfung nach Ablauf der Frist fand die Änderung nicht vor |
| nicht prüfbar | mit Grund: Domäne nicht eindeutig, Gruppe im AD nicht gefunden oder nicht rechtzeitig geprüft |

- Die Frist steht unter Verwaltung → AD-Berechtigungen („Auftrag gilt als nicht umgesetzt nach“,
  `AD_ORDER_LATE_HOURS`, Vorgabe 24, höchstens 240 Stunden). 0 schaltet die Prüfung aus.
- Es ist nur eine Anzeige. Eine Nachricht verschickt das Portal nicht, und an das AD schreibt es
  auch hier nichts.
- Geprüft wird ein Auftrag bis 14 Tage nach dem Senden und nur, bis er umgesetzt ist, nach Ablauf
  der Frist noch alle zwölf Stunden. Ein Lauf liest höchstens 40 Gruppen; weitere sind im nächsten
  Lauf zuerst dran.
- Ein späterer Auftrag für dasselbe Konto und dieselbe Gruppe mit der anderen Aktion löst den
  früheren ab: Dieser wird nicht weiter geprüft.
- Antwortet das AD nicht, bleibt der alte Stand mit dem Zeitpunkt der letzten Prüfung stehen, und
  „nicht umgesetzt“ wird daraus nicht. Der Lauf „Prüfung der AD-Aufträge“ steht unter
  Info → Letzte Läufe.
- Ein Auftrag merkt sich die Domäne, an die er ging. Fehlt sie, nimmt das Portal die des Mandanten
  mit demselben Namen und derselben Mandant-Nr, sonst heißt der Auftrag „nicht prüfbar“.

## Mandant-Nr und Verweise

Die Mandant-Nr trägt ein Admin beim Anlegen des Mandanten ein; sie ist Pflicht. Sie lässt sich
berichtigen: Verwaltung → AD-Berechtigungen, Mandant aufklappen, **Mandant-Nr** ändern,
**Speichern**. Die neue Nummer gilt ab dem nächsten Auftrag; geschriebene CSV-Dateien und die Liste
der Aufträge behalten die alte. Alte und neue Nummer stehen im Änderungsprotokoll. Haben zwei
Mandanten dieselbe Nummer, weist die Seite darauf hin.

**Suche und Verweise:** Die [Suche](suche.md) findet die Gruppen aus der Auswahl (Mandant →
Applikation → AD-Gruppe) nach Gruppe, Applikation und Mandant und öffnet das Auftragsformular
mit dieser Auswahl. Das AD selbst und die Aufträge durchsucht sie nicht. In Aufgaben und
Notizen verweist `#adperm/groups/12` auf eine Gruppe der Auswahl
([aufgaben.md](aufgaben.md#verweise-mit-)). Ist im Formular eine Gruppe gewählt, steht
darunter „Aufgaben, die hierauf verweisen“ mit dem Knopf „Aufgabe anlegen“. Treffer und
Verweis folgen dem Team der Applikation. Die Nummer gehört zum Eintrag in der Auswahl:
Wird die Gruppe dort gelöscht und neu angelegt, bleibt ein alter Verweis Text.

## Rollen

Admins dürfen alles. Für alle anderen gilt die Rolle in dieser Anwendung (Verwaltung → Benutzer):
„Benutzer“ liest und schreibt, „Nur-Lesen“ liest, „Kein Zugriff“ sieht die Anwendung nicht.
Einzelheiten: [betrieb.md](betrieb.md), „Rolle je Anwendung“.

## Änderungsprotokoll

Jede gelungene Aktion steht mit Namen und Ziel im Änderungsprotokoll (Verwaltung →
Änderungsprotokoll): „AD-Auftrag senden“ mit Aktion und Gruppe. Mandanten, Applikationen und AD-Gruppen pflegt ein Admin unter Verwaltung →
AD-Berechtigungen; auch das steht dort. Abgewiesene und gescheiterte Anfragen stehen mit
Methode und Pfad darin.

## API

| Endpunkt | Wirkung |
|---|---|
| `GET /api/v1/adperm/orders` | Aufträge lesen, je Auftrag mit `state` (`open`, `done`, `late`, `unknown`), `done_at`, `checked_at` und `domain` |

Anmeldung, Tokens und Antworten: [api.md](api.md).

## Bekannte Grenzen

Die Tests laufen gegen den Test-Server von `ldap3` und nachgebaute Gegenstellen. Von Version und
Konfiguration des Verzeichnisses und des Dateiservers hängen diese Punkte ab:

- **Anmeldeverfahren:** In Domänen, die nicht die des Kontos sind, lehnt ein Domänencontroller den
  Simple Bind mit `data 52e` ab; verlangt er Channel Binding, scheitert NTLM ohne dieses mit
  `data 80090346`.
- **Suche über die SID:** Der Test-Server kann den Binärvergleich auf `objectSid` nicht, die Suche
  ist deshalb nur am gesendeten Filter geprüft.
- **Freigabe:** Ob ein Schreiben über DFS gelingt, hängt von den Rechten des AD-Benutzers auf dem
  Zielordner ab. Aus dem Container braucht es bei eingeschränktem NTLM Kerberos und damit
  zusätzlich `gssapi`. Gleichzeitige Schreiber auf dieselbe Datei sind nicht geprüft.

- **Gleiche Kontonamen in mehreren Domänen:** Ob jemand schon Mitglied ist, vergleicht das Portal
  über den Kontonamen, nicht über die SID. Gibt es denselben Kontonamen in zwei Domänen des
  Forests, kann die Vorschau „schon Mitglied“ für das falsche Konto zeigen; der Auftrag entsteht
  dann nicht.
- **Stand im AD:** Auch ob ein Auftrag umgesetzt ist, vergleicht das Portal über den Kontonamen.
  Mitglieder aus einer anderen Domäne, die sich nicht nachschlagen lassen, sieht es nicht: Ein
  Hinzufügen bleibt dann „nicht umgesetzt“, ein Entfernen gälte als umgesetzt.
- **Samba als Domänencontroller:** Negotiate scheitert dort mit `invalidCredentials, data 57`.
  `pyspnego` sendet bei NTLM ohne Signatur einen Sitzungsschlüssel von 1 Byte, den Windows
  annimmt und Samba ablehnt. Für den Dienstbenutzer hilft `AD_BIND_METHOD=simple`; die
  Anmeldung der Benutzer mit dem AD-Konto geht gegen Samba nicht.
  Die Fehlermeldung (auch im Verbindungstest) nennt bei `data 57` diesen Ausweg:
  Anmeldeverfahren „Simple Bind“, das über LDAPS (636/3269) läuft.
- Mitglieder, die eine Gruppe nur als primäre Gruppe haben (üblich bei „Domänen-Benutzer“),
  stehen im AD nicht in `member`. Das Portal zeigt sie nicht; als Zugangsgruppe der Anmeldung
  taugt eine solche Gruppe deshalb nicht.
- Die Suche nach einem Benutzer findet neben Konto- und Anzeigename auch die UPN
  (`anna.muster@example.com`), wenn sie vom Kontonamen abweicht.
- `ldap3` 2.9.1 (LGPL-3.0) hat seit 2021 kein stabiles Release; es ist fest gepinnt. Für Negotiate
  liefert `pyspnego` (MIT, ohnehin Abhängigkeit von `smbprotocol`) die Anmeldedaten, `ldap3` nur
  den Transport; unter Windows über die Windows-Anmeldung (SSPI), im Container über das NTLM von
  `pyspnego` (Kerberos bräuchte dort zusätzlich `gssapi`). `pyasn1` ist auf 0.6.5 gepinnt, weil
  `ldap3` dort veraltete
  Namen benutzt (Warnung `tagMap is deprecated`).
- Höchstens 200 Zeilen je Auftrag, höchstens 2000 verschachtelte Gruppen je Auflösung.
- Die SMB-Ablage nutzt `smbprotocol` 1.17.0 (MIT).
