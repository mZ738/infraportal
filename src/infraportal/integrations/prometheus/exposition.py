"""Textformat von Prometheus: Familien von Messwerten und ihre Ausgabe.

Herausgelöst aus ``monitoring/metrics.py``: Automic, Lizenzen und SAP
bauen ihre Messwerte mit ``Family`` und griffen dafür in die Anwendung Monitoring. Hier hängt das
Format an keiner Anwendung.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass, field


def _escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def _number(value: float) -> str:
    if math.isnan(value):
        return "NaN"
    if math.isinf(value):
        return "+Inf" if value > 0 else "-Inf"
    if float(value).is_integer():
        return str(int(value))
    return repr(float(value))


OPTIONAL_LABELS = frozenset({"sachgebiet", "pool", "mandanten", "objekt"})
"""Labels für persönliche Abonnements (seit 3.44.0): Leer entfallen sie ganz. Prometheus behandelt
ein leeres Label wie ein fehlendes; so bleiben die Reihen ohne Sachgebiet wie bisher."""


@dataclass
class Family:
    name: str
    help: str
    samples: list[tuple[dict[str, str], float]] = field(default_factory=list)

    def add(self, value: float, **labels: object) -> None:
        self.samples.append(
            (
                {
                    k: str(v)
                    for k, v in labels.items()
                    if not (k in OPTIONAL_LABELS and (v is None or v == ""))
                },
                value,
            )
        )

    def render(self) -> str:
        lines = [f"# HELP {self.name} {self.help}", f"# TYPE {self.name} gauge"]
        for labels, value in self.samples:
            if labels:
                text = ",".join(f'{k}="{_escape(v)}"' for k, v in sorted(labels.items()))
                lines.append(f"{self.name}{{{text}}} {_number(value)}")
            else:
                lines.append(f"{self.name} {_number(value)}")
        return "\n".join(lines)


def render(families: Iterable[Family]) -> str:
    return "\n".join(f.render() for f in families) + "\n"
