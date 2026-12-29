"""Zwei Server vergleichen, z. B. Test gegen Produktion: nur aus dem, was sie gemeldet haben.

Verglichen wird je Bereich (Eckdaten, Anwendungen, Dienste, Patches, Laufzeiten). Hat ein Server
einen Bereich nicht gemeldet, gibt es dort keinen Vergleich (:attr:`Area.problem`): Was nicht
gelesen wurde, ist kein Unterschied. Dasselbe gilt für eine einzelne leere Angabe
(:data:`UNKNOWN`).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

from .models import Service, Software, SystemRecord
from .patchsearch import (
    SOURCE_HOTFIX,
    SOURCE_SCCM,
    STATUS_INSTALLED,
    STATUS_TITLES,
    Patch,
    server_status,
)
from .runtimes import Runtime
from .software_names import without_version

DIFFERENT = "different"
ONLY_LEFT = "left"
ONLY_RIGHT = "right"
UNKNOWN = "unknown"
SAME = "same"
KINDS = (DIFFERENT, ONLY_LEFT, ONLY_RIGHT, UNKNOWN, SAME)
"""Reihenfolge der Zeilen in einem Bereich."""

NOT_REPORTED = "nicht gemeldet"

FACTS = "eckdaten"
SOFTWARE = "anwendungen"
SERVICES = "dienste"
PATCHES = "patches"
RUNTIMES = "laufzeiten"
AREA_TITLES = {
    FACTS: "Eckdaten",
    SOFTWARE: "Anwendungen",
    SERVICES: "Dienste",
    PATCHES: "Patches",
    RUNTIMES: "Laufzeiten",
}

START_TITLES = {
    "Automatic": "automatisch",
    "Manual": "manuell",
    "Disabled": "deaktiviert",
}
_PATCH_SOURCES = {
    SOURCE_SCCM: "die Bewertung des SCCM-Clients",
    SOURCE_HOTFIX: "die Liste von Windows",
}


@dataclass(frozen=True)
class Side:
    """Einer der beiden Server mit allem, was verglichen wird."""

    system: SystemRecord
    software: Sequence[Software] = ()
    services: Sequence[Service] = ()
    patches: Sequence[Patch] = ()
    runtimes: Sequence[Runtime] = ()
    runtimes_read: bool = False

    @property
    def patch_sources(self) -> tuple[str, ...]:
        reported = (
            (SOURCE_SCCM, self.system.patches_reported),
            (SOURCE_HOTFIX, self.system.hotfixes_reported),
        )
        return tuple(source for source, there in reported if there)


@dataclass(frozen=True)
class Row:
    name: str
    left: str
    right: str
    kind: str
    detail: str = ""
    """Zweite Zeile unter dem Namen, z. B. der interne Name eines Dienstes."""


@dataclass(frozen=True)
class Area:
    key: str
    rows: tuple[Row, ...] = ()
    problem: str = ""
    """Warum es keinen Vergleich gibt; leer = verglichen."""
    left_state: str = ""
    right_state: str = ""
    """Ohne Vergleich: was jeder Server gemeldet hat, z. B. „nicht gemeldet“."""
    note: str = ""
    hidden: int = 0
    """Unterschiede an Windows-eigenen Diensten, die ``rows`` nicht enthält."""

    @property
    def title(self) -> str:
        return AREA_TITLES[self.key]

    def count(self, kind: str) -> int:
        return sum(1 for row in self.rows if row.kind == kind)

    @property
    def differences(self) -> int:
        return sum(self.count(kind) for kind in (DIFFERENT, ONLY_LEFT, ONLY_RIGHT))

    def shown(self, same: bool) -> list[Row]:
        return [row for row in self.rows if same or row.kind != SAME]


def _sorted(rows: Iterable[Row]) -> tuple[Row, ...]:
    return tuple(
        sorted(rows, key=lambda row: (KINDS.index(row.kind), row.name.casefold(), row.detail))
    )


def _unreported(key: str, left: tuple[bool, int], right: tuple[bool, int]) -> Area | None:
    """Der Bereich ohne Vergleich, wenn ihn mindestens ein Server nicht gemeldet hat."""
    if left[0] and right[0]:
        return None

    def state(side: tuple[bool, int]) -> str:
        return f"gemeldet ({side[1]})" if side[0] else NOT_REPORTED

    return Area(
        key,
        problem="Kein Vergleich: Der Bereich ist nicht von beiden Servern gemeldet.",
        left_state=state(left),
        right_state=state(right),
    )


def _facts_of(system: SystemRecord) -> dict[str, str]:
    hardware = system.hardware
    return {
        "Betriebssystem": system.os_name,
        "Version": system.os_version,
        "Ausgabe": system.os_display_version,
        "Build": system.build_label,
        "Letztes Update": system.last_update,
        "Neustart ausstehend": (
            "" if system.reboot_pending is None else "ja" if system.reboot_pending else "nein"
        ),
        "Prozessor": hardware.cpu_name,
        "Kerne": str(hardware.cpu_cores or ""),
        "Logische Prozessoren": str(hardware.cpu_logical or ""),
        "Arbeitsspeicher": f"{system.memory_gb} GB" if system.memory_gb else "",
        "Laufwerke": ", ".join(
            f"{disk.name} {disk.size_bytes / 1024**3:.0f} GB" for disk in system.disks
        ),
    }


def facts(left: Side, right: Side) -> Area:
    ours, theirs = _facts_of(left.system), _facts_of(right.system)
    missing = _unreported(
        FACTS,
        (left.system.has_report, sum(1 for value in ours.values() if value)),
        (right.system.has_report, sum(1 for value in theirs.values() if value)),
    )
    if missing:
        return missing
    rows = []
    for name, one in ours.items():
        two = theirs[name]
        if not one and not two:
            continue  # auf keiner Seite bekannt: nichts zu vergleichen
        kind = UNKNOWN if not (one and two) else SAME if one == two else DIFFERENT
        rows.append(Row(name, one or NOT_REPORTED, two or NOT_REPORTED, kind))
    # Eckdaten behalten ihre Reihenfolge: Sie ist geläufiger als eine nach Art.
    return Area(FACTS, tuple(rows))


def _numeric(text: str) -> tuple[tuple[int, int, str], ...]:
    """Versionen wie Zahlen ordnen: 8.10 steht hinter 8.9."""
    parts = text.replace("-", ".").split(".")
    return tuple((0, int(p), "") if p.isascii() and p.isdigit() else (1, 0, p) for p in parts)


def _software_groups(items: Iterable[Software]) -> dict[str, list[Software]]:
    groups: dict[str, list[Software]] = {}
    for item in items:
        groups.setdefault(without_version(item.name).casefold(), []).append(item)
    return groups


def _versions(items: Iterable[Software]) -> list[str]:
    return sorted({item.version for item in items}, key=_numeric)


def software(left: Side, right: Side) -> Area:
    """Je Anwendung die Versionen beider Seiten. Eine Version im Namen zählt nicht zum Namen;
    mehrere Versionen nebeneinander stehen in einer Zeile."""
    missing = _unreported(
        SOFTWARE,
        (bool(left.software), len(left.software)),
        (bool(right.software), len(right.software)),
    )
    if missing:
        return missing
    ours, theirs = _software_groups(left.software), _software_groups(right.software)
    rows = []
    for key in ours.keys() | theirs.keys():
        one, two = ours.get(key, []), theirs.get(key, [])
        names = {item.name.casefold(): item.name for item in (*two, *one)}
        name = next(iter(names.values()))
        if len(names) > 1:
            name = without_version(name)
        old, new = _versions(one), _versions(two)
        if not one or not two:
            kind = ONLY_LEFT if one else ONLY_RIGHT
        elif old == new:
            kind = SAME
        else:
            # Meldet eine Seite gar keine Version, ist das kein Unterschied.
            kind = DIFFERENT if any(old) and any(new) else UNKNOWN

        def text(found: list[Software], versions: list[str]) -> str:
            if not found:
                return "nicht installiert"
            return ", ".join(version or "ohne Version" for version in versions)

        rows.append(Row(name, text(one, old), text(two, new), kind))
    return Area(SOFTWARE, _sorted(rows))


def _service_text(service: Service | None, other: Service | None) -> str:
    if service is None:
        return "nicht vorhanden"
    start = START_TITLES.get(service.start_type, service.start_type) or NOT_REPORTED
    text = f"Start: {start}{' (Auslöser)' if service.trigger_start else ''}"
    if service.account:
        return f"{text}, Konto: {service.account}"
    # Linux meldet nie ein Konto: Nur wenn die andere Seite eines nennt, fehlt hier etwas.
    return f"{text}, Konto: {NOT_REPORTED}" if other and other.account else text


def _service_kind(one: Service | None, two: Service | None) -> str:
    if one is None:
        return ONLY_RIGHT
    if two is None:
        return ONLY_LEFT
    pairs = (
        (one.start_type, two.start_type),
        (one.account.casefold(), two.account.casefold()),
    )
    if any(a and b and a != b for a, b in pairs) or one.trigger_start != two.trigger_start:
        return DIFFERENT
    return UNKNOWN if any(bool(a) != bool(b) for a, b in pairs) else SAME


def services(left: Side, right: Side, *, windows: bool) -> Area:
    """Starttyp und Konto je Dienst. Der Laufstatus zählt nicht: Er ist eine Momentaufnahme."""
    missing = _unreported(
        SERVICES,
        (bool(left.services), len(left.services)),
        (bool(right.services), len(right.services)),
    )
    if missing:
        return missing
    ours = {item.name.casefold(): item for item in left.services}
    theirs = {item.name.casefold(): item for item in right.services}
    rows, hidden = [], 0
    for key in ours.keys() | theirs.keys():
        one, two = ours.get(key), theirs.get(key)
        there = [item for item in (one, two) if item is not None]
        kind = _service_kind(one, two)
        if not windows and all(item.is_windows for item in there):
            hidden += kind in (DIFFERENT, ONLY_LEFT, ONLY_RIGHT)
            continue
        shown = there[0]
        name = shown.display_name or shown.name
        rows.append(
            Row(
                name,
                _service_text(one, two),
                _service_text(two, one),
                kind,
                detail=shown.name if shown.name != name else "",
            )
        )
    return Area(SERVICES, _sorted(rows), hidden=hidden)


def _patch_groups(patches: Iterable[Patch], sources: Sequence[str]) -> dict[str, list[Patch]]:
    groups: dict[str, list[Patch]] = {}
    for patch in patches:
        if patch.source in sources:
            groups.setdefault((patch.article or patch.title).casefold(), []).append(patch)
    return groups


def patches(left: Side, right: Side) -> Area:
    """Installierte Patches, nur aus Quellen, die beide Server gemeldet haben: Der SCCM-Client
    nennt viel mehr als die Liste von Windows, über Kreuz verglichen fehlte fast alles."""

    def installed(side: Side) -> int:
        found = _patch_groups([p for p in side.patches if p.installed], side.patch_sources)
        return len(found)

    missing = _unreported(
        PATCHES,
        (bool(left.patch_sources), installed(left)),
        (bool(right.patch_sources), installed(right)),
    )
    if missing:
        if "linux" in (left.system.os_family, right.system.os_family):
            note = "Linux-Server melden keine Patches; ihre Pakete stehen unter „Anwendungen“."
            return Area(PATCHES, (), missing.problem, missing.left_state, missing.right_state, note)
        return missing
    common = [source for source in left.patch_sources if source in right.patch_sources]
    if not common:
        return Area(
            PATCHES,
            problem="Kein Vergleich: Die Server melden ihre Patches aus verschiedenen Quellen.",
            left_state=f"gemeldet: {_PATCH_SOURCES[left.patch_sources[0]]}",
            right_state=f"gemeldet: {_PATCH_SOURCES[right.patch_sources[0]]}",
        )
    ours, theirs = _patch_groups(left.patches, common), _patch_groups(right.patches, common)
    rows = []
    for key in ours.keys() | theirs.keys():
        states = []
        for groups in (ours, theirs):
            found = groups.get(key, [])
            status, patch = server_status(found, sccm_reported=True, hotfix_reported=True)
            day = next((p.installed_on for p in found if p.installed_on), "")
            text = STATUS_TITLES[status]
            if patch is not None and status == STATUS_INSTALLED and day:
                text = f"{text} am {day}"
            states.append((status == STATUS_INSTALLED, text))
        (one, left_text), (two, right_text) = states
        if not one and not two:
            continue
        everything = [*ours.get(key, []), *theirs.get(key, [])]
        title = max((p.title for p in everything), key=len)
        kb = everything[0].kb
        rows.append(
            Row(
                kb or title,
                left_text,
                right_text,
                SAME if one and two else ONLY_LEFT if one else ONLY_RIGHT,
                detail=title if kb else "",
            )
        )
    return Area(
        PATCHES,
        _sorted(rows),
        note=f"Verglichen: {' und '.join(_PATCH_SOURCES[source] for source in common)}.",
    )


def runtimes(left: Side, right: Side) -> Area:
    """Je Laufzeit und Zweig die Versionen; der Hersteller zählt, wenn ihn beide nennen."""
    missing = _unreported(
        RUNTIMES,
        (left.runtimes_read, len(left.runtimes)),
        (right.runtimes_read, len(right.runtimes)),
    )
    if missing:
        return missing
    sides: list[Mapping[tuple[str, str], list[Runtime]]] = []
    for side in (left, right):
        groups: dict[tuple[str, str], list[Runtime]] = {}
        for item in side.runtimes:
            groups.setdefault((item.product, item.cycle), []).append(item)
        sides.append(groups)
    ours, theirs = sides
    rows = []
    for key in ours.keys() | theirs.keys():
        one, two = ours.get(key, []), theirs.get(key, [])
        named = all(item.vendor for item in (*one, *two))

        def builds(items: list[Runtime], vendors: bool = named) -> set[tuple[str, str]]:
            return {(r.version, r.vendor.casefold() if vendors else "") for r in items}

        def text(items: list[Runtime]) -> str:
            found = {
                f"{r.version or 'ohne Version'}{f' ({r.vendor})' if r.vendor else ''}"
                for r in items
            }
            return ", ".join(sorted(found, key=_numeric)) or "nicht gefunden"

        if not one or not two:
            kind = ONLY_LEFT if one else ONLY_RIGHT
        else:
            kind = SAME if builds(one) == builds(two) else DIFFERENT
        rows.append(Row((one or two)[0].title, text(one), text(two), kind))
    return Area(RUNTIMES, _sorted(rows))


def compare(left: Side, right: Side, *, windows_services: bool = False) -> list[Area]:
    """Alle Bereiche in der Reihenfolge der Reiter."""
    return [
        facts(left, right),
        software(left, right),
        services(left, right, windows=windows_services),
        patches(left, right),
        runtimes(left, right),
    ]
