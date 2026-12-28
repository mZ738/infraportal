"""Seit 3.71.0: Ein gesperrter Knopf ist als gesperrt zu erkennen.

„Jetzt prüfen“ und „Jetzt abrufen“ sind während eines Laufs ``disabled``. Das Stylesheet hatte
dafür keine Regel, der Knopf sah aus wie ein aktiver.
"""

from __future__ import annotations

import re
from pathlib import Path

import infraportal

BASE_CSS = Path(infraportal.__file__).parent / "static" / "base.css"


def test_a_disabled_button_looks_disabled() -> None:
    css = BASE_CSS.read_text(encoding="utf-8")
    rule = re.search(r"\.button:disabled[^{]*\{([^}]*)\}", css)
    assert rule is not None, "base.css kennt keinen gesperrten Knopf"
    assert "opacity" in rule.group(1)
    assert "cursor: not-allowed" in rule.group(1)
