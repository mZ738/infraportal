"""JSON-Datei mit Arbeitselementen lesen (Spezialfunktionen, seit 4.2.0).

Aufbau: ``formatVersion`` 1, ``parent`` mit der Nummer (``id``) des vorhandenen Elements, unter dem
alles entsteht, und ``items``. Jedes Element hat ``type``, ``title``, wahlweise ``description``
und wahlweise ``children`` mit demselben Aufbau. Ein Kind hängt später an dem Element, in dem es
hier steht.
"""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass

from ..integrations.azuredevops.client import MAX_TITLE_LENGTH
from ..integrations.azuredevops.config import MAX_WORK_ITEM_ID
from .form import MAX_DESCRIPTION

FORMAT_VERSION = 1
MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_ITEMS = 2000
MAX_LEVELS = 8
MAX_TYPE = 128
_KNOWN = frozenset({"type", "title", "description", "children"})


class ImportFileError(ValueError):
    """Die Datei gilt nicht; die Meldung nennt die Stelle."""


@dataclass(frozen=True)
class Entry:
    """Ein Element der Datei; ``parent`` ist die Stelle seines Elternteils in der Liste."""

    parent: int | None
    depth: int
    type: str
    title: str
    description: str


@dataclass(frozen=True)
class ImportFile:
    parent_id: int
    parent_title: str
    entries: tuple[Entry, ...]
    """Eltern stehen immer vor ihren Kindern."""
    ignored: tuple[str, ...] = ()
    """Angaben, die das Portal nicht kennt und nicht übernimmt."""


def type_counts(types: list[str]) -> list[tuple[str, int]]:
    """Anzahl je Typ in der Reihenfolge des ersten Vorkommens."""
    return list(Counter(types).items())


def _line(value: object, where: str, name: str, limit: int) -> str:
    text = " ".join(value.split()) if isinstance(value, str) else ""
    if not text:
        raise ImportFileError(f"{where}: „{name}“ fehlt oder ist leer.")
    if len(text) > limit:
        raise ImportFileError(f"{where}: „{name}“ hat mehr als {limit} Zeichen.")
    if not text.isprintable():
        raise ImportFileError(f"{where}: „{name}“ enthält ein unzulässiges Zeichen.")
    return text


def _entry(item: object, where: str, parent: int | None, depth: int) -> Entry:
    if not isinstance(item, dict):
        raise ImportFileError(f"{where}: erwartet ist ein Objekt mit „type“ und „title“.")
    kind = _line(item.get("type"), where, "type", MAX_TYPE)
    if "/" in kind:
        raise ImportFileError(f"{where}: „type“ darf kein / enthalten.")
    title = _line(item.get("title"), where, "title", MAX_TITLE_LENGTH)
    description = item.get("description") or ""
    if not isinstance(description, str):
        raise ImportFileError(f"{where}: „description“ muss Text sein.")
    if len(description) > MAX_DESCRIPTION:
        raise ImportFileError(f"{where}: „description“ hat mehr als {MAX_DESCRIPTION} Zeichen.")
    return Entry(parent, depth, kind, title, description.replace("\x00", ""))


def read_import(raw: bytes) -> ImportFile:
    try:
        data = json.loads(raw.decode("utf-8-sig"))
    except (ValueError, RecursionError):
        raise ImportFileError("Die Datei ist kein lesbares JSON (UTF-8).") from None
    if not isinstance(data, dict):
        raise ImportFileError("Die Datei muss ein JSON-Objekt mit „parent“ und „items“ sein.")
    version = data.get("formatVersion", FORMAT_VERSION)
    if version != FORMAT_VERSION or isinstance(version, bool):
        raise ImportFileError(f"„formatVersion“ muss {FORMAT_VERSION} sein.")
    parent = data.get("parent")
    number = parent.get("id") if isinstance(parent, dict) else None
    if isinstance(number, bool) or not isinstance(number, int):
        raise ImportFileError("„parent.id“ fehlt: die Nummer des vorhandenen Elements darüber.")
    if not 1 <= number <= MAX_WORK_ITEM_ID:
        raise ImportFileError("„parent.id“ ist keine gültige Nummer.")
    items = data.get("items")
    if not isinstance(items, list) or not items:
        raise ImportFileError("„items“ fehlt oder ist leer.")

    entries: list[Entry] = []
    ignored: dict[str, None] = dict.fromkeys(
        str(key)[:60] for key in data if key not in ("formatVersion", "parent", "items")
    )
    # Mit eigenem Stapel statt Rekursion; umgekehrt abgelegt, damit die Reihenfolge bleibt.
    stack: list[tuple[object, str, int | None, int]] = []
    stack.extend((item, f"items[{index}]", None, 0) for index, item in enumerate(items))
    stack.reverse()
    while stack:
        item, where, above, depth = stack.pop()
        if len(entries) >= MAX_ITEMS:
            raise ImportFileError(f"Höchstens {MAX_ITEMS} Elemente je Datei.")
        entries.append(_entry(item, where, above, depth))
        assert isinstance(item, dict)  # noqa: S101 - geprüft in _entry
        ignored.update((str(key)[:60], None) for key in item if key not in _KNOWN)
        children = item.get("children") or []
        if not isinstance(children, list):
            raise ImportFileError(f"{where}: „children“ muss eine Liste sein.")
        if children and depth + 1 >= MAX_LEVELS:
            raise ImportFileError(f"{where}: höchstens {MAX_LEVELS} Ebenen.")
        own = len(entries) - 1
        stack.extend(
            [
                (child, f"{where}.children[{index}]", own, depth + 1)
                for index, child in enumerate(children)
            ][::-1]
        )
    title = parent.get("title") if isinstance(parent, dict) else None
    return ImportFile(
        parent_id=number,
        parent_title=" ".join(title.split())[:300] if isinstance(title, str) else "",
        entries=tuple(entries),
        ignored=tuple(list(ignored)[:10]),
    )
