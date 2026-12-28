"""Die CI teilt die Tests auf (``deploy/testteile.py``); dabei darf keine Datei fehlen."""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

ROOT = Path(__file__).parent.parent.parent


def _split(parts: int) -> list[list[str]]:
    spec = importlib.util.spec_from_file_location("testteile", ROOT / "deploy" / "testteile.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.split(parts)


def test_every_test_file_is_in_exactly_one_part() -> None:
    groups = _split(4)
    names = [name for group in groups for name in group]
    expected = {p.relative_to(ROOT).as_posix() for p in (ROOT / "tests").rglob("test_*.py")}
    assert len(names) == len(set(names))
    assert set(names) == expected
    assert all(groups)


def test_ci_runs_every_part() -> None:
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert re.findall(r"teil: \[(.+)\]", ci) == ["1, 2, 3, 4", "1, 2, 3, 4"]
    assert ci.count("testteile.py ${{ matrix.teil }}/4") == 2
