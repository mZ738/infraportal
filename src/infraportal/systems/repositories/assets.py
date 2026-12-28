"""Zertifikate in den Speichern der Server und Belegung der Platten im Verlauf."""

from __future__ import annotations

import sqlite3
from datetime import datetime

from ...db import from_db_timestamp, to_db_timestamp
from ...forecast import Sample
from ..models import ServerCertificate
from ._base import RepositoryBase


def _certificate_of(r: sqlite3.Row) -> ServerCertificate:
    return ServerCertificate(
        store=r["store"],
        fingerprint_sha256=r["fingerprint_sha256"],
        subject=r["subject"],
        issuer=r["issuer"],
        not_before=from_db_timestamp(r["not_before"]) if r["not_before"] else None,
        not_after=from_db_timestamp(r["not_after"]) if r["not_after"] else None,
        serial=r["serial"],
        friendly_name=r["friendly_name"],
        private_key=bool(r["private_key"]),
        dns_names=tuple(n for n in r["dns_names"].split(", ") if n),
        inventory_id=r["inventory_id"],
        thumbprint=r["thumbprint"],
        der=r["der"],
    )


class AssetsMixin(RepositoryBase):
    """Bereich von ``SystemRepository``: Zertifikate und Platten."""

    def key_certificates(self, system_id: int | None = None) -> dict[int, list[ServerCertificate]]:
        """Zertifikate mit privatem Schlüssel je System, mit Nummer im Inventar (seit 2.15.0)."""
        where = " AND s.system_id = ?" if system_id is not None else ""
        params = (*(() if system_id is None else (system_id,)),)
        sql = (
            "SELECT s.*, (SELECT c.id FROM certificates c"  # noqa: S608
            " WHERE c.fingerprint_sha256 = s.fingerprint_sha256) AS inventory_id"
            f" FROM system_certificates s WHERE s.private_key = 1{where}"
            " ORDER BY s.system_id, s.not_after IS NULL, s.not_after"
        )
        found: dict[int, list[ServerCertificate]] = {}
        with self._db.connect() as conn:
            for r in conn.execute(sql, params):
                found.setdefault(r["system_id"], []).append(_certificate_of(r))
        return found

    def certificates(self, system_id: int) -> list[ServerCertificate]:
        """Zertifikate auf dem System; ``inventory_id``, wenn das Inventar sie kennt."""
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT s.*, (SELECT c.id FROM certificates c"
                " WHERE c.fingerprint_sha256 = s.fingerprint_sha256) AS inventory_id"
                " FROM system_certificates s WHERE s.system_id = ?"
                " ORDER BY s.not_after IS NULL, s.not_after, s.store",
                (system_id,),
            ).fetchall()
        return [_certificate_of(r) for r in rows]

    def uninventoried_counts(self) -> dict[int, int]:
        """Je System die Zahl der Zertifikate mit privatem Schlüssel, die das Inventar nicht kennt.

        Nur mit privatem Schlüssel: Ohne ihn ist es meist ein Zwischen- oder Fremdzertifikat, das
        kein Dienst ausliefert. Seit 2.15.0 ohne selbstsignierte (Aussteller gleich Inhaber).
        """
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT s.system_id, COUNT(*) AS n FROM system_certificates s"
                " WHERE s.private_key = 1 AND lower(s.subject) <> lower(s.issuer)"
                " AND NOT EXISTS (SELECT 1 FROM certificates c"
                " WHERE c.fingerprint_sha256 = s.fingerprint_sha256) GROUP BY s.system_id"
            ).fetchall()
        return {row["system_id"]: row["n"] for row in rows}

    def disk_samples(
        self, system_id: int, limit: int = 12
    ) -> dict[str, list[tuple[datetime, int]]]:
        """Belegung je Laufwerk in Prozent, jüngste zuerst (höchstens ``limit`` je Laufwerk)."""
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT name, sampled_at, size_bytes, free_bytes FROM system_disk_samples"
                " WHERE system_id = ? ORDER BY name, sampled_at DESC",
                (system_id,),
            ).fetchall()
        samples: dict[str, list[tuple[datetime, int]]] = {}
        for r in rows:
            entries = samples.setdefault(r["name"], [])
            if len(entries) < limit and r["size_bytes"]:
                used = round(100 * (r["size_bytes"] - r["free_bytes"]) / r["size_bytes"])
                entries.append((from_db_timestamp(r["sampled_at"]), used))
        return samples

    def disk_history(
        self, since: datetime, system_id: int | None = None
    ) -> dict[int, dict[str, list[Sample]]]:
        """Messungen der Laufwerke seit ``since``, je Server und Laufwerk (seit 2.1.0); mit
        ``system_id`` nur eines Servers (seit 2.5.1)."""
        where = " AND system_id = ?" if system_id is not None else ""
        params = (to_db_timestamp(since), *(() if system_id is None else (system_id,)))
        # where ist einer von zwei festen Texten, nie eine Eingabe.
        sql = (
            "SELECT system_id, name, sampled_at, size_bytes, free_bytes"  # noqa: S608
            f" FROM system_disk_samples WHERE sampled_at >= ?{where}"
            " ORDER BY sampled_at"
        )
        with self._db.connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        history: dict[int, dict[str, list[Sample]]] = {}
        for r in rows:
            history.setdefault(r["system_id"], {}).setdefault(r["name"], []).append(
                Sample(from_db_timestamp(r["sampled_at"]), r["size_bytes"], r["free_bytes"])
            )
        return history
