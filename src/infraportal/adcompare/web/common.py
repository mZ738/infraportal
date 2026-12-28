"""AD-Vergleich: Konstanten der Oberfläche und was die Seiten zeigen."""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

from ...config import ADCOMPARE_APP
from ...integrations.ldap.directory import AdGroup, AdUser, UserGroups
from ..compare import LEFT, NUMBER, RIGHT, SAME, Row
from ..members import GroupSide, MemberRow

logger = logging.getLogger("infraportal.adcompare")

AD_UNAVAILABLE = "Das AD hat nicht geantwortet. Bitte später erneut versuchen."
"""Antwort an den Browser statt des Ausnahmetexts; der steht im Log."""
PREFIX = f"/{ADCOMPARE_APP}"
_PACKAGE_DIR = Path(__file__).parent.parent
_MAX_BODY_BYTES = 16 * 1024
MAX_TERM = 100
_DOMAIN = re.compile(r"[a-z0-9-]+(\.[a-z0-9-]+)+")
SHOW_ALL, SHOW_DIFF = "alle", "unterschiede"
MIN_SUGGEST = 2
"""Ab so vielen Zeichen fragt die Seite beim Tippen das AD nach Vorschlägen."""
MAX_SUGGEST = 10
Domains = Callable[[], list[tuple[str, str]]]
"""Domänen zur Auswahl: (Domäne, Beschriftung), z. B. ("firma.example", "Mandant A
(firma.example)")."""
DOMAIN_ERROR = "Bitte eine Domäne wählen."
"""Für jede Domäne, die nicht zur Auswahl steht. Bis 4.11.0 nahm die Anwendung jeden Namen mit
Punkt an, auch einen fremden Host oder eine IP-Adresse, und meldete sich dort mit dem
Dienstkonto an (LDAPS). Jetzt fragt sie nur noch Domänen der Auswahl (:func:`domain_allowed`)."""
_STATUS = {"same": SAME, "number": NUMBER, "left": LEFT, "right": RIGHT}


def _clean(term: str, domain: str) -> tuple[str, str]:
    return " ".join(term.split())[:MAX_TERM], domain.strip().lower().rstrip(".")


def domain_allowed(domain: str, known: Iterable[str]) -> bool:
    """Ob ``domain`` (schon bereinigt, :func:`_clean`) eine der bekannten Domänen ist, ohne
    Rücksicht auf Groß- und Kleinschreibung. Nur dann verbindet sich das Portal dorthin."""
    return bool(_DOMAIN.fullmatch(domain)) and domain in {
        name.strip().lower().rstrip(".") for name in known
    }


@dataclass(frozen=True)
class Side:
    """Eine Seite des Vergleichs: die Eingabe und was das AD dazu geliefert hat."""

    term: str = ""
    domain: str = ""
    found: UserGroups | None = None
    error: str = ""
    candidates: tuple[AdUser, ...] = ()

    @property
    def asked(self) -> bool:
        return bool(self.term)

    @property
    def label(self) -> str:
        return f"{self.found.user.sam}@{self.found.domain}" if self.found else ""

    def groups(self, nested: bool) -> list[AdGroup]:
        if self.found is None:
            return []
        return [group for group in self.found.groups if nested or not group.indirect]


@dataclass(frozen=True)
class UserResult:
    """Was die Seite „Benutzer“ zeigt und der Export schreibt."""

    left: Side
    right: Side
    nested: bool
    show: str
    rows: list[Row]
    totals: dict[str, int]

    @property
    def both(self) -> bool:
        return self.left.found is not None and self.right.found is not None

    @property
    def single(self) -> list[AdGroup]:
        return self.left.groups(self.nested) if self.left.found and not self.both else []

    @property
    def answered(self) -> list[Side]:
        return [side for side in (self.left, self.right) if side.found is not None]


@dataclass(frozen=True)
class GroupResult:
    """Was die Seite „Gruppen“ zeigt und der Export schreibt."""

    left: GroupSide
    right: GroupSide
    nested: bool
    show: str
    rows: list[MemberRow]
    totals: dict[str, int]

    @property
    def both(self) -> bool:
        return self.left.group is not None and self.right.group is not None

    @property
    def single(self) -> list[AdUser]:
        return self.left.members(self.nested) if self.left.group and not self.both else []

    @property
    def answered(self) -> list[GroupSide]:
        return [side for side in (self.left, self.right) if side.group is not None]
