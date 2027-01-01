"""Formulare einer Seite lesen und abschicken wie der Browser, für Tests mit zwei Personen."""

from __future__ import annotations

from html.parser import HTMLParser

from fastapi.testclient import TestClient


class _Forms(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.forms: list[dict[str, str]] = []
        self._area = ""
        self._select = ""
        self._first = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        given = {name: value or "" for name, value in attrs}
        name = given.get("name", "")
        if tag == "form":
            self.forms.append({})
        if not self.forms:
            return
        form = self.forms[-1]
        if tag == "input" and name and "disabled" not in given:
            kind = given.get("type", "text")
            if kind in ("submit", "button", "file", "reset"):
                return
            if kind in ("checkbox", "radio"):
                if "checked" in given:
                    form[name] = given.get("value", "on")
                return
            form[name] = given.get("value", "")
        elif tag == "textarea" and name and "disabled" not in given:
            self._area = name
            form[name] = ""
        elif tag == "select" and name and "disabled" not in given:
            self._select, self._first = name, True
        elif tag == "option" and self._select and (self._first or "selected" in given):
            # Ohne Auswahl schickt der Browser den ersten Eintrag.
            form[self._select] = given.get("value", "")
            self._first = False

    def handle_endtag(self, tag: str) -> None:
        if tag == "textarea":
            self._area = ""
        elif tag == "select":
            self._select = ""

    def handle_data(self, data: str) -> None:
        if self._area:
            self.forms[-1][self._area] += data


def page_form(html: str, field: str) -> dict[str, str]:
    """Das erste Formular der Seite mit dem Feld ``field``, mit allen versteckten Feldern.

    Mehrere Felder gleichen Namens (Ankreuzlisten) behält es nicht, nur das letzte."""
    parser = _Forms()
    parser.feed(html)
    return next(form for form in parser.forms if field in form)


def conflicting_saves(
    client: TestClient,
    url: str,
    theirs: tuple[str, str],
    mine: tuple[str, str],
    *,
    post: str = "",
) -> str:
    """Zwei Personen öffnen ``url``; die erste speichert ``theirs``, danach die zweite ``mine``.

    Prüft, dass die zweite mit 409 abgewiesen wird, und liefert deren Seite."""
    page = client.get(url)
    assert page.status_code == 200, url
    first = {**page_form(page.text, theirs[0]), theirs[0]: theirs[1]}
    second = {**page_form(page.text, mine[0]), mine[0]: mine[1]}
    assert "form_seen" in first, "edit_mark fehlt im Formular"
    saved = client.post(post or url, data=first, follow_redirects=False)
    assert saved.status_code == 303, saved.text[:2000]
    refused = client.post(post or url, data=second, follow_redirects=False)
    assert refused.status_code == 409
    assert "Nicht gespeichert: inzwischen geändert" in refused.text
    return refused.text
