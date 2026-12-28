"""Produkte (je ein Ordner), die Installer darin und ihre Zuordnung zur installierten Software.

Die installierte Software kommt aus der Inventarisierung (Tabelle ``system_software`` der
Anwendung „Server / Systeme“); diese Anwendung liest sie nur.

Zuordnung eines Produkts zu einem installierten Eintrag:

1. MSI: UpgradeCode einer Datei im Ordner; gilt sofort, er bleibt über Versionen gleich.
2. Sonst eine Regel, die ein Admin einmal bestätigt: Name des Uninstall-Schlüssels oder
   Anfang des Anzeigenamens, wahlweise mit Hersteller. Bis dahin „Zuordnung prüfen“.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime

from ..db import Database, from_db_timestamp, to_db_timestamp
from ..guids import normalize_guid
from ..lists import split_list
from . import versions
from .installer import KIND_MSI

ORIGIN_MANUAL = "manual"
ORIGIN_ROOT = "root"
MAX_NAME = 120
MAX_FOLDER = 400
MAX_RULE = 200
_VERSION_IN_NAME = re.compile(r"\s+v?\d+(?:\.\d+)+.*$")
_TRAILING = re.compile(r"[\s(\[\-:," + chr(0x2013) + "]+$")  # auch Gedankenstrich


class ProductConflictError(Exception):
    """Den Ordner gibt es schon als Produkt."""


@dataclass(frozen=True)
class InstallerFile:
    file_name: str
    size_bytes: int
    modified_at: datetime | None
    sha256: str
    kind: str
    version: str
    product_name: str
    publisher: str
    product_code: str
    upgrade_code: str
    error: str
    scanned_at: datetime

    @property
    def parsed(self) -> versions.Version | None:
        return versions.parse(self.version) if not self.error else None

    @property
    def is_msi(self) -> bool:
        return self.kind == KIND_MSI


@dataclass(frozen=True)
class Product:
    id: int
    name: str
    folder: str
    origin: str
    match_key: str
    match_name: str
    match_publisher: str
    rule_confirmed: bool
    created_at: datetime
    scanned_at: datetime | None
    scan_error: str
    files: tuple[InstallerFile, ...] = ()
    install_args: str = ""
    """Eigene Parameter der Installation; leer = Vorgabe der Art (seit 2.2.0)."""
    team: str = ""
    """Sachgebiet (seit 3.45.0); leer bei Produkten aus dem Stammordner, bis es jemand pflegt."""
    required_all: bool = False
    """Seit 3.69.0: Pflicht auf allen Windows-Servern (``required.py``)."""
    required_teams: tuple[str, ...] = ()
    """Seit 3.69.0: Pflicht auf den Servern dieser Sachgebiete."""
    required_products: tuple[str, ...] = ()
    """Seit 3.69.0: Pflicht auf Servern, an denen eines dieser Produkte eingetragen ist."""

    @property
    def has_requirement(self) -> bool:
        return self.required_all or bool(self.required_teams or self.required_products)

    @property
    def latest(self) -> InstallerFile | None:
        """Datei mit der höchsten Version; bei gleicher Version die zuletzt geänderte."""
        usable = [f for f in self.files if f.parsed is not None]
        if not usable:
            return None
        return max(
            usable,
            key=lambda f: (f.parsed, f.modified_at.timestamp() if f.modified_at else 0.0),
        )

    @property
    def upgrade_codes(self) -> frozenset[str]:
        return frozenset(f.upgrade_code for f in self.files if f.upgrade_code and not f.error)

    @property
    def has_rule(self) -> bool:
        return self.rule_confirmed and bool(self.match_key or self.match_name)

    @property
    def is_assigned(self) -> bool:
        """Zuordnung wirksam: über einen UpgradeCode oder eine bestätigte Regel."""
        return bool(self.upgrade_codes) or self.has_rule

    def matches(self, entry: Installed) -> bool:
        if entry.upgrade_code and entry.upgrade_code in self.upgrade_codes:
            return True
        if not self.has_rule:
            return False
        if self.match_key and entry.uninstall_key.casefold() == self.match_key.casefold():
            return True
        if not self.match_name or not entry.name.casefold().startswith(self.match_name.casefold()):
            return False
        return not self.match_publisher or (
            entry.publisher.casefold() == self.match_publisher.casefold()
        )


@dataclass(frozen=True)
class Installed:
    system_id: int
    system: str
    name: str
    version: str
    publisher: str
    uninstall_key: str
    upgrade_code: str


@dataclass(frozen=True)
class Installation:
    """Ein zugeordneter Eintrag auf einem Server und sein Stand zur Freigabe."""

    entry: Installed
    available: str
    update: bool
    newer: bool
    """Installiert ist eine höhere Version als die höchste in der Freigabe."""
    unknown: bool
    """Die installierte Version ist nicht als Zahl lesbar."""


@dataclass(frozen=True)
class Update:
    product_id: int
    product: str
    system_id: int
    system: str
    installed_name: str
    installed: str
    available: str
    file_name: str


@dataclass(frozen=True)
class Proposal:
    """Vorschlag für die Regel eines Produkts, gezählt über das Inventar."""

    uninstall_key: str
    name: str
    publisher: str
    systems: int
    examples: tuple[str, ...] = field(default=())


def compare(product: Product, entry: Installed) -> Installation:
    latest = product.latest
    installed = versions.parse(entry.version)
    if latest is None or latest.parsed is None:
        return Installation(entry, "", False, False, installed is None)
    available = latest.parsed
    if installed is None:
        return Installation(entry, latest.version, False, False, True)
    msi = latest.is_msi
    return Installation(
        entry,
        latest.version,
        versions.is_newer(
            available, installed, msi=msi, installed_parts=versions.parts(entry.version)
        ),
        versions.is_newer(installed, available, msi=msi),
        False,
    )


def name_prefix(display_name: str) -> str:
    """Anzeigename ohne Version und Rest: „PuTTY release 0.83 (64-bit)“ → „PuTTY release“."""
    cut = _VERSION_IN_NAME.sub("", display_name)
    return _TRAILING.sub("", cut).strip() or display_name.strip()


class SoftwareRepository:
    def __init__(self, database: Database) -> None:
        self._db = database

    # --- Produkte ----------------------------------------------------------------------

    def _files(self, conn: sqlite3.Connection, product_ids: list[int]) -> dict[int, list]:
        files: dict[int, list[InstallerFile]] = {pid: [] for pid in product_ids}
        if not product_ids:
            return files
        marks = ",".join("?" * len(product_ids))
        for r in conn.execute(
            f"SELECT * FROM software_files WHERE product_id IN ({marks})"  # noqa: S608
            " ORDER BY file_name COLLATE NOCASE",
            product_ids,
        ):
            files[r["product_id"]].append(
                InstallerFile(
                    file_name=r["file_name"],
                    size_bytes=r["size_bytes"],
                    modified_at=from_db_timestamp(r["modified_at"]) if r["modified_at"] else None,
                    sha256=r["sha256"],
                    kind=r["kind"],
                    version=r["version"],
                    product_name=r["product_name"],
                    publisher=r["publisher"],
                    product_code=r["product_code"],
                    upgrade_code=r["upgrade_code"],
                    error=r["error"],
                    scanned_at=from_db_timestamp(r["scanned_at"]),
                )
            )
        return files

    @staticmethod
    def _product(r: sqlite3.Row, files: list[InstallerFile]) -> Product:
        return Product(
            id=r["id"],
            name=r["name"],
            folder=r["folder"],
            origin=r["origin"],
            match_key=r["match_key"],
            match_name=r["match_name"],
            match_publisher=r["match_publisher"],
            rule_confirmed=bool(r["rule_confirmed"]),
            created_at=from_db_timestamp(r["created_at"]),
            scanned_at=from_db_timestamp(r["scanned_at"]) if r["scanned_at"] else None,
            scan_error=r["scan_error"],
            files=tuple(files),
            install_args=r["install_args"],
            team=r["team"],
            required_all=bool(r["required_all"]),
            required_teams=split_list(r["required_teams"]),
            required_products=split_list(r["required_products"]),
        )

    def list_products(self) -> list[Product]:
        with self._db.read_snapshot() as conn:
            rows = conn.execute(
                "SELECT * FROM software_products WHERE ignored = 0 ORDER BY name COLLATE NOCASE"
            ).fetchall()
            files = self._files(conn, [r["id"] for r in rows])
        return [self._product(r, files[r["id"]]) for r in rows]

    def get_product(self, product_id: int) -> Product | None:
        with self._db.read_snapshot() as conn:
            row = conn.execute(
                "SELECT * FROM software_products WHERE id = ? AND ignored = 0", (product_id,)
            ).fetchone()
            if row is None:
                return None
            files = self._files(conn, [row["id"]])
        return self._product(row, files[row["id"]])

    def add_product(
        self,
        name: str,
        folder: str,
        *,
        now: datetime,
        origin: str = ORIGIN_MANUAL,
        team: str = "",
    ) -> int:
        """Neues Produkt; ein ausgeblendetes mit demselben Ordner kommt zurück."""
        with self._db.transaction() as conn:
            row = conn.execute(
                "SELECT id, ignored FROM software_products WHERE folder = ? COLLATE NOCASE",
                (folder,),
            ).fetchone()
            if row is not None:
                if not row["ignored"]:
                    raise ProductConflictError("Diesen Ordner gibt es schon als Produkt.")
                conn.execute(
                    "UPDATE software_products SET ignored = 0, name = ?, origin = ?, team = ?"
                    " WHERE id = ?",
                    (name, origin, team, row["id"]),
                )
                return int(row["id"])
            cursor = conn.execute(
                "INSERT INTO software_products (name, folder, origin, created_at, team)"
                " VALUES (?, ?, ?, ?, ?)",
                (name, folder, origin, to_db_timestamp(now), team),
            )
            return int(cursor.lastrowid or 0)

    def set_teams(self, teams: dict[int, str]) -> int:
        """Sammelbearbeitung (seit 3.46.0): Sachgebiet vieler Produkte in einer Transaktion."""
        with self._db.transaction() as conn:
            return sum(
                conn.execute(
                    "UPDATE software_products SET team = ? WHERE id = ?", (team, number)
                ).rowcount
                for number, team in teams.items()
            )

    def update_product(self, product_id: int, name: str, folder: str, team: str) -> None:
        with self._db.transaction() as conn:
            other = conn.execute(
                "SELECT id FROM software_products WHERE folder = ? COLLATE NOCASE AND id <> ?",
                (folder, product_id),
            ).fetchone()
            if other is not None:
                raise ProductConflictError("Diesen Ordner gibt es schon als Produkt.")
            old = conn.execute(
                "SELECT folder FROM software_products WHERE id = ?", (product_id,)
            ).fetchone()
            conn.execute(
                "UPDATE software_products SET name = ?, folder = ?, team = ? WHERE id = ?",
                (name, folder, team, product_id),
            )
            if old is not None and old["folder"].casefold() != folder.casefold():
                # Anderer Ordner: Die bisher gelesenen Dateien gelten nicht mehr.
                conn.execute("DELETE FROM software_files WHERE product_id = ?", (product_id,))
                conn.execute(
                    "UPDATE software_products SET scanned_at = NULL, scan_error = '' WHERE id = ?",
                    (product_id,),
                )

    def delete_product(self, product_id: int) -> None:
        """Löschen; ein Produkt aus dem Stammordner wird nur ausgeblendet, sonst käme es zurück."""
        with self._db.transaction() as conn:
            row = conn.execute(
                "SELECT origin FROM software_products WHERE id = ?", (product_id,)
            ).fetchone()
            if row is None:
                return
            conn.execute("DELETE FROM software_files WHERE product_id = ?", (product_id,))
            if row["origin"] == ORIGIN_ROOT:
                conn.execute(
                    "UPDATE software_products SET ignored = 1, rule_confirmed = 0, match_key = '',"
                    " match_name = '', match_publisher = '', scanned_at = NULL, scan_error = ''"
                    " WHERE id = ?",
                    (product_id,),
                )
            else:
                conn.execute("DELETE FROM software_products WHERE id = ?", (product_id,))

    def known_folders(self) -> set[str]:
        """Alle Ordner, auch ausgeblendete (kleingeschrieben)."""
        with self._db.connect() as conn:
            return {
                r["folder"].casefold() for r in conn.execute("SELECT folder FROM software_products")
            }

    def set_rule(self, product_id: int, *, key: str, name: str, publisher: str) -> None:
        confirmed = 1 if key or name else 0
        with self._db.transaction() as conn:
            conn.execute(
                "UPDATE software_products SET match_key = ?, match_name = ?, match_publisher = ?,"
                " rule_confirmed = ? WHERE id = ?",
                (key, name, publisher, confirmed, product_id),
            )

    def set_requirement(self, product_id: int, *, every: bool, teams: str, products: str) -> None:
        """Soll des Produkts (seit 3.69.0); ``teams`` und ``products`` als Liste „A, B“."""
        with self._db.transaction() as conn:
            conn.execute(
                "UPDATE software_products SET required_all = ?, required_teams = ?,"
                " required_products = ? WHERE id = ?",
                (int(every), teams, products, product_id),
            )

    def set_install_args(self, product_id: int, arguments: str) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "UPDATE software_products SET install_args = ? WHERE id = ?",
                (arguments, product_id),
            )

    # --- Dateien -----------------------------------------------------------------------

    def store_scan(
        self,
        product_id: int,
        files: list[InstallerFile] | None,
        *,
        now: datetime,
        error: str = "",
    ) -> None:
        """Ergebnis eines Laufs; ``files=None`` (Ordner nicht lesbar) lässt die Dateien stehen."""
        with self._db.transaction() as conn:
            conn.execute(
                "UPDATE software_products SET scanned_at = ?, scan_error = ? WHERE id = ?",
                (to_db_timestamp(now), error, product_id),
            )
            if files is None:
                return
            conn.execute("DELETE FROM software_files WHERE product_id = ?", (product_id,))
            conn.executemany(
                "INSERT INTO software_files (product_id, file_name, size_bytes, modified_at,"
                " sha256, kind, version, product_name, publisher, product_code, upgrade_code,"
                " error, scanned_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        product_id,
                        f.file_name,
                        f.size_bytes,
                        to_db_timestamp(f.modified_at) if f.modified_at else None,
                        f.sha256,
                        f.kind,
                        f.version,
                        f.product_name,
                        f.publisher,
                        f.product_code,
                        f.upgrade_code,
                        f.error,
                        to_db_timestamp(f.scanned_at),
                    )
                    for f in files
                ],
            )

    # --- Zuordnung ---------------------------------------------------------------------

    def installed(self, system_id: int | None = None) -> list[Installed]:
        """Installierte Software aller Server, mit ``system_id`` nur eines Servers (2.5.1)."""
        where, params = (
            (" WHERE w.system_id = ?", (system_id,)) if system_id is not None else ("", ())
        )
        # where ist einer von zwei festen Texten, nie eine Eingabe.
        sql = (
            "SELECT w.system_id, s.name AS system, w.name, w.version, w.publisher,"  # noqa: S608
            " w.uninstall_key, w.upgrade_code FROM system_software w"
            f" JOIN systems s ON s.id = w.system_id{where}"
            " ORDER BY s.name COLLATE NOCASE, w.name COLLATE NOCASE"
        )
        with self._db.connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [
            Installed(
                r["system_id"],
                r["system"],
                r["name"],
                r["version"],
                r["publisher"],
                r["uninstall_key"],
                normalize_guid(r["upgrade_code"]),
            )
            for r in rows
        ]

    def installations(
        self, product: Product, entries: list[Installed] | None = None
    ) -> list[Installation]:
        if not product.is_assigned:
            return []
        pool = self.installed() if entries is None else entries
        return [compare(product, entry) for entry in pool if product.matches(entry)]

    def updates(self, *, system_id: int | None = None) -> list[Update]:
        products = self.list_products()
        entries = self.installed(system_id)
        found: list[Update] = []
        for product in products:
            latest = product.latest
            if latest is None:
                continue
            for item in self.installations(product, entries):
                if item.update:
                    found.append(
                        Update(
                            product.id,
                            product.name,
                            item.entry.system_id,
                            item.entry.system,
                            item.entry.name,
                            item.entry.version,
                            latest.version,
                            latest.file_name,
                        )
                    )
        return sorted(found, key=lambda u: (u.system.casefold(), u.product.casefold()))

    def updates_for_system(self, system_id: int) -> list[Update]:
        """Für die Seite eines Systems in „Server / Systeme“."""
        return self.updates(system_id=system_id)

    def proposals(self, product: Product, limit: int = 10) -> list[Proposal]:
        """Treffer aus dem Inventar, deren Anzeigename den Produkt- oder Dateinamen enthält."""
        needles = {product.name.casefold().strip()}
        needles |= {f.product_name.casefold().strip() for f in product.files if f.product_name}
        needles.discard("")
        groups: dict[tuple[str, str, str], set[str]] = {}
        examples: dict[tuple[str, str, str], list[str]] = {}
        for entry in self.installed():
            name = entry.name.casefold()
            if not any(needle in name for needle in needles):
                continue
            # Bei MSI ist der Schlüssel der ProductCode, der sich mit jeder Version ändert.
            key = "" if normalize_guid(entry.uninstall_key) else entry.uninstall_key
            group = (key, name_prefix(entry.name), entry.publisher)
            groups.setdefault(group, set()).add(entry.system)
            sample = f"{entry.name} {entry.version}".strip()
            if sample not in examples.setdefault(group, []) and len(examples[group]) < 3:
                examples[group].append(sample)
        ranked = sorted(groups.items(), key=lambda item: (-len(item[1]), item[0][1].casefold()))
        return [
            Proposal(key, name, publisher, len(systems), tuple(examples[(key, name, publisher)]))
            for (key, name, publisher), systems in ranked[:limit]
        ]

    def counts(self) -> dict[int, tuple[int, int]]:
        """Je Produkt: (Server mit Installation, Server mit Update)."""
        entries = self.installed()
        result: dict[int, tuple[int, int]] = {}
        for product in self.list_products():
            items = self.installations(product, entries)
            result[product.id] = (
                len({i.entry.system_id for i in items}),
                len({i.entry.system_id for i in items if i.update}),
            )
        return result
