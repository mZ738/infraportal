"""Nachrichten der Berichts-Abos mit den Kernzahlen eines Berichts (``reports/keyfigures.py``).

Die Management-Summary hat ihre eigenen Texte in ``report_abo.py``; die Hülle der Teams-Karte
teilen sich beide.
"""

from __future__ import annotations

import html

from ..reports.keyfigures import KeyFigures
from ..reports.overview import Figure
from ..reports.period import MONTH

MAX_BLOCKS = 30
"""So viele Abschnitte (Projekte, Anwendungen) nennt eine Teams-Karte; Teams lehnt große ab."""


def _value(figure: Figure) -> str:
    return f"{figure.value} ({figure.note})" if figure.note else figure.value


def text_body(found: KeyFigures, link: str) -> str:
    lines: list[str] = []
    for block in found.blocks:
        lines.append(block.title)
        lines += [f"  - {figure.label}: {_value(figure)}" for figure in block.figures]
        lines.append("")
    lines += found.notes
    if link:
        lines += ["", f"Im Portal: {link}"]
    return "\n".join(lines)


def html_body(found: KeyFigures, title: str, link: str) -> str:
    parts = [f"<h2>{html.escape(title)}</h2>"]
    for block in found.blocks:
        items = "".join(
            f"<li>{html.escape(f.label)}: <strong>{html.escape(f.value)}</strong>"
            + (f" ({html.escape(f.note)})" if f.note else "")
            + "</li>"
            for f in block.figures
        )
        parts.append(f"<h3>{html.escape(block.title)}</h3><ul>{items}</ul>")
    parts += [f"<p><small>{html.escape(note)}</small></p>" for note in found.notes]
    if link:
        parts.append(f'<p><a href="{html.escape(link)}">Im Portal ansehen</a></p>')
    return "\n".join(parts)


def card(title: str, blocks: list[dict[str, object]], link: str) -> dict[str, object]:
    """Die Hülle einer Teams-Nachricht: Titel, Abschnitte, Knopf zur Seite."""
    content: dict[str, object] = {
        "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
        "type": "AdaptiveCard",
        "version": "1.4",
        "body": [
            {
                "type": "TextBlock",
                "text": title,
                "weight": "Bolder",
                "size": "Medium",
                "wrap": True,
            },
            *blocks,
        ],
        "msteams": {"width": "Full"},
    }
    if link:
        content["actions"] = [{"type": "Action.OpenUrl", "title": "Im Portal ansehen", "url": link}]
    return {
        "type": "message",
        "attachments": [
            {"contentType": "application/vnd.microsoft.card.adaptive", "content": content}
        ],
    }


def teams_card(found: KeyFigures, title: str, link: str) -> dict[str, object]:
    blocks: list[dict[str, object]] = []
    for block in found.blocks[:MAX_BLOCKS]:
        facts = [{"title": figure.label, "value": _value(figure)} for figure in block.figures]
        blocks.append({"type": "TextBlock", "text": block.title, "weight": "Bolder", "wrap": True})
        blocks.append({"type": "FactSet", "facts": facts})
    rest = len(found.blocks) - MAX_BLOCKS
    notes = [*found.notes, *([f"{rest} weitere Abschnitte im Portal."] if rest > 0 else [])]
    blocks += [
        {"type": "TextBlock", "text": note, "isSubtle": True, "size": "Small", "wrap": True}
        for note in notes
    ]
    return card(title, blocks, link)


def webhook_payload(found: KeyFigures, title: str, link: str) -> dict[str, object]:
    return {
        "version": "1",
        "type": "portal.report",
        "report": found.kind.key,
        "period": found.period.key,
        "kind": "month" if found.period.kind == MONTH else "week",
        "team": found.team,
        "title": title,
        "blocks": [
            {
                "title": block.title,
                "figures": [
                    {"label": figure.label, "value": figure.value, "note": figure.note}
                    for figure in block.figures
                ],
            }
            for block in found.blocks
        ],
        "notes": list(found.notes),
        "link": link,
    }
