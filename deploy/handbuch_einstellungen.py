"""Kapitel „Einstellungen“ des Betriebshandbuchs, erzeugt aus dem Programm selbst.

Jede Einstellung steht mit der Seite der Verwaltung, auf der sie heute zu finden ist. Seite und
Abschnitt kommen aus ``runtime_settings`` (``tab_of``, ``PORTAL_PAGES``), also aus derselben
Quelle wie die Seitenleiste des Portals. Eine eigene Liste im Handbuch gäbe es sonst ein zweites
Mal, und sie veraltete bei jedem Umbau der Verwaltung.

    python deploy/handbuch_einstellungen.py    # Markdown auf die Standardausgabe
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

_KINDS = {
    "text": "Text",
    "int": "Zahl",
    "bool": "an/aus",
    "choice": "Auswahl",
    "secret": "Geheimnis",
    "list": "Liste",
}


def _cell(text: str) -> str:
    return " ".join(text.split()).replace("|", "\\|")


def _default(definition) -> str:
    if definition.kind == "secret" or definition.generated:
        return "ohne"
    if definition.kind == "bool":
        return "an" if definition.default.lower() in ("1", "true", "yes", "on") else "aus"
    if definition.kind == "choice":
        shown = dict(definition.choices).get(definition.default, definition.default)
        return _cell(shown) or "ohne"
    if not definition.default:
        return "leer"
    value = definition.default
    return _cell(value if len(value) <= 40 else value[:37] + "…")


def _note(definition) -> str:
    parts = [definition.help] if definition.help else []
    if definition.kind == "choice" and definition.choices:
        parts.append("Auswahl: " + ", ".join(label for _, label in definition.choices) + ".")
    if definition.generated:
        parts.append("Erzeugt das Portal selbst.")
    if definition.kind == "secret":
        parts.append("Wird verschlüsselt gespeichert und nicht wieder angezeigt.")
    return _cell(" ".join(parts))


def render() -> str:
    try:
        from infraportal import runtime_settings as settings
    except ModuleNotFoundError:
        sys.path.insert(0, str(ROOT / "src"))
        from infraportal import runtime_settings as settings
    from infraportal.config import KNOWN_APPS

    visible = [d for d in settings.DEFINITIONS if not d.hidden]
    by_tab: dict[str, dict[str, list]] = {}
    for definition in visible:
        by_tab.setdefault(settings.tab_of(definition), {}).setdefault(definition.group, []).append(
            definition
        )

    out = [
        "# Einstellungen",
        "",
        "Alle Einstellungen, die ein Admin im Portal unter **Verwaltung** setzt, geordnet nach der",
        "Seite, auf der sie stehen. Die Liste ist aus dem Programm dieser Version erzeugt; Seiten",
        "und Abschnitte heißen hier wie in der Seitenleiste der Verwaltung. Die Suche oben in der",
        "Seitenleiste („Einstellung suchen“) findet jede Einstellung auch über ihren Schlüssel.",
        "",
        f"Stand dieser Version: {len(visible)} Einstellungen. Einstellungen einer Anwendung",
        "erscheinen nur, wenn die Anwendung eingeschaltet ist (Verwaltung → Anwendungen). Was",
        "weiter in `portal.env` steht (Adresse, Port, Datenbank, Protokoll), beschreibt das",
        "Kapitel „Konfiguration“.",
        "",
        "Geheimnisse (Passwörter, Tokens) haben keine Vorgabe und stehen hier ohne Wert.",
        "",
    ]

    def page(title: str, tab: str, order: tuple[str, ...]) -> None:
        groups = by_tab.get(tab)
        if not groups:
            return
        out.extend(["## " + " → ".join(("Verwaltung", title)), ""])
        names = [name for name in order if name in groups]
        names += [name for name in groups if name not in names]
        for name in names:
            out.extend([f"### {name}", ""])
            out.append("| Einstellung | Schlüssel | Art | Vorgabe | Hinweis |")
            out.append("|---|---|---|---|---|")
            for definition in groups[name]:
                out.append(
                    f"| {_cell(definition.title)} | `{definition.key}` | "
                    f"{_KINDS.get(definition.kind, definition.kind)} | {_default(definition)} | "
                    f"{_note(definition)} |"
                )
            out.append("")

    for tab, (title, order) in settings.PORTAL_PAGES.items():
        page(title, tab, order)
    for app in KNOWN_APPS:
        page(app.title, app.id, ())
    return "\n".join(out)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    print(render())
