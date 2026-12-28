"""Git: Verweise auf Aufgaben und andere Einträge in Kommentaren (seit 3.56.0).

In Kommentaren zu Ständen und in Merge Requests werden ``#``-Verweise der Anwendung Aufgaben
(``#tasks/12``, ``#systems/3``, … siehe tasklinks.py) zu Links. Dazu gilt ``#12`` allein als
Verweis auf die Aufgabe 12, wie Issues in GitLab. Verlinkt wird nur, was die Person sehen darf
(Anwendung eingeschaltet, Rolle, Sachgebiet); alles andere bleibt Text.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from markdown_it.token import Token
from markupsafe import Markup, escape

from ...tasklinks import Ref, RefNames, Resolved, git_pieces


def split(text: str) -> list[str | tuple[str, Ref]]:
    """Text in Stücke: Text bleibt Text, ein Verweis kommt als (Schreibweise, Verweis).

    Seit 3.57.0 in tasklinks.py, weil auch Rückverweise aus Merge Requests ``#12`` zählen."""
    return git_pieces(text)


class Linker:
    """Löst Verweise für eine Person auf; ohne Namen (Aufgaben aus) bleibt alles Text."""

    def __init__(self, names: RefNames | None) -> None:
        self._names = names

    def _known(self, parts: Sequence[str | tuple[str, Ref]]) -> dict[Ref, Resolved]:
        if self._names is None:
            return {}
        return self._names.lookup(piece[1] for piece in parts if not isinstance(piece, str))

    def html(self, text: str) -> Markup:
        """Text maskiert, aufgelöste Verweise als Link."""
        parts = split(text)
        known = self._known(parts)
        out: list[str] = []
        for piece in parts:
            if isinstance(piece, str):
                out.append(str(escape(piece)))
                continue
            written, ref = piece
            found = known.get(ref)
            if found is None:
                out.append(str(escape(written)))
            else:
                out.append(
                    f'<a class="task-ref" href="{escape(found.href)}"'
                    f' title="{escape(found.label)}: {escape(found.name)}">{escape(written)}</a>'
                )
        return Markup("".join(out))  # noqa: S704 - jedes Stück ist oben maskiert

    def tokens(self, items: list[Any]) -> list[Any]:
        """Für Markdown: Textstücke außerhalb von Links in Text und Links zerlegen."""
        result: list[Any] = []
        depth = 0
        for token in items:
            if token.type == "link_open":
                depth += 1
            elif token.type == "link_close":
                depth -= 1
            if token.type != "text" or depth > 0 or "#" not in token.content:
                result.append(token)
                continue
            parts = split(token.content)
            known = self._known(parts)
            for piece in parts:
                if isinstance(piece, str):
                    result.append(_text(piece))
                    continue
                written, ref = piece
                found = known.get(ref)
                if found is None:
                    result.append(_text(written))
                    continue
                link = Token("link_open", "a", 1)
                link.attrSet("href", found.href)
                link.attrSet("class", "task-ref")
                link.attrSet("title", f"{found.label}: {found.name}")
                result.extend((link, _text(written), Token("link_close", "a", -1)))
        return result


def _text(content: str) -> Token:
    token = Token("text", "", 0)
    token.content = content
    return token
