"""Verantwortliche im Serverformular (seit 4.13.0).

Aus ``serverform.py`` herausgelöst, damit das Modul unter der Grenze für Module der Oberfläche
bleibt (``tests/kern/test_regelwerk.py``). Das Formular zeigt Person, Vertretung und Text nur,
wo es auch die Felder des Systems zeigt (Server / Systeme, nicht Firewall-Management).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from fastapi import Request
from starlette.datastructures import FormData

from ...fielderrors import FormError
from ...repository import Session
from ...systems.owners import MAX_NOTE, OwnerStore, describe
from ...systems.owners import chosen as chosen_owners
from ...systems.repositories import SystemRepository
from ...ui.kit import Note

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class OwnerFields:
    """Verantwortliche im Formular (seit 4.13.0): Auswahl und wer zur Wahl steht."""

    owner_id: int | None
    deputy_id: int | None
    note: str
    candidates: list[tuple[int, str]]


OwnerRaw = tuple[str, str, str] | None
"""Person, Vertretung und Text, wie abgeschickt; None, wenn das Formular sie nicht trug."""
OWNER_FORM_FIELDS = ("resp_owner", "resp_deputy", "resp_note")


def owner_raw(form: FormData) -> OwnerRaw:
    if OWNER_FORM_FIELDS[0] not in form:
        return None
    owner, deputy, text = (_field(form, name) for name in OWNER_FORM_FIELDS)
    return owner, deputy, text


def _field(form: FormData, name: str) -> str:
    value = form.get(name)
    return value if isinstance(value, str) else ""


class OwnerForm:
    """Liest, prüft und speichert die Verantwortlichen eines Servers aus dem Formular."""

    def __init__(self, systems: SystemRepository, note: Note, *, shown: bool) -> None:
        self._systems = systems
        self._store = OwnerStore(systems.database)
        self._note = note
        self._shown = shown

    def fields(self, system_id: int | None, raw: OwnerRaw) -> OwnerFields | None:
        """Verantwortliche des Systems, überlagert von dem, was im Formular gewählt wurde;
        None, wo das Formular sie nicht zeigt (Firewall-Management). Für einen neuen Server
        ohne System stehen alle zur Wahl, die Server sehen dürfen; geprüft wird beim Speichern
        gegen das Sachgebiet."""
        if not self._shown:
            return None
        if system_id is None:
            candidates = self._store.people()
            if raw is None:
                return OwnerFields(None, None, "", candidates)
        else:
            candidates = self._store.candidates(system_id)
            if raw is None:
                current = self._store.get(system_id)
                return OwnerFields(current.owner_id, current.deputy_id, current.note, candidates)

        def number(text: str) -> int | None:
            text = text.strip()
            return int(text) if text.isascii() and text.isdigit() and len(text) <= 9 else None

        return OwnerFields(number(raw[0]), number(raw[1]), raw[2][: MAX_NOTE + 50], candidates)

    def people(self, system_id: int | None) -> dict[str, str]:
        """Nummer → Name für die Meldung zu gleichzeitigem Bearbeiten; auch wer eingetragen
        ist, aber nicht mehr zur Wahl steht."""
        if not self._shown or system_id is None:
            return {}
        current = self._store.get(system_id)
        names = {current.owner_id: current.owner, current.deputy_id: current.deputy}
        names |= dict(self._store.candidates(system_id))
        return {str(uid): name for uid, name in names.items() if uid is not None}

    def checked(self, raw: OwnerRaw, team: str) -> tuple[int | None, int | None, str] | None:
        """Prüft die Auswahl, bevor der Server gespeichert wird; Fehler am Feld. Die Person ist
        Pflicht. Maßgeblich ist das Sachgebiet aus dem Formular: Es kann im selben Zug geändert
        worden sein. None, wenn die Anfrage die Felder nicht trug (kein Formular des Portals):
        Dann bleiben die Verantwortlichen, wie sie sind."""
        if not self._shown or raw is None:
            return None
        try:
            owner_id, deputy_id, text = chosen_owners(*raw)
        except ValueError as exc:
            raise FormError.one(f"resp_{exc.args[0]}", str(exc.args[1])) from None
        allowed = {uid for uid, _ in self._store.candidates_for_team(team)}
        for name, uid in (("owner", owner_id), ("deputy", deputy_id)):
            if uid is not None and uid not in allowed:
                raise FormError.one(f"resp_{name}", "Diese Person darf den Server nicht sehen.")
        return owner_id, deputy_id, text

    def apply(
        self,
        request: Request,
        session: Session,
        system_id: int | None,
        wanted: tuple[int | None, int | None, str] | None,
    ) -> None:
        """Speichert die Verantwortlichen, wenn sie sich geändert haben."""
        if system_id is None or wanted is None:
            return
        current = self._store.get(system_id)
        if (current.owner_id, current.deputy_id, current.note) == wanted:
            return
        record = self._systems.get_system(system_id)
        name = record.name if record else ""
        try:
            self._store.save(
                system_id,
                owner_id=wanted[0],
                deputy_id=wanted[1],
                note=wanted[2],
                by=session.user.username,
            )
        except ValueError as exc:
            # Vorher geprüft; hier nur noch, wenn sich zwischen Prüfung und Speichern etwas
            # geändert hat (Person gesperrt, System zusammengeführt).
            logger.warning("Verantwortliche von %s nicht gespeichert: %s", name, exc)
            return
        text = describe(self._store.get(system_id))
        logger.info("Verantwortliche von %s durch %s: %s", name, session.user.username, text)
        self._note(request, session, "Verantwortliche ändern", f"{name}: {text}")
