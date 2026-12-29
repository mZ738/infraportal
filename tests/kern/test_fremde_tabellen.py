"""Fremde Tabellen werden nicht neu per SQL angesprochen (seit 3.71.0).

Die Tabellen ``systems`` und ``maturity_daily`` führt die Anwendung ``systems``, ``servers`` die
Firewall-Verwaltung. Andere Module sollen sie über die Lese-Schnittstellen der führenden
Anwendung erreichen (``systems/queries.py``, ``firewall/queries.py``,
``systems/maturity_store.py``). import-linter sieht einen SQL-Zugriff nicht; dieser Test schon.

Die Listen unten halten den Bestand fest. Ein neuer Zugriff lässt den Test scheitern, ein
Eintrag ohne Zugriff ebenfalls, damit die Listen beim Abbau mitschrumpfen. Die Suche ist eine
Heuristik über SQL-Schlüsselwörter in Großbuchstaben; SQL, das über mehrere Python-Zeichenketten
zwischen Schlüsselwort und Tabellenname verteilt ist, findet sie nicht.
"""

from __future__ import annotations

import re
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[2] / "src" / "infraportal"

# Tabelle -> Paket der führenden Anwendung.
OWNERS = {
    "systems": "systems",
    "maturity_daily": "systems",
    "servers": "firewall",
}

# Module außerhalb der führenden Anwendung, die die Tabelle heute per SQL ansprechen.
READERS = {
    "systems": {
        "certificates/repository.py",
        "firewall/fieldimport.py",
        "firewall/portcheck.py",
        "licenses/repositories/system_links.py",
        "monitoring/availability.py",
        "monitoring/external.py",
        "monitoring/plans.py",
        "monitoring/probes.py",
        "monitoring/runbooks.py",
        "notifications/areas.py",
        "portalsearch.py",
        "reports/overview.py",
        "reports/stock.py",
        "reports/summary.py",
        "saphosts.py",
        "software/repository.py",
        "vulnerabilities/repository.py",
    },
    "maturity_daily": {
        "reports/overview.py",
        "reports/summary.py",
    },
    "servers": {
        "portalsearch.py",
        "reports/stock.py",
        "reports/summary.py",
        "software/required.py",
        "systems/maturity_store.py",
        "systems/owners.py",
        "systems/queries.py",
        "systems/repositories/reports.py",
        "systems/repositories/systems.py",
        "systems/suggestion_field.py",
        "tasklinks.py",
        "teamgaps.py",
        "vulnerabilities/repository.py",
        "web/followups.py",
    },
}

# Davon schreiben diese Module in die fremde Tabelle.
WRITERS = {
    "systems": {
        "monitoring/external.py",
        "monitoring/probes.py",
    },
    "maturity_daily": set(),
    "servers": {
        "systems/repositories/reports.py",
        "systems/repositories/systems.py",
    },
}

_ACCESS = r"\b(?:FROM|JOIN|INTO|UPDATE|TABLE)\s+{table}\b"
_WRITE = r"\b(?:INSERT(?:\s+OR\s+\w+)?\s+INTO|UPDATE|DELETE\s+FROM)\s+{table}\b"


def _modules() -> dict[str, str]:
    return {
        path.relative_to(PACKAGE).as_posix(): path.read_text(encoding="utf-8")
        for path in PACKAGE.rglob("*.py")
    }


def _foreign(table: str, pattern: str) -> set[str]:
    owner = OWNERS[table] + "/"
    regex = re.compile(pattern.format(table=re.escape(table)))
    return {
        name
        for name, text in _modules().items()
        if not name.startswith(owner) and regex.search(text)
    }


def test_kein_neuer_zugriff_auf_fremde_tabellen() -> None:
    for table in OWNERS:
        assert _foreign(table, _ACCESS) == READERS[table], table


def test_kein_neuer_schreibzugriff_auf_fremde_tabellen() -> None:
    for table in OWNERS:
        assert _foreign(table, _WRITE) == WRITERS[table], table


def test_schreiber_stehen_auch_bei_den_lesern() -> None:
    for table in OWNERS:
        assert WRITERS[table] <= READERS[table], table


def test_suche_findet_sql_ueber_zeilenumbrueche() -> None:
    regex = re.compile(_ACCESS.format(table="servers"))
    assert regex.search('"SELECT id FROM\n    servers WHERE x = ?"')
    assert not regex.search("from .servers import names")
    assert not regex.search("FROM serversettings")
