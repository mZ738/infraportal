"""Seit 3.40.0: Grafana-Dashboard „Automic“ aus dem Generator."""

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


def test_the_automic_dashboard_is_generated_and_up_to_date() -> None:
    generator = _generator()
    assert generator.DASHBOARDS["portal-automic.json"] is generator.automic
    text = (DASHBOARDS / "portal-automic.json").read_text(encoding="utf-8")
    assert text == generator.render(generator.automic)
    board = json.loads(text)
    assert board["uid"] == "portal-automic"
    assert board["tags"] == ["infrastruktur-portal"]
    kinds = {panel["type"] for panel in board["panels"]}
    assert {"stat", "table", "timeseries"} <= kinds


def test_the_dashboard_reads_only_automic_series() -> None:
    board = json.loads((DASHBOARDS / "portal-automic.json").read_text(encoding="utf-8"))
    expressions = [
        target["expr"] for panel in board["panels"] for target in panel.get("targets", [])
    ]
    assert expressions
    assert all("portal_automic_" in expr for expr in expressions)
    titles = {panel["title"] for panel in board["panels"]}
    assert {"Fehlgeschlagen", "Laufen zu lange", "Bleiben aus"} <= titles
