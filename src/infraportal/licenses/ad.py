"""Dienstkonten aus dem AD: Konto- und Kennwortablauf (seit 3.41.0).

Quellen (Microsoft-Doku, gelesen 2026-12-03):

- ``accountExpires``: 100-ns-Intervalle seit 1601-01-01 UTC; 0 und 0x7FFFFFFFFFFFFFFF heißen
  „läuft nie ab“.
- ``msDS-UserPasswordExpiryTimeComputed`` (berechnet): 0x7FFFFFFFFFFFFFFF = läuft nie ab,
  0 = kein Datum (``pwdLastSet`` fehlt bzw. Änderung bei der nächsten Anmeldung).
- ``userAccountControl``: 0x2 deaktiviert, 0x10000 Kennwort läuft nie ab.
- Gruppenverwaltete Dienstkonten (gMSA): Windows wechselt das Kennwort selbst; nur der
  Kontoablauf zählt.

Nicht belegt ist, ob der Domänencontroller das berechnete Attribut auch bei einer Suche über
einen Teilbaum liefert. Deshalb drei Stufen: mit der Suche anfordern; fehlt es, das Konto
einzeln nachlesen (Base-Scope, begrenzt); fehlt es dann noch, ``pwdLastSet`` plus
``maxPwdAge`` der Domäne. Die dritte Stufe kennt keine Fine-Grained Password Policies
(``msDS-ResultantPSO``); das steht als Grenze in docs/lizenzen.md.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, tzinfo
from typing import Protocol

from .config import LicenseSettings, ou_dn
from .models import CRED_SERVICE, SOURCE_AD, FoundCredential

logger = logging.getLogger("infraportal.licenses.ad")

NEVER = 0x7FFFFFFFFFFFFFFF
UAC_DISABLED = 0x2
UAC_DONT_EXPIRE = 0x10000
GMSA_CLASS = "msds-groupmanagedserviceaccount"
MAX_GROUPS = 200
MAX_ACCOUNTS = 5000
SCOPE_BASE, SCOPE_SUBTREE = "base", "subtree"
ATTRIBUTES = (
    "objectClass",
    "sAMAccountName",
    "displayName",
    "userAccountControl",
    "accountExpires",
    "pwdLastSet",
    "msDS-UserPasswordExpiryTimeComputed",
)
_ACCOUNT_FILTER = (
    "(|(&(objectCategory=person)(objectClass=user))(objectClass=msDS-GroupManagedServiceAccount))"
)
_EPOCH = datetime(1601, 1, 1, tzinfo=UTC)

Entry = tuple[str, dict[str, list[str]]]
"""(Distinguished Name, Attribut in Kleinbuchstaben → Werte als Text)."""


class Searcher(Protocol):
    def search(
        self, base: str, search_filter: str, scope: str, attributes: tuple[str, ...]
    ) -> list[Entry]: ...


SearcherFactory = Callable[[str], AbstractContextManager[Searcher]]
"""Domäne → angemeldete Suche (mit dem Lesekonto der AD-Anbindung)."""


class AdSourceError(Exception):
    """AD nicht erreichbar oder Suche abgelehnt; die Meldung ist für die Anzeige."""


@dataclass(frozen=True)
class AdAccount:
    dn: str
    domain: str
    sam: str
    display_name: str
    gmsa: bool
    disabled: bool
    account_expires: datetime | None
    """None = läuft nie ab."""
    password_expires: datetime | None
    """None = läuft nie ab oder kein Datum (siehe ``password_note``)."""
    password_note: str
    connections: tuple[str, ...] = ()
    """Anbindungen des Portals, die dieses Konto nutzen (seit 3.41.0, „Komplett AD“)."""


def filetime(value: object) -> datetime | None:
    """100-ns-Intervalle seit 1601 → Zeitpunkt; 0, „nie“ und Unlesbares → None."""
    if isinstance(value, datetime):
        return value if value.year < 9000 else None
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    if number <= 0 or number >= NEVER:
        return None
    try:
        moment = _EPOCH + timedelta(microseconds=number // 10)
    except OverflowError:
        return None
    return None if moment.year >= 9000 else moment


def _first(attributes: dict[str, list[str]], name: str) -> str | None:
    values = attributes.get(name.lower())
    return values[0] if values else None


def _int(attributes: dict[str, list[str]], name: str) -> int | None:
    value = _first(attributes, name)
    try:
        return int(str(value).strip()) if value is not None else None
    except ValueError:
        return None


def dn_domain(dn: str) -> str:
    parts = [p.split("=", 1)[1] for p in dn.split(",") if p.strip().lower().startswith("dc=")]
    return ".".join(part.strip() for part in parts).lower()


def domain_dn(domain: str) -> str:
    return ",".join(f"DC={label}" for label in domain.split("."))


def _escape(value: str, *, keep_star: bool = False) -> str:
    """Maskierung für LDAP-Filter (RFC 4515); bei Mustern bleibt der Stern."""
    replacements = {"\\": r"\5c", "(": r"\28", ")": r"\29", "\0": r"\00"}
    if not keep_star:
        replacements["*"] = r"\2a"
    return "".join(replacements.get(ch, ch) for ch in value)


class AdAccounts:
    """Liest die ausgewählten Dienstkonten mit ihren Ablaufdaten."""

    def __init__(self, open_searcher: SearcherFactory, settings: LicenseSettings) -> None:
        self._open = open_searcher
        self._settings = settings

    def read(
        self, connections: Sequence[tuple[str, str]] = (), home_domains: Sequence[str] = ()
    ) -> tuple[list[AdAccount], list[str]]:
        """(Konten, Hinweise). Wirft AdSourceError, wenn das AD nicht antwortet.

        ``connections``: (Anbindung, Kontoname) der Anbindungen des Portals; sie zählen nur, wenn
        sie sich im AD auflösen lassen. ``home_domains``: Domänen, in denen ein Name ohne Domäne
        gesucht wird (etwa die des AD-Zugangs).
        """
        settings = self._settings
        entries: dict[str, Entry] = {}
        notes: list[str] = []
        domains = sorted(
            {domain for domain, _ in settings.ad_ous}
            | {domain for domain, _ in settings.ad_groups}
            | {domain for domain, _ in settings.ad_patterns}
        )
        for domain in domains:
            with self._open(domain) as searcher:
                for ou_domain, path in settings.ad_ous:
                    if ou_domain != domain:
                        continue
                    found = searcher.search(
                        ou_dn(domain, path), _ACCOUNT_FILTER, SCOPE_SUBTREE, ATTRIBUTES
                    )
                    if not found:
                        notes.append(f"OU {domain}/{'/'.join(path)}: keine Konten gefunden")
                    self._take(entries, found)
                for group_domain, name in settings.ad_groups:
                    if group_domain != domain:
                        continue
                    self._take(entries, self._group(searcher, domain, name, notes))
                for pattern_domain, pattern in settings.ad_patterns:
                    if pattern_domain != domain:
                        continue
                    flt = f"(&{_ACCOUNT_FILTER}(sAMAccountName={_escape(pattern, keep_star=True)}))"
                    self._take(
                        entries, searcher.search(domain_dn(domain), flt, SCOPE_SUBTREE, ATTRIBUTES)
                    )
                if len(entries) > MAX_ACCOUNTS:
                    raise AdSourceError(
                        f"Mehr als {MAX_ACCOUNTS} Konten: Auswahl (OUs, Gruppen, Muster)"
                        " eingrenzen."
                    )
        labels: dict[str, list[str]] = {}
        candidates = list(dict.fromkeys([*domains, *home_domains]))
        for label, raw in connections:
            found = self._connection(label, raw, candidates, notes)
            if found is not None:
                dn, attributes = found
                entries.setdefault(dn.lower(), (dn, attributes))
                labels.setdefault(dn.lower(), []).append(label)
        accounts = self._complete(entries, notes, labels)
        return sorted(accounts, key=lambda a: (a.domain, a.sam.casefold())), notes

    def _connection(
        self, label: str, raw: str, candidates: list[str], notes: list[str]
    ) -> Entry | None:
        """Konto einer Anbindung im AD finden: DOMÄNE\\name, name@domäne (UPN) oder name.

        DOMÄNE\\name nennt den NetBIOS-Namen, aus dem sich der DNS-Name nicht ableiten lässt;
        gesucht wird dann in den bekannten Domänen. Nicht gefunden oder mehrdeutig ist kein
        Fehler, nur ein Hinweis.
        """
        text = raw.strip()
        upn = ""
        domains = list(candidates)
        if "\\" in text:
            sam = text.split("\\", 1)[1]
        elif "@" in text:
            upn = text
            sam, _, domain = text.partition("@")
            domains = [domain.lower(), *[d for d in candidates if d != domain.lower()]]
        else:
            sam = text
        if not sam or not domains:
            notes.append(f"Anbindung {label}: nicht im AD gefunden (keine Domäne bekannt)")
            return None
        clauses = f"(sAMAccountName={_escape(sam)})"
        if upn:
            clauses = f"(|(userPrincipalName={_escape(upn)}){clauses})"
        hits: dict[str, Entry] = {}
        for domain in domains:
            try:
                with self._open(domain) as searcher:
                    for dn, attributes in searcher.search(
                        domain_dn(domain),
                        f"(&{_ACCOUNT_FILTER}{clauses})",
                        SCOPE_SUBTREE,
                        ATTRIBUTES,
                    ):
                        hits.setdefault(dn.lower(), (dn, attributes))
            except AdSourceError:
                continue  # z. B. die Maildomäne eines Kontos ist keine AD-Domäne
            if upn and hits:
                break
        if not hits:
            notes.append(f"Anbindung {label}: nicht im AD gefunden")
            return None
        if len(hits) > 1:
            notes.append(f"Anbindung {label}: mehrdeutig ({len(hits)} Konten), nicht übernommen")
            return None
        return next(iter(hits.values()))

    @staticmethod
    def _take(entries: dict[str, Entry], found: list[Entry]) -> None:
        for dn, attributes in found:
            if _first(attributes, "sAMAccountName"):
                entries.setdefault(dn.lower(), (dn, attributes))

    def _group(self, searcher: Searcher, domain: str, name: str, notes: list[str]) -> list[Entry]:
        """Mitglieder einer Gruppe, verschachtelt; Konten anderer Domänen bleiben außen vor."""
        flt = f"(&(objectClass=group)(sAMAccountName={_escape(name)}))"
        groups = searcher.search(domain_dn(domain), flt, SCOPE_SUBTREE, ("member",))
        if not groups:
            notes.append(f"Gruppe {domain}\\{name}: nicht gefunden")
            return []
        queue = [groups[0]]
        seen: set[str] = set()
        found: list[Entry] = []
        while queue:
            dn, attributes = queue.pop(0)
            if dn.lower() in seen:
                continue
            seen.add(dn.lower())
            if len(seen) > MAX_GROUPS:
                notes.append(f"Gruppe {domain}\\{name}: mehr als {MAX_GROUPS} Gruppen, abgebrochen")
                break
            for member in attributes.get("member", []):
                hits = searcher.search(
                    member, "(objectClass=*)", SCOPE_BASE, (*ATTRIBUTES, "member")
                )
                if not hits:
                    continue
                classes = {value.lower() for value in hits[0][1].get("objectclass", [])}
                if "group" in classes:
                    queue.append(hits[0])
                elif "user" in classes or GMSA_CLASS in classes:
                    if "computer" in classes and GMSA_CLASS not in classes:
                        continue
                    found.append(hits[0])
        return found

    def _complete(
        self,
        entries: dict[str, Entry],
        notes: list[str],
        labels: dict[str, list[str]] | None = None,
    ) -> list[AdAccount]:
        """Ablaufdaten bestimmen, notfalls nachlesen oder berechnen."""
        base_reads = 0
        max_age: dict[str, int | None] = {}
        accounts: list[AdAccount] = []
        for dn, attributes in entries.values():
            domain = dn_domain(dn)
            classes = {value.lower() for value in attributes.get("objectclass", [])}
            gmsa = GMSA_CLASS in classes
            uac = _int(attributes, "userAccountControl") or 0
            disabled = bool(uac & UAC_DISABLED)
            account_expires = filetime(_first(attributes, "accountExpires"))
            if gmsa:
                password, note = None, "gMSA: Windows wechselt das Kennwort selbst"
            elif uac & UAC_DONT_EXPIRE:
                password, note = None, "Kennwort läuft nie ab"
            else:
                computed = _int(attributes, "msDS-UserPasswordExpiryTimeComputed")
                if computed is None and base_reads < self._settings.ad_base_reads:
                    base_reads += 1
                    with self._open(domain) as searcher:
                        again = searcher.search(
                            dn,
                            "(objectClass=*)",
                            SCOPE_BASE,
                            ("msDS-UserPasswordExpiryTimeComputed",),
                        )
                    if again:
                        computed = _int(again[0][1], "msDS-UserPasswordExpiryTimeComputed")
                if computed is not None:
                    password, note = self._from_computed(computed)
                else:
                    password, note = self._calculated(attributes, domain, max_age)
            accounts.append(
                AdAccount(
                    dn=dn,
                    domain=domain,
                    sam=_first(attributes, "sAMAccountName") or "",
                    display_name=(_first(attributes, "displayName") or "").strip(),
                    gmsa=gmsa,
                    disabled=disabled,
                    account_expires=account_expires,
                    password_expires=password,
                    password_note=note,
                    connections=tuple((labels or {}).get(dn.lower(), ())),
                )
            )
        if base_reads:
            notes.append(f"{base_reads} Konten einzeln nachgelesen (Kennwortablauf)")
        return accounts

    @staticmethod
    def _from_computed(value: int) -> tuple[datetime | None, str]:
        if value >= NEVER:
            return None, "Kennwort läuft nie ab"
        if value <= 0:
            return None, "Kennwort muss bei der nächsten Anmeldung geändert werden"
        moment = filetime(value)
        return moment, "" if moment else "Kennwortablauf unlesbar"

    def _calculated(
        self, attributes: dict[str, list[str]], domain: str, cache: dict[str, int | None]
    ) -> tuple[datetime | None, str]:
        last_set = filetime(_first(attributes, "pwdLastSet"))
        if last_set is None:
            return None, "Kennwort muss bei der nächsten Anmeldung geändert werden"
        if domain not in cache:
            with self._open(domain) as searcher:
                hits = searcher.search(
                    domain_dn(domain), "(objectClass=*)", SCOPE_BASE, ("maxPwdAge",)
                )
            cache[domain] = _int(hits[0][1], "maxPwdAge") if hits else None
        age = cache[domain]
        if age is None or age == 0 or age <= -NEVER:
            return None, "Kennwort läuft nie ab (Richtlinie der Domäne)"
        moment = last_set + timedelta(microseconds=abs(age) // 10)
        return moment, "berechnet aus pwdLastSet und maxPwdAge der Domäne"


UF_LOCKOUT = 0x0010
"""Bit in ``msDS-User-Account-Control-Computed`` (Microsoft-Doku, gelesen 2026-12-04)."""
LOCK_ATTRIBUTES = ("sAMAccountName", "msDS-User-Account-Control-Computed", "lockoutTime")
LOCK_BLOCK = 50
"""So viele Konten je Suche (ODER-Filter über sAMAccountName)."""
LOCKOUT_UNTIL_ADMIN = (0, -0x8000000000000000)
"""Annahme, nicht in der gelesenen Doku belegt: ``lockoutDuration`` 0 bzw. 0x8000000000000000
heißt „gesperrt, bis ein Admin entsperrt“. Gilt nur für den Rückfall (Stufe 3)."""


class AdLockouts:
    """Sperre der schon bekannten AD-Konten (seit 3.42.0), für den kurzen Prüflauf.

    Quellen (Microsoft-Doku, gelesen 2026-12-04, docs/lizenzen.md):

    - ``msDS-User-Account-Control-Computed``: „much like userAccountControl, but the attribute's
      value can contain additional bits that are not persisted“; 0x0010 = UF_LOCKOUT.
    - ``lockoutTime``: 0 heißt nicht gesperrt; ein Wert ungleich 0 bleibt bis zur nächsten
      erfolgreichen Anmeldung stehen, auch wenn die Sperre schon abgelaufen ist. Gesperrt ist
      das Konto, solange ``lockoutTime`` plus Sperrdauer in der Zukunft liegt.
    - ``badPwdCount`` zählt je Domänencontroller und wird nicht repliziert; deshalb nicht genutzt.

    Wie beim Kennwortablauf ist nicht belegt, ob das berechnete Attribut bei einer Suche über
    einen Teilbaum kommt. Drei Stufen: mit der Suche; sonst je Konto nachlesen (Base-Scope,
    höchstens ``ad_base_reads``); sonst aus ``lockoutTime`` und ``lockoutDuration`` der Domäne
    (ohne Fine-Grained Password Policies).
    """

    def __init__(self, open_searcher: SearcherFactory, settings: LicenseSettings) -> None:
        self._open = open_searcher
        self._settings = settings

    def read(
        self, targets: Sequence[tuple[int, str]], now: datetime
    ) -> tuple[dict[int, tuple[bool, datetime | None]], list[str]]:
        """(Zugang → (gesperrt, seit), Hinweise). ``targets``: (Zugang, Domäne\\Anmeldename).
        Nicht gefundene Konten fehlen im Ergebnis (ihr Stand bleibt). Wirft AdSourceError."""
        by_domain: dict[str, list[tuple[int, str]]] = {}
        for credential_id, key in targets:
            domain, _, sam = key.partition("\\")
            if domain and sam:
                by_domain.setdefault(domain.lower(), []).append((credential_id, sam))
        states: dict[int, tuple[bool, datetime | None]] = {}
        counts = {"base": 0, "calculated": 0, "missing": 0}
        for domain, items in sorted(by_domain.items()):
            with self._open(domain) as searcher:
                found: dict[str, Entry] = {}
                for start in range(0, len(items), LOCK_BLOCK):
                    block = items[start : start + LOCK_BLOCK]
                    clauses = "".join(f"(sAMAccountName={_escape(sam)})" for _, sam in block)
                    for dn, attributes in searcher.search(
                        domain_dn(domain),
                        f"(&{_ACCOUNT_FILTER}(|{clauses}))",
                        SCOPE_SUBTREE,
                        LOCK_ATTRIBUTES,
                    ):
                        sam = _first(attributes, "sAMAccountName")
                        if sam:
                            found[sam.lower()] = (dn, attributes)
                duration: list[int | None] = []
                for credential_id, sam in items:
                    hit = found.get(sam.lower())
                    if hit is None:
                        counts["missing"] += 1
                        continue
                    states[credential_id] = self._state(
                        searcher, domain, hit, now, counts, duration
                    )
        notes = []
        if counts["base"]:
            notes.append(f"{counts['base']} Konten einzeln nachgelesen")
        if counts["calculated"]:
            notes.append(f"{counts['calculated']} aus lockoutTime und Sperrdauer berechnet")
        if counts["missing"]:
            notes.append(f"{counts['missing']} Konten im AD nicht gefunden")
        return states, notes

    def _state(
        self,
        searcher: Searcher,
        domain: str,
        entry: Entry,
        now: datetime,
        counts: dict[str, int],
        duration: list[int | None],
    ) -> tuple[bool, datetime | None]:
        dn, attributes = entry
        computed = _int(attributes, "msDS-User-Account-Control-Computed")
        lockout_raw = _first(attributes, "lockoutTime")
        if computed is None and counts["base"] < self._settings.ad_base_reads:
            counts["base"] += 1
            again = searcher.search(
                dn,
                "(objectClass=*)",
                SCOPE_BASE,
                ("msDS-User-Account-Control-Computed", "lockoutTime"),
            )
            if again:
                computed = _int(again[0][1], "msDS-User-Account-Control-Computed")
                lockout_raw = _first(again[0][1], "lockoutTime") or lockout_raw
        since = filetime(lockout_raw)
        if computed is not None:
            locked = bool(computed & UF_LOCKOUT)
            return locked, since if locked else None
        counts["calculated"] += 1
        if since is None:
            return False, None
        if not duration:
            hits = searcher.search(
                domain_dn(domain), "(objectClass=*)", SCOPE_BASE, ("lockoutDuration",)
            )
            duration.append(_int(hits[0][1], "lockoutDuration") if hits else None)
        value = duration[0]
        if value is None:
            # Sperrdauer unlesbar: lieber kein Alarm als ein falscher (lockoutTime bleibt nach
            # Ablauf der Sperre stehen, siehe oben).
            return False, None
        if value in LOCKOUT_UNTIL_ADMIN:
            return True, since
        locked = since + timedelta(microseconds=abs(value) // 10) > now
        return locked, since if locked else None


def to_found(accounts: list[AdAccount], zone: tzinfo) -> list[FoundCredential]:
    """Konten als Zugänge: Ablauf = was zuerst abläuft, Konto oder Kennwort."""

    def local(moment: datetime | None) -> date | None:
        return moment.astimezone(zone).date() if moment is not None else None

    found: list[FoundCredential] = []
    for account in accounts:
        candidates = [
            (account.account_expires, "Konto läuft ab"),
            (account.password_expires, "Kennwort läuft ab"),
        ]
        dated = [(moment, text) for moment, text in candidates if moment is not None]
        expires, reason = min(dated) if dated else (None, "")
        details = [reason] if reason else []
        if account.password_note:
            details.append(account.password_note)
        if account.account_expires is None:
            details.append("Konto ohne Ablauf")
        if account.disabled:
            details.append("deaktiviert")
        found.append(
            FoundCredential(
                source=SOURCE_AD,
                source_key=f"{account.domain}\\{account.sam}".lower(),
                name=account.sam,
                kind=CRED_SERVICE,
                service=f"Active Directory ({account.domain})"
                + (", gMSA" if account.gmsa else "")
                + ("; Anbindung " + ", ".join(account.connections) if account.connections else ""),
                expires_on=local(expires),
                detail="; ".join(details),
                disabled=account.disabled,
                owner=account.display_name,
            )
        )
    return found


class Ldap3Searcher:
    """Searcher über eine angemeldete ldap3-Verbindung (ohne Schema: Werte als Text)."""

    def __init__(self, connection: object) -> None:
        self._conn = connection

    def search(
        self, base: str, search_filter: str, scope: str, attributes: tuple[str, ...]
    ) -> list[Entry]:
        # ldap3 über directory.py: Dort ist der Import gegen Warnungen von pyasn1 abgesichert.
        from ..integrations.ldap.directory import BASE, SUBTREE, LDAPException
        from ..integrations.ldap.directory import LDAPOperationResult as _Result

        conn = self._conn
        try:
            # Seitenweise: Ein Domänencontroller liefert sonst höchstens MaxPageSize (1.000).
            response = conn.extend.standard.paged_search(  # type: ignore[attr-defined]
                base,
                search_filter,
                search_scope=BASE if scope == SCOPE_BASE else SUBTREE,
                attributes=list(attributes),
                paged_size=500,
                generator=False,
            )
        except _Result as exc:
            if getattr(exc, "result", None) == 32:  # noSuchObject: nichts da
                return []
            raise AdSourceError(
                f"AD hat die Suche nicht beantwortet ({type(exc).__name__})"
            ) from None
        except LDAPException as exc:
            # Nie die Meldung von ldap3: Sie könnte Anmeldedaten wiederholen.
            raise AdSourceError(
                f"AD hat die Suche nicht beantwortet ({type(exc).__name__})"
            ) from None
        found: list[Entry] = []
        for item in response or []:
            if item.get("type") != "searchResEntry":
                continue
            values: dict[str, list[str]] = {}
            for key, value in (item.get("attributes") or {}).items():
                items = value if isinstance(value, list) else [value]
                values[key.lower()] = [str(entry) for entry in items if entry not in (None, "")]
            found.append((item.get("dn", ""), values))
        return found


def ldap_searcher_factory(directory: object) -> SearcherFactory:
    """Aus der AD-Anbindung des Portals (``LdapDirectory``) eine SearcherFactory."""
    from contextlib import contextmanager

    from ..integrations.ldap.directory import DirectoryError

    @contextmanager
    def open_searcher(domain: str) -> Iterator[Searcher]:
        try:
            with directory.session(domain) as conn:  # type: ignore[attr-defined]
                yield Ldap3Searcher(conn)
        except DirectoryError as exc:
            raise AdSourceError(str(exc)) from None

    return open_searcher
