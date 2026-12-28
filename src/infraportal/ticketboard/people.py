"""Zugewiesene Personen, auf Knopfdruck und nur für die Antwort (seit 3.23.0).

Name, Konto und Mailadresse liest das Portal erst, wenn eine
berechtigte Person sie anfordert, und speichert sie nicht. Der Abruf steht im
Änderungsprotokoll.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..integrations.azuredevops.client import AzureDevOpsError
from .sync import BoardClient
from .tickets import FIELD_ASSIGNED, FIELD_ID

MAX_TICKETS = 2000
"""So viele Tickets je Abruf; darüber bittet die Seite, erst zu filtern."""
MAX_ALL = 20000
"""Grenze für „Alle Personen abfragen“ (seit 4.4.0): so viele Tickets hält die Übersicht."""


@dataclass(frozen=True)
class Person:
    name: str
    account: str = ""
    mail: str = ""

    @property
    def key(self) -> str:
        return (self.account or self.name).casefold()

    def matches(self, term: str) -> bool:
        wanted = term.casefold()
        return any(wanted in value.casefold() for value in (self.name, self.account, self.mail))


def _mail(identity: dict[str, object]) -> str:
    """``properties.Mail.$value`` einer Identität."""
    properties = identity.get("properties")
    entry = properties.get("Mail") if isinstance(properties, dict) else None
    value = entry.get("$value") if isinstance(entry, dict) else None
    return value.strip() if isinstance(value, str) else ""


def lookup(client: BoardClient, ids: list[int]) -> tuple[dict[int, Person], str]:
    """Person je Ticket und ein Hinweis, falls die Mailadressen nicht lesbar waren.

    Azure DevOps liefert die zugewiesene Person als Objekt mit ``displayName``, ``uniqueName``
    (on-premises ``DOMÄNE\\konto``, in der Cloud die Mailadresse) und ``id``; die Mailadresse
    steht on-premises nur an der Identität (Scope „Identity (Read)“).
    """
    assigned: dict[int, dict[str, object]] = {}
    plain: dict[int, Person] = {}
    for item in client.work_item_fields(ids, [FIELD_ID, FIELD_ASSIGNED]):
        number, fields = item.get("id"), item.get("fields")
        if not isinstance(number, int) or not isinstance(fields, dict):
            continue
        value = fields.get(FIELD_ASSIGNED)
        if isinstance(value, dict):
            assigned[number] = value
        elif isinstance(value, str) and value.strip():
            plain[number] = Person(value.strip())
    wanted = sorted({str(v["id"]).lower() for v in assigned.values() if v.get("id")})
    note = ""
    identities: dict[str, dict[str, object]] = {}
    if wanted:
        try:
            identities = client.identities(wanted)
        except AzureDevOpsError as exc:
            note = (
                "Mailadressen nicht lesbar; das Zugriffstoken braucht dafür den Scope "
                f"„Identity (Read)“ ({exc})."
            )
    people = dict(plain)
    for number, value in assigned.items():
        unique = str(value.get("uniqueName") or "")
        mail = _mail(identities.get(str(value.get("id") or "").lower(), {}))
        if not mail and "@" in unique:
            mail = unique
        people[number] = Person(
            name=str(value.get("displayName") or unique or "Unbekannt"),
            account=unique.rsplit("\\", 1)[-1] if "@" not in unique else "",
            mail=mail,
        )
    return people, note
