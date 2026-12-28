# Neuigkeiten

Kurze Beiträge über Neuerungen im Portal und in seinen Anwendungen. Sie ergänzen die
Release-Notizen (Info → Release-Notizen): Dort steht jede Änderung je Version, hier steht, was
Admins den Benutzern eigens mitteilen wollen.

## Wo sie stehen

- **Runder Knopf ganz links in der Leiste oben**, auf jeder Seite, vor „Portal“. Er ist immer da,
  auch solange es noch keinen Beitrag gibt.
  - Mit ungelesenen Beiträgen ist er mit einem Verlauf von Pink nach Bernstein gefüllt und
    trägt eine Plakette mit ihrer Zahl (ab 100: „99+“). Der Zustand hängt damit nicht allein
    an der Farbe.
  - Ohne ungelesene Beiträge steht er zurückhaltend in den Farben der Leiste, ohne Plakette.
  - Screenreader lesen „Neuigkeiten: 3 neue Beiträge“ oder „Neuigkeiten: keine neuen Beiträge“.
- **Ein Klick öffnet eine Leiste von links** mit den fünf neuesten Beiträgen und dem Link „Alle
  Neuigkeiten“. Esc, „Schließen“ und ein Klick daneben schließen sie, der Fokus kehrt zum Knopf
  zurück. Ohne JavaScript ist der Knopf ein Link auf die Seite.
- **Seite `/news`**: alle Beiträge, neueste zuerst, 20 je Seite, mit Filter nach Thema. Der Filter
  nennt nur Themen, zu denen es für den Benutzer sichtbare Beiträge gibt, mit ihrer Anzahl.

Eine Kachel bei den Anwendungen der Startseite gibt es nicht; Neuigkeiten sind keine Anwendung.

## Wer schreibt

Nur Admins. Auf der Seite `/news` stehen für sie „Neuer Beitrag“ und an jedem Beitrag
„Bearbeiten“ und „Löschen“ (mit Bestätigung). „Neuer Beitrag“ steht für sie auch oben in der
geöffneten Leiste. Ein eigenes Recht gibt es nicht.

| Feld | Regel |
|---|---|
| Thema | „Portal allgemein“ oder eine eingeschaltete Anwendung, mit ihrem Titel aus der Verwaltung |
| Titel | Pflicht, höchstens 120 Zeichen |
| Text | Pflicht, höchstens 4000 Zeichen |

Der Text nutzt dieselbe einfache Auszeichnung wie die Release-Notizen: Leerzeile für einen neuen
Absatz, Zeilen mit `- ` für eine Aufzählung, `**fett**`, Code in Backticks und Links als
`[Text](https://…)`. Alles andere erscheint so, wie es eingegeben wurde; HTML wird nicht
ausgeführt. Bilder gibt es nicht.

- **Veröffentlichen** zeigt den Beitrag sofort allen, die ihn sehen dürfen.
- **Als Entwurf speichern** zeigt ihn nur Admins, mit der Marke „Entwurf“. Bei einem schon
  veröffentlichten Beitrag nimmt es ihn zurück.
- Ein veröffentlichter Beitrag behält beim Ändern sein Datum und gilt für niemanden erneut als
  neu. Ein zurückgenommener Beitrag bekommt beim nächsten Veröffentlichen ein neues Datum.

## Wer was sieht

| Beitrag | sieht |
|---|---|
| Thema „Portal allgemein“, veröffentlicht | jeder angemeldete Benutzer |
| Thema einer Anwendung, veröffentlicht | wer diese Anwendung öffnen darf (dieselbe Prüfung wie für ihre Kachel auf der Startseite), und Admins |
| Entwurf | nur Admins |
| Thema einer inzwischen ausgeschalteten Anwendung | nur Admins |

Das gilt überall gleich: auf der Seite, in der Leiste, im Zähler am Knopf, im Filter und in der
[Suche](suche.md) über alle Anwendungen, die Titel und Text der Beiträge durchsucht. Wer die
Seite mit dem Thema einer Anwendung aufruft, die er nicht öffnen darf (`/news?thema=…`), bekommt
seine gewöhnliche Liste.

## Was „neu“ heißt

Ein veröffentlichter Beitrag ist für einen Benutzer neu, bis er die Leiste geöffnet oder die Seite
`/news` aufgerufen hat. Das Portal merkt je Benutzer einen Zeitpunkt „zuletzt gesehen“; neu ist,
was danach veröffentlicht wurde.

- Bei dem Aufruf, der die Beiträge als gesehen merkt, tragen sie die Marke „Neu“ noch.
- Beiträge, die vor dem Anlegen des Kontos veröffentlicht wurden, sind nicht neu.
- Eigene Beiträge sind für den Verfasser nicht neu.
- Die Leiste merkt „gesehen“ nur mit dem Formular-Token der Sitzung (POST). Ein Link aus einer
  E-Mail oder von einer fremden Seite kann das nicht auslösen.

## Änderungsprotokoll

Jede gelungene Änderung steht mit dem Namen des Admins im Änderungsprotokoll, in derselben
Transaktion wie die Änderung selbst:

| Aktion | Ziel |
|---|---|
| Neuigkeit anlegen | `#<Nummer> <Titel> (<Thema>, veröffentlicht oder Entwurf)` |
| Neuigkeit ändern | wie oben, mit dem Stand nach der Änderung |
| Neuigkeit löschen | wie oben, mit dem Stand vor dem Löschen |

Ein Versuch ohne Admin-Rolle steht dort als „abgewiesen“. Das Öffnen der Leiste und der Seite
steht nicht im Protokoll.

## Technik

- Tabellen `news_posts` und `news_seen` (Migration 124); die Marke „zuletzt gesehen“ verschwindet
  mit dem Konto.
- Routen: `GET /news`, `POST /news/panel` (Fragment für die Leiste), `GET` und `POST`
  `/admin/news/new` und `/admin/news/<Nummer>/edit`, `POST /admin/news/<Nummer>/delete`.
- Die Leiste lädt `static/news.js` per `fetch` vom Portal selbst. Dafür erlaubt die
  Content-Security-Policy der Portalseiten nach der Anmeldung `connect-src 'self'`
  ([sicherheit.md](sicherheit.md)); die Anwendungen erlaubten das schon.
- Je Seitenaufruf kostet der Knopf eine Zählabfrage. Die Beiträge selbst lädt erst der Klick.

## Grenzen

Keine Bilder, keine Kommentare, kein Versand per E-Mail oder Push, kein Anheften, keine Marken
„Neu“ an den Kacheln der Startseite.
