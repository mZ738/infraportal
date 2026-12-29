"""Datenzugriff für Zertifikate und Benachrichtigungsprotokoll."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from .. import teamscope
from ..db import Database, from_db_timestamp, to_db_timestamp, utc_now
from ..fielderrors import Collector
from ..hostnames import MAX_LENGTH as MAX_HOSTNAME_LENGTH
from ..jobs import record_job
from ..lists import normalize_list, split_list
from ..repository import User
from ..security import hash_token, new_token
from ..systems.repositories.systems import link_certificate_systems
from ..team_term import TERM, Titles
from .certparse import ParsedCertificate
from .weakness import matches_filter

MAX_NOTES_LENGTH = 20_000
MAX_FIELD_LENGTH = 200
MAX_SEARCH_LENGTH = 200


class DuplicateCertificateError(Exception):
    def __init__(self, existing_id: int) -> None:
        super().__init__("Zertifikat ist bereits vorhanden")
        self.existing_id = existing_id


class ReplacementError(ValueError):
    """Das zu ersetzende Zertifikat existiert nicht (mehr) oder wurde bereits ersetzt."""


# Spaltennamen der manuell gepflegten Felder (feste Konstante, nie Benutzereingabe).
METADATA_COLUMNS: tuple[str, ...] = (
    "label",
    "kind",
    "team",
    "products",
    "tenants",
    "status",
    "purpose",
    "system",
    "applications",
    "owner",
    "notes",
    "workflow",
    "external_dependency",
    "renewal",
)
# Mehrzeilige Freitextfelder ohne Vorschläge.
MULTILINE_COLUMNS: frozenset[str] = frozenset({"notes", "workflow"})
# Mehrere Werte, gespeichert als "a, b".
LIST_COLUMNS: frozenset[str] = frozenset({"products", "tenants", "system", "applications"})
# Ja/Nein-Felder (in der Datenbank 0/1, im Formular Checkbox).
BOOLEAN_COLUMNS: frozenset[str] = frozenset({"external_dependency"})
# Durchsuchbare Textfelder.
TEXT_COLUMNS: tuple[str, ...] = tuple(c for c in METADATA_COLUMNS if c not in BOOLEAN_COLUMNS)

_CERTIFICATE_BASE_COLUMNS: tuple[str, ...] = (
    "fingerprint_sha256",
    "subject",
    "common_name",
    "issuer",
    "issuer_common_name",
    "serial_number",
    "not_before",
    "not_after",
    "subject_alt_names_json",
    "key_description",
    "signature_algorithm",
    "key_usage_json",
    "extended_key_usage_json",
    "is_ca",
    "is_self_signed",
    "pem",
    "source_filename",
    "created_by",
    "created_at",
    "updated_at",
)
_INSERT_COLUMNS = (*_CERTIFICATE_BASE_COLUMNS, *METADATA_COLUMNS)
# Nur aus Konstanten zusammengesetzt; Werte laufen ausschließlich über Platzhalter.
_INSERT_CERTIFICATE_SQL = (
    f"INSERT INTO certificates ({', '.join(_INSERT_COLUMNS)})"  # noqa: S608
    f" VALUES ({', '.join('?' * len(_INSERT_COLUMNS))})"
)

# system: exakter Filter für Querverweise aus dem Firewall-Management (Server / System).
FILTER_COLUMNS: frozenset[str] = frozenset(
    {"kind", "team", "tenants", "status", "system", "applications", "renewal"}
)

SECURITY_FILTER = "security"
"""Filter „Sicherheit“: keine Spalte, sondern aus den Angaben berechnet (weakness.py)."""

# Felder der Sammelbearbeitung (seit 3.46.0, certificates/web/bulk.py).
BULK_COLUMNS: frozenset[str] = frozenset(
    {"team", "kind", "status", "owner", "products", "tenants", "applications", "renewal"}
)

RENEWAL_ACME = "ACME"
RENEWAL_ADCS = "ADCS"
RENEWAL_MANUAL = "manuell"
RENEWALS: tuple[str, ...] = (RENEWAL_ACME, RENEWAL_ADCS, RENEWAL_MANUAL)
"""Wie ein Zertifikat erneuert wird (seit 3.68.0); leer = nicht angegeben."""
AUTOMATIC_RENEWALS: frozenset[str] = frozenset({RENEWAL_ACME, RENEWAL_ADCS})
"""Erneuern sich selbst: Steht ein solches Zertifikat kurz vor Ablauf noch da, ist die
Erneuerung ausgeblieben."""
RENEWAL_LABELS = {
    RENEWAL_ACME: "ACME (automatisch)",
    RENEWAL_ADCS: "ADCS-Autoenrollment (automatisch)",
    RENEWAL_MANUAL: "manuell",
}


def normalize_renewal(value: str) -> str:
    """Einer der Werte aus :data:`RENEWALS` (Groß-/Kleinschreibung egal) oder leer."""
    cleaned = value.strip()
    if not cleaned:
        return ""
    for known in RENEWALS:
        if cleaned.casefold() == known.casefold():
            return known
    raise ValueError("Erneuerung: ACME, ADCS, manuell oder leer")


REPLACED_STATUS = "Ersetzt"
"""Status, den ein Zertifikat beim Ersetzen automatisch erhält."""

DEFAULT_SORT = "days"
"""Standard: kürzeste Restlaufzeit zuerst (entspricht „Gültig bis“ aufsteigend)."""

FIELD_TITLES = Titles(
    {
        "label": "Bezeichnung",
        "kind": "Art",
        "team": "{TERM.one}",
        "products": "Produkte",
        "tenants": "Mandant",
        "status": "Status",
        "purpose": "Zweck",
        "system": "Server / System",
        "applications": "Anwendung",
        "owner": "Verantwortlich",
        "notes": "Notizen",
        "workflow": "Workflow",
        "external_dependency": "Externe Abhängigkeit",
        "renewal": "Erneuerung",
    }
)


@dataclass(frozen=True)
class CertificateMetadata:
    """Manuell gepflegte Angaben; alles andere stammt unveränderlich aus dem Zertifikat."""

    label: str = ""
    kind: str = ""
    team: str = ""
    products: str = ""
    tenants: str = ""
    status: str = ""
    purpose: str = ""
    system: str = ""
    applications: str = ""
    owner: str = ""
    notes: str = ""
    workflow: str = ""
    external_dependency: bool = False
    renewal: str = ""
    """ACME, ADCS, manuell oder leer (seit 3.68.0)."""

    @property
    def renews_itself(self) -> bool:
        return self.renewal in AUTOMATIC_RENEWALS

    @property
    def product_list(self) -> tuple[str, ...]:
        return split_list(self.products)

    @property
    def tenant_list(self) -> tuple[str, ...]:
        return split_list(self.tenants)

    @property
    def application_list(self) -> tuple[str, ...]:
        return split_list(self.applications)

    @property
    def system_list(self) -> tuple[str, ...]:
        return split_list(self.system)

    @classmethod
    def validated(cls, raw: Mapping[str, str]) -> CertificateMetadata:
        """Bereinigt und prüft Formularwerte (Textfelder mit Vorschlägen, Ja/Nein-Felder)."""
        values: dict[str, Any] = {}
        # Alle Felder prüfen, damit die Fehlerübersicht jeden Fehler auf einmal nennt.
        errors = Collector()
        for name in METADATA_COLUMNS:
            value = raw.get(name, "")
            with errors.field(name):
                if name in BOOLEAN_COLUMNS:
                    values[name] = form_bool(value)
                elif name in MULTILINE_COLUMNS:
                    values[name] = normalize_notes(value, FIELD_TITLES[name])
                elif name == "system":
                    # Seit 1.34.0 je Eintrag ein FQDN, also bis 253 Zeichen (hostnames.py).
                    values[name] = normalize_list(
                        value, FIELD_TITLES[name], max_item_length=MAX_HOSTNAME_LENGTH
                    )
                elif name in LIST_COLUMNS:
                    values[name] = normalize_list(value, FIELD_TITLES[name])
                elif name == "renewal":
                    values[name] = normalize_renewal(value)
                else:
                    values[name] = normalize_single_line(value, FIELD_TITLES[name])
        errors.raise_if_any()
        return cls(**values)

    @classmethod
    def unvalidated(cls, raw: Mapping[str, str]) -> CertificateMetadata:
        """Formularwerte unverändert für die erneute Anzeige nach einem Fehler."""
        values: dict[str, Any] = {
            name: form_bool(raw.get(name, "")) if name in BOOLEAN_COLUMNS else raw.get(name, "")
            for name in METADATA_COLUMNS
        }
        return cls(**values)


def require_team(metadata: CertificateMetadata) -> None:
    """Sachgebiet ist in den Formularen Pflicht (seit 3.45.0).

    Ohne Sachgebiet sähe ein auf Sachgebiete eingeschränkter Benutzer das Zertifikat nie. Getrennt
    von ``validated``, damit das
    Formular den Fehler zusammen mit dem zu den Servernamen nennt.
    """
    if not metadata.team:
        raise ValueError(f"Bitte das {TERM.one} angeben.")
    teamscope.check_allowed(metadata.team)


def form_bool(value: str) -> bool:
    """Checkbox: angehakt sendet der Browser einen Wert, sonst gar nichts."""
    return value.strip().lower() in {"1", "on", "true", "ja"}


def normalize_single_line(value: str, title: str, max_length: int = MAX_FIELD_LENGTH) -> str:
    single_line = " ".join(value.split())
    if len(single_line) > max_length:
        raise ValueError(f"{title} darf höchstens {max_length} Zeichen lang sein")
    return single_line


@dataclass(frozen=True)
class PendingUpload:
    pem: str
    source_filename: str | None
    chain_count: int
    replaces_id: int | None
    private_key_discarded: bool = False


@dataclass(frozen=True)
class CertificateRecord:
    id: int
    fingerprint_sha256: str
    subject: str
    common_name: str | None
    issuer: str
    issuer_common_name: str | None
    serial_number: str
    not_before: datetime
    not_after: datetime
    subject_alt_names: tuple[str, ...]
    key_description: str
    signature_algorithm: str
    key_usage: tuple[str, ...]
    extended_key_usage: tuple[str, ...]
    is_ca: bool
    is_self_signed: bool
    pem: str
    source_filename: str | None
    metadata: CertificateMetadata
    archived: bool
    replaced_by_id: int | None
    predecessor_id: int | None
    created_by: str | None
    created_at: datetime
    updated_at: datetime
    ticket_id: int | None = None
    """Nummer des Tickets (Arbeitselement) zu diesem Zertifikat, falls eines verknüpft ist."""

    @property
    def notes(self) -> str:
        return self.metadata.notes

    @property
    def display_name(self) -> str:
        if self.metadata.label:
            return self.metadata.label
        if self.common_name:
            return self.common_name
        if self.subject_alt_names:
            return self.subject_alt_names[0].split(":", 1)[1]
        return self.subject or self.fingerprint_sha256[:23]

    def remaining(self, now: datetime) -> timedelta:
        return self.not_after - now


def _metadata_from_row(row: sqlite3.Row) -> CertificateMetadata:
    values: dict[str, Any] = {
        name: bool(row[name]) if name in BOOLEAN_COLUMNS else row[name] for name in METADATA_COLUMNS
    }
    return CertificateMetadata(**values)


def _row_to_certificate(row: sqlite3.Row) -> CertificateRecord:
    return CertificateRecord(
        id=row["id"],
        fingerprint_sha256=row["fingerprint_sha256"],
        subject=row["subject"],
        common_name=row["common_name"],
        issuer=row["issuer"],
        issuer_common_name=row["issuer_common_name"],
        serial_number=row["serial_number"],
        not_before=from_db_timestamp(row["not_before"]),
        not_after=from_db_timestamp(row["not_after"]),
        subject_alt_names=tuple(json.loads(row["subject_alt_names_json"])),
        key_description=row["key_description"],
        signature_algorithm=row["signature_algorithm"],
        key_usage=tuple(json.loads(row["key_usage_json"])),
        extended_key_usage=tuple(json.loads(row["extended_key_usage_json"])),
        is_ca=bool(row["is_ca"]),
        is_self_signed=bool(row["is_self_signed"]),
        pem=row["pem"],
        source_filename=row["source_filename"],
        metadata=_metadata_from_row(row),
        archived=bool(row["archived"]),
        replaced_by_id=row["replaced_by_id"],
        predecessor_id=row["predecessor_id"],
        created_by=row["created_by_username"],
        created_at=from_db_timestamp(row["created_at"]),
        updated_at=from_db_timestamp(row["updated_at"]),
        ticket_id=row["ticket_id"],
    )


_CERT_SELECT = """
    SELECT c.*, u.username AS created_by_username,
           (SELECT p.id FROM certificates p WHERE p.replaced_by_id = c.id
            ORDER BY p.id DESC LIMIT 1) AS predecessor_id,
           (SELECT t.work_item_id FROM certificate_tickets t
            WHERE t.certificate_id = c.id) AS ticket_id
    FROM certificates c
    LEFT JOIN users u ON u.id = c.created_by
"""


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def normalize_notes(notes: str, title: str = "Notizen") -> str:
    cleaned = notes.replace("\r\n", "\n").replace("\r", "\n").strip()
    if len(cleaned) > MAX_NOTES_LENGTH:
        raise ValueError(f"{title}: höchstens {MAX_NOTES_LENGTH} Zeichen erlaubt")
    return cleaned


class Repository:
    def __init__(self, database: Database) -> None:
        self._db = database

    @property
    def database(self) -> Database:
        """Für das Übernehmen vom Server (2.17.0), das die Daten der Systeme liest."""
        return self._db

    def record_job(self, job: str, *, ok: bool, summary: str) -> None:
        record_job(self._db, job, ok=ok, summary=summary)

    # --- Zertifikate ----------------------------------------------------------------------

    def found_on(self, fingerprint_sha256: str) -> list[tuple[int, str, str]]:
        """Systeme, auf denen die Inventarisierung dieses Zertifikat gefunden hat (seit 1.38.0):
        (Nummer des Systems, Name, Speicher)."""
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT y.id, y.name, s.store FROM system_certificates s"
                " JOIN systems y ON y.id = s.system_id WHERE s.fingerprint_sha256 = ?"
                " ORDER BY y.name COLLATE NOCASE, s.store",
                (fingerprint_sha256,),
            ).fetchall()
        return [(row["id"], row["name"], row["store"]) for row in rows]

    def find_by_fingerprint(self, fingerprint_sha256: str) -> int | None:
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT id FROM certificates WHERE fingerprint_sha256 = ?", (fingerprint_sha256,)
            ).fetchone()
        return row[0] if row else None

    def add_certificate(
        self,
        parsed: ParsedCertificate,
        *,
        metadata: CertificateMetadata,
        source_filename: str | None,
        created_by: User,
        replaces_id: int | None = None,
    ) -> int:
        """Legt ein Zertifikat an; mit replaces_id wird das alte atomar archiviert, verknüpft und
        erhält den Status "Ersetzt"."""
        now = to_db_timestamp(utc_now())
        with self._db.transaction() as conn:
            existing = conn.execute(
                "SELECT id FROM certificates WHERE fingerprint_sha256 = ?",
                (parsed.fingerprint_sha256,),
            ).fetchone()
            if existing is not None:
                raise DuplicateCertificateError(existing[0])
            if replaces_id is not None:
                old = conn.execute(
                    "SELECT replaced_by_id FROM certificates WHERE id = ?", (replaces_id,)
                ).fetchone()
                if old is None:
                    raise ReplacementError("Das zu ersetzende Zertifikat existiert nicht mehr")
                if old["replaced_by_id"] is not None:
                    raise ReplacementError("Dieses Zertifikat wurde bereits ersetzt")
            cursor = conn.execute(
                _INSERT_CERTIFICATE_SQL,
                (
                    parsed.fingerprint_sha256,
                    parsed.subject,
                    parsed.common_name,
                    parsed.issuer,
                    parsed.issuer_common_name,
                    parsed.serial_number,
                    to_db_timestamp(parsed.not_before),
                    to_db_timestamp(parsed.not_after),
                    json.dumps(list(parsed.subject_alt_names)),
                    parsed.key_description,
                    parsed.signature_algorithm,
                    json.dumps(list(parsed.key_usage)),
                    json.dumps(list(parsed.extended_key_usage)),
                    int(parsed.is_ca),
                    int(parsed.is_self_signed),
                    parsed.pem,
                    source_filename,
                    created_by.id,
                    now,
                    now,
                    *(getattr(metadata, name) for name in METADATA_COLUMNS),
                ),
            )
            new_id = cursor.lastrowid or 0
            link_certificate_systems(conn, new_id, metadata.system_list, now)
            if replaces_id is not None:
                conn.execute(
                    "UPDATE certificates SET archived = 1, replaced_by_id = ?, status = ?,"
                    " updated_at = ? WHERE id = ?",
                    (new_id, REPLACED_STATUS, now, replaces_id),
                )
            return new_id

    def get_certificate(self, certificate_id: int) -> CertificateRecord | None:
        with self._db.connect() as conn:
            row = conn.execute(_CERT_SELECT + " WHERE c.id = ?", (certificate_id,)).fetchone()
        return _row_to_certificate(row) if row else None

    def list_certificates(
        self,
        *,
        search: str = "",
        include_archived: bool = False,
        filters: Mapping[str, str] | None = None,
        sort: str = DEFAULT_SORT,
        descending: bool = False,
    ) -> list[CertificateRecord]:
        """filters: exakte Treffer auf kind, team oder status; leere Werte werden ignoriert.
        SECURITY_FILTER nimmt einen Wert aus weakness.SECURITY_FILTERS.

        sort: einer der Schlüssel aus SORT_KEYS (siehe sort_certificates).
        """
        if sort not in SORT_KEYS:
            raise ValueError(f"Unbekannte Sortierung: {sort}")
        clauses: list[str] = []
        params: list[object] = []
        if not include_archived:
            clauses.append("c.archived = 0")
        security = ""
        for column, value in (filters or {}).items():
            if column == SECURITY_FILTER:
                security = value
                continue
            if column not in FILTER_COLUMNS:
                raise ValueError(f"Unbekannter Filter: {column}")
            if value:
                if column in LIST_COLUMNS:
                    # Genau ein Eintrag der Liste "a, b" (lower wie NOCASE nur für ASCII).
                    clauses.append(
                        f"instr(', ' || lower(c.{column}) || ',', ', ' || lower(?) || ',') > 0"
                    )
                else:
                    clauses.append(f"c.{column} = ? COLLATE NOCASE")
                params.append(value)
        term = search.strip()[:MAX_SEARCH_LENGTH]
        if term:
            pattern = f"%{_escape_like(term)}%"
            searchable = (
                *(f"c.{name}" for name in TEXT_COLUMNS if name != "notes"),
                "c.common_name",
                "c.subject",
                "c.issuer",
                "c.subject_alt_names_json",
                "c.serial_number",
                "c.fingerprint_sha256",
                "c.notes",
            )
            clauses.append(
                "(" + " OR ".join(f"{col} LIKE ? ESCAPE '\\'" for col in searchable) + ")"
            )
            params.extend([pattern] * len(searchable))
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        with self._db.connect() as conn:
            rows = conn.execute(
                _CERT_SELECT + where + " ORDER BY c.archived ASC, c.not_after ASC, c.id ASC",
                params,
            ).fetchall()
        certificates = [_row_to_certificate(row) for row in rows]
        if security:
            certificates = [c for c in certificates if matches_filter(c, security)]
        return sort_certificates(certificates, sort=sort, descending=descending)

    def update_metadata(self, certificate_id: int, metadata: CertificateMetadata) -> bool:
        now = to_db_timestamp(utc_now())
        with self._db.transaction() as conn:
            assignments = ", ".join(f"{name} = ?" for name in METADATA_COLUMNS)
            cursor = conn.execute(
                f"UPDATE certificates SET {assignments}, updated_at = ? WHERE id = ?",  # noqa: S608
                (
                    *(getattr(metadata, name) for name in METADATA_COLUMNS),
                    now,
                    certificate_id,
                ),
            )
            if cursor.rowcount == 1:
                link_certificate_systems(conn, certificate_id, metadata.system_list, now)
        return cursor.rowcount == 1

    def set_metadata_values(self, column: str, values: Mapping[int, str]) -> int:
        """Sammelbearbeitung (seit 3.46.0): ein Feld vieler Zertifikate in einer Transaktion.

        Nur die Felder aus :data:`BULK_COLUMNS`; „Server / System“ nicht, weil daran die
        Verknüpfung mit Server / Systeme hängt. Liefert die Zahl der geänderten Zertifikate."""
        if column not in BULK_COLUMNS:
            raise ValueError(f"Feld {column} ist nicht für die Sammelbearbeitung freigegeben")
        now = to_db_timestamp(utc_now())
        with self._db.transaction() as conn:
            return sum(
                conn.execute(
                    f"UPDATE certificates SET {column} = ?, updated_at = ? WHERE id = ?",  # noqa: S608 - Spalte aus BULK_COLUMNS
                    (value, now, number),
                ).rowcount
                for number, value in values.items()
            )

    # --- Ausstehende Uploads (Prüfdialog vor dem Speichern) -------------------------------

    def create_pending_upload(self, user: User, pending: PendingUpload, ttl: timedelta) -> str:
        token = new_token()
        now = utc_now()
        with self._db.transaction() as conn:
            conn.execute(
                "DELETE FROM pending_uploads WHERE expires_at <= ?", (to_db_timestamp(now),)
            )
            conn.execute(
                "INSERT INTO pending_uploads (token_hash, user_id, pem, source_filename,"
                " chain_count, replaces_id, private_key_discarded, created_at, expires_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    hash_token(token),
                    user.id,
                    pending.pem,
                    pending.source_filename,
                    pending.chain_count,
                    pending.replaces_id,
                    int(pending.private_key_discarded),
                    to_db_timestamp(now),
                    to_db_timestamp(now + ttl),
                ),
            )
        return token

    def get_pending_upload(self, token: str, user: User) -> PendingUpload | None:
        """Nur der hochladende Benutzer kann den Upload sehen oder bestätigen."""
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT pem, source_filename, chain_count, replaces_id, private_key_discarded"
                " FROM pending_uploads"
                " WHERE token_hash = ? AND user_id = ? AND expires_at > ?",
                (hash_token(token), user.id, to_db_timestamp(utc_now())),
            ).fetchone()
        if row is None:
            return None
        return PendingUpload(
            pem=row["pem"],
            source_filename=row["source_filename"],
            chain_count=row["chain_count"],
            replaces_id=row["replaces_id"],
            private_key_discarded=bool(row["private_key_discarded"]),
        )

    def delete_pending_upload(self, token: str, user: User) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "DELETE FROM pending_uploads WHERE token_hash = ? AND user_id = ?",
                (hash_token(token), user.id),
            )

    def set_archived(self, certificate_id: int, archived: bool) -> bool:
        with self._db.transaction() as conn:
            cursor = conn.execute(
                "UPDATE certificates SET archived = ?, updated_at = ? WHERE id = ?",
                (int(archived), to_db_timestamp(utc_now()), certificate_id),
            )
        return cursor.rowcount == 1

    def delete_certificate(self, certificate_id: int) -> bool:
        with self._db.transaction() as conn:
            cursor = conn.execute("DELETE FROM certificates WHERE id = ?", (certificate_id,))
        return cursor.rowcount == 1

    # --- Benachrichtigungen ---------------------------------------------------------------

    def active_certificates_expiring_before(
        self, limit: datetime, skip_statuses: Sequence[str] = ()
    ) -> list[CertificateRecord]:
        """Nicht archivierte Zertifikate, deren Status keine Benachrichtigung ausschließt."""
        with self._db.connect() as conn:
            rows = conn.execute(
                _CERT_SELECT + " WHERE c.archived = 0 AND c.not_after <= ? ORDER BY c.not_after",
                (to_db_timestamp(limit),),
            ).fetchall()
        # Vergleich in Python, da SQLite NOCASE nur ASCII kennt („GELÖSCHT“ vs. „Gelöscht“).
        skip = {status.casefold() for status in skip_statuses}
        certificates = [_row_to_certificate(row) for row in rows]
        return [c for c in certificates if c.metadata.status.casefold() not in skip]

    # --- Tickets --------------------------------------------------------------------------

    def certificates_without_ticket_expiring_before(
        self, now: datetime, limit: datetime, skip_statuses: Sequence[str] = ()
    ) -> list[CertificateRecord]:
        """Noch gültige, nicht archivierte Zertifikate ohne Ticket, die vor ``limit`` ablaufen.

        Eine laufende Reservierung zählt hier nicht als Ticket; sie wird beim Anlegen geprüft.
        """
        with self._db.connect() as conn:
            rows = conn.execute(
                # Nur aus Konstanten zusammengesetzt; Werte laufen über Platzhalter.
                _CERT_SELECT  # noqa: S608
                + " WHERE c.archived = 0 AND c.not_after > ? AND c.not_after < ?"
                " AND NOT EXISTS (SELECT 1 FROM certificate_tickets t"
                " WHERE t.certificate_id = c.id AND t.work_item_id IS NOT NULL)"
                " ORDER BY c.not_after, c.id",
                (to_db_timestamp(now), to_db_timestamp(limit)),
            ).fetchall()
        skip = {status.casefold() for status in skip_statuses}
        certificates = [_row_to_certificate(row) for row in rows]
        return [c for c in certificates if c.metadata.status.casefold() not in skip]

    def claim_ticket(self, certificate_id: int, stale_before: datetime) -> bool:
        """Reserviert die Ticket-Anlage atomar (sicher auch bei mehreren Prozessen).

        Eine Reservierung ohne Ticket, die älter ist als ``stale_before``, stammt von einem
        abgebrochenen Lauf und wird übernommen.
        """
        now = to_db_timestamp(utc_now())
        with self._db.transaction() as conn:
            conn.execute(
                "DELETE FROM certificate_tickets"
                " WHERE certificate_id = ? AND work_item_id IS NULL AND created_at < ?",
                (certificate_id, to_db_timestamp(stale_before)),
            )
            cursor = conn.execute(
                "INSERT OR IGNORE INTO certificate_tickets"
                " (certificate_id, work_item_id, source, created_at) VALUES (?, NULL, 'auto', ?)",
                (certificate_id, now),
            )
            return cursor.rowcount == 1

    def complete_ticket(self, certificate_id: int, work_item_id: int) -> None:
        """Trägt das angelegte Ticket ein; ohne Reservierung (Zertifikat gelöscht) ohne Wirkung."""
        with self._db.transaction() as conn:
            conn.execute(
                "UPDATE certificate_tickets SET work_item_id = ?, created_at = ?"
                " WHERE certificate_id = ? AND work_item_id IS NULL",
                (work_item_id, to_db_timestamp(utc_now()), certificate_id),
            )

    def release_ticket(self, certificate_id: int) -> None:
        """Gibt die Reservierung nach einem Fehler frei (erneuter Versuch beim nächsten Lauf)."""
        with self._db.transaction() as conn:
            conn.execute(
                "DELETE FROM certificate_tickets WHERE certificate_id = ? AND work_item_id IS NULL",
                (certificate_id,),
            )

    def set_ticket(self, certificate_id: int, work_item_id: int | None) -> None:
        """Verknüpft ein Ticket von Hand oder löst die Verknüpfung (``None``)."""
        with self._db.transaction() as conn:
            current = conn.execute(
                "SELECT work_item_id FROM certificate_tickets WHERE certificate_id = ?",
                (certificate_id,),
            ).fetchone()
            if current is not None and current["work_item_id"] == work_item_id:
                return
            if current is None and work_item_id is None:
                return
            conn.execute(
                "DELETE FROM certificate_tickets WHERE certificate_id = ?", (certificate_id,)
            )
            if work_item_id is not None:
                conn.execute(
                    "INSERT INTO certificate_tickets"
                    " (certificate_id, work_item_id, source, created_at)"
                    " VALUES (?, ?, 'manual', ?)",
                    (certificate_id, work_item_id, to_db_timestamp(utc_now())),
                )

    def count_active_by_system(self, system: str) -> int:
        """Nicht archivierte Zertifikate, bei denen dieser Server / dieses System eingetragen ist.

        Vergleich in Python (casefold), da SQLite NOCASE nur ASCII berücksichtigt.
        """
        wanted = " ".join(system.split()).casefold()
        if not wanted:
            return 0
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT system FROM certificates WHERE archived = 0 AND system != ''"
            ).fetchall()
        return sum(
            1
            for row in rows
            if any(item.casefold() == wanted for item in split_list(row["system"]))
        )

    def distinct_values(self, column: str) -> list[str]:
        """Bereits verwendete Werte eines Filterfelds (für Vorschläge und Filter)."""
        if column not in FILTER_COLUMNS:
            raise ValueError(f"Unbekannte Spalte: {column}")
        with self._db.connect() as conn:
            rows = conn.execute(
                f"SELECT DISTINCT {column} FROM certificates"  # noqa: S608
                f" WHERE {column} != '' ORDER BY {column} COLLATE NOCASE"
            ).fetchall()
        if column in LIST_COLUMNS:
            # Listenfelder ("A, B"): jeder Eintrag einzeln, ohne Dopplungen (casefold).
            seen: dict[str, str] = {}
            for row in rows:
                for value in split_list(row[0]):
                    seen.setdefault(value.casefold(), value)
            return sorted(seen.values(), key=str.casefold)
        return [row[0] for row in rows]


SortKey = Callable[["CertificateRecord"], "str | bool | datetime"]

SORT_KEYS: Mapping[str, SortKey] = {
    "days": lambda cert: cert.not_after,
    "name": lambda cert: cert.display_name.casefold(),
    "team": lambda cert: cert.metadata.team.casefold(),
    "products": lambda cert: cert.metadata.products.casefold(),
    "tenants": lambda cert: cert.metadata.tenants.casefold(),
    "applications": lambda cert: cert.metadata.applications.casefold(),
    "status": lambda cert: cert.metadata.status.casefold(),
    "external": lambda cert: cert.metadata.external_dependency,
    "issuer": lambda cert: (cert.issuer_common_name or cert.issuer).casefold(),
}
"""Sortierschlüssel der Übersicht; sortiert wird nach dem angezeigten Wert."""


def sort_certificates(
    certificates: Sequence[CertificateRecord], *, sort: str = DEFAULT_SORT, descending: bool = False
) -> list[CertificateRecord]:
    """Sortiert nach `sort`; archivierte und leere Werte stehen unabhängig von der Richtung am Ende.

    Python sortiert stabil: Die Durchläufe gehen von der schwächsten zur stärksten Ordnung
    (Gleichstand: Ablaufdatum, dann ID). In Python statt SQL, damit die Reihenfolge exakt dem
    angezeigten Namen (Bezeichnung, CN oder SAN) entspricht.
    """
    key = SORT_KEYS[sort]
    ordered = sorted(certificates, key=lambda cert: (cert.not_after, cert.id))
    ordered.sort(key=key, reverse=descending)
    ordered.sort(key=lambda cert: key(cert) == "")
    ordered.sort(key=lambda cert: cert.archived)
    return ordered
