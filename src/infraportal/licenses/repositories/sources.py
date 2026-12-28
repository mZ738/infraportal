"""Automatische Quellen: Zugänge aus AD und Azure DevOps, Sperre der AD-Konten, Abrufe.

Teil der Klasse ``LicenseRepository`` (``licenses/repository.py``).
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from ...db import Database, from_db_timestamp, to_db_timestamp, utc_now
from ..models import FETCH_LOCKOUT, SOURCE_AD, Fetch, FoundCredential, _iso

KEEP_FETCHES = 200


class SourcesMixin:
    """Quellen, Sperrprüfung und Abrufe; ``_db`` setzt ``LicenseRepository``."""

    _db: Database

    def apply_source(
        self, source: str, found: Sequence[FoundCredential], *, complete: bool, now: datetime
    ) -> tuple[int, int]:
        """Zugänge einer Quelle übernehmen: (neu, nicht mehr gefunden).

        Vorhandene werden auf den Stand der Quelle gebracht, ohne Besitzer, Bemerkung, Fristen
        und Server anzufassen. Nur wenn ``complete`` (die Quelle hat vollständig geantwortet),
        gilt ein Zugang, der fehlt, als „nicht mehr gefunden“; gelöscht wird er nie.
        """
        stamp = to_db_timestamp(now)
        added = 0
        with self._db.transaction() as conn:
            existing = {
                row["source_key"]: row["id"]
                for row in conn.execute(
                    "SELECT id, source_key FROM credentials WHERE source = ?", (source,)
                )
            }
            seen: set[str] = set()
            for item in found:
                seen.add(item.source_key)
                if item.source_key in existing:
                    conn.execute(
                        "UPDATE credentials SET name = ?, kind = ?, service = ?, expires_on = ?,"
                        " detail = ?, disabled = ?, missing = 0, last_seen_at = ?"
                        " WHERE id = ?",
                        (
                            item.name,
                            item.kind,
                            item.service,
                            _iso(item.expires_on),
                            item.detail,
                            int(item.disabled),
                            stamp,
                            existing[item.source_key],
                        ),
                    )
                else:
                    conn.execute(
                        "INSERT INTO credentials (name, kind, service, owner, expires_on,"
                        " source, source_key, detail, disabled, last_seen_at, created_at,"
                        " updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            item.name,
                            item.kind,
                            item.service,
                            item.owner,
                            _iso(item.expires_on),
                            source,
                            item.source_key,
                            item.detail,
                            int(item.disabled),
                            stamp,
                            stamp,
                            stamp,
                        ),
                    )
                    added += 1
            gone = [number for key, number in existing.items() if key not in seen]
            if complete and gone:
                conn.executemany(
                    "UPDATE credentials SET missing = 1 WHERE id = ? AND missing = 0",
                    [(number,) for number in gone],
                )
        return added, len(gone) if complete else 0

    # -- Sperre der AD-Konten (seit 3.42.0) ------------------------------------------------

    def lock_targets(self) -> list[tuple[int, str]]:
        """(Zugang, Domäne\\Anmeldename) der AD-Konten, deren Sperre geprüft wird: nicht
        deaktiviert, nicht verschwunden."""
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT id, source_key FROM credentials"
                " WHERE source = ? AND disabled = 0 AND missing = 0 ORDER BY id",
                (SOURCE_AD,),
            ).fetchall()
        return [(row["id"], row["source_key"]) for row in rows if "\\" in row["source_key"]]

    def set_lock_states(
        self, states: dict[int, tuple[bool, datetime | None]], now: datetime | None = None
    ) -> tuple[list[int], list[int]]:
        """Ergebnis eines Prüflaufs speichern: Zugang → (gesperrt, seit). Gibt (neu gesperrt,
        entsperrt) zurück. AD-Konten, die nicht mehr geprüft werden (deaktiviert, verschwunden),
        gelten danach als nicht gesperrt: Sie melden ohnehin nichts."""
        moment = to_db_timestamp(now or utc_now())
        newly, released = [], []
        with self._db.transaction() as conn:
            before = {
                row["id"]: bool(row["locked"])
                for row in conn.execute(
                    "SELECT id, locked FROM credentials WHERE source = ?", (SOURCE_AD,)
                )
            }
            for credential_id, (locked, since) in states.items():
                if credential_id not in before:
                    continue
                conn.execute(
                    "UPDATE credentials SET locked = ?, locked_since = ?, lock_checked_at = ?"
                    " WHERE id = ?",
                    (
                        int(locked),
                        to_db_timestamp(since) if locked and since else None,
                        moment,
                        credential_id,
                    ),
                )
                if locked and not before[credential_id]:
                    newly.append(credential_id)
                elif not locked and before[credential_id]:
                    released.append(credential_id)
            conn.execute(
                "UPDATE credentials SET locked = 0, locked_since = NULL"
                " WHERE source = ? AND locked = 1 AND (disabled = 1 OR missing = 1)",
                (SOURCE_AD,),
            )
        return newly, released

    # -- Abrufe ----------------------------------------------------------------------------

    def record_fetch(
        self,
        source: str,
        started: datetime,
        *,
        ok: bool,
        rows: int = 0,
        message: str = "",
        finished: datetime | None = None,
    ) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "INSERT INTO license_fetches (source, started_at, finished_at, ok, rows, message)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (
                    source,
                    to_db_timestamp(started),
                    to_db_timestamp(finished or utc_now()),
                    int(ok),
                    rows,
                    message[:1000],
                ),
            )
            conn.execute(
                "DELETE FROM license_fetches WHERE id NOT IN"
                " (SELECT id FROM license_fetches ORDER BY id DESC LIMIT ?)",
                (KEEP_FETCHES,),
            )

    def fetches(self, limit: int = 50) -> list[Fetch]:
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM license_fetches ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [
            Fetch(
                id=row["id"],
                source=row["source"],
                started_at=from_db_timestamp(row["started_at"]),
                finished_at=from_db_timestamp(row["finished_at"]),
                ok=bool(row["ok"]),
                rows=row["rows"],
                message=row["message"],
            )
            for row in rows
        ]

    def failures_in_a_row(self) -> dict[str, int]:
        """Je Quelle: gescheiterte Abrufe seit dem letzten gelungenen."""
        found: dict[str, int] = {}
        done: set[str] = set()
        for fetch in self.fetches(KEEP_FETCHES):
            if fetch.source in done:
                continue
            if fetch.ok:
                done.add(fetch.source)
                found.setdefault(fetch.source, 0)
            else:
                found[fetch.source] = found.get(fetch.source, 0) + 1
        return found

    def last_fetch(self) -> datetime | None:
        """Letzter Abruf der Quellen (ohne die Prüfläufe auf Sperre: die laufen alle paar
        Minuten und dürfen den Abruf alle paar Stunden nicht verschieben)."""
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT started_at FROM license_fetches WHERE source <> ? ORDER BY id DESC LIMIT 1",
                (FETCH_LOCKOUT,),
            ).fetchone()
        return from_db_timestamp(row["started_at"]) if row else None
