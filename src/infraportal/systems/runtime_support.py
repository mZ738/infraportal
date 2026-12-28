"""Support-Ende der Laufzeiten (seit 3.72.0): fest im Code, gepflegt mit jedem Release.

Welches Ende gilt, bestimmt die Herkunft: Ein
Paket der Distribution folgt der Distribution, alles andere dem Hersteller. Was die Tabelle
nicht kennt, ist „unbekannt“ und nie „ohne Support“. Ein Test hält fest, dass jede Tabelle
einen Zweig kennt, der noch länger als 90 Tage läuft.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Protocol

from .runtimes import (
    ORIGIN_DISTRO,
    ORIGIN_UNKNOWN,
    PACKAGE_SOURCES,
    PRODUCT_DOTNET,
    PRODUCT_DOTNET_FRAMEWORK,
    PRODUCT_JAVA,
    PRODUCT_PHP,
    Runtime,
)

SOURCE = (
    "php.net (Supported Versions), Microsoft (.NET Support Policy, .NET Framework Lifecycle FAQ,"
    " Microsoft Build of OpenJDK), adoptium.net (Temurin), Red Hat (Application Streams Life"
    " Cycle), endoflife.date (Oracle JDK und ältere Zweige); Stand 2026-12-19"
)

# Dieselben Werte wie in checks.py; von dort kann dieses Modul nicht importieren (Zyklus).
SUPPORT_ENDED = "ended"
SUPPORT_ENDING = "ending"
SUPPORT_OK = "ok"
SUPPORT_UNKNOWN = "unknown"
SUPPORT_TITLES = {
    SUPPORT_ENDED: "ohne Support",
    SUPPORT_ENDING: "Support endet bald",
    SUPPORT_OK: "im Support",
    SUPPORT_UNKNOWN: "unbekannt",
}

BASIS_UPSTREAM = "upstream"
BASIS_DISTRO = "distro"
BASIS_APPSTREAM = "appstream"
BASIS_OS = "os"
BASIS_TITLES = {
    BASIS_UPSTREAM: "Hersteller",
    BASIS_DISTRO: "Distribution",
    BASIS_APPSTREAM: "Application Stream der Distribution",
    BASIS_OS: "Betriebssystem",
}


@dataclass(frozen=True)
class Cycle:
    ends: date
    """Letzter Tag mit Sicherheitsupdates."""
    extended: date | None = None
    """Kostenpflichtige Verlängerung (Oracle Extended Support): nur ein Hinweis."""


def _table(*entries: tuple[str, date]) -> dict[str, Cycle]:
    return {cycle: Cycle(ends) for cycle, ends in entries}


# php.net „Supported Versions“ (Ende der Sicherheitsupdates); Zweige vor 8.1 nach endoflife.date.
_PHP = _table(
    ("5.6", date(2018, 12, 31)),
    ("7.0", date(2019, 1, 10)),
    ("7.1", date(2019, 12, 1)),
    ("7.2", date(2020, 11, 30)),
    ("7.3", date(2021, 12, 6)),
    ("7.4", date(2022, 11, 28)),
    ("8.0", date(2023, 11, 26)),
    ("8.1", date(2025, 12, 31)),
    ("8.2", date(2026, 12, 31)),
    ("8.3", date(2027, 12, 31)),
    ("8.4", date(2028, 12, 31)),
    ("8.5", date(2029, 12, 31)),
    ("8.6", date(2030, 12, 31)),
)

# Microsoft „.NET and .NET Core Support Policy“; Zweige vor 6.0 nach endoflife.date.
_DOTNET = _table(
    ("1.0", date(2019, 6, 27)),
    ("1.1", date(2019, 6, 27)),
    ("2.0", date(2018, 10, 1)),
    ("2.1", date(2021, 8, 21)),
    ("2.2", date(2019, 12, 23)),
    ("3.0", date(2020, 3, 3)),
    ("3.1", date(2022, 12, 13)),
    ("5.0", date(2022, 5, 10)),
    ("6.0", date(2024, 11, 12)),
    ("7.0", date(2024, 5, 14)),
    ("8.0", date(2026, 11, 10)),
    ("9.0", date(2026, 11, 10)),
    ("10.0", date(2028, 11, 14)),
    ("11.0", date(2028, 11, 14)),
)

# adoptium.net „Support“: Termine der LTS-Zweige sind dort „mindestens bis“; übrige Zweige nach
# endoflife.date.
_TEMURIN = _table(
    ("8", date(2032, 12, 31)),
    ("11", date(2032, 1, 31)),
    ("16", date(2021, 9, 30)),
    ("17", date(2029, 1, 31)),
    ("18", date(2022, 9, 30)),
    ("19", date(2023, 3, 31)),
    ("20", date(2023, 9, 19)),
    ("21", date(2031, 9, 30)),
    ("22", date(2024, 9, 17)),
    ("23", date(2025, 3, 18)),
    ("24", date(2025, 9, 22)),
    ("25", date(2033, 9, 30)),
    ("26", date(2026, 9, 22)),
    ("27", date(2027, 3, 9)),
)

# Oracle JDK: Ende des Premier Support, dazu der kostenpflichtige Extended Support als Hinweis.
# Nur aus endoflife.date gelesen; die Seite von Oracle ließ sich am 2026-12-19 nicht abrufen.
_ORACLE = {
    "8": Cycle(date(2022, 3, 31), date(2030, 12, 31)),
    "11": Cycle(date(2023, 9, 30), date(2032, 1, 31)),
    "17": Cycle(date(2026, 9, 30), date(2029, 9, 30)),
    "21": Cycle(date(2028, 9, 30), date(2031, 9, 30)),
    "25": Cycle(date(2030, 9, 30), date(2033, 9, 30)),
    "26": Cycle(date(2026, 9, 18)),
    "27": Cycle(date(2027, 3, 31)),
}

# Microsoft Build of OpenJDK („Support roadmap“): Microsoft nennt den Monat als frühestes Ende;
# hier steht der letzte Tag des Monats.
_MICROSOFT_JDK = _table(
    ("11", date(2027, 9, 30)),
    ("17", date(2027, 9, 30)),
    ("21", date(2028, 9, 30)),
    ("25", date(2030, 9, 30)),
)

# Woran der Hersteller einer Java-Laufzeit zu erkennen ist (Feld IMPLEMENTOR der Datei release
# bzw. der Firmenname der Versionsressource). Die Schreibweisen sind nicht an echten
# Installationen gemessen: Was nicht passt, bleibt „unbekannt“.
_JAVA_VENDORS = (
    ("adoptium", "temurin"),
    ("temurin", "temurin"),
    ("oracle", "oracle"),
    ("microsoft", "microsoft"),
)
_JAVA_TABLES = {"temurin": _TEMURIN, "oracle": _ORACLE, "microsoft": _MICROSOFT_JDK}
_JAVA_NAMES = {
    "temurin": "Eclipse Temurin",
    "oracle": "Oracle JDK",
    "microsoft": "Microsoft Build of OpenJDK",
}

# .NET Framework (Microsoft Lifecycle FAQ): 4.5.2, 4.6 und 4.6.1 endeten am 26.04.2022, 4, 4.5
# und 4.5.1 am 12.01.2016. Ab 4.6.2 ist es Bestandteil von Windows und folgt dessen Ende.
FRAMEWORK_ENDED = {
    "4.5": date(2016, 1, 12),
    "4.5.1": date(2016, 1, 12),
    "4.5.2": date(2022, 4, 26),
    "4.6": date(2022, 4, 26),
    "4.6.1": date(2022, 4, 26),
}
FRAMEWORK_WITH_WINDOWS = ("4.6.2", "4.7", "4.7.1", "4.7.2", "4.8", "4.8.1")

# Red Hat „Application Streams Life Cycle“ (abgerufen 2026-12-19): je Hauptversion und Zweig der
# Monat des Endes, hier der letzte Tag des Monats. None steht für „Full Life“: bis zum Ende der
# Distribution. Rocky Linux und AlmaLinux bauen RHEL nach; dass sie dieselben Termine halten,
# ist eine Annahme.
_FULL_LIFE = None
_APPSTREAMS: dict[str, dict[tuple[str, str], date | None]] = {
    "8": {
        (PRODUCT_PHP, "7.2"): date(2021, 5, 31),
        (PRODUCT_PHP, "7.3"): date(2021, 11, 30),
        (PRODUCT_PHP, "7.4"): _FULL_LIFE,
        (PRODUCT_PHP, "8.0"): date(2024, 11, 30),
        (PRODUCT_PHP, "8.2"): date(2029, 5, 31),
        (PRODUCT_JAVA, "8"): date(2026, 11, 30),
        (PRODUCT_JAVA, "11"): date(2024, 10, 31),
        (PRODUCT_JAVA, "17"): date(2027, 12, 31),
        (PRODUCT_JAVA, "21"): date(2029, 12, 31),
        (PRODUCT_DOTNET, "2.1"): date(2021, 8, 31),
        (PRODUCT_DOTNET, "3.0"): date(2020, 3, 31),
        (PRODUCT_DOTNET, "3.1"): date(2022, 12, 31),
        (PRODUCT_DOTNET, "5.0"): date(2022, 5, 31),
        (PRODUCT_DOTNET, "6.0"): date(2024, 11, 30),
        (PRODUCT_DOTNET, "7.0"): date(2024, 5, 31),
        (PRODUCT_DOTNET, "8.0"): date(2026, 11, 30),
        (PRODUCT_DOTNET, "9.0"): date(2026, 11, 30),
        (PRODUCT_DOTNET, "10.0"): date(2028, 11, 30),
        (PRODUCT_DOTNET, "11.0"): date(2028, 11, 30),
    },
    "9": {
        (PRODUCT_PHP, "8.0"): _FULL_LIFE,
        (PRODUCT_PHP, "8.1"): date(2025, 5, 31),
        (PRODUCT_PHP, "8.2"): date(2029, 5, 31),
        (PRODUCT_PHP, "8.3"): date(2029, 5, 31),
        (PRODUCT_PHP, "8.4"): date(2029, 5, 31),
        (PRODUCT_JAVA, "8"): date(2026, 11, 30),
        (PRODUCT_JAVA, "11"): date(2024, 10, 31),
        (PRODUCT_JAVA, "17"): date(2027, 12, 31),
        (PRODUCT_JAVA, "21"): date(2029, 12, 31),
        (PRODUCT_JAVA, "25"): date(2030, 12, 31),
        (PRODUCT_DOTNET, "6.0"): date(2024, 11, 30),
        (PRODUCT_DOTNET, "7.0"): date(2024, 5, 31),
        (PRODUCT_DOTNET, "8.0"): date(2026, 11, 30),
        (PRODUCT_DOTNET, "9.0"): date(2026, 11, 30),
        (PRODUCT_DOTNET, "10.0"): date(2028, 11, 30),
        (PRODUCT_DOTNET, "11.0"): date(2028, 11, 30),
    },
    "10": {
        (PRODUCT_PHP, "8.3"): _FULL_LIFE,
        (PRODUCT_PHP, "8.4"): date(2029, 5, 31),
        (PRODUCT_JAVA, "21"): date(2029, 12, 31),
        (PRODUCT_JAVA, "25"): date(2030, 12, 31),
        (PRODUCT_DOTNET, "8.0"): date(2026, 11, 30),
        (PRODUCT_DOTNET, "9.0"): date(2026, 11, 30),
        (PRODUCT_DOTNET, "10.0"): date(2028, 11, 30),
        (PRODUCT_DOTNET, "11.0"): date(2028, 11, 30),
    },
}
_RED_HAT_FAMILY = ("red hat enterprise linux", "rocky linux", "almalinux")


class OsSupport(Protocol):
    """Das Support-Ende des Betriebssystems (``checks.SupportEnd``)."""

    @property
    def product(self) -> str: ...

    @property
    def ends(self) -> date: ...


@dataclass(frozen=True)
class Support:
    """Was für eine Laufzeit auf einem Server gilt."""

    state: str = SUPPORT_UNKNOWN
    ends: date | None = None
    basis: str = ""
    note: str = ""
    """Woher der Termin kommt bzw. warum es keinen gibt, für die Anzeige."""
    extended_until: date | None = None

    @property
    def flagged(self) -> bool:
        return self.state in (SUPPORT_ENDED, SUPPORT_ENDING)

    @property
    def state_title(self) -> str:
        return SUPPORT_TITLES[self.state]

    @property
    def basis_title(self) -> str:
        return BASIS_TITLES.get(self.basis, "")


def upstream_tables() -> dict[str, dict[str, Cycle]]:
    """Die Tabellen der Hersteller, für den Test der Pflege und die Dokumentation."""
    return {
        "php": dict(_PHP),
        "dotnet": dict(_DOTNET),
        "java/temurin": dict(_TEMURIN),
        "java/oracle": dict(_ORACLE),
        "java/microsoft": dict(_MICROSOFT_JDK),
    }


def java_vendor(vendor: str) -> str:
    """``temurin``, ``oracle``, ``microsoft`` oder leer für einen unbekannten Hersteller."""
    folded = vendor.casefold()
    for needle, key in _JAVA_VENDORS:
        if needle in folded:
            return key
    return ""


def _state(ends: date, today: date, warn_days: int) -> str:
    if today > ends:
        return SUPPORT_ENDED
    if (ends - today).days <= warn_days:
        return SUPPORT_ENDING
    return SUPPORT_OK


def _dated(
    ends: date, today: date, warn_days: int, basis: str, note: str, extended: date | None = None
) -> Support:
    return Support(_state(ends, today, warn_days), ends, basis, note, extended)


def _unknown(note: str) -> Support:
    return Support(note=note)


def _upstream(runtime: Runtime, today: date, warn_days: int) -> Support:
    if runtime.product == PRODUCT_PHP:
        table, name = _PHP, "php.net"
    elif runtime.product == PRODUCT_DOTNET:
        table, name = _DOTNET, "Microsoft"
    else:
        key = java_vendor(runtime.vendor)
        if not key:
            return _unknown("Hersteller nicht bekannt")
        table, name = _JAVA_TABLES[key], _JAVA_NAMES[key]
    entry = table.get(runtime.cycle)
    if entry is None:
        return _unknown(f"Zweig bei {name} nicht in der Tabelle")
    return _dated(entry.ends, today, warn_days, BASIS_UPSTREAM, name, entry.extended)


def _distribution(
    runtime: Runtime,
    today: date,
    warn_days: int,
    os_name: str,
    os_version: str,
    os_support: OsSupport | None,
) -> Support:
    system = " ".join(os_name.casefold().split())
    if system.startswith(_RED_HAT_FAMILY):
        streams = _APPSTREAMS.get(os_version.strip().split(".")[0])
        key = (runtime.product, runtime.cycle)
        if streams is None or key not in streams:
            return _unknown("Application Stream nicht in der Tabelle")
        ends = streams[key]
        if ends is not None:
            # Die Anzeige setzt „Application Stream der Distribution:“ davor.
            product = os_support.product if os_support is not None else os_name.strip()
            return _dated(ends, today, warn_days, BASIS_APPSTREAM, product)
    if os_support is None:
        return _unknown("Support-Ende der Distribution nicht bekannt")
    return _dated(os_support.ends, today, warn_days, BASIS_DISTRO, os_support.product)


def support_of(
    runtime: Runtime,
    today: date,
    warn_days: int,
    *,
    os_name: str = "",
    os_version: str = "",
    os_support: OsSupport | None = None,
) -> Support:
    """Das Support-Ende, das für diese Laufzeit auf diesem Server gilt."""
    if not runtime.cycle:
        return _unknown("Zweig nicht erkennbar")
    if runtime.product == PRODUCT_DOTNET_FRAMEWORK:
        if runtime.cycle in FRAMEWORK_ENDED:
            return _dated(
                FRAMEWORK_ENDED[runtime.cycle], today, warn_days, BASIS_UPSTREAM, "Microsoft"
            )
        if runtime.cycle in FRAMEWORK_WITH_WINDOWS and os_support is not None:
            return _dated(os_support.ends, today, warn_days, BASIS_OS, os_support.product)
        return _unknown("folgt dem Betriebssystem, dessen Support-Ende nicht bekannt ist")
    if runtime.product not in (PRODUCT_PHP, PRODUCT_JAVA, PRODUCT_DOTNET):
        return _unknown("Produkt nicht bekannt")
    if runtime.origin == ORIGIN_DISTRO:
        return _distribution(runtime, today, warn_days, os_name, os_version, os_support)
    if runtime.origin == ORIGIN_UNKNOWN and runtime.source in PACKAGE_SOURCES:
        # Ein Paket, dessen Herkunft offen ist: Ob die Distribution oder der Hersteller gilt,
        # lässt sich nicht sagen.
        return _unknown("Herkunft des Pakets nicht bekannt")
    return _upstream(runtime, today, warn_days)


__all__ = [
    "BASIS_APPSTREAM",
    "BASIS_DISTRO",
    "BASIS_OS",
    "BASIS_TITLES",
    "BASIS_UPSTREAM",
    "FRAMEWORK_ENDED",
    "FRAMEWORK_WITH_WINDOWS",
    "SOURCE",
    "SUPPORT_ENDED",
    "SUPPORT_ENDING",
    "SUPPORT_OK",
    "SUPPORT_TITLES",
    "SUPPORT_UNKNOWN",
    "Cycle",
    "OsSupport",
    "Support",
    "java_vendor",
    "support_of",
    "upstream_tables",
]
