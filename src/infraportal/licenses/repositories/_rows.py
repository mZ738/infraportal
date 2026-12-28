"""Zeilen der Datenbank als Modelle der Anwendung „Lizenzen und Zugänge“.

Gemeinsam genutzt von der Klasse ``LicenseRepository`` und ihren Teilen; aus
``repository.py`` herausgelöst.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from datetime import date, datetime

from ...db import from_db_timestamp
from ..models import Credential, License, Pool, SystemRef


def _day(value: str | None) -> date | None:
    return date.fromisoformat(value) if value else None


def _moment(value: str | None) -> datetime | None:
    return from_db_timestamp(value) if value else None


def _license(row: sqlite3.Row, systems: Sequence[SystemRef] = ()) -> License:
    return License(
        id=row["id"],
        product=row["product"],
        vendor=row["vendor"],
        kind=row["kind"],
        purchased=row["purchased"],
        used=row["used"],
        starts_on=_day(row["starts_on"]),
        ends_on=_day(row["ends_on"]),
        contract=row["contract"],
        notice=row["notice"],
        responsible=row["responsible"],
        note=row["note"],
        warn_days=row["warn_days"],
        critical_days=row["critical_days"],
        created_at=from_db_timestamp(row["created_at"]),
        updated_at=from_db_timestamp(row["updated_at"]),
        systems=tuple(systems),
        source=row["source"],
        source_key=row["source_key"],
        reported_at=_moment(row["reported_at"]),
        pool_id=row["pool_id"],
        team=row["team"],
        tenants=row["tenants"],
        license_number=row["license_number"],
        report_fields=tuple(name for name in row["report_fields"].split(",") if name),
    )


def _pool(row: sqlite3.Row, members: Sequence[int] = ()) -> Pool:
    return Pool(
        id=row["id"],
        name=row["name"],
        responsible=row["responsible"],
        note=row["note"],
        usage_warn_percent=row["usage_warn_percent"],
        created_at=from_db_timestamp(row["created_at"]),
        updated_at=from_db_timestamp(row["updated_at"]),
        member_ids=tuple(members),
        team=row["team"],
    )


def _credential(row: sqlite3.Row, systems: Sequence[SystemRef] = ()) -> Credential:
    return Credential(
        id=row["id"],
        name=row["name"],
        kind=row["kind"],
        service=row["service"],
        owner=row["owner"],
        expires_on=_day(row["expires_on"]),
        source=row["source"],
        source_key=row["source_key"],
        detail=row["detail"],
        disabled=bool(row["disabled"]),
        missing=bool(row["missing"]),
        last_seen_at=_moment(row["last_seen_at"]),
        note=row["note"],
        warn_days=row["warn_days"],
        critical_days=row["critical_days"],
        created_at=from_db_timestamp(row["created_at"]),
        updated_at=from_db_timestamp(row["updated_at"]),
        systems=tuple(systems),
        locked=bool(row["locked"]),
        locked_since=_moment(row["locked_since"]),
        lock_checked_at=_moment(row["lock_checked_at"]),
        team=row["team"],
    )
