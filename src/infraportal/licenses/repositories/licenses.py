"""Lizenzen und Lizenzpools: lesen, speichern, löschen, Sammelbearbeitung.

Teil der Klasse ``LicenseRepository`` (``licenses/repository.py``).
"""

from __future__ import annotations

import sqlite3

from ...db import Database, to_db_timestamp, utc_now
from ..models import License, LicenseInput, Pool, PoolInput, UsagePoint, _iso, merge_history
from ._rows import _license, _pool
from .system_links import SystemLinksMixin
from .usage import UsageMixin


class LicensesMixin(UsageMixin, SystemLinksMixin):
    """Lizenzen und Pools; ``_db`` setzt ``LicenseRepository``. Erbt den Verlauf
    (``UsageMixin``) und die Server-Verknüpfung (``SystemLinksMixin``), die es nutzt."""

    _db: Database

    def licenses(self) -> list[License]:
        with self._db.connect() as conn:
            links = self._links(conn, "license_systems", "license_id")
            rows = conn.execute("SELECT * FROM licenses ORDER BY product COLLATE NOCASE, id")
            return [_license(row, links.get(row["id"], ())) for row in rows]

    def license(self, license_id: int) -> License | None:
        with self._db.connect() as conn:
            row = conn.execute("SELECT * FROM licenses WHERE id = ?", (license_id,)).fetchone()
            if row is None:
                return None
            links = self._links(conn, "license_systems", "license_id")
            return _license(row, links.get(license_id, ()))

    def save_license(self, data: LicenseInput, license_id: int | None = None) -> int:
        now = to_db_timestamp(utc_now())
        values = (
            data.product,
            data.vendor,
            data.kind,
            data.purchased,
            data.used,
            _iso(data.starts_on),
            _iso(data.ends_on),
            data.contract,
            data.notice,
            data.responsible,
            data.note,
            data.warn_days,
            data.critical_days,
            data.pool_id,
            data.team,
            data.tenants,
            data.license_number,
        )
        with self._db.transaction() as conn:
            if license_id is None:
                cursor = conn.execute(
                    "INSERT INTO licenses (product, vendor, kind, purchased, used, starts_on,"
                    " ends_on, contract, notice, responsible, note, warn_days, critical_days,"
                    " pool_id, team, tenants, license_number, created_at, updated_at)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (*values, now, now),
                )
                license_id = int(cursor.lastrowid or 0)
                self._record_usage(conn, license_id, now, data.purchased, data.used)
            else:
                before = conn.execute(
                    "SELECT * FROM licenses WHERE id = ?", (license_id,)
                ).fetchone()
                if before is not None and before["source"]:
                    # Seit 3.42.0: Gemeldete Lizenz - gekauft/genutzt liefert nur die Meldung,
                    # seit 3.46.0 auch die Felder, die sie zuletzt geliefert hat.
                    values = (*values[:3], before["purchased"], before["used"], *values[5:])
                    keep = {"product": 0, "vendor": 1, "ends_on": 6, "license_number": 16}
                    changed = list(values)
                    for name in before["report_fields"].split(","):
                        if name in keep:
                            changed[keep[name]] = before[name]
                    values = tuple(changed)
                # Seit 3.42.0: Verlauf nur, wenn sich eine der beiden Zahlen ändert.
                elif before is not None and (before["purchased"], before["used"]) != (
                    data.purchased,
                    data.used,
                ):
                    self._record_usage(conn, license_id, now, data.purchased, data.used)
                conn.execute(
                    "UPDATE licenses SET product = ?, vendor = ?, kind = ?, purchased = ?,"
                    " used = ?, starts_on = ?, ends_on = ?, contract = ?, notice = ?,"
                    " responsible = ?, note = ?, warn_days = ?, critical_days = ?,"
                    " pool_id = ?, team = ?, tenants = ?, license_number = ?, updated_at = ?"
                    " WHERE id = ?",
                    (*values, now, license_id),
                )
            self._set_links(conn, "license_systems", "license_id", license_id, data.system_ids)
        return license_id

    def delete_license(self, license_id: int) -> bool:
        with self._db.transaction() as conn:
            return conn.execute("DELETE FROM licenses WHERE id = ?", (license_id,)).rowcount > 0

    # -- Lizenzpools (seit 3.43.0) -----------------------------------------------------------

    def _members(self, conn: sqlite3.Connection) -> dict[int, list[int]]:
        found: dict[int, list[int]] = {}
        rows = conn.execute(
            "SELECT id, pool_id FROM licenses WHERE pool_id IS NOT NULL"
            " ORDER BY product COLLATE NOCASE, id"
        )
        for row in rows:
            found.setdefault(row["pool_id"], []).append(row["id"])
        return found

    def pools(self) -> list[Pool]:
        with self._db.connect() as conn:
            members = self._members(conn)
            rows = conn.execute("SELECT * FROM license_pools ORDER BY name COLLATE NOCASE, id")
            return [_pool(row, members.get(row["id"], ())) for row in rows]

    def pool(self, pool_id: int) -> Pool | None:
        with self._db.connect() as conn:
            row = conn.execute("SELECT * FROM license_pools WHERE id = ?", (pool_id,)).fetchone()
            if row is None:
                return None
            return _pool(row, self._members(conn).get(pool_id, ()))

    def save_pool(self, data: PoolInput, pool_id: int | None = None) -> int:
        """Pool anlegen oder ändern; die Mitglieder ersetzen die bisherigen. Eine Lizenz aus
        einem anderen Pool wechselt in diesen (sie gehört höchstens einem Pool an)."""
        now = to_db_timestamp(utc_now())
        values = (data.name, data.responsible, data.note, data.usage_warn_percent, data.team)
        with self._db.transaction() as conn:
            if pool_id is None:
                cursor = conn.execute(
                    "INSERT INTO license_pools (name, responsible, note, usage_warn_percent,"
                    " team, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (*values, now, now),
                )
                pool_id = int(cursor.lastrowid or 0)
            else:
                conn.execute(
                    "UPDATE license_pools SET name = ?, responsible = ?, note = ?,"
                    " usage_warn_percent = ?, team = ?, updated_at = ? WHERE id = ?",
                    (*values, now, pool_id),
                )
            conn.execute("UPDATE licenses SET pool_id = NULL WHERE pool_id = ?", (pool_id,))
            conn.executemany(
                "UPDATE licenses SET pool_id = ? WHERE id = ?",
                [(pool_id, number) for number in data.member_ids],
            )
        return pool_id

    def delete_pool(self, pool_id: int) -> bool:
        """Pool löschen; seine Lizenzen bleiben, ohne Pool (ON DELETE SET NULL)."""
        with self._db.transaction() as conn:
            return conn.execute("DELETE FROM license_pools WHERE id = ?", (pool_id,)).rowcount > 0

    _BULK_COLUMNS = frozenset(
        {
            ("licenses", "team"),
            ("licenses", "tenants"),
            ("licenses", "responsible"),
            ("licenses", "pool_id"),
            ("license_pools", "team"),
            ("license_pools", "responsible"),
            ("credentials", "team"),
            ("credentials", "owner"),
        }
    )

    def set_values(self, table: str, column: str, values: dict[int, str | int | None]) -> int:
        """Sammelbearbeitung (seit 3.46.0): eine Spalte vieler Einträge in einer Transaktion.

        Ein Pool gibt ein neues Sachgebiet an seine Lizenzen ohne Sachgebiet weiter (wie in
        Verwaltung → „Team fehlt“). Liefert die Zahl der geänderten Einträge."""
        if (table, column) not in self._BULK_COLUMNS:
            raise ValueError(f"{table}.{column} ist nicht für die Sammelbearbeitung freigegeben")
        now = to_db_timestamp(utc_now())
        changed = 0
        with self._db.transaction() as conn:
            for number, value in values.items():
                changed += conn.execute(
                    f"UPDATE {table} SET {column} = ?, updated_at = ? WHERE id = ?",  # noqa: S608 - Namen aus der festen Liste oben
                    (value, now, number),
                ).rowcount
                if (table, column) == ("license_pools", "team"):
                    conn.execute(
                        "UPDATE licenses SET team = ?, updated_at = ? WHERE pool_id = ?"
                        " AND team = ''",
                        (value, now, number),
                    )
        return changed

    def pool_history(self, pool_id: int) -> list[UsagePoint]:
        """Verlauf eines Pools aus dem seiner heutigen Mitglieder, neueste zuerst."""
        pool = self.pool(pool_id)
        if pool is None:
            return []
        return merge_history([self.usage_history(number) for number in pool.member_ids])
