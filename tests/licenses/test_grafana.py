"""Seit 3.41.0: Grafana-Dashboard „Lizenzen und Zugänge“ aus dem Generator."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
GRAFANA = ROOT / "deploy" / "grafana"
DASHBOARDS = ROOT / "src" / "infraportal" / "monitoring" / "dashboards"


def _generator():
    spec = importlib.util.spec_from_file_location("erzeugen", GRAFANA / "erzeugen.py")
    module = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


def test_the_licenses_dashboard_is_generated_and_up_to_date() -> None:
    generator = _generator()
    assert generator.DASHBOARDS["portal-lizenzen.json"] is generator.licenses
    text = (DASHBOARDS / "portal-lizenzen.json").read_text(encoding="utf-8")
    assert text == generator.render(generator.licenses)
    board = json.loads(text)
    assert board["uid"] == "portal-lizenzen"
    assert {"stat", "table"} <= {panel["type"] for panel in board["panels"]}


def test_the_dashboard_reads_only_license_series() -> None:
    board = json.loads((DASHBOARDS / "portal-lizenzen.json").read_text(encoding="utf-8"))
    expressions = [
        target["expr"] for panel in board["panels"] for target in panel.get("targets", [])
    ]
    assert expressions
    assert all("portal_licenses_" in expr for expr in expressions)
    titles = {panel["title"] for panel in board["panels"]}
    assert {"Läuft ab", "Auslastung", "Überbucht", "Abgelaufen"} <= titles
