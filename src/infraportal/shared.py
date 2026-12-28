"""Was den Neuaufbau der Anwendung überlebt (seit 2.10.0).

Das Speichern einer Einstellung baut die Anwendung im laufenden Prozess neu auf. Bis 2.9.0
entstanden dabei auch die Zähler der Anmeldesperre und die Sperren der Hintergrundläufe neu: Die
Fehlversuche begannen von vorn, und ein laufender Abfrage- oder Scannerlauf lief neben einem neu
gestarteten weiter. Objekte aus ``keep`` gibt es je Datenbank und Name genau einmal im Prozess.

Hierher gehört nur, was keine Einstellung enthält: Zähler, Sperren, Merker. Alles andere soll nach
dem Speichern mit den neuen Werten neu entstehen.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path

_guard = threading.Lock()
_objects: dict[tuple[str, str], object] = {}


def keep[T](database_path: Path, name: str, factory: Callable[[], T]) -> T:
    """Das Objekt dieses Namens für diese Datenbank; beim ersten Aufruf aus ``factory``."""
    key = (str(Path(database_path).resolve()), name)
    with _guard:
        if key not in _objects:
            _objects[key] = factory()
        return _objects[key]  # type: ignore[return-value]


def forget(database_path: Path) -> None:
    """Vergisst alles zu einer Datenbank (Tests, die einen Neustart des Prozesses nachstellen)."""
    prefix = str(Path(database_path).resolve())
    with _guard:
        for key in [key for key in _objects if key[0] == prefix]:
            del _objects[key]
