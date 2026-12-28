"""Speicher der Anwendung „Lizenzen und Zugänge“ (seit 3.41.0).

Lizenzen und Zugänge mit ihren Servern, dazu die Abrufe der automatischen Quellen. Ein Zugang
aus einer Quelle (``source`` ad oder azdo) wird über ``source_key`` wiedergefunden; der Abruf
ändert nur, was die Quelle liefert. Server, Bemerkung, Besitzer und Fristen bleiben.

``LicenseRepository`` setzt sich aus Teilen unter
``repositories/`` zusammen: Lizenzen und Pools (``licenses.py``), Meldungen und Verlauf
(``usage.py``), Zugänge (``credentials.py``), automatische Quellen (``sources.py``) und die
Server-Verknüpfung (``system_links.py``); Modelle und Begriffe stehen in ``models.py``.
Aufrufer nutzen weiter nur diese Klasse.
"""

from __future__ import annotations

from ..db import Database
from .models import Credential, License
from .repositories.credentials import CredentialsMixin
from .repositories.licenses import LicensesMixin
from .repositories.sources import SourcesMixin
from .repositories.system_links import SystemLinksMixin
from .repositories.usage import UsageMixin


class LicenseRepository(
    LicensesMixin, UsageMixin, CredentialsMixin, SourcesMixin, SystemLinksMixin
):
    """Lizenzen, Zugänge und Abrufe einer Datenbank; jede Methode öffnet ihre eigene
    Verbindung bzw. Transaktion. Hier steht nur, was Lizenzen und Zugänge verbindet."""

    def __init__(self, database: Database) -> None:
        self._db = database

    @property
    def database(self) -> Database:
        return self._db

    # -- Querverweis -----------------------------------------------------------------------

    def for_system(self, system_id: int) -> tuple[list[License], list[Credential]]:
        """Lizenzen und Zugänge eines Servers (Seite des Servers in „Server / Systeme“)."""
        with self._db.connect() as conn:
            license_ids = [
                row["license_id"]
                for row in conn.execute(
                    "SELECT license_id FROM license_systems WHERE system_id = ?", (system_id,)
                )
            ]
            credential_ids = [
                row["credential_id"]
                for row in conn.execute(
                    "SELECT credential_id FROM credential_systems WHERE system_id = ?",
                    (system_id,),
                )
            ]
        licenses = [item for item in self.licenses() if item.id in license_ids]
        credentials = [item for item in self.credentials() if item.id in credential_ids]
        return licenses, credentials
