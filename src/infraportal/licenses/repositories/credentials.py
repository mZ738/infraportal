"""Zugänge von Hand: lesen, speichern, Ablauf setzen, löschen.

Teil der Klasse ``LicenseRepository`` (``licenses/repository.py``).
"""

from __future__ import annotations

from datetime import date

from ...db import Database, to_db_timestamp, utc_now
from ..models import SOURCE_MANUAL, Credential, CredentialInput, _iso
from ._rows import _credential
from .system_links import SystemLinksMixin

AUTOMIC_TOKEN_NAME = "Token der Automic-Anbindung"  # noqa: S105 - Name eines Eintrags, kein Wert


class CredentialsMixin(SystemLinksMixin):
    """Zugänge; ``_db`` setzt ``LicenseRepository``. Erbt die Server-Verknüpfung
    (``SystemLinksMixin``), die es nutzt."""

    _db: Database

    def credentials(self) -> list[Credential]:
        with self._db.connect() as conn:
            links = self._links(conn, "credential_systems", "credential_id")
            rows = conn.execute("SELECT * FROM credentials ORDER BY name COLLATE NOCASE, id")
            return [_credential(row, links.get(row["id"], ())) for row in rows]

    def credential(self, credential_id: int) -> Credential | None:
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM credentials WHERE id = ?", (credential_id,)
            ).fetchone()
            if row is None:
                return None
            links = self._links(conn, "credential_systems", "credential_id")
            return _credential(row, links.get(credential_id, ()))

    def save_credential(self, data: CredentialInput, credential_id: int | None = None) -> int:
        """Von Hand anlegen oder ändern. Bei einem Zugang aus einer Quelle ändert das Formular
        nur Besitzer, Bemerkung, Fristen und Server; den Rest liefert die Quelle."""
        now = to_db_timestamp(utc_now())
        with self._db.transaction() as conn:
            if credential_id is None:
                cursor = conn.execute(
                    "INSERT INTO credentials (name, kind, service, owner, expires_on, source,"
                    " note, warn_days, critical_days, team, created_at, updated_at)"
                    " VALUES (?, ?, ?, ?, ?, 'manual', ?, ?, ?, ?, ?, ?)",
                    (
                        data.name,
                        data.kind,
                        data.service,
                        data.owner,
                        _iso(data.expires_on),
                        data.note,
                        data.warn_days,
                        data.critical_days,
                        data.team,
                        now,
                        now,
                    ),
                )
                credential_id = int(cursor.lastrowid or 0)
            else:
                row = conn.execute(
                    "SELECT source FROM credentials WHERE id = ?", (credential_id,)
                ).fetchone()
                if row is None:
                    raise KeyError(credential_id)
                if row["source"] == SOURCE_MANUAL:
                    conn.execute(
                        "UPDATE credentials SET name = ?, kind = ?, service = ?, owner = ?,"
                        " expires_on = ?, note = ?, warn_days = ?, critical_days = ?,"
                        " team = ?, updated_at = ? WHERE id = ?",
                        (
                            data.name,
                            data.kind,
                            data.service,
                            data.owner,
                            _iso(data.expires_on),
                            data.note,
                            data.warn_days,
                            data.critical_days,
                            data.team,
                            now,
                            credential_id,
                        ),
                    )
                else:
                    conn.execute(
                        "UPDATE credentials SET owner = ?, note = ?, warn_days = ?,"
                        " critical_days = ?, team = ?, updated_at = ? WHERE id = ?",
                        (
                            data.owner,
                            data.note,
                            data.warn_days,
                            data.critical_days,
                            data.team,
                            now,
                            credential_id,
                        ),
                    )
            self._set_links(
                conn, "credential_systems", "credential_id", credential_id, data.system_ids
            )
        return credential_id

    def set_expiry(self, credential_id: int, expires_on: date | None, detail: str) -> None:
        """Ablauf des PAT der Azure-DevOps-Anbindung von Hand (seit 3.41.1).

        Die Einstellung dazu schreibt web.py; das hier zeigt das Datum sofort, nicht erst nach dem
        nächsten Abruf."""
        with self._db.transaction() as conn:
            conn.execute(
                "UPDATE credentials SET expires_on = ?, detail = ?, updated_at = ? WHERE id = ?",
                (_iso(expires_on), detail, to_db_timestamp(utc_now()), credential_id),
            )

    def delete_credential(self, credential_id: int) -> bool:
        with self._db.transaction() as conn:
            return (
                conn.execute("DELETE FROM credentials WHERE id = ?", (credential_id,)).rowcount > 0
            )
