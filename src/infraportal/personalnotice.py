"""Hinweis an einzelne Personen: Typ und Zustellung für Dokumentation und Git.

Beide Anwendungen melden einer Person einen Vorgang mit einer Zeile und einem Verweis
(Beobachten, gemeldete Fehler, Anträge, neuer Stand, Merge Request). Wohin die Nachricht geht,
entscheidet die Anwendung Monitoring (Standardziel der Person); ``web/default_target.py`` gibt
den Versand als ``Send`` mit. Die Anwendungen dürfen einander nicht importieren, deshalb liegt
das Gemeinsame hier im Kern; ihre Arten (``KIND_…``) bleiben in ``docs/notify.py`` und
``git/notify.py``.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass


class NotifyError(Exception):
    """Versand gescheitert; die Meldung ist ohne Secrets und darf ins Protokoll."""


@dataclass(frozen=True)
class Notice:
    kind: str
    key: str
    """Tag (JJJJ-MM-TT)."""
    title: str
    intro: str
    line: str
    link: str
    """Adresse im Portal, ab ``/``."""


Send = Callable[[int, Notice], bool]
"""Stellt einer Person (Nummer des Benutzers) eine Nachricht zu; False ohne Standardziel."""


def deliver(
    send: Send | None,
    user_ids: Sequence[int],
    notice: Notice,
    *,
    logger: logging.Logger,
    label: str,
) -> None:
    """Stellt jeder Person zu; ein Fehler bei einer stört weder die anderen noch den Aufrufer.

    ``logger`` und ``label`` (Name der Anwendung) bestimmen, wo und wie ein Fehler im Protokoll
    steht. Ohne ``send`` (kein Monitoring) geschieht nichts."""
    if send is None:
        return
    for user_id in user_ids:
        try:
            send(user_id, notice)
        except NotifyError as exc:
            logger.warning("%s: Nachricht nicht zugestellt (%s)", label, exc)
        except Exception as exc:
            logger.error("%s: Nachricht nicht zugestellt (%s)", label, type(exc).__name__)
