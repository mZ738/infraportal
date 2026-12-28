"""Attrappen für die Tests der Anwendung „Lizenzen und Zugänge“: AD und Azure DevOps."""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

from infraportal.licenses.ad import NEVER, SCOPE_BASE, Entry

DOMAIN = "firma.example"
EPOCH = datetime(1601, 1, 1, tzinfo=UTC)
NOW = datetime(2026, 12, 3, 9, 0, tzinfo=UTC)


def filetime(moment: datetime) -> str:
    return str(int((moment - EPOCH).total_seconds() * 10_000_000))


def account(
    sam: str,
    *,
    ou: str = "OU=Konten,OU=Dienste",
    account_expires: datetime | int | None = None,
    password_expires: datetime | int | None = None,
    pwd_last_set: datetime | None = None,
    uac: int = 0x200,
    gmsa: bool = False,
    computed_on_subtree: bool = True,
    display: str = "",
    upn: str = "",
) -> tuple[str, dict[str, list[str]], bool]:
    """(DN, Attribute, liefert das berechnete Attribut auch bei der Suche über den Teilbaum)."""
    dn = f"CN={sam},{ou},DC=firma,DC=example"
    classes = ["top", "person", "organizationalPerson", "user"]
    if gmsa:
        classes += ["computer", "msDS-GroupManagedServiceAccount"]
    attributes: dict[str, list[str]] = {
        "objectclass": classes,
        "samaccountname": [sam],
        "useraccountcontrol": [str(uac)],
    }
    if display:
        attributes["displayname"] = [display]
    if upn:
        attributes["userprincipalname"] = [upn]
    if account_expires is not None:
        attributes["accountexpires"] = [
            str(account_expires) if isinstance(account_expires, int) else filetime(account_expires)
        ]
    else:
        attributes["accountexpires"] = [str(NEVER)]
    if password_expires is not None:
        attributes["msds-userpasswordexpirytimecomputed"] = [
            str(password_expires)
            if isinstance(password_expires, int)
            else filetime(password_expires)
        ]
    if pwd_last_set is not None:
        attributes["pwdlastset"] = [filetime(pwd_last_set)]
    return dn, attributes, computed_on_subtree


class FakeDirectory:
    """Ein kleines AD: Konten, Gruppen, Domäne mit maxPwdAge. Zählt die Anfragen."""

    def __init__(self, *, max_pwd_age_days: int | None = 90) -> None:
        self.objects: dict[str, dict[str, list[str]]] = {}
        self.hidden_on_subtree: set[str] = set()
        self.base_hidden: set[str] = set()
        """Konten, bei denen das berechnete Sperr-Attribut gar nicht kommt (Rückfall-Stufe 3)."""
        self.calls: list[tuple[str, str, str]] = []
        self.fail = False
        self.opened: list[str] = []
        domain_attrs: dict[str, list[str]] = {"objectclass": ["domain"]}
        if max_pwd_age_days is not None:
            domain_attrs["maxpwdage"] = [str(-max_pwd_age_days * 864_000_000_000)]
        self.objects["dc=firma,dc=example"] = domain_attrs
        self.dns: dict[str, str] = {"dc=firma,dc=example": "DC=firma,DC=example"}

    def add(self, item: tuple[str, dict[str, list[str]], bool]) -> str:
        dn, attributes, on_subtree = item
        self.objects[dn.lower()] = attributes
        self.dns[dn.lower()] = dn
        if not on_subtree:
            self.hidden_on_subtree.add(dn.lower())
        return dn

    def lock(
        self, dn: str, *, computed: int | None = None, lockout_time: datetime | None = None
    ) -> None:
        """Sperre setzen (seit 3.42.0): berechnetes Attribut und/oder lockoutTime."""
        attributes = self.objects[dn.lower()]
        if computed is not None:
            attributes["msds-user-account-control-computed"] = [str(computed)]
        attributes["lockouttime"] = [filetime(lockout_time) if lockout_time else "0"]

    def lockout_duration(self, value: int) -> None:
        self.objects["dc=firma,dc=example"]["lockoutduration"] = [str(value)]

    def group(self, name: str, members: list[str], ou: str = "OU=Gruppen") -> str:
        dn = f"CN={name},{ou},DC=firma,DC=example"
        self.objects[dn.lower()] = {
            "objectclass": ["top", "group"],
            "samaccountname": [name],
            "member": members,
        }
        self.dns[dn.lower()] = dn
        return dn

    @contextmanager
    def open(self, domain: str) -> Iterator[FakeDirectory]:
        self.opened.append(domain)
        if domain != DOMAIN:
            from infraportal.licenses.ad import AdSourceError

            raise AdSourceError(f"AD {domain}:636 nicht erreichbar (LDAPSocketOpenError).")
        if self.fail:
            from infraportal.licenses.ad import AdSourceError

            raise AdSourceError("AD firma.example:636 nicht erreichbar (LDAPSocketOpenError).")
        yield self

    def _matches(self, attributes: dict[str, list[str]], search_filter: str) -> bool:
        classes = {value.lower() for value in attributes.get("objectclass", [])}
        sam = (attributes.get("samaccountname") or [""])[0].lower()
        if search_filter == "(objectClass=*)":
            return True
        if search_filter.startswith("(&(objectClass=group)(sAMAccountName="):
            wanted = search_filter.split("sAMAccountName=", 1)[1].rstrip(")").lower()
            return "group" in classes and sam == wanted
        is_account = (
            "user" in classes and "computer" not in classes
        ) or "msds-groupmanagedserviceaccount" in classes
        if not is_account:
            return False
        if "(|(sAMAccountName=" in search_filter:
            # Prüfung auf Sperre (seit 3.42.0): ODER über mehrere Anmeldenamen.
            names = {
                part.split(")", 1)[0].lower()
                for part in search_filter.split("(sAMAccountName=")[1:]
            }
            return sam in names
        if "(userPrincipalName=" in search_filter:
            upn = search_filter.split("(userPrincipalName=", 1)[1].split(")", 1)[0].lower()
            sam_wanted = search_filter.split("(sAMAccountName=", 1)[1].split(")", 1)[0].lower()
            own = (attributes.get("userprincipalname") or [""])[0].lower()
            return own == upn or sam == sam_wanted
        if "(sAMAccountName=" in search_filter:
            pattern = search_filter.split("(sAMAccountName=", 1)[1].split(")", 1)[0].lower()
            if "*" in pattern:
                head, _, tail = pattern.partition("*")
                return sam.startswith(head) and sam.endswith(tail.replace("*", ""))
            return sam == pattern
        return True

    def search(
        self, base: str, search_filter: str, scope: str, attributes: tuple[str, ...]
    ) -> list[Entry]:
        self.calls.append((base, search_filter, scope))
        wanted = {name.lower() for name in attributes}
        base_key = base.lower()
        found: list[Entry] = []
        for key, values in self.objects.items():
            if scope == SCOPE_BASE:
                if key != base_key:
                    continue
            elif not (key == base_key or key.endswith("," + base_key)):
                continue
            if not self._matches(values, search_filter):
                continue
            picked = {name: value for name, value in values.items() if name in wanted}
            if scope != SCOPE_BASE and key in self.hidden_on_subtree:
                picked.pop("msds-userpasswordexpirytimecomputed", None)
                picked.pop("msds-user-account-control-computed", None)
            if key in self.base_hidden:
                picked.pop("msds-user-account-control-computed", None)
            found.append((self.dns[key], picked))
        return found


class FakeAzdo:
    """PAT-Lifecycle-API: Antwort einstellbar, merkt sich die Aufrufe."""

    def __init__(self, status: int = 200, tokens: list[dict] | None = None) -> None:
        self.status = status
        self.tokens = (
            tokens
            if tokens is not None
            else [{"displayName": "portal", "validTo": "2027-01-20T10:15:00.1234567Z"}]
        )
        self.calls: list[tuple[str, dict[str, str]]] = []

    def __call__(
        self, url: str, headers: dict[str, str], timeout: float, ca_file: str | None
    ) -> tuple[int, bytes]:
        self.calls.append((url, headers))
        return self.status, json.dumps({"patTokens": self.tokens}).encode()


def days(count: int) -> datetime:
    return NOW + timedelta(days=count)
