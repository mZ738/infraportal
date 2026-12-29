"""SAP: Softwarestand der Systeme im Vergleich (Tabelle CVERS und Version der HANA).

Das Skript liest CVERS nur mit ``schema`` im Abschnitt der Datenbank und mit dem Recht darauf.
Fehlt eins davon, bleibt der Rest des Berichts gültig; die Seite sagt dann „nicht gelesen“ und
nennt, was fehlt. Eine nicht gelesene Komponente ist nie eine Abweichung.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

from .evaluate import SapDatabase
from .models import SapSystem
from .report import KIND_TENANT, Q_SOFTWARE

READ, KEPT, FAILED, MISSING = "read", "kept", "failed", "missing"
"""Gelesen; letzter Stand, zuletzt nicht gelesen; gescheitert; nicht abgefragt."""
RIGHT = "SELECT auf die Tabelle CVERS im Schema des ABAP-Systems"
HANA = "HANA-Datenbank"


@dataclass(frozen=True)
class Column:
    """Eine Datenbank im Vergleich, in der Regel der Tenant eines SAP-Systems."""

    sid: str
    label: str
    """Name der Datenbank, nur gesetzt, wenn ein System mit mehreren vertreten ist."""
    environment: str
    hana: str
    state: str
    error: str = ""
    components: dict[str, tuple[str, str]] = field(default_factory=dict)
    """Komponente → (Release, Stand des Support Package)."""

    @property
    def title(self) -> str:
        return f"{self.sid} {self.label}".strip()

    @property
    def known(self) -> bool:
        return self.state in (READ, KEPT)


@dataclass(frozen=True)
class Cell:
    text: str
    package: str = ""
    known: bool = True
    """False: nicht gelesen, zählt nicht zum Vergleich."""
    differs: bool = False


@dataclass(frozen=True)
class Row:
    component: str
    cells: tuple[Cell, ...]

    @property
    def differs(self) -> bool:
        return any(cell.differs for cell in self.cells)


def _state(database: SapDatabase) -> tuple[str, str]:
    error = database.errors.get(Q_SOFTWARE, "")
    if Q_SOFTWARE in database.extra:
        return (KEPT if error or not database.reachable else READ), error
    return (FAILED, error) if error else (MISSING, "")


def columns(systems: Iterable[SapSystem]) -> list[Column]:
    """Je System die Tenants; ohne Tenant die erste Datenbank, für die Version der HANA."""
    found = []
    for system in systems:
        databases = [d for d in system.databases if d.kind == KIND_TENANT or Q_SOFTWARE in d.extra]
        databases = databases or list(system.databases[:1])
        for database in databases:
            state, error = _state(database)
            found.append(
                Column(
                    sid=system.sid,
                    label=database.label if len(databases) > 1 else "",
                    environment=system.environment,
                    hana=database.version,
                    state=state,
                    error=error,
                    components={
                        name.strip(): (release.strip(), package.strip())
                        for name, release, package in database.rows(Q_SOFTWARE)
                    },
                )
            )
    return found


def _marked(cells: Sequence[Cell]) -> tuple[Cell, ...]:
    """Markiert, was von der Mehrheit abweicht; ohne eindeutige Mehrheit weichen alle ab."""
    counts = Counter((cell.text, cell.package) for cell in cells if cell.known)
    if len(counts) < 2:
        return tuple(cells)
    (usual, most), (_, second) = counts.most_common(2)
    reference = usual if most > second else None
    return tuple(
        Cell(cell.text, cell.package, cell.known, True)
        if cell.known and (cell.text, cell.package) != reference
        else cell
        for cell in cells
    )


ABSENT = "fehlt"


def compare(found: Sequence[Column]) -> list[Row]:
    """HANA zuerst, dann die Komponenten nach Name."""
    names = sorted({name for column in found for name in column.components}, key=str.casefold)
    rows = []
    if any(column.hana for column in found):
        hana = [Cell(column.hana or "—", known=bool(column.hana)) for column in found]
        rows.append(Row(HANA, _marked(hana)))
    for name in names:
        cells = []
        for column in found:
            if not column.known:
                cells.append(Cell("—", known=False))
            elif name in column.components:
                cells.append(Cell(*column.components[name]))
            else:
                cells.append(Cell(ABSENT))
        rows.append(Row(name, _marked(cells)))
    return rows
