"""Dokumentation: Verweise auf Dateien im Git (``#git/files/12``) und der Stand der Datei dazu.

``doc_code_refs`` hält je Verweis den Inhalt fest, den die Prüfung des Dokuments zuletzt kannte;
``codewatch.py`` vergleicht ihn mit main.
"""

from __future__ import annotations

import sqlite3

from ..tasklinks import Ref, parse

FILE_REF = "git/files"
"""Präfix der Verweise auf eine Datei (``tasklinks.TARGETS``)."""
UNKNOWN = ""
"""Stand eines Verweises, dessen Nummer es (noch) nicht gibt."""
GONE = "-"
"""Stand einer Datei, die es auf main nicht mehr gibt."""
FILE_STATE = (
    f"CASE WHEN f.id IS NULL THEN '{UNKNOWN}' WHEN f.gone_at IS NOT NULL THEN '{GONE}'"
    " ELSE f.blob END"
)


def link_files(conn: sqlite3.Connection, doc_id: int) -> None:
    """Zieht ``doc_code_refs`` nach, sobald ``doc_links`` eines Dokuments neu berechnet ist. Ein
    neuer Verweis merkt sich den heutigen Stand der Datei; ein bestehender behält seinen."""
    conn.execute(
        "DELETE FROM doc_code_refs WHERE doc_id = ? AND file_id NOT IN"
        " (SELECT target_id FROM doc_links WHERE doc_id = ? AND kind = ?)",
        (doc_id, doc_id, FILE_REF),
    )
    conn.execute(
        "INSERT OR IGNORE INTO doc_code_refs (doc_id, file_id, blob)"  # noqa: S608 - feste Texte
        f" SELECT l.doc_id, l.target_id, {FILE_STATE} FROM doc_links l"
        " LEFT JOIN main.git_files f ON f.id = l.target_id WHERE l.doc_id = ? AND l.kind = ?",
        (doc_id, FILE_REF),
    )


def new_file_refs(text: str, before: str) -> list[Ref]:
    """Verweise auf Dateien im Git, die ``text`` hat und ``before`` noch nicht."""
    old = set(parse(before))
    return [ref for ref in parse(text) if ref.prefix == FILE_REF and ref not in old]
