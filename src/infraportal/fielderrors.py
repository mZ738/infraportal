"""Fehler mit Bezug auf Formularfelder (seit 1.24.0).

Die Oberfläche zeigt sie nach dem Muster des GOV.UK Design Systems: oben eine Übersicht mit
Sprunglinks, die Meldung am Feld selbst und ``aria-invalid`` am Eingabefeld. Eine Prüfung wirft
``FormError`` (eine Unterklasse von ``ValueError``); wer nur ``ValueError`` fängt, sieht wie
bisher eine lesbare Meldung.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from typing import Any

from jinja2 import Undefined


class FormError(ValueError):
    """Ein oder mehrere Fehler, je Feldname eine Meldung (Reihenfolge wie im Formular)."""

    status_code = 400
    """Status der Seite, die das Formular mit dem Fehler wieder zeigt."""

    def __init__(self, errors: Mapping[str, str]) -> None:
        self.errors = dict(errors)
        super().__init__(" ".join(self.errors.values()))

    @classmethod
    def one(cls, field: str, message: str) -> FormError:
        return cls({field: message})


class Collector:
    """Sammelt Fehler mehrerer Felder, damit die Übersicht alle auf einmal nennt."""

    def __init__(self) -> None:
        self.errors: dict[str, str] = {}

    @contextmanager
    def field(self, name: str) -> Iterator[None]:
        try:
            yield
        except FormError as exc:
            for key, message in exc.errors.items():
                self.errors.setdefault(key, message)
        except ValueError as exc:
            self.errors.setdefault(name, str(exc))

    def raise_if_any(self) -> None:
        if self.errors:
            raise FormError(self.errors)


def field_errors(error: Any) -> dict[str, str]:
    """Für die Vorlagen: die Feldfehler einer Ausnahme, sonst nichts."""
    if error is None or isinstance(error, (str, Undefined)):
        return {}
    errors = getattr(error, "errors", None)
    return errors if isinstance(errors, dict) else {}


def _value(values: Any, name: str) -> Any:
    if isinstance(values, Mapping):
        return values.get(name)
    return getattr(values, name, None)


def more_open(
    error: Any,
    values: Any,
    names: Iterable[str],
    filled: Mapping[str, Any] | None = None,
    groups: Mapping[str, Iterable[str]] | None = None,
) -> bool:
    """Ob „Weitere Angaben“ eines Formulars offen sein muss (``form_more`` in ``_form.html``).

    Offen, sobald eines der dort stehenden Felder einen Wert trägt oder einen Fehler meldet:
    Ein Wert oder ein Fehler darf nie in einem zugeklappten Bereich verborgen sein.

    ``names`` sind die Namen der Felder des Bereichs, so wie die Vorlage sie aufzählt.
    ``groups`` nennt zu einem Namen die Formularfelder, wenn es mehrere sind oder sie anders
    heißen. ``filled`` beantwortet „trägt einen Wert“ für Felder, bei denen ``values`` das nicht
    sagt: Auswahl mit Vorgabe, Ankreuzlisten, Secrets, die nie zurück in die Seite kommen. Ein
    Fehler zählt auch, wenn sein Schlüssel mit ``<Feld>-`` beginnt (Zeilen wie ``addr-0-vlan``).
    """
    errors = field_errors(error)
    for name in names:
        fields = tuple((groups or {}).get(name, (name,)))
        for key in errors:
            if any(key == field or key.startswith(field + "-") for field in fields):
                return True
        if filled is not None and name in filled:
            if filled[name]:
                return True
            continue
        for field in fields:
            value = _value(values, field)
            if value is None or isinstance(value, Undefined):
                continue
            if isinstance(value, str):
                if value.strip():
                    return True
            elif value:
                return True
    return False


def install(env: Any) -> None:
    """Macht ``field_errors`` und ``more_open`` in einer Jinja-Umgebung verfügbar."""
    env.globals["field_errors"] = field_errors
    env.globals["more_open"] = more_open
