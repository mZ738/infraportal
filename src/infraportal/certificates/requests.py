"""Zertifikatsanforderungen, die auf einem Server erzeugt wurden (seit 3.68.0, Migration 104)."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime

from ..db import Database, from_db_timestamp, inserted_id, to_db_timestamp

STATUS_OPEN = "offen"
STATUS_ACCEPTED = "angenommen"
STATUS_DISCARDED = "verworfen"


@dataclass(frozen=True)
class CertificateRequest:
    id: int
    team: str
    system: str
    common_name: str
    csr_pem: str
    public_key_sha256: str
    replaces_id: int | None
    status: str
    created_by: str
    created_at: datetime
    closed_by: str | None
    closed_at: datetime | None
    fingerprint_sha256: str | None

    @property
    def is_open(self) -> bool:
        return self.status == STATUS_OPEN


def _row(row: sqlite3.Row) -> CertificateRequest:
    return CertificateRequest(
        id=row["id"],
        team=row["team"],
        system=row["system"],
        common_name=row["common_name"],
        csr_pem=row["csr_pem"],
        public_key_sha256=row["public_key_sha256"],
        replaces_id=row["replaces_id"],
        status=row["status"],
        created_by=row["created_by"],
        created_at=from_db_timestamp(row["created_at"]),
        closed_by=row["closed_by"],
        closed_at=from_db_timestamp(row["closed_at"]) if row["closed_at"] else None,
        fingerprint_sha256=row["fingerprint_sha256"],
    )


class RequestStore:
    def __init__(self, database: Database) -> None:
        self._db = database

    def add(
        self,
        *,
        team: str,
        system: str,
        common_name: str,
        csr_pem: str,
        public_key_sha256: str,
        replaces_id: int | None,
        created_by: str,
        now: datetime,
    ) -> int:
        with self._db.transaction() as conn:
            cursor = conn.execute(
                "INSERT INTO certificate_requests (team, system, common_name, csr_pem,"
                " public_key_sha256, replaces_id, created_by, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    team,
                    system,
                    common_name,
                    csr_pem,
                    public_key_sha256,
                    replaces_id,
                    created_by,
                    to_db_timestamp(now),
                ),
            )
            return inserted_id(cursor)

    def get(self, request_id: int) -> CertificateRequest | None:
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM certificate_requests WHERE id = ?", (request_id,)
            ).fetchone()
        return _row(row) if row else None

    def open_requests(self) -> list[CertificateRequest]:
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM certificate_requests WHERE status = ? ORDER BY created_at DESC",
                (STATUS_OPEN,),
            ).fetchall()
        return [_row(row) for row in rows]

    def close(
        self,
        request_id: int,
        status: str,
        by: str,
        now: datetime,
        fingerprint_sha256: str | None = None,
    ) -> bool:
        """Schließt eine offene Anforderung; False, wenn sie schon geschlossen war."""
        with self._db.transaction() as conn:
            return (
                conn.execute(
                    "UPDATE certificate_requests SET status = ?, closed_by = ?, closed_at = ?,"
                    " fingerprint_sha256 = ? WHERE id = ? AND status = ?",
                    (status, by, to_db_timestamp(now), fingerprint_sha256, request_id, STATUS_OPEN),
                ).rowcount
                == 1
            )
