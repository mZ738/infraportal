# Prüfskripte für größere Releases

Zwei Skripte, die mehr prüfen als die Tests, aber zu lange laufen oder zu viel Zufall enthalten,
um bei jedem Testlauf mitzulaufen. Sie arbeiten gegen eine frische Datenbank im Temp-Ordner und
ändern nichts an einer Installation.

| Skript | Prüft | Dauer | Ergebnis mit 2.8.x |
|---|---|---|---|
| `seiten_fuzz.py` | grast die Seiten des Portals ab und sendet jede Adresse und jedes Formular mit Störwerten (leer, sehr lang, Ziffern außerhalb von ASCII, Sonderzeichen); Fund ist jede Ausnahme im Server und jeder Status ab 500 | rund 5 Minuten, 19.000 Anfragen | zwei Funde, behoben in 2.8.1 |
| `last.py` | echter Server auf `127.0.0.1`: 24 Threads schreiben und lesen 20 s lang gleichzeitig; danach derselbe Ansturm mit hartem Abbruch des Prozesses, Integritätsprüfung und Neustart | rund 1 Minute | 3.833 Anfragen, einmal `database is locked`; nach dem Abbruch Integrität ok |

```
PYTHONPATH="src;." python deploy/pruefung/seiten_fuzz.py     # Linux: PYTHONPATH=src:.
PYTHONPATH=src python deploy/pruefung/last.py
```

Beide brauchen `.[dev]` und laufen aus dem Wurzelordner des Repos, weil sie Hilfen aus `tests/`
benutzen. Ein Fund wird behoben und bekommt einen Test; die Skripte selbst sind kein Ersatz dafür.

Dauerhaft in den Tests liegen dagegen `tests/kern/test_routen_matrix.py` (jede Route gegen Anmeldung,
Rolle und CSRF-Token) und `tests/kern/test_fuzz_eingaben.py` (zufällige Eingaben an die Parser).
