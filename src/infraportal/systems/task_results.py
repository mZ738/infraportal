"""Ergebniscodes geplanter Aufgaben im Klartext (seit 3.1.0).

Die Aufgabenplanung meldet als letztes Ergebnis entweder einen eigenen Code (``SCHED_S_*``,
``SCHED_E_*``), einen Windows-Fehler als HRESULT (``0x8007....``), einen NTSTATUS des beendeten
Programms (``0xC000....``) oder schlicht den Rückgabewert des Programms. Die Liste nennt die
Codes, die im Betrieb vorkommen; alles andere bleibt bei der Zahl.
"""

from __future__ import annotations

TITLES: dict[int, str] = {
    0x0: "erfolgreich",
    # Kleine Codes sind der Rückgabewert des Programms (gemessen: „exit 3“ steht als
    # 3 da). Windows-Programme geben oft den Windows-Fehler gleicher Nummer zurück; deshalb der
    # Hinweis in Klammern, nicht als Aussage.
    0x1: "Rückgabewert 1 des Programms",
    0x2: "Rückgabewert 2 des Programms (als Windows-Fehler: Datei nicht gefunden)",
    0x3: "Rückgabewert 3 des Programms (als Windows-Fehler: Pfad nicht gefunden)",
    0x5: "Rückgabewert 5 des Programms (als Windows-Fehler: Zugriff verweigert)",
    0xFFFFFFFF: "Rückgabewert -1 des Programms",
    0x41300: "bereit",
    0x41301: "läuft gerade",
    0x41302: "deaktiviert",
    0x41303: "noch nicht gelaufen",
    0x41304: "keine weiteren Läufe geplant",
    0x41305: "nicht geplant (Eigenschaften fehlen)",
    0x41306: "beendet (von Hand oder durch die Laufzeitgrenze)",
    0x41307: "keine gültigen Auslöser",
    0x41308: "nur Ereignis-Auslöser",
    0x4131B: "nicht alle Auslöser aktiv",
    0x4131C: "Anmelderecht als Stapelverarbeitung fehlt",
    0x41325: "in der Warteschlange",
    0x8004130F: "Kontoangaben der Aufgabe fehlen",
    0x8004131F: "eine Instanz der Aufgabe läuft schon",
    0x80041323: "Aufgabenplanung ausgelastet",
    0x80041326: "Aufgabe ist deaktiviert",
    0x80070002: "Datei nicht gefunden",
    0x80070003: "Pfad nicht gefunden",
    0x80070005: "Zugriff verweigert",
    0x8007010B: "Arbeitsordner ungültig",
    0x800704DD: "Konto nicht angemeldet",
    0x8007052E: "Anmeldung fehlgeschlagen (Konto oder Passwort)",
    0x80070569: "Anmeldeart nicht erlaubt (Recht „Anmelden als Stapelverarbeitungsauftrag“ fehlt)",
    0x800710E0: "vom Operator oder Administrator abgelehnt",
    0xC0000005: "Programm abgestürzt (Zugriffsverletzung)",
    0xC000013A: "Programm abgebrochen (Strg+C oder Abmeldung)",
    0xC0000142: "Programm konnte nicht starten (DLL-Initialisierung)",
}

# Erfolgs- und Zustandscodes des Taskplaners (WinError.h, SCHED_S_*): kein Fehler der letzten
# Ausführung. SCHED_S_TASK_TERMINATED (0x41306, vom Benutzer oder durch die Laufzeitgrenze
# beendet) zählt als Fehler: Die Aufgabe ist nicht zu Ende gelaufen.
OK_RESULTS = frozenset(
    {
        0x0,
        0x41300,  # bereit
        0x41301,  # läuft
        0x41302,  # deaktiviert
        0x41303,  # noch nicht gelaufen
        0x41304,  # keine weiteren Läufe
        0x41305,  # nicht geplant
        0x41307,  # keine gültigen Auslöser
        0x41308,  # Ereignis-Auslöser
        0x4131B,  # nicht alle Auslöser aktiv
        0x4131C,  # Anmelderecht als Stapelverarbeitung fehlt
        0x41325,  # in der Warteschlange
    }
)


def is_ok(code: int) -> bool:
    return (code & 0xFFFFFFFF) in OK_RESULTS


_PROGRAM_EXIT_LIMIT = 0x10000
"""Darunter ist ein unbekannter Code fast immer der Rückgabewert des Programms selbst."""


def title(code: int | None) -> str:
    """Bedeutung des Codes oder leer, wenn sie nicht bekannt ist."""
    if code is None:
        return ""
    value = code & 0xFFFFFFFF
    known = TITLES.get(value)
    if known:
        return known
    if value < _PROGRAM_EXIT_LIMIT:
        return f"Rückgabewert {value} des Programms"
    return ""
