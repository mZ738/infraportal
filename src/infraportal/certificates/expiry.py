"""Zertifikate als Quelle der Aufgaben aus Abläufen (``expirytasks.Source``, docs/zertifikate.md).

Regeln:

- Eine Aufgabe entsteht nur für Zertifikate mit Erneuerung „manuell“, im eingestellten Vorlauf.
  Bei ACME und ADCS erst, wenn die Erneuerung ausgeblieben ist: Das Zertifikat steht
  ``missing_days`` Tage vor dem Ablauf noch im Inventar (dieselbe Frist wie der Alarm
  „Erneuerung ausgeblieben“; die Oberfläche gibt sie aus dem Monitoring mit). Zertifikate ohne
  Angabe zur Erneuerung bekommen keine Aufgabe.
- Zählen wie bei den Ablauf-Alarmen nur nicht archivierte Zertifikate, deren Status keine
  Benachrichtigung ausschließt (``NOTIFY_SKIP_STATUSES``).
- Zuständig ist die verantwortliche Person eines Servers aus „Server / System“
  (``certificate_systems``, ``system_owners``), in der Reihenfolge des Felds. Ist keine
  wählbar, die Vertretung eines dieser Server, in derselben Reihenfolge.
- Ersetzt (``replaced_by_id``) oder archiviert: An der Aufgabe ist nichts mehr zu tun.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from ..db import Database, from_db_timestamp
from ..expirytasks import KIND_CERTIFICATE, Candidate, Current
from .config import CertificatesSettings
from .repository import RENEWAL_LABELS, RENEWAL_MANUAL, CertificateRecord, Repository

REF = "certmanager/certificates"


class CertificateExpiry:
    kind = KIND_CERTIFICATE

    def __init__(
        self,
        repository: Repository,
        settings: CertificatesSettings,
        zone: ZoneInfo,
        *,
        missing_days: int,
    ) -> None:
        self._repository = repository
        self._settings = settings
        self._zone = zone
        self._missing_days = missing_days

    @property
    def _db(self) -> Database:
        return self._repository.database

    def _lead(self, certificate: CertificateRecord, lead_days: int) -> int | None:
        """Vorlauf in Tagen für dieses Zertifikat; None = keine Aufgabe."""
        if certificate.metadata.renewal == RENEWAL_MANUAL:
            return lead_days
        if certificate.metadata.renews_itself:
            return self._missing_days
        return None

    def candidates(self, today: date, lead_days: int) -> list[Candidate]:
        reach = max(lead_days, self._missing_days) + 1
        horizon = datetime.combine(today + timedelta(days=reach), time.min, tzinfo=self._zone)
        found = self._repository.active_certificates_expiring_before(
            horizon, self._settings.notify_skip_statuses
        )
        owners = self._owners([certificate.id for certificate in found])
        candidates = []
        for certificate in found:
            day = certificate.not_after.astimezone(self._zone).date()
            lead = self._lead(certificate, lead_days)
            if lead is None or day < today or (day - today).days > lead:
                continue
            candidates.append(
                self._candidate(certificate, day, *owners.get(certificate.id, ((), ())))
            )
        return candidates

    def _candidate(
        self,
        certificate: CertificateRecord,
        day: date,
        owner_ids: tuple[int, ...],
        deputy_ids: tuple[int, ...],
    ) -> Candidate:
        meta = certificate.metadata
        name = certificate.display_name
        when = day.strftime("%d.%m.%Y")
        if meta.renews_itself:
            title = (
                f"Zertifikat {name}: Erneuerung ({meta.renewal}) ausgeblieben, läuft am {when} ab"
            )
            summary = (
                f"läuft am {when} ab. Die automatische Erneuerung ({meta.renewal}) ist"
                " ausgeblieben: Es steht noch kein neues Zertifikat im Inventar."
            )
        else:
            title = f"Zertifikat {name} läuft am {when} ab"
            summary = f"läuft am {when} ab und wird von Hand erneuert."
        lines = [
            f"Gültig bis: {certificate.not_after.astimezone(self._zone):%d.%m.%Y %H:%M}",
            f"Erneuerung: {RENEWAL_LABELS.get(meta.renewal, meta.renewal)}",
        ]
        for label, value in (
            ("Server / System", ", ".join(meta.system_list)),
            ("Anwendung", ", ".join(meta.application_list)),
            ("Aussteller", certificate.issuer_common_name or ""),
            ("Verantwortlich laut Zertifikat", meta.owner),
        ):
            if value:
                lines.append(f"{label}: {value}")
        return Candidate(
            kind=self.kind,
            object_id=certificate.id,
            ref=f"{REF}/{certificate.id}",
            title=title,
            expires_on=day,
            due_on=day,
            team=meta.team,
            summary=summary,
            lines=tuple(lines),
            tenants=meta.tenants,
            owner_ids=owner_ids,
            owner_title="verantwortliche Person des Servers",
            deputy_ids=deputy_ids,
            deputy_title="Vertretung des Servers",
        )

    def _owners(
        self, certificate_ids: Sequence[int]
    ) -> dict[int, tuple[tuple[int, ...], tuple[int, ...]]]:
        """Je Zertifikat die verantwortlichen Personen seiner Server und deren Vertretungen,
        beide in der Reihenfolge des Felds „Server / System“."""
        if not certificate_ids:
            return {}
        wanted = set(certificate_ids)
        found: dict[int, tuple[list[int], list[int]]] = {}
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT l.certificate_id, o.owner_user_id, o.deputy_user_id"
                " FROM certificate_systems l JOIN system_owners o ON o.system_id = l.system_id"
                " ORDER BY l.certificate_id, l.position"
            ).fetchall()
        for row in rows:
            if row["certificate_id"] not in wanted:
                continue
            owners, deputies = found.setdefault(row["certificate_id"], ([], []))
            for users, user_id in (
                (owners, row["owner_user_id"]),
                (deputies, row["deputy_user_id"]),
            ):
                if user_id is not None and user_id not in users:
                    users.append(user_id)
        return {
            certificate_id: (tuple(owners), tuple(deputies))
            for certificate_id, (owners, deputies) in found.items()
        }

    def current(self, object_ids: Sequence[int]) -> dict[int, Current]:
        if not object_ids:
            return {}
        wanted = set(object_ids)
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT id, not_after, archived, replaced_by_id FROM certificates"
            ).fetchall()
        found = {}
        for row in rows:
            if row["id"] not in wanted:
                continue
            if row["replaced_by_id"] is not None:
                ended = f"ersetzt durch #{REF}/{row['replaced_by_id']}"
            elif row["archived"]:
                ended = "archiviert"
            else:
                ended = ""
            day = from_db_timestamp(row["not_after"]).astimezone(self._zone).date()
            found[row["id"]] = Current(day, ended)
        return found
