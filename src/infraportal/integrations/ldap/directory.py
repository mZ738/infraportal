"""Lesender Zugriff auf das Active Directory über LDAPS (ldap3).

Angemeldet wird mit einem eigenen AD-Benutzer, ausschließlich über TLS: Port 636 für die Domäne,
3269 für den Global Catalog. Standard ist Negotiate (Kerberos, sonst NTLM) mit Channel Binding,
siehe negotiate.py; das geht auch in Domänen, die dem Konto nur über eine Vertrauensstellung
trauen. Wahlweise Simple Bind (AD_BIND_METHOD=simple), laut Microsoft (KB 935834) über TLS
ebenfalls zulässig, aber nur in der eigenen Domäne des Kontos. Geschrieben wird nichts.

Reihenfolge der Suche: Benutzer zuerst exakt über den Kontonamen,
dann über Vor- und Nachname; Mehrdeutiges wird nie automatisch aufgelöst. Gruppen werden über
eine Warteschlange rekursiv aufgelöst; Mitglieder aus vertrauten Domänen (Foreign Security
Principals) über ihre SID im Global Catalog.
"""

from __future__ import annotations

import logging
import re
import socket
import ssl
import warnings
from collections import deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from typing import Literal, Protocol

with warnings.catch_warnings():
    # ldap3 2.9.1 nutzt Namen, die pyasn1 0.6 als veraltet meldet (tagMap, typeMap). Harmlos,
    # aber unter "python -W error" (Release-Tests) sonst ein Abbruch beim Import.
    warnings.filterwarnings("ignore", category=DeprecationWarning, message=r"(tag|type)Map")
    from ldap3 import BASE, NONE, SIMPLE, SUBTREE, Connection, Server, Tls
    from ldap3.core.exceptions import (
        LDAPAdminLimitExceededResult,
        LDAPBusyResult,
        LDAPException,
        LDAPOperationResult,
        LDAPOperationsErrorResult,
        LDAPSizeLimitExceededResult,
        LDAPTimeLimitExceededResult,
        LDAPUnavailableResult,
    )

from spnego.exceptions import SpnegoError

from .negotiate import NegotiateError, negotiate_bind
from .settings import AdSettings
from .sid import entry_sid

logger = logging.getLogger(__name__)

MAX_NAME_CANDIDATES = 10
MAX_GROUPS = 2000
"""Obergrenze für die rekursive Auflösung; schützt vor riesigen oder kaputten Strukturen."""

_USER_BASE = "(objectCategory=person)(objectClass=user)"
_FSP = re.compile(r"^CN=(S-1-5-[0-9-]+),", re.IGNORECASE)
_SID = re.compile(r"^S-1-(\d+)((?:-\d+)+)$")
_ATTRS = ["objectClass", "sAMAccountName", "displayName", "distinguishedName", "objectSid"]
_GROUP_ATTRS = [*_ATTRS, "member"]
_MEMBER_ATTRS = [*_ATTRS, "userAccountControl", "lastLogonTimestamp"]
"""Beide stehen auch im Global Catalog, den :meth:`LdapDirectory._lookup_member` zuerst fragt."""
_UAC_DISABLED = 0x2
_FILETIME_EPOCH = datetime(1601, 1, 1, tzinfo=UTC)
_MEMBER_BATCH = 20
"""So viele ``member=``-Bedingungen in einem Filter (Gruppen eines Benutzers, Ebene für Ebene)."""


_LDAP_UNAVAILABLE = (
    LDAPAdminLimitExceededResult,
    LDAPBusyResult,
    LDAPOperationsErrorResult,
    LDAPTimeLimitExceededResult,
    LDAPUnavailableResult,
)
"""Antworten des Servers, die „gerade nicht“ heißen und kein leeres Ergebnis sind."""


def _is_empty_result(exc: Exception) -> bool:
    """Hat der Server geantwortet, dass es nichts gibt (kein Objekt, keine Rechte darauf)?

    Alles andere ist ein Fehler der Verbindung oder des Servers. Bis 2.6.3 galt jeder Fehler
    als „keine Treffer“: Nach einer Zeitüberschreitung waren Gruppen scheinbar leer und
    Benutzer „nicht gefunden“, und ein Auftrag entstand auf falscher Grundlage.
    """
    return isinstance(exc, LDAPOperationResult) and not isinstance(exc, _LDAP_UNAVAILABLE)


class DirectoryError(Exception):
    """Das AD war nicht erreichbar oder hat abgelehnt; die Meldung ist für die Anzeige."""


@dataclass(frozen=True)
class AdUser:
    sam: str
    display_name: str
    via: str = field(default="", compare=False)
    """Bei Mitgliedern einer Gruppe: verschachtelte Gruppe(n) mit Domäne, über die der Benutzer
    Mitglied ist, z. B. "Gruppe-Unter (firma.example)"; leer = direktes Mitglied. Solche Mitglieder
    lassen sich über die Gruppe selbst nicht entfernen."""
    disabled: bool | None = field(default=None, compare=False)
    """Nur bei Mitgliedern einer Gruppe: Konto deaktiviert? None = nicht gelesen."""
    last_logon: date | None = field(default=None, compare=False)
    """Nur bei Mitgliedern einer Gruppe: Tag aus ``lastLogonTimestamp``; die letzte Anmeldung
    kann bis zu 14 Tage jünger sein. None = kein Wert."""

    @property
    def label(self) -> str:
        return f"{self.sam} - {self.display_name}" if self.display_name else self.sam


@dataclass(frozen=True)
class AdGroup:
    """Eine Gruppe, in der ein Benutzer Mitglied ist (Anwendung AD-Vergleich, seit 3.20.0)."""

    name: str
    domain: str
    via: str = field(default="", compare=False)
    """Leer = direktes Mitglied; sonst die Gruppe, über die die Mitgliedschaft geerbt ist."""

    @property
    def indirect(self) -> bool:
        return bool(self.via)


@dataclass(frozen=True)
class UserGroups:
    user: AdUser
    domain: str
    """Domäne, in der das Konto liegt (kann von der gesuchten abweichen: Global Catalog)."""
    groups: tuple[AdGroup, ...]
    truncated: bool = False
    """Mehr als MAX_GROUPS: Die Liste ist unvollständig."""


@dataclass(frozen=True)
class Resolution:
    term: str
    status: str
    """found, ambiguous oder not_found"""
    user: AdUser | None = None
    candidates: tuple[AdUser, ...] = ()


_Scope = Literal["BASE", "LEVEL", "SUBTREE"]
"""Suchbereich einer LDAP-Suche, wie ldap3 ihn erwartet."""


class Directory(Protocol):
    def check(self, domain: str) -> None: ...

    def resolve(self, term: str, domain: str) -> Resolution: ...

    def members(self, group: str, domain: str) -> list[AdUser]: ...

    def find_group(self, name: str, domain: str) -> AdGroup | None: ...


class SearchDirectory(Directory, Protocol):
    """Dazu Suche und Gruppen eines Kontos, für den AD-Vergleich."""

    def search_users(self, term: str, domain: str, limit: int = 10) -> list[AdUser]: ...

    def search_groups(self, term: str, domain: str, limit: int = 10) -> list[AdGroup]: ...

    def user_groups(self, sam: str, domain: str) -> UserGroups | None: ...

    def first_members(self, group: str, domain: str, limit: int) -> list[AdUser]: ...


def escape_filter(value: str) -> str:
    """Maskierung für LDAP-Filter nach RFC 4515."""
    replacements = {"\\": r"\5c", "*": r"\2a", "(": r"\28", ")": r"\29", "\0": r"\00"}
    return "".join(replacements.get(ch, ch) for ch in value)


def resolved(host: str, limit: int = 8) -> str:
    """Adressen, die der DNS-Name liefert (für das Protokoll); nie eine Ausnahme."""
    try:
        infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
    except OSError as exc:
        return f"nicht auflösbar ({type(exc).__name__})"
    addresses = list(dict.fromkeys(str(info[4][0]) for info in infos))
    more = f", +{len(addresses) - limit}" if len(addresses) > limit else ""
    return ", ".join(addresses[:limit]) + more


def domain_dn(domain: str) -> str:
    """tochter.example → DC=tochter,DC=example"""
    labels = [label for label in domain.strip().strip(".").split(".") if label]
    if not labels:
        raise DirectoryError("Keine Domäne angegeben.")
    return ",".join(f"DC={label}" for label in labels)


def sid_filter_value(sid: str) -> str:
    """SID in Textform als maskierter Binärwert für einen Filter auf objectSid."""
    match = _SID.match(sid)
    if not match:
        raise ValueError(f"keine SID: {sid!r}")
    authority = int(match.group(1))
    subs = [int(part) for part in match.group(2).strip("-").split("-")]
    raw = bytes([1, len(subs)]) + authority.to_bytes(6, "big")
    raw += b"".join(sub.to_bytes(4, "little") for sub in subs)
    return "".join(f"\\{byte:02x}" for byte in raw)


def _value(entry, name: str) -> str:
    attribute = entry.entry_attributes_as_dict.get(name) or []
    return str(attribute[0]) if attribute else ""


def _most_specific_class(entry) -> str:
    classes = [str(c).lower() for c in entry.entry_attributes_as_dict.get("objectClass", [])]
    return classes[-1] if classes else ""


def _dn_domain(dn: str) -> str:
    """firma.example aus ...,DC=firma,DC=example."""
    parts = [p.split("=", 1)[1] for p in dn.split(",") if p.strip().lower().startswith("dc=")]
    return ".".join(p.strip() for p in parts).lower()


def _group_label(entry, dn: str) -> str:
    name = _value(entry, "sAMAccountName") or _value(entry, "cn") or dn.split(",", 1)[0][3:]
    domain = _dn_domain(dn)
    return f"{name} ({domain})" if domain else name


def _dn_name(dn: str) -> str:
    """Gruppe-App aus CN=Gruppe-App,OU=..."""
    first = dn.split(",", 1)[0]
    return first.split("=", 1)[1] if "=" in first else first


def _to_user(entry) -> AdUser:
    sam = _value(entry, "sAMAccountName")
    return AdUser(sam=sam, display_name=_value(entry, "displayName").strip() or "Unbekannt")


def _number(entry, name: str) -> int | None:
    raw = _value(entry, name)
    return int(raw) if raw.isascii() and raw.isdigit() else None


def _to_member(entry, via: str) -> AdUser:
    """Mitglied einer Gruppe, dazu der Stand des Kontos, soweit das AD ihn nennt."""
    control, ticks = _number(entry, "userAccountControl"), _number(entry, "lastLogonTimestamp")
    try:
        # 100-ns-Schritte seit 1601; 0 heißt: kein Wert.
        logon = (_FILETIME_EPOCH + timedelta(microseconds=ticks // 10)).date() if ticks else None
    except OverflowError:
        logon = None
    return replace(
        _to_user(entry),
        via=via,
        disabled=None if control is None else bool(control & _UAC_DISABLED),
        last_logon=logon,
    )


ConnectionFactory = Callable[[str, bool], Connection]
"""(Domäne, Global Catalog?) → gebundene Verbindung."""


class LdapDirectory:
    def __init__(
        self,
        settings: AdSettings,
        *,
        connect: ConnectionFactory | None = None,
        gc_base: str = "",
    ) -> None:
        """``gc_base`` leer heißt: der ganze Global Catalog (alle Domänen des Forests)."""
        self._settings = settings
        self._connect = connect or self._tls_connection
        self._gc_base = gc_base

    def _tls_connection(self, domain: str, global_catalog: bool) -> Connection:
        tls = Tls(
            validate=ssl.CERT_REQUIRED if self._settings.tls_verify else ssl.CERT_NONE,
            version=ssl.PROTOCOL_TLS_CLIENT,
            ca_certs_file=str(self._settings.ca_file) if self._settings.ca_file else None,
        )
        server = Server(
            domain,
            port=3269 if global_catalog else 636,
            use_ssl=True,
            tls=tls,
            get_info=NONE,
            connect_timeout=self._settings.timeout_seconds,
        )
        if self._negotiate:
            # Anmeldedaten gehen erst in negotiate_bind an pyspnego, nicht an ldap3.
            return Connection(
                server,
                read_only=True,
                receive_timeout=self._settings.timeout_seconds,
                raise_exceptions=True,
            )
        return Connection(
            server,
            user=self._settings.bind_user,
            password=self._settings.bind_password,
            authentication=SIMPLE,
            read_only=True,
            receive_timeout=self._settings.timeout_seconds,
            raise_exceptions=True,
        )

    @property
    def _negotiate(self) -> bool:
        return self._settings.bind_method == "negotiate"

    def _bind(self, conn: Connection) -> None:
        if self._negotiate and self._connect == self._tls_connection:
            protocol = negotiate_bind(
                conn, self._settings.bind_user or "", self._settings.bind_password or ""
            )
            logger.debug("AD-Anmeldung per %s an %s", protocol, conn.server.host)
        else:
            conn.bind()

    @contextmanager
    def _session(self, domain: str, global_catalog: bool) -> Iterator[Connection]:
        if not self._settings.configured and self._connect == self._tls_connection:
            raise DirectoryError("Der AD-Zugang ist nicht eingerichtet (AD_BIND_USER).")
        port = "3269" if global_catalog else "636"
        try:
            conn = self._connect(domain, global_catalog)
            self._bind(conn)
        except (LDAPException, NegotiateError, SpnegoError) as exc:
            # Nie die Meldung von ldap3 oder pyspnego: Sie könnte Anmeldedaten wiederholen. Die
            # eigene von NegotiateError enthält nur Ergebnis und data-Code des DCs.
            detail = str(exc) if isinstance(exc, NegotiateError) else type(exc).__name__
            # Seit 1.27.1 mit den Adressen, die der DNS-Name liefert: Ist nur einer der
            # Domänencontroller nicht erreichbar, scheitert nur ein Teil der Verbindungen.
            logger.warning(
                "AD %s:%s nicht erreichbar: %s (DNS: %s)", domain, port, detail, resolved(domain)
            )
            raise DirectoryError(
                f"AD {domain}:{port} nicht erreichbar oder Anmeldung abgelehnt ({detail})."
            ) from exc
        try:
            yield conn
        finally:
            conn.unbind()

    def _search(
        self,
        conn: Connection,
        base: str,
        search_filter: str,
        *,
        scope: _Scope = SUBTREE,
        limit: int = 0,
        attributes: list[str] | None = None,
    ) -> list:
        try:
            conn.search(
                base,
                search_filter,
                search_scope=scope,
                attributes=attributes or _ATTRS,
                size_limit=limit,
            )
        except LDAPSizeLimitExceededResult:
            pass  # Mehr Treffer als erlaubt: Die bis dahin gelieferten genügen.
        except LDAPException as exc:
            name = type(exc).__name__
            if not _is_empty_result(exc):
                logger.warning("LDAP-Suche gescheitert (%s): %r", name, search_filter[:120])
                raise DirectoryError(f"AD hat die Suche nicht beantwortet ({name}).") from exc
            logger.info("LDAP-Suche ohne Ergebnis (%s): %r", name, search_filter[:120])
            return []
        return list(conn.entries)

    # -- Öffentlich --

    def session(self, domain: str, global_catalog: bool = False):
        """Angemeldete Verbindung mit dem Dienstkonto, für andere Module (AD-Anmeldung)."""
        return self._session(domain, global_catalog)

    def check(self, domain: str) -> None:
        with self._session(domain, False) as conn:
            self._search(conn, domain_dn(domain), "(objectClass=domain)", scope=BASE, limit=1)

    def resolve(self, term: str, domain: str) -> Resolution:
        term = term.strip()
        escaped = escape_filter(term)
        base = domain_dn(domain)
        # Seit 3.45.0 auch die UPN: Sie weicht oft vom Kontonamen ab
        # (anna.muster@example.com zu amuster) und steht wie dieser im Global Catalog.
        sam_filter = f"(&{_USER_BASE}(|(sAMAccountName={escaped})(userPrincipalName={escaped})))"
        parts = [p for p in re.split(r"[\s,]+", term) if p]
        if len(parts) >= 2:
            first = escape_filter(parts[0])
            rest = escape_filter(" ".join(parts[1:]))
            name_filter = (
                f"(&{_USER_BASE}(|(&(givenName={first}*)(sn={rest}*))"
                f"(&(givenName={rest}*)(sn={first}*))(displayName={escaped}*)))"
            )
        else:
            name_filter = (
                f"(&{_USER_BASE}(|(givenName={escaped}*)(sn={escaped}*)(displayName={escaped}*)))"
            )
        with self._session(domain, False) as conn:
            hits = self._unique(self._search(conn, base, sam_filter, limit=2))
        if len(hits) == 1:
            return Resolution(term, "found", hits[0])
        with self._session(domain, True) as gc:
            hits = self._unique(self._search(gc, self._gc_base, sam_filter, limit=2))
            if len(hits) == 1:
                return Resolution(term, "found", hits[0])
            if len(hits) > 1:
                return Resolution(term, "ambiguous", candidates=tuple(hits))
            with self._session(domain, False) as conn:
                for connection, search_base in ((conn, base), (gc, self._gc_base)):
                    found = self._unique(
                        self._search(
                            connection, search_base, name_filter, limit=MAX_NAME_CANDIDATES + 1
                        )
                    )
                    if len(found) == 1:
                        return Resolution(term, "found", found[0])
                    if len(found) > 1:
                        return Resolution(term, "ambiguous", candidates=tuple(found))
        return Resolution(term, "not_found")

    def search_users(self, term: str, domain: str, limit: int = 10) -> list[AdUser]:
        """Benutzer der Domäne, deren Konto, Vor-, Nach-, Anzeigename oder UPN (seit 3.45.0) mit
        ``term`` beginnt.

        Für die Vorschläge beim Tippen (Anwendung AD-Vergleich, seit 3.20.0): nur die Domäne
        selbst, höchstens ``limit`` Treffer, sortiert nach dem Konto.
        """
        term = term.strip()
        # Ohne Buchstaben oder Ziffer keine Suche: Ein einzelnes Sonderzeichen wie * soll nie
        # zur Liste aller Konten werden, auch nicht bei einem Server, der es anders deutet.
        if not re.search(r"\w", term):
            return []
        escaped = escape_filter(term)
        words = [p for p in re.split(r"[\s,]+", term) if p]
        names = (
            f"(givenName={escaped}*)(sn={escaped}*)(displayName={escaped}*)"
            f"(userPrincipalName={escaped}*)"
        )
        if len(words) >= 2:
            first, rest = escape_filter(words[0]), escape_filter(" ".join(words[1:]))
            names += f"(&(givenName={first}*)(sn={rest}*))(&(givenName={rest}*)(sn={first}*))"
        search = f"(&{_USER_BASE}(|(sAMAccountName={escaped}*){names}))"
        with self._session(domain, False) as conn:
            hits = self._unique(self._search(conn, domain_dn(domain), search, limit=limit))
        return sorted(hits, key=lambda user: user.sam.casefold())[:limit]

    def search_groups(self, term: str, domain: str, limit: int = 10) -> list[AdGroup]:
        """Gruppen der Domäne, deren Name mit ``term`` beginnt (Vorschläge beim Tippen, 3.22.0)."""
        term = term.strip()
        if not re.search(r"\w", term):
            return []
        escaped = escape_filter(term)
        search = f"(&(objectClass=group)(|(sAMAccountName={escaped}*)(cn={escaped}*)))"
        with self._session(domain, False) as conn:
            hits = self._search(conn, domain_dn(domain), search, limit=limit)
        found: dict[str, AdGroup] = {}
        for entry in hits:
            group = self._to_group(entry, domain)
            found.setdefault(group.name.casefold(), group)
        return sorted(found.values(), key=lambda group: group.name.casefold())[:limit]

    def find_group(self, name: str, domain: str) -> AdGroup | None:
        """Die Gruppe genau dieses Namens: erst in ``domain``, dann im Global Catalog.

        ``members`` liefert für eine unbekannte Gruppe eine leere Liste; wer „gibt es nicht“ von
        „hat keine Mitglieder“ unterscheiden muss, fragt vorher hier (AD-Vergleich, seit 3.22.0).
        """
        name = name.strip()
        if not name:
            return None
        escaped = escape_filter(name)
        search = f"(&(objectClass=group)(|(sAMAccountName={escaped})(cn={escaped})))"
        with self._session(domain, False) as conn:
            hits = self._search(conn, domain_dn(domain), search, limit=1)
        if not hits:
            with self._session(domain, True) as gc:
                hits = self._search(gc, self._gc_base, search, limit=1)
        return self._to_group(hits[0], domain) if hits else None

    @staticmethod
    def _to_group(entry, domain: str) -> AdGroup:
        dn = _value(entry, "distinguishedName") or entry.entry_dn
        name = _value(entry, "sAMAccountName") or _dn_name(dn)
        return AdGroup(name, _dn_domain(dn) or domain.strip().lower())

    def user_groups(self, sam: str, domain: str) -> UserGroups | None:
        """Gruppen eines Benutzers in seiner Domäne: direkte und über andere Gruppen geerbte.

        Gesucht wird das Konto erst in ``domain``, dann im Global Catalog; None, wenn es das
        Konto nicht oder nicht eindeutig gibt. Die Gruppen kommen vom Domänencontroller der
        Domäne des Kontos (Suche nach ``member``), Ebene für Ebene nach oben. Nicht enthalten
        sind die primäre Gruppe (meist „Domänen-Benutzer“, steht nicht in ``member``) und
        domänenlokale Gruppen anderer Domänen.
        """
        sam_filter = f"(&{_USER_BASE}(sAMAccountName={escape_filter(sam.strip())}))"
        with self._session(domain, False) as conn:
            hits = self._search(conn, domain_dn(domain), sam_filter, limit=2)
        if len(hits) != 1:
            with self._session(domain, True) as gc:
                hits = self._search(gc, self._gc_base, sam_filter, limit=2)
        if len(hits) != 1:
            return None
        entry = hits[0]
        user_dn = _value(entry, "distinguishedName") or entry.entry_dn
        home = _dn_domain(user_dn) or domain.lower()
        found: dict[str, AdGroup] = {}
        truncated = False
        with self._session(home, False) as conn:
            base = domain_dn(home)
            # Ebene für Ebene: erst die Gruppen des Kontos, dann die Gruppen dieser Gruppen.
            level: dict[str, str] = {user_dn: ""}
            while level and not truncated:
                following: dict[str, str] = {}
                names = list(level)
                for start in range(0, len(names), _MEMBER_BATCH):
                    batch = names[start : start + _MEMBER_BATCH]
                    clauses = "".join(f"(member={escape_filter(dn)})" for dn in batch)
                    groups = self._search(
                        conn,
                        base,
                        f"(&(objectClass=group)(|{clauses}))",
                        limit=MAX_GROUPS,
                        attributes=_GROUP_ATTRS,
                    )
                    for group in groups:
                        dn = _value(group, "distinguishedName") or group.entry_dn
                        if dn.lower() in found:
                            continue
                        members = {
                            str(m).lower() for m in group.entry_attributes_as_dict.get("member", [])
                        }
                        # Über welche Gruppe der Ebene davor? Fehlt ``member`` in der Antwort
                        # (große Gruppen liefern es in Abschnitten), bleibt es die erste.
                        via = next((level[d] or "" for d in batch if d.lower() in members), "")
                        parent = next((d for d in batch if d.lower() in members), batch[0])
                        label = _value(group, "sAMAccountName") or dn.split(",", 1)[0][3:]
                        inherited = "" if parent == user_dn else (via or _dn_name(parent))
                        found[dn.lower()] = AdGroup(label, _dn_domain(dn), inherited)
                        following[dn] = label if parent == user_dn else inherited
                        if len(found) >= MAX_GROUPS:
                            truncated = True
                            break
                    if truncated:
                        break
                level = following
        ordered = sorted(found.values(), key=lambda g: (g.name.casefold(), g.domain))
        return UserGroups(_to_user(entry), home, tuple(ordered), truncated)

    def members(self, group: str, domain: str) -> list[AdUser]:
        """Alle Benutzer, verschachtelt. Direkte Mitgliedschaft geht vor (Breitensuche)."""
        return self.first_members(group, domain, 0)

    def first_members(self, group: str, domain: str, limit: int) -> list[AdUser]:
        """Wie :meth:`members`, hört aber nach ``limit`` Benutzern auf (0: ohne Grenze): Jedes
        Mitglied kostet eine Abfrage, und wer nur wissen will, ob es zu viele sind, braucht
        nicht alle."""
        found: dict[str, AdUser] = {}
        for entry, via in self._member_entries(group, domain, limit=limit):
            user = _to_member(entry, via)
            if user.sam:
                found.setdefault(user.sam.lower(), user)
        return sorted(found.values(), key=lambda u: u.sam.lower())

    def member_sids(self, group: str, domain: str) -> frozenset[str]:
        """SIDs aller Benutzer der Gruppe, verschachtelt; eindeutig auch über Domänen hinweg.

        Ein Mitglied aus einer anderen Domäne (Foreign Security Principal), das sich nicht
        nachschlagen lässt, zählt mit der SID aus seinem Namen: Für die Zugangsprüfung reicht sie.
        """
        unresolved: list[str] = []
        entries = self._member_entries(group, domain, unresolved)
        sids = {sid for entry, _ in entries if (sid := entry_sid(entry))}
        return frozenset(sids | set(unresolved))

    def _member_entries(
        self, group: str, domain: str, unresolved: list[str] | None = None, *, limit: int = 0
    ) -> list[tuple[object, str]]:
        """(Eintrag, Weg) je Benutzer; der Weg nennt die verschachtelten Gruppen, leer = direkt."""
        base = domain_dn(domain)
        found: list[tuple[object, str]] = []
        names: set[str] = set()
        with self._session(domain, False) as conn, self._session(domain, True) as gc:
            queue: deque[tuple[str, str]] = deque([(group, "")])
            seen: set[str] = set()
            while queue:
                current, path = queue.popleft()
                if current.lower() in seen:
                    continue
                seen.add(current.lower())
                if len(seen) > MAX_GROUPS:
                    raise DirectoryError(f"Mehr als {MAX_GROUPS} verschachtelte Gruppen.")
                for member_dn in self._group_members(conn, gc, current, base):
                    entry = self._lookup_member(conn, gc, member_dn)
                    if entry is None:
                        fsp = _FSP.match(member_dn)
                        if fsp and unresolved is not None:
                            unresolved.append(fsp.group(1).upper())
                        continue
                    kind = _most_specific_class(entry)
                    if kind == "group":
                        dn = _value(entry, "distinguishedName") or entry.entry_dn
                        step = _group_label(entry, dn)
                        queue.append((dn, f"{path} > {step}" if path else step))
                    elif kind == "user":
                        found.append((entry, path))
                        names.add(_value(entry, "sAMAccountName").lower())
                        if limit and len(names) >= limit:
                            return found
        return found

    # -- Intern --

    def _group_members(self, conn: Connection, gc: Connection, group: str, base: str) -> list[str]:
        lookups: list[tuple[Connection, str, str, _Scope]]
        if "=" in group and "," in group:
            lookups = [
                (conn, group, "(objectClass=group)", BASE),
                (gc, group, "(objectClass=group)", BASE),
            ]
        else:
            name = escape_filter(group)
            flt = f"(&(objectClass=group)(|(sAMAccountName={name})(cn={name})))"
            lookups = [(conn, base, flt, SUBTREE), (gc, self._gc_base, flt, SUBTREE)]
        failed: LDAPException | None = None
        for connection, search_base, flt, scope in lookups:
            try:
                connection.search(
                    search_base, flt, search_scope=scope, attributes=["member"], size_limit=2
                )
            except LDAPSizeLimitExceededResult:
                pass
            except LDAPException as exc:
                if not _is_empty_result(exc):
                    failed = exc
                continue
            if connection.entries:
                return [
                    str(m) for m in connection.entries[0].entry_attributes_as_dict.get("member", [])
                ]
        if failed is not None:
            # Keine der Verbindungen hat die Gruppe geliefert und mindestens eine ist
            # gescheitert: unbekannt, nicht „leer“.
            name = type(failed).__name__
            raise DirectoryError(f"AD hat die Suche nicht beantwortet ({name}).") from failed
        return []

    def _lookup_member(self, conn: Connection, gc: Connection, member_dn: str):
        fsp = _FSP.match(member_dn)
        if fsp:
            try:
                value = sid_filter_value(fsp.group(1))
            except ValueError:
                return None
            hits = self._search(
                gc, self._gc_base, f"(objectSid={value})", limit=1, attributes=_MEMBER_ATTRS
            )
            return hits[0] if hits else None
        for connection in (gc, conn):
            hits = self._search(
                connection,
                member_dn,
                "(objectClass=*)",
                scope=BASE,
                limit=1,
                attributes=_MEMBER_ATTRS,
            )
            if hits:
                return hits[0]
        return None

    @staticmethod
    def _unique(entries: list) -> list[AdUser]:
        users: dict[str, AdUser] = {}
        for entry in entries:
            user = _to_user(entry)
            if user.sam:
                users.setdefault(user.sam.lower(), user)
        return sorted(users.values(), key=lambda u: u.sam.lower())
