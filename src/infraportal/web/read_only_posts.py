"""POST-Wege, die nur lesen (ausgewertet in ``web/middleware.py``)."""

from __future__ import annotations

# POST nur, weil die Eingabe nicht in die Adresse gehört; ändert nichts, ohne Protokoll.
# Wer die Anwendung nicht nutzen darf, scheitert trotzdem an ihrer Anmeldung (SessionGate).
# /news/panel liefert die Leiste der Neuigkeiten und merkt nur beim Aufrufer selbst, dass er
# sie gesehen hat (web/news.py): für jede Rolle, ohne Zeile im Protokoll je Öffnen.
# Der AD-Vergleich hält seine Abfragen selbst im Protokoll fest (adcompare/web/people.py).
READ_ONLY_POSTS = frozenset(
    {
        "/adperm/resolve",
        "/adcompare/personen",
        "/adcompare/personen/export.csv",
        "/news/panel",
    }
)
