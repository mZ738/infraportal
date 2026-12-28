"""Felder mit mehreren Werten, gespeichert als "A, B, C"."""

from __future__ import annotations

MAX_LIST_ITEM_LENGTH = 100
MAX_LIST_ITEMS = 20


def label_list(values: tuple[str, ...] | list[str]) -> str:
    """Liste als Label eines Alarms (seit 3.44.0): ``|A|B|``, leer ohne Werte. Eingerahmt, damit
    ein Matcher des Alertmanagers einen Wert genau trifft (``mandanten=~".*\\|A\\|.*"``)."""
    return f"|{'|'.join(values)}|" if values else ""


def split_list(value: str) -> tuple[str, ...]:
    """Gespeicherte Liste ("A, B") als Tupel."""
    return tuple(item for item in value.split(", ") if item)


def normalize_list(
    raw: str,
    title: str,
    *,
    max_item_length: int = MAX_LIST_ITEM_LENGTH,
    max_items: int = MAX_LIST_ITEMS,
) -> str:
    """Eingabe mit Komma, Semikolon oder Zeilenumbruch als Trenner; Duplikate ohne Beachtung der
    Groß-/Kleinschreibung entfernt. Ergebnis: "A, B, C"."""
    items: list[str] = []
    for part in raw.replace(";", ",").replace("\n", ",").split(","):
        item = " ".join(part.split())
        if not item:
            continue
        if len(item) > max_item_length:
            raise ValueError(
                f"{title}: ein Eintrag darf höchstens {max_item_length} Zeichen lang sein"
            )
        if item.casefold() not in {existing.casefold() for existing in items}:
            items.append(item)
    if len(items) > max_items:
        raise ValueError(f"{title}: höchstens {max_items} Einträge")
    return ", ".join(items)
