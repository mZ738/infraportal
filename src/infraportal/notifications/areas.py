"""Bereiche, die man abonnieren kann, und wie ein Abonnement die Alarme trifft (seit 3.44.0).

Jeder abonnierbare Alarm trägt ``bereich`` (monitoring/rules.py) und, wo bekannt,
``sachgebiet`` und ``mandanten``. Eine Auswahl einzelner Einträge trifft die Kennung, die der
Bereich ohnehin trägt (``server_id``, ``certificate_id`` …); Lizenzen und Zugänge tragen dafür
``objekt``. Matcher entstehen nur aus Werten der eigenen Tabellen, mit maskierten Zeichen.

Seit 3.72.0 gibt es daneben Bereiche, die ein **Ereignis** melden (``Area.event``): Dafür gibt
es keinen Alarm in Prometheus; das Portal stellt die Nachricht selbst zu (``events.py``).
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from ..config import (
    ADWATCH_APP,
    AUTOMIC_APP,
    CERTIFICATES_APP,
    LICENSES_APP,
    MONITORING_APP,
    SAP_APP,
    SYSTEMS_APP,
    VULNERABILITIES_APP,
)
from ..monitoring.rules import (
    AREA_AD,
    AREA_AUTOMIC,
    AREA_CERTIFICATES,
    AREA_LICENSES,
    AREA_PUSH,
    AREA_SAP,
    AREA_SECURITY,
    AREA_SERVER,
    AREA_TITLES,
)
from ..team_term import filled

AREA_VULNERABILITIES = "schwachstellen"
"""Seit 3.72.0: Alarm „neuer kritischer Fund“ der Anwendung Schwachstellen."""

MAX_CHOICES = 2000
"""Höchstens so viele Einträge in einer Auswahl; mehr hat keine Installation des Portals."""

Choices = Callable[[sqlite3.Connection], list[tuple[str, str]]]


def _rows(sql: str) -> Choices:
    def read(conn: sqlite3.Connection) -> list[tuple[str, str]]:
        return [
            (str(row[0]), str(row[1]))
            for row in conn.execute(sql, (MAX_CHOICES,)).fetchall()
            if str(row[0])
        ]

    return read


@dataclass(frozen=True)
class Selection:
    """Eine Art Eintrag, die man in einem Bereich auswählen kann."""

    kind: str
    title: str
    label: str
    """Label des Alarms, das den Eintrag trägt."""
    value: str
    """Wert des Labels aus der Kennung; ``{}`` steht für die Kennung."""
    choices: Choices
    split: str = ""
    """Kennung aus zwei Labels (``domain\\gruppe``): Trenner; dann eine Route je Eintrag."""
    second_label: str = ""

    def matchers(self, keys: Sequence[str]) -> list[list[str]]:
        """Matcher-Listen für die gewählten Kennungen; jede Liste ist eine eigene Route."""
        if not keys:
            return []
        if self.split:
            routes = []
            for key in keys:
                first, _, second = key.partition(self.split)
                routes.append(
                    [
                        f'{self.label}="{quote(first)}"',
                        f'{self.second_label}="{quote(second)}"',
                    ]
                )
            return routes
        values = [self.value.format(key) for key in keys]
        if len(values) == 1:
            return [[f'{self.label}="{quote(values[0])}"']]
        pattern = "|".join(regex_escape(v) for v in values)
        return [[f'{self.label}=~"{quote(pattern)}"']]


@filled("event")
@dataclass(frozen=True)
class Area:
    key: str
    title: str
    app: str
    """Anwendung, deren Leserecht das Abonnement voraussetzt."""
    selections: tuple[Selection, ...]
    tenants: bool
    """Ob die Alarme des Bereichs ``mandanten`` tragen (Server, Zertifikate)."""
    event: str = ""
    """Seit 3.72.0: Der Bereich meldet ein Ereignis statt eines Alarms; der Satz beschreibt es
    im Formular. Das Portal stellt die Nachricht selbst zu, sobald das Ereignis eintritt: keine
    Route im Alertmanager, keine Erinnerung, keine Entwarnung, keine Wochenübersicht."""

    def selection(self, kind: str) -> Selection | None:
        return next((s for s in self.selections if s.kind == kind), None)


_SERVER = Selection(
    "server",
    "Server",
    "server_id",
    "{}",
    _rows("SELECT id, name FROM systems ORDER BY name COLLATE NOCASE LIMIT ?"),
)

AREAS: dict[str, Area] = {
    area.key: area
    for area in (
        Area(
            AREA_LICENSES,
            AREA_TITLES[AREA_LICENSES],
            LICENSES_APP,
            (
                Selection(
                    "lizenz",
                    "Lizenzen",
                    "objekt",
                    "lizenz-{}",
                    _rows(
                        "SELECT id, product FROM licenses ORDER BY product COLLATE NOCASE LIMIT ?"
                    ),
                ),
                Selection(
                    "pool",
                    "Pools",
                    "pool",
                    "pool-{}",
                    _rows(
                        "SELECT id, name FROM license_pools ORDER BY name COLLATE NOCASE LIMIT ?"
                    ),
                ),
                Selection(
                    "zugang",
                    "Zugänge",
                    "objekt",
                    "zugang-{}",
                    _rows("SELECT id, name FROM credentials ORDER BY name COLLATE NOCASE LIMIT ?"),
                ),
            ),
            tenants=False,
        ),
        Area(
            AREA_CERTIFICATES,
            AREA_TITLES[AREA_CERTIFICATES],
            CERTIFICATES_APP,
            (
                Selection(
                    "zertifikat",
                    "Zertifikate",
                    "certificate_id",
                    "{}",
                    _rows(
                        "SELECT id, COALESCE(NULLIF(common_name, ''), subject) AS label"
                        " FROM certificates ORDER BY label COLLATE NOCASE LIMIT ?"
                    ),
                ),
                _SERVER,
            ),
            tenants=True,
        ),
        Area(
            AREA_AUTOMIC,
            AREA_TITLES[AREA_AUTOMIC],
            AUTOMIC_APP,
            (
                Selection(
                    "job",
                    "Jobs",
                    "name",
                    "{}",
                    _rows(
                        "SELECT DISTINCT name, name FROM automic_runs"
                        " ORDER BY name COLLATE NOCASE LIMIT ?"
                    ),
                ),
            ),
            tenants=False,
        ),
        Area(
            AREA_PUSH,
            AREA_TITLES[AREA_PUSH],
            MONITORING_APP,
            (
                Selection(
                    "pruefung",
                    "Prüfungen",
                    "id",
                    "{}",
                    _rows("SELECT id, name FROM push_checks ORDER BY name COLLATE NOCASE LIMIT ?"),
                ),
                Selection(
                    "zulieferer",
                    "Meldender Rechner",
                    "collector",
                    "{}",
                    _rows(
                        "SELECT DISTINCT collector, collector FROM push_checks"
                        " WHERE collector <> '' ORDER BY collector COLLATE NOCASE LIMIT ?"
                    ),
                ),
            ),
            tenants=False,
        ),
        Area(AREA_SERVER, AREA_TITLES[AREA_SERVER], SYSTEMS_APP, (_SERVER,), tenants=True),
        Area(AREA_SECURITY, AREA_TITLES[AREA_SECURITY], SYSTEMS_APP, (_SERVER,), tenants=True),
        Area(
            AREA_AD,
            AREA_TITLES[AREA_AD],
            ADWATCH_APP,
            (
                Selection(
                    "gruppe",
                    "Gruppen",
                    "domain",
                    "{}",
                    _rows(
                        "SELECT domain || '\\' || name, domain || '\\' || name FROM adwatch_groups"
                        " ORDER BY domain, name COLLATE NOCASE LIMIT ?"
                    ),
                    split="\\",
                    second_label="group",
                ),
            ),
            tenants=False,
        ),
        Area(
            AREA_SAP,
            AREA_TITLES[AREA_SAP],
            SAP_APP,
            (
                Selection(
                    "system",
                    "Systeme",
                    "sid",
                    "{}",
                    _rows(
                        "SELECT sid, sid || CASE WHEN description = '' THEN ''"
                        " ELSE ' - ' || description END FROM sap_systems ORDER BY sid LIMIT ?"
                    ),
                ),
            ),
            tenants=False,
        ),
        Area(
            AREA_VULNERABILITIES,
            "Schwachstellen",
            VULNERABILITIES_APP,
            (),
            tenants=False,
            event=(
                "Ein Abruf aus dem Security Center bringt neue kritische Funde:"
                " eine Sammelmeldung je Abruf und {TERM.one}."
            ),
        ),
    )
}

_REGEX_SPECIAL = frozenset("\\.+*?()|[]{}^$")


def regex_escape(value: str) -> str:
    """Zeichen, die im regulären Ausdruck (RE2) etwas bedeuten, mit Backslash."""
    return "".join(f"\\{ch}" if ch in _REGEX_SPECIAL else ch for ch in value)


def quote(value: str) -> str:
    """Wert für einen Matcher in doppelten Anführungszeichen (Backslash, Anführungszeichen)."""
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ").replace("\r", " ")


def tenant_matcher(tenants: Sequence[str]) -> str:
    """Matcher auf ``mandanten`` (``|A|B|``): trifft, wenn einer der Mandanten dabei ist."""
    pattern = "|".join(regex_escape(t) for t in tenants)
    return f'mandanten=~"{quote(f".*\\|({pattern})\\|.*")}"'
