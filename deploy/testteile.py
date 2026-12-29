"""Teilt die Testdateien für die CI in gleich große Teile: ``python deploy/testteile.py 1/4``.

Gibt die Dateien des Teils aus, eine je Zeile. Gewicht einer Datei ist die Zahl ihrer
Testfunktionen; die schwerste Datei kommt jeweils in den bisher leichtesten Teil. Jede Datei steht
in genau einem Teil (``tests/kern/test_testteile.py``), neue Dateien verteilen sich von selbst.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_TEST = re.compile(r"^\s*(?:async )?def test_", re.M)


def split(parts: int) -> list[list[str]]:
    weights = {
        path.relative_to(ROOT).as_posix(): len(_TEST.findall(path.read_text(encoding="utf-8")))
        for path in (ROOT / "tests").rglob("test_*.py")
    }
    groups: list[list[str]] = [[] for _ in range(parts)]
    totals = [0] * parts
    for name in sorted(weights, key=lambda item: (-weights[item], item)):
        lightest = totals.index(min(totals))
        groups[lightest].append(name)
        totals[lightest] += weights[name] + 1
    return [sorted(group) for group in groups]


def main(argv: list[str]) -> int:
    match = re.fullmatch(r"(\d+)/(\d+)", argv[0]) if len(argv) == 1 else None
    if match is None or not 1 <= int(match[1]) <= int(match[2]):
        print("Aufruf: python deploy/testteile.py <Teil>/<Anzahl>, z. B. 1/4", file=sys.stderr)
        return 2
    print("\n".join(split(int(match[2]))[int(match[1]) - 1]))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
