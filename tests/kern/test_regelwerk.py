"""AGENTS.md bleibt kurz, die Module der Oberfläche bleiben klein und an ihrem Platz."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).parent.parent.parent


def test_agents_md_leads_and_stays_short() -> None:
    lines = (ROOT / "AGENTS.md").read_text(encoding="utf-8").splitlines()
    assert len(lines) <= 200


def test_no_ui_module_grows_beyond_the_limit() -> None:
    """Die Oberfläche bleibt in Modulen je Bereich (seit 2.0.0); bis 1.45 hatte web.py 2500 Zeilen.

    Wächst ein Modul über die Grenze, wird es geteilt, nicht die Grenze angehoben.
    """
    root = Path(__file__).resolve().parents[2] / "src" / "infraportal"
    modules = [*root.glob("web/*.py"), *root.glob("*/web/*.py"), *root.glob("*/web.py")]
    assert len(modules) > 30
    too_long = {
        str(path.relative_to(root)): count
        for path in modules
        if (count := len(path.read_text(encoding="utf-8").splitlines())) > 600
    }
    assert not too_long, too_long


def test_no_application_has_a_flat_ui_module() -> None:
    """Seit 3.71.0 hat jede Anwendung ihre Oberfläche im Paket ``web/``.

    Eine neue ``<app>/web.py`` oder ``<app>/*_web.py`` gehört als Bereichsmodul nach ``web/``.
    """
    root = Path(__file__).resolve().parents[2] / "src" / "infraportal"
    flat = sorted(
        str(path.relative_to(root).as_posix())
        for path in [*root.glob("*/web.py"), *root.glob("*/*_web.py")]
        if path.parent.name != "web"  # die Portal-Oberfläche selbst, keine Anwendung
    )
    assert flat == []


def test_portal_pages_live_in_their_own_modules() -> None:
    root = Path(__file__).resolve().parents[2] / "src" / "infraportal"
    assert not (root / "web.py").exists()
    for name in (
        "auth",
        "account",
        "admin_users",
        "admin_audit",
        "admin_settings",
        "suggestions",
        "admin_apps",
        "admin_permissions",
        "admin_search",
    ):
        text = (root / "web" / f"{name}.py").read_text(encoding="utf-8")
        assert "def create_router(ctx: PortalContext" in text, name
