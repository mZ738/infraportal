"""Anmeldung am Portal mit dem AD-Konto (seit 1.18.0).

Ablauf:

1. Eingabe ``benutzer@domäne`` oder ``DOMÄNE\\benutzer``; die Domäne muss in AUTH_AD_DOMAINS stehen.
2. Das Passwort prüft ein LDAPS-Bind als dieser Benutzer, per Negotiate mit Channel Binding wie
   der Zugang der AD-Berechtigungen. Das Portal speichert das Passwort nicht.
3. Mit dem Dienstkonto (AD_BIND_USER): SID und Kontostatus des Benutzers, dann die Mitgliedschaft
   in einer der Gruppen aus AUTH_AD_REQUIRE_GROUP, verschachtelt und über Vertrauensstellungen.
4. Rollen vergibt das Portal; ein neuer AD-Benutzer bekommt keine Anwendung und keine Rechte.

Meldungen an den Benutzer nennen nie, ob ein Konto existiert. Was das AD dazu sagt, steht nur im
Protokoll, und auch dort nur Typ und data-Code, nie die Meldung der Bibliothek.
"""

from __future__ import annotations

import contextlib
import logging
import re
import ssl
import threading
import time
import warnings
from collections.abc import Callable
from dataclasses import dataclass, replace

from spnego.exceptions import SpnegoError

from .adlogin_settings import AdLoginSettings
from .integrations.ldap.directory import DirectoryError, LdapDirectory, domain_dn, escape_filter
from .integrations.ldap.negotiate import NegotiateError, negotiate_bind
from .integrations.ldap.settings import AdSettings
from .integrations.ldap.sid import entry_sid

with warnings.catch_warnings():
    warnings.filterwarnings("ignore", category=DeprecationWarning, message=r"(tag|type)Map")
    from ldap3 import BASE, NONE, SUBTREE, Connection, Server, Tls
    from ldap3.core.exceptions import LDAPException

logger = logging.getLogger(__name__)

GROUP_CACHE_SECONDS = 300
RECHECK_PAUSE_SECONDS = 60
"""Antwortet das AD einer Domäne bei der Nachprüfung einer Sitzung nicht, fragt das Portal diese
Domäne so lange nicht erneut (seit 3.71.0). Bis 3.70.x wartete jede Anfrage jeder
AD-Sitzung erneut bis ``AD_TIMEOUT_SECONDS`` und belegte einen Platz im Threadpool."""
_ACCOUNT_DISABLED = 0x2
_NAME = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


@dataclass(frozen=True)
class AdIdentity:
    sid: str
    sam: str
    domain: str
    display_name: str = ""
    groups: tuple[str, ...] = ()
    """Zugangsgruppen, in denen das Konto Mitglied ist (domäne\\Gruppe), seit 1.26.0."""


@dataclass(frozen=True)
class AdLoginResult:
    identity: AdIdentity | None
    reason: str = ""
    """Für das Protokoll: falsch, nicht in der Gruppe, deaktiviert, AD nicht erreichbar."""
    detail: str = ""
    """Bei „AD nicht erreichbar“: welcher Schritt woran scheiterte (seit 1.27.1), ohne
    Benutzer- oder Passwortdaten, z. B.
    „Zugangsgruppe lesen: AD firma.example: LDAPSocketOpenError“."""


def _unreachable(step: str, exc: Exception) -> AdLoginResult:
    """„AD nicht erreichbar“ mit Schritt und Ursache für Protokoll und Änderungsprotokoll.

    DirectoryError-Meldungen dieses Pakets nennen nur Domäne, Port und Fehlertyp; bei anderen
    Ausnahmen nur der Typ, nie deren Text (könnte Anmeldedaten wiederholen).
    """
    cause = str(exc) if isinstance(exc, DirectoryError) else type(exc).__name__
    detail = f"{step}: {cause}"[:300]
    logger.warning("AD-Anmeldung: %s", detail)
    return AdLoginResult(None, "AD nicht erreichbar", detail)


def parse_login_name(name: str, settings: AdLoginSettings, netbios: Callable[[str], str | None]):
    """(Domäne, Anmeldename für den Bind, Suchfilter) oder None, wenn es kein AD-Name ist."""
    name = name.strip()
    if "\\" in name:
        prefix, _, sam = name.partition("\\")
        domain = netbios(prefix.strip())
        if domain is None or not _NAME.match(sam):
            return None
        return domain, f"{prefix.strip()}\\{sam}", f"(sAMAccountName={escape_filter(sam)})"
    if "@" in name:
        user, _, suffix = name.rpartition("@")
        if suffix.lower() not in settings.domains or not _NAME.match(user):
            return None
        # Explizite UPN oder die implizite konto@dns-domäne; mehrdeutig findet die Suche nichts.
        search = (
            f"(|(userPrincipalName={escape_filter(name)})(sAMAccountName={escape_filter(user)}))"
        )
        return suffix.lower(), name, search
    if len(settings.domains) == 1 and _NAME.match(name):
        # Ohne Domäne nur bei genau einer erlaubten; gebunden wird mit der impliziten UPN.
        domain = settings.domains[0]
        return domain, f"{name}@{domain}", f"(sAMAccountName={escape_filter(name)})"
    return None


class AdLogin:
    """Prüft AD-Anmeldungen. ``bind_as`` und ``lookup`` sind für Tests austauschbar."""

    def __init__(
        self,
        settings: AdLoginSettings,
        ad: AdSettings,
        *,
        directory: LdapDirectory | None = None,
        bind_as: Callable[[str, str, str], None] | None = None,
        lookup: Callable[[str, str], tuple[AdIdentity, bool] | None] | None = None,
        netbios_names: dict[str, str] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.settings = settings
        self._ad = ad
        self._directory = directory or LdapDirectory(ad)
        self._bind_as = bind_as or self._ldap_bind_as
        self._lookup = lookup or self._ldap_lookup
        self._netbios: dict[str, str] = {k.upper(): v for k, v in (netbios_names or {}).items()}
        self._clock = clock
        self._groups: dict[tuple[str, str], tuple[float, frozenset[str]]] = {}
        self._unreachable_until: dict[str, float] = {}
        self._lock = threading.Lock()

    def throttle_key(self, name: str) -> str:
        """Ein Konto, gleich wie geschrieben (DOMÄNE\\konto, konto@domäne, konto): Kontoteil."""
        name = name.strip()
        if "\\" in name:
            return name.partition("\\")[2].strip().lower()
        return name.rpartition("@")[0].lower() if "@" in name else name.lower()

    def is_ad_name(self, name: str) -> bool:
        if not self.settings.enabled:
            return False
        if "\\" in name:
            return True
        return "@" in name and name.rpartition("@")[2].lower() in self.settings.domains

    def accepts_plain(self, name: str) -> bool:
        """Ein Name ohne Domäne kann ein AD-Konto sein: nur bei genau einer erlaubten Domäne."""
        name = name.strip()
        return (
            self.settings.enabled
            and len(self.settings.domains) == 1
            and "\\" not in name
            and "@" not in name
            and bool(_NAME.match(name))
        )

    # -- Anmeldung --

    def authenticate(self, name: str, password: str) -> AdLoginResult:
        try:
            parsed = parse_login_name(name, self.settings, self._netbios_domain)
        except (DirectoryError, LDAPException) as exc:
            return _unreachable("NetBIOS-Name auflösen", exc)
        if parsed is None or not password:
            return AdLoginResult(None, "falsch")
        domain, bind_name, search = parsed
        try:
            self._bind_as(domain, bind_name, password)
        except _BindRejectedError as exc:
            return AdLoginResult(None, f"falsch ({exc})")
        except (DirectoryError, LDAPException) as exc:
            return _unreachable(f"Anmeldung an {domain}:636", exc)
        return self._authorize(domain, search)

    def allowed_groups(self, sid: str, domain: str) -> tuple[str, ...] | None:
        """Zugangsgruppen des Kontos; leer = kein Zugang mehr, None = AD antwortet nicht.

        Nach einem Ausfall gilt die Domäne ``RECHECK_PAUSE_SECONDS`` lang als nicht erreichbar,
        ohne Anfrage an das AD: Die Sitzung läuft so lange weiter wie bisher bei einem Ausfall.
        """
        key = domain.lower()
        with self._lock:
            if self._unreachable_until.get(key, 0.0) > self._clock():
                return None
        try:
            found = self._lookup(domain, f"(objectSid={_sid_value(sid)})")
            if found is None:
                groups: tuple[str, ...] = ()
            else:
                identity, enabled = found
                groups = self._required_groups_of(identity.sid) if enabled else ()
        except (DirectoryError, LDAPException) as exc:
            with self._lock:
                self._unreachable_until[key] = self._clock() + RECHECK_PAUSE_SECONDS
            logger.warning(
                "Nachprüfung der AD-Sitzungen für %s pausiert %d s: %s",
                domain,
                RECHECK_PAUSE_SECONDS,
                type(exc).__name__,
            )
            return None
        except ValueError:
            # Gespeicherte SID unbrauchbar: Sitzung läuft weiter wie bei "AD nicht erreichbar",
            # statt jede Seite mit HTTP 500 abzubrechen. Die Datenbank-Reparatur beim Start
            # (db.repair_ad_sids) behebt die bekannte Ursache.
            logger.warning("Nachprüfung übersprungen: gespeicherte SID ist keine SID")
            return None
        with self._lock:
            self._unreachable_until.pop(key, None)
        return groups

    def _authorize(self, domain: str, search: str) -> AdLoginResult:
        try:
            found = self._lookup(domain, search)
        except (DirectoryError, LDAPException) as exc:
            return _unreachable(f"Konto in {domain} suchen", exc)
        if found is None:
            return AdLoginResult(None, "nicht gefunden")
        identity, enabled = found
        if not enabled:
            return AdLoginResult(None, "im AD deaktiviert")
        try:
            groups = self._required_groups_of(identity.sid)
        except (DirectoryError, LDAPException) as exc:
            return _unreachable("Zugangsgruppe lesen", exc)
        if not groups:
            return AdLoginResult(None, "nicht in der Zugangsgruppe")
        return AdLoginResult(replace(identity, groups=groups))

    def _required_groups_of(self, sid: str) -> tuple[str, ...]:
        """Alle Zugangsgruppen mit dem Konto, als domäne\\Gruppe.

        Ist eine Gruppe nicht lesbar, zählt sie nicht, solange eine andere passt; sonst gilt das
        wie „AD nicht erreichbar“ (DirectoryError), wie bis 1.25.
        """
        found: list[str] = []
        failure: DirectoryError | None = None
        for group in self.settings.require_groups:
            try:
                if sid in self._group_sids(group):
                    found.append(f"{group[0]}\\{group[1]}")
            except DirectoryError as exc:
                logger.warning("Zugangsgruppe %s\\%s nicht lesbar: %s", group[0], group[1], exc)
                failure = failure or exc
        if not found and failure is not None:
            raise failure
        return tuple(found)

    def _group_sids(self, group: tuple[str, str]) -> frozenset[str]:
        """Mitglieds-SIDs, 5 Minuten im Speicher. Eine leere Antwort kann auch ein Suchfehler
        sein: Sie wird nicht gespeichert und gilt wie „AD nicht erreichbar“."""
        now = self._clock()
        with self._lock:
            cached = self._groups.get(group)
            if cached and now - cached[0] < GROUP_CACHE_SECONDS:
                return cached[1]
        domain, name = group
        try:
            sids = self._directory.member_sids(name, domain)
        except LDAPException as exc:
            raise DirectoryError(f"AD {domain}: {type(exc).__name__}") from exc
        if not sids:
            raise DirectoryError(f"AD {domain}: Gruppe {name} ohne Mitglieder oder nicht lesbar")
        with self._lock:
            self._groups[group] = (now, sids)
        return sids

    # -- AD --

    def _netbios_domain(self, prefix: str) -> str | None:
        """NetBIOS-Name → DNS-Domäne, nur für erlaubte Domänen; einmal je Domäne nachgeschlagen."""
        key = prefix.upper()
        if key in self._netbios:
            return self._netbios[key]
        for domain in self.settings.domains:
            if domain in self._netbios.values():
                continue
            name = self._read_netbios(domain)
            if name:
                self._netbios[name.upper()] = domain
        return self._netbios.get(key)

    def _read_netbios(self, domain: str) -> str | None:
        try:
            return self._read_netbios_unchecked(domain)
        except LDAPException as exc:
            raise DirectoryError(f"AD {domain}: {type(exc).__name__}") from exc

    def _read_netbios_unchecked(self, domain: str) -> str | None:
        with self._directory.session(domain) as conn:
            conn.search(
                "", "(objectClass=*)", search_scope=BASE, attributes=["configurationNamingContext"]
            )
            if not conn.entries:
                return None
            config = str(conn.entries[0].configurationNamingContext)
            conn.search(
                f"CN=Partitions,{config}",
                f"(&(objectClass=crossRef)(dnsRoot={escape_filter(domain)})(nETBIOSName=*))",
                search_scope=SUBTREE,
                attributes=["nETBIOSName"],
                size_limit=1,
            )
            return str(conn.entries[0].nETBIOSName) if conn.entries else None

    def _ldap_lookup(self, domain: str, search: str) -> tuple[AdIdentity, bool] | None:
        try:
            return self._ldap_lookup_unchecked(domain, search)
        except LDAPException as exc:
            raise DirectoryError(f"AD {domain}: {type(exc).__name__}") from exc

    def _ldap_lookup_unchecked(self, domain: str, search: str) -> tuple[AdIdentity, bool] | None:
        flt = f"(&(objectCategory=person)(objectClass=user){search})"
        with self._directory.session(domain) as conn:
            conn.search(
                domain_dn(domain),
                flt,
                search_scope=SUBTREE,
                attributes=[
                    "objectSid",
                    "sAMAccountName",
                    "givenName",
                    "sn",
                    "displayName",
                    "userAccountControl",
                ],
                size_limit=2,
            )
            entries = list(conn.entries)
        if len(entries) != 1:
            return None
        sid = entry_sid(entries[0])
        entry = entries[0].entry_attributes_as_dict
        sam = str((entry.get("sAMAccountName") or [""])[0])
        control = int((entry.get("userAccountControl") or [0])[0] or 0)
        if not sid or not sam:
            return None
        display = person_name(
            str((entry.get("givenName") or [""])[0]),
            str((entry.get("sn") or [""])[0]),
            str((entry.get("displayName") or [""])[0]),
        )
        return AdIdentity(sid, sam, domain, display), not control & _ACCOUNT_DISABLED

    def _ldap_bind_as(self, domain: str, name: str, password: str) -> None:
        tls = Tls(
            validate=ssl.CERT_REQUIRED if self._ad.tls_verify else ssl.CERT_NONE,
            version=ssl.PROTOCOL_TLS_CLIENT,
            ca_certs_file=str(self._ad.ca_file) if self._ad.ca_file else None,
        )
        server = Server(
            domain,
            port=636,
            use_ssl=True,
            tls=tls,
            get_info=NONE,
            connect_timeout=self._ad.timeout_seconds,
        )
        conn = Connection(
            server, read_only=True, receive_timeout=self._ad.timeout_seconds, raise_exceptions=True
        )
        try:
            negotiate_bind(conn, name, password)
        except NegotiateError as exc:
            # Nur Ergebnis und data-Code des DCs (z. B. 52e falsches Passwort, 775 gesperrt).
            logger.info("AD-Anmeldung abgelehnt an %s: %s", domain, exc)
            raise _BindRejectedError(str(exc)) from exc
        except (LDAPException, SpnegoError, OSError) as exc:
            # SpnegoError kommt auch bei falschen Anmeldedaten (NTLM); nie seine Meldung zeigen.
            if isinstance(exc, SpnegoError):
                raise _BindRejectedError(type(exc).__name__) from exc
            logger.warning("AD %s:636 nicht erreichbar: %s", domain, type(exc).__name__)
            raise DirectoryError(f"AD {domain} nicht erreichbar") from exc
        finally:
            with contextlib.suppress(LDAPException, OSError):
                conn.unbind()


def person_name(given: str, surname: str, display: str) -> str:
    """„Vorname Nachname“; fehlt eins davon, der Anzeigename aus dem AD. Höchstens 128 Zeichen."""
    name = " ".join(part.strip() for part in (given, surname) if part.strip())
    if not (given.strip() and surname.strip()):
        name = display.strip() or name
    return " ".join(name.split())[:128]


class _BindRejectedError(Exception):
    """Das AD hat Name oder Passwort abgelehnt."""


def _sid_value(sid: str) -> str:
    from .integrations.ldap.directory import sid_filter_value

    return sid_filter_value(sid)


__all__ = [
    "AdIdentity",
    "AdLogin",
    "AdLoginResult",
    "AdLoginSettings",
]
