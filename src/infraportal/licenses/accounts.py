"""Wo läuft dieses Konto? Kontonamen von Diensten und Aufgaben den Zugängen zuordnen.

Windows schreibt dasselbe Konto verschieden: ``DOMÄNE\\name``, ``name@domäne.example`` oder ohne
Domäne. Verglichen wird ohne Groß- und Kleinschreibung:

- **Sicher** ist eine Zuordnung, wenn Name und Domäne passen. Kurzer und voller Name einer Domäne
  passen zusammen, wenn der kurze der erste Teil des vollen ist (höchstens 15 Zeichen, NetBIOS).
- **Unsicher** ist sie, wenn nur der Name passt und eine Seite keine Domäne nennt oder sich kurzer
  und voller Name nicht vergleichen lassen: Ein NetBIOS-Name darf auch ganz anders lauten.
- **Lokale Konten** (``.\\name``, ``SERVER\\name``) gelten je Server. Gleiche Namen auf zwei
  Servern sind zwei Konten.

Eingebaute Konten von Windows haben kein Kennwort, das jemand pflegt, und fallen weg.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime

from .models import CRED_PASSWORD, CRED_SERVICE, SOURCE_AD, Credential

SERVICE, TASK = "Dienst", "Aufgabe"
NETBIOS_LENGTH = 15
MAX_ACCOUNT = 256

_BUILTIN_NAMES = frozenset(
    {
        "localsystem",
        "system",
        "local system",
        "lokales system",
        "localservice",
        "local service",
        "lokaler dienst",
        "networkservice",
        "network service",
        "netzwerkdienst",
    }
)
_BUILTIN_DOMAINS = frozenset(
    {
        "nt authority",
        "nt-autorität",
        "nt service",
        "nt-dienst",
        "nt virtual machine",
        "iis apppool",
        "builtin",
        "vordefiniert",
        "window manager",
        "font driver host",
    }
)
_BUILTIN_SID = re.compile(r"s-1-5-(18|19|20|(32|80|82|83|90|96)(-[0-9]+)+)")
_NOT_IN_ACCOUNT = re.compile(r'[\s"/\\\[\]:;|=,+*?<>@]')
"""Zeichen, die ein Anmeldename nicht enthält; so ist „Dienstkonto Sicherung“ kein Konto."""


@dataclass(frozen=True)
class Account:
    """Ein Konto in einer Schreibweise, alles klein; ``domain`` leer heißt: nicht genannt."""

    domain: str
    name: str

    @property
    def local(self) -> bool:
        return self.domain == "."


@dataclass(frozen=True)
class AccountUse:
    """Ein Dienst oder eine Aufgabe, wie das Inventar sie meldet."""

    server_id: int
    server: str
    server_names: frozenset[str]
    """Namen des Servers, klein: So heißt die „Domäne“ seiner lokalen Konten."""
    kind: str
    name: str
    title: str
    state: str
    account: str
    reported_at: datetime


@dataclass(frozen=True)
class Inventory:
    """Was der Benutzer im Inventar sieht."""

    uses: tuple[AccountUse, ...] = ()
    servers: int = 0
    """Windows-Server mit Meldung."""
    without_tasks: tuple[str, ...] = ()
    """Windows-Server, deren geplante Aufgaben die Abfrage nicht lesen konnte."""


InventorySource = Callable[[], Inventory]


@dataclass(frozen=True)
class Match:
    use: AccountUse
    sure: bool


@dataclass(frozen=True)
class Unassigned:
    """Ein Konto, das in keinem Zugang sicher steht; lokale Konten je Server eines."""

    account: str
    local_on: str
    """Server eines lokalen Kontos, sonst leer."""
    uses: tuple[AccountUse, ...]
    maybe: tuple[Credential, ...]
    """Zugänge, die nur unsicher passen."""


def parse_account(raw: str) -> Account | None:
    """Zerlegt eine Schreibweise; None bei leerem Text und eingebauten Konten von Windows."""
    text = " ".join(raw.split())[:MAX_ACCOUNT].casefold()
    if not text or text in _BUILTIN_NAMES or _BUILTIN_SID.fullmatch(text):
        return None
    if "\\" in text:
        domain, name = (part.strip() for part in text.split("\\", 1))
        if domain in _BUILTIN_DOMAINS or not name:
            return None
        return Account(domain.rstrip(".") or ".", name)
    if "@" in text:
        name, domain = (part.strip() for part in text.rsplit("@", 1))
        if name and domain:
            return Account(domain.rstrip(".") or ".", name)
    return Account("", text)


def credential_account(item: Credential) -> Account | None:
    """Das Konto eines Zugangs: bei der Quelle AD aus ihrem Schlüssel, sonst aus dem Namen, wenn
    er wie ein Kontoname aussieht."""
    found = parse_account(item.source_key if item.source == SOURCE_AD else item.name)
    if found is None or _NOT_IN_ACCOUNT.search(found.name):
        return None
    return found


def names_account(item: Credential) -> bool:
    """Ob die Seite des Zugangs nach dem Konto sucht: nur bei Arten mit Anmeldenamen."""
    return item.kind in (CRED_SERVICE, CRED_PASSWORD) and credential_account(item) is not None


def _same_domain(left: str, right: str) -> bool | None:
    """None, wenn es sich nicht entscheiden lässt."""
    if left == right:
        return True
    if ("." in left) == ("." in right):
        return False
    short, full = (right, left) if "." in left else (left, right)
    return True if full.split(".", 1)[0][:NETBIOS_LENGTH] == short else None


def _local(account: Account, use: AccountUse) -> bool:
    return account.local or account.domain in use.server_names


def compare(item: Credential, wanted: Account, use: AccountUse, used: Account) -> bool | None:
    """True = sicher dasselbe Konto, False = unsicher, None = ein anderes."""
    if wanted.name != used.name:
        return None
    if _local(used, use):
        if wanted.domain and not _local(wanted, use):
            return None
        if wanted.domain and not wanted.local:
            return True  # Der Zugang nennt den Server selbst.
        linked = {ref.id for ref in item.systems}
        if linked:
            return True if use.server_id in linked else None
        return False
    if wanted.local:
        # „.\name“ am Zugang: Der Dienst muss lokal sein, sagt es ohne Domäne aber nicht.
        linked = {ref.id for ref in item.systems}
        return None if used.domain or (linked and use.server_id not in linked) else False
    if not wanted.domain or not used.domain:
        return False
    same = _same_domain(wanted.domain, used.domain)
    if same is None:
        return False
    return True if same else None


def uses_of(item: Credential, inventory: Inventory) -> list[Match]:
    """Dienste und Aufgaben dieses Zugangs, sichere zuerst."""
    wanted = credential_account(item)
    if wanted is None:
        return []
    found = []
    for use in inventory.uses:
        used = parse_account(use.account)
        verdict = None if used is None else compare(item, wanted, use, used)
        if verdict is not None:
            found.append(Match(use, verdict))
    return sorted(found, key=lambda match: (not match.sure, *_order(match.use)))


def _order(use: AccountUse) -> tuple[str, str, str]:
    return use.server.casefold(), use.kind, use.title.casefold()


def unassigned(
    inventory: Inventory, everyone: Iterable[Credential], visible: Iterable[Credential]
) -> list[Unassigned]:
    """Konten ohne sicheren Zugang. ``everyone`` sind alle Zugänge, auch die anderer Teams:
    Ein Konto, das dort steht, fehlt nicht. Genannt werden nur ``visible``."""
    known = [(item, wanted) for item in everyone if (wanted := credential_account(item))]
    shown = {item.id for item in visible}
    groups: dict[tuple[str, str, int], list[AccountUse]] = {}
    maybe: dict[tuple[str, str, int], dict[int, Credential]] = {}
    for use in inventory.uses:
        used = parse_account(use.account)
        if used is None:
            continue
        verdicts = [(item, compare(item, wanted, use, used)) for item, wanted in known]
        if any(verdict for _, verdict in verdicts):
            continue
        local = _local(used, use)
        key = ("." if local else used.domain, used.name, use.server_id if local else 0)
        groups.setdefault(key, []).append(use)
        maybe.setdefault(key, {}).update(
            {
                item.id: item
                for item, verdict in verdicts
                if verdict is not None and item.id in shown
            }
        )
    return [
        Unassigned(
            account=uses[0].account,
            local_on=uses[0].server if key[0] == "." else "",
            uses=tuple(sorted(uses, key=_order)),
            maybe=tuple(maybe[key].values()),
        )
        for key, uses in sorted(groups.items(), key=lambda entry: (entry[0][1], entry[0]))
    ]
