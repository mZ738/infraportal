"""Provisioning-Dateien für Grafana (seit 3.38.0). Ohne YAML-Parser: das Portal braucht keinen."""

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
GRAFANA = ROOT / "deploy" / "grafana"
DASHBOARDS = ROOT / "src" / "infraportal" / "monitoring" / "dashboards"


def _value(text: str, key: str) -> str:
    """Wert eines Schlüssels; jeder Schlüssel steht in diesen Dateien genau einmal."""
    found = re.findall(rf"^\s*-?\s*{key}:\s*(\S.*?)\s*$", text, flags=re.MULTILINE)
    assert len(found) == 1, (key, found)
    return found[0]


def test_the_dashboard_provider_points_grafana_at_a_read_only_folder() -> None:
    text = (GRAFANA / "dashboards.yaml").read_text(encoding="utf-8")
    assert _value(text, "apiVersion") == "1"
    assert text.count("- name:") == 1
    assert _value(text, "type") == "file"
    assert _value(text, "folder") == "Infrastruktur-Portal"
    assert _value(text, "allowUiUpdates") == "false"
    assert _value(text, "disableDeletion") == "false"
    # Über 10 Sekunden fragt Grafana den Ordner ab, statt auf Dateisystem-Ereignisse zu warten.
    assert int(_value(text, "updateIntervalSeconds")) > 10
    assert _value(text, "path").startswith("/")


def test_the_dashboards_preselect_the_provisioned_datasource() -> None:
    text = (GRAFANA / "datenquelle.yaml").read_text(encoding="utf-8")
    name, uid = _value(text, "name"), _value(text, "uid")
    assert uid == "infrastruktur-portal"
    paths = sorted(DASHBOARDS.glob("portal-*.json"))
    assert len(paths) == 13  # seit 3.45.0 mit „SAP“
    for path in paths:
        dashboard = json.loads(path.read_text(encoding="utf-8"))
        variable = dashboard["templating"]["list"][0]
        assert variable["type"] == "datasource", path.name
        assert variable["current"] == {"text": name, "value": uid}, path.name


def test_the_windows_package_carries_the_provider_file() -> None:
    package = (ROOT / "deploy" / "windows-iis" / "build-package.ps1").read_text(
        encoding="utf-8-sig"
    )
    assert '"dashboards.yaml"' in package
