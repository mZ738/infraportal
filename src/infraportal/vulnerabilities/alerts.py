"""Alarm „neuer kritischer Fund“ (seit 3.72.0): die Sammelmeldungen eines Abrufs.

Je Abruf und Sachgebiet eine Meldung mit Zahl, den ersten Funden und dem Weg zur gefilterten
Liste. Wer sie bekommt, entscheiden die Abonnements der Benachrichtigungen (Bereich
„Schwachstellen“). Diese Anwendung kennt sie nicht: ``web/apps.py`` gibt ``announce`` mit. Ohne
die Anwendung Monitoring gibt es keine Ziele und damit nichts zu verschicken.

Jeder neue kritische
Fund zählt, nicht nur einer mit bekanntem Exploit.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import urlencode

from ..config import VULNERABILITIES_APP
from ..team_term import TERM
from .config import SEVERITY_CRITICAL
from .repository import NewCritical

logger = logging.getLogger("infraportal.vulnerabilities")

KIND = "portal.vulnerabilities.critical"
"""``type`` der Nachricht an einen Webhook."""
MAX_LINES = 10
"""So viele Funde nennt eine Meldung; der Rest steht als „und N weitere“ darunter."""
_PREFIX = f"/{VULNERABILITIES_APP}"
_TABS = ((False, "manual", "manuelle Behebung"), (True, "auto", "automatische Behebung"))


@dataclass(frozen=True)
class Notice:
    """Die Sammelmeldung eines Abrufs für ein Sachgebiet."""

    team: str
    """Sachgebiet der Server; leer für Funde ohne Sachgebiet (auch Rechner, die das Portal
    nicht kennt)."""
    count: int
    kind: str
    key: str
    """Tag des Abrufs (JJJJ-MM-TT)."""
    title: str
    intro: str
    lines: tuple[tuple[str, str], ...]
    """(Text, Adresse im Portal ab ``/``), höchstens ``MAX_LINES``."""
    more: int
    links: tuple[tuple[str, str], ...]
    """(Text, Adresse im Portal ab ``/``): die Liste der kritischen Funde je Reiter."""


Announce = Callable[[Sequence[Notice]], object]
"""Stellt die Meldungen eines Abrufs allen zu, die das Sachgebiet abonniert haben."""


def _line(item: NewCritical) -> tuple[str, str]:
    text = f"{item.host}: {item.plugin_name}"
    if item.port:
        text += f" (Port {item.port}/{item.protocol})"
    return text, f"{_PREFIX}/hosts/{item.host_id}"


def _notice(team: str, items: Sequence[NewCritical], fetched: datetime) -> Notice:
    count = len(items)
    hosts = len({item.host_id for item in items})
    where = f"{TERM.one} {team}" if team else f"ohne {TERM.one}"
    if count == 1:
        title = f"Schwachstellen: 1 neuer kritischer Fund ({where})"
        what, which = "1 kritischen Fund", "den"
    else:
        title = f"Schwachstellen: {count} neue kritische Funde ({where})"
        what, which = f"{count} kritische Funde", "die"
    on = "1 Server" if hosts == 1 else f"{hosts} Servern"
    links = tuple(
        (
            f"Kritische Funde, {label}",
            f"{_PREFIX}/findings?" + urlencode({"tab": tab, "severity": SEVERITY_CRITICAL}),
        )
        for automatic, tab, label in _TABS
        if any(item.automatic == automatic for item in items)
    )
    return Notice(
        team=team,
        count=count,
        kind=KIND,
        key=fetched.date().isoformat(),
        title=title,
        intro=(
            f"Der Abruf aus dem Security Center vom {fetched:%d.%m.%Y %H:%M} brachte {what} auf"
            f" {on}, {which} der vorige Abruf nicht als kritisch führte."
        ),
        lines=tuple(_line(item) for item in items[:MAX_LINES]),
        more=max(0, count - MAX_LINES),
        links=links,
    )


def notices(found: Sequence[NewCritical], *, fetched: datetime) -> list[Notice]:
    """Je Sachgebiet eine Meldung; ``fetched`` ist der Beginn des Abrufs in der Zeitzone der
    Anzeige. Die Funde stehen nach Server und Name."""
    by_team: dict[str, list[NewCritical]] = {}
    for item in sorted(
        found, key=lambda f: (f.host.casefold(), f.plugin_name.casefold(), f.port, f.plugin_id)
    ):
        by_team.setdefault(item.team, []).append(item)
    return [_notice(team, items, fetched) for team, items in sorted(by_team.items())]


def announce(send: Announce, batch: Sequence[Notice]) -> None:
    """Für den Thread nach dem Abruf: Ein Fehler der Zustellung endet im Protokoll.

    Nur der Typ: Die Meldung einer Bibliothek kann Adresse oder Kopfzeilen wiederholen."""
    try:
        send(batch)
    except Exception as exc:
        logger.error("Schwachstellen: Alarm nicht zugestellt (%s)", type(exc).__name__)
