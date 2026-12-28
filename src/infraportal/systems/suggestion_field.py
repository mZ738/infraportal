"""Server / Systeme: das Feld „Server / System“ der Vorschlagslisten (seit 1.34.0).

Die Liste dieses Felds ist die Liste der Systeme: Ein neuer Eintrag ist ein neues System,
Umbenennen benennt das System um. Die Vorschlagslisten (``infraportal.suggestions``) kennen dafür
nur die Schnittstelle ``SystemField``; die Oberfläche übergibt ihnen ``SystemSuggestionField``.
Beide Methoden laufen in der Schreibtransaktion der Vorschlagslisten.
"""

from __future__ import annotations

import sqlite3

from ..db import to_db_timestamp, utc_now
from .models import ORIGIN_SUGGESTION, ORIGIN_SUGGESTION_API, SystemConflictError
from .repositories.systems import (
    enable_inventory_from_api,
    ensure_system,
    find_system_id,
    rename_system_row,
)


class SystemSuggestionField:
    """Erfüllt ``infraportal.suggestions.SystemField``."""

    def add(self, conn: sqlite3.Connection, names: list[str], *, from_api: bool) -> int:
        """Legt die fehlenden Systeme an und liefert ihre Zahl; ``names`` sind geprüfte FQDN.

        Seit 2.13.0: Über die API entsteht das System mit Abfrage „automatisch“, von Hand mit
        „keine“. Ein vorhandenes, von Hand angelegtes System stellt die API einmalig auf
        „automatisch“ (enable_inventory_from_api); es zählt dabei nicht als neuer Eintrag.
        """
        stamp = to_db_timestamp(utc_now())
        origin = ORIGIN_SUGGESTION_API if from_api else ORIGIN_SUGGESTION
        added = 0
        for name in names:
            system_id = find_system_id(conn, name)
            if system_id is None:
                ensure_system(conn, name, origin, stamp)
                added += 1
            elif from_api:
                enable_inventory_from_api(conn, system_id)
        return added

    def rename(self, conn: sqlite3.Connection, old: str, new: str) -> int | None:
        """Benennt das System um; liefert die Zahl seiner Server und Zertifikate.

        Server und Zertifikate verweisen auf das System; ihre Namen ziehen mit, und ein schon
        vorhandener neuer Name führt beide Systeme zusammen (rename_system_row). ``None``, wenn
        es kein System mit dem alten Namen gibt.
        """
        system_id = find_system_id(conn, old.strip().rstrip("."))
        if system_id is None:
            return None
        before = conn.execute(
            "SELECT (SELECT COUNT(*) FROM servers WHERE system_id = ?)"
            " + (SELECT COUNT(*) FROM certificate_systems WHERE system_id = ?)",
            (system_id, system_id),
        ).fetchone()[0]
        try:
            rename_system_row(conn, system_id, new)
        except SystemConflictError as exc:
            raise ValueError(str(exc)) from exc
        return before
