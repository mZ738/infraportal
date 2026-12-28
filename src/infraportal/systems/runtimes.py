"""Laufzeiten im Inventar (seit 3.72.0): PHP, Java, .NET und .NET Framework je Server.

Die Abfrage meldet, was sie gelesen hat (Feld ``runtimes``, docs/systeme.md). Dieses Modul
ordnet den Zweig zu, fasst unter Linux die PHP-Pakete zu einer Laufzeit je Zweig zusammen und
bestimmt die Herkunft. Das Support-Ende steht in ``runtime_support.py``.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import datetime
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .models import Report, Software

PRODUCT_PHP = "php"
PRODUCT_JAVA = "java"
PRODUCT_DOTNET = "dotnet"
PRODUCT_DOTNET_FRAMEWORK = "dotnet-framework"
PRODUCT_TITLES = {
    PRODUCT_DOTNET: ".NET",
    PRODUCT_DOTNET_FRAMEWORK: ".NET Framework",
    PRODUCT_JAVA: "Java",
    PRODUCT_PHP: "PHP",
}
"""Produkte in der Reihenfolge der Listen (nach Kennung sortiert)."""

ORIGIN_DISTRO = "distro"
ORIGIN_REPO = "repo"
ORIGIN_MSI = "msi"
ORIGIN_ZIP = "zip"
ORIGIN_OS = "os"
ORIGIN_UNKNOWN = "unknown"
ORIGIN_TITLES = {
    ORIGIN_DISTRO: "Paket der Distribution",
    ORIGIN_REPO: "Paket aus einem fremden Repository",
    ORIGIN_MSI: "Installer",
    ORIGIN_ZIP: "ZIP oder Kopie",
    ORIGIN_OS: "Bestandteil des Betriebssystems",
    ORIGIN_UNKNOWN: "unbekannt",
}

SOURCE_DPKG = "dpkg"
SOURCE_RPM = "rpm"
SOURCE_CONFIG = "config"
SOURCE_TITLES = {
    SOURCE_DPKG: "Pakete (dpkg)",
    SOURCE_RPM: "Pakete (rpm)",
    "registry": "Registry",
    "iis-fastcgi": "IIS-Konfiguration (FastCGI)",
    "fileversion": "Versionsangabe der Datei",
    "release-file": "Datei release",
    "dotnet-folder": "Ordner unter dotnet/shared",
    "service": "Pfad eines Dienstes",
    "process": "laufender Prozess",
    SOURCE_CONFIG: "Konfiguration",
}
PACKAGE_SOURCES = (SOURCE_DPKG, SOURCE_RPM)
"""Was das Portal selbst aus den Paketen ableitet, auch ohne den Teil ``runtimes``."""

USE_TITLES = {
    "iis": "IIS",
    "fpm": "PHP-FPM",
    "mod_php": "Apache-Modul",
    "service": "Dienst",
    "process": "laufender Prozess",
}
"""Wodurch eine Laufzeit genutzt wird, in der Reihenfolge der Anzeige."""

MAX_RUNTIMES = 500
MAX_CONTAINERS = 10
CONTAINER_TITLES = {"docker": "Docker", "podman": "Podman"}

_NUMBERS = re.compile(r"\d+")
_LEADING = re.compile(r"^\s*v?(\d+(?:[._]\d+)*)")


@dataclass(frozen=True)
class Runtime:
    """Eine Laufzeit auf einem Server."""

    product: str
    version: str
    cycle: str
    """Zweig: 8.2 (PHP), 17 (Java), 8.0 (.NET), 4.8 (.NET Framework); leer = nicht erkennbar."""
    vendor: str = ""
    """Hersteller bzw. Build, z. B. Eclipse Adoptium oder bei PHP „The PHP Group, NTS“."""
    path: str = ""
    origin: str = ORIGIN_UNKNOWN
    source: str = ""
    in_use: tuple[str, ...] = ()
    used_by: str = ""
    """Wer sie nutzt, z. B. die IIS-Sites oder der Dienst."""
    first_seen: datetime | None = None
    last_seen: datetime | None = None

    @property
    def title(self) -> str:
        name = PRODUCT_TITLES.get(self.product, self.product)
        return f"{name} {self.cycle}" if self.cycle else name

    @property
    def origin_title(self) -> str:
        return ORIGIN_TITLES.get(self.origin, ORIGIN_TITLES[ORIGIN_UNKNOWN])

    @property
    def source_title(self) -> str:
        return SOURCE_TITLES.get(self.source, self.source)

    @property
    def use_title(self) -> str:
        return ", ".join(USE_TITLES[key] for key in self.in_use if key in USE_TITLES)

    @property
    def numbers(self) -> tuple[int, ...]:
        """Die Version als Zahlen, zum Sortieren und für „kleiner als“."""
        return numbers(self.version) or numbers(self.cycle)


@dataclass(frozen=True)
class Scan:
    """Wann die Laufzeiten eines Servers zuletzt gelesen wurden (ohne Eintrag: nie)."""

    scanned_at: datetime
    containers: tuple[str, ...] = ()
    """Docker oder Podman ist vorhanden; ihren Inhalt liest das Portal nicht."""

    @property
    def container_title(self) -> str:
        return ", ".join(CONTAINER_TITLES.get(name, name) for name in self.containers)


def numbers(version: str) -> tuple[int, ...]:
    """„8.2.37-1+deb…“ → (8, 2, 37); „1.8.0_432“ → (8, 0, 432); ohne führende Zahl ()."""
    match = _LEADING.match(version or "")
    if match is None:
        return ()
    parts = tuple(int(part) for part in _NUMBERS.findall(match.group(1)))[:6]
    # Java bis 8 schreibt 1.8.0_432: Die 1 vorn ist kein Zweig.
    if len(parts) > 1 and parts[0] == 1 and parts[1] <= 8 and "_" in match.group(1):
        return parts[1:]
    return parts


def cycle_of(product: str, version: str) -> str:
    """Zweig aus der Version; leer, wenn sie nicht mit einer Zahl beginnt."""
    text = (version or "").strip()
    # Paketversionen tragen eine Epoche („1:8.2.25-1“); sie gehört nicht zur Version.
    if re.match(r"^\d+:", text):
        text = text.split(":", 1)[1]
    parts = numbers(text)
    if not parts:
        return ""
    first = parts[0]
    second = parts[1] if len(parts) > 1 else None
    if product == PRODUCT_JAVA:
        return str(second) if first == 1 and second is not None else str(first)
    if second is None:
        return f"{first}.0" if product == PRODUCT_DOTNET else str(first)
    return f"{first}.{second}"


# Tabelle „Minimum version“ aus „Determine which .NET Framework versions are installed“
# (learn.microsoft.com, abgerufen 2026-12-19), größte Zahl zuerst.
_FRAMEWORK_RELEASES = (
    (533320, "4.8.1"),
    (528040, "4.8"),
    (461808, "4.7.2"),
    (461308, "4.7.1"),
    (460798, "4.7"),
    (394802, "4.6.2"),
    (394254, "4.6.1"),
    (393295, "4.6"),
    (379893, "4.5.2"),
    (378675, "4.5.1"),
    (378389, "4.5"),
)


def framework_version(release: int) -> str:
    """.NET Framework aus dem Wert ``Release`` der Registry; leer unter 4.5."""
    for minimum, version in _FRAMEWORK_RELEASES:
        if release >= minimum:
            return version
    return ""


# --- Herkunft eines Pakets ----------------------------------------------------------------------
# Woran ein Paket der Distribution zu erkennen ist: am Maintainer (dpkg) bzw. Vendor (rpm).
# Debian gemessen am Paketindex (Maintainer mit debian.org oder debian.net); „Red Hat, Inc.“
# steht so in den Testdaten der Linux-Abfrage seit 2.16.0. Rocky Linux, AlmaLinux und Ubuntu
# sind Annahmen.
_DISTRO_MARKS = (
    ("debian", "debian"),
    ("ubuntu", "ubuntu"),
    ("red hat enterprise linux", "red hat"),
    ("rocky linux", "rocky"),
    ("almalinux", "almalinux"),
)
# Fremde Repositories, die auch im Namen der Distribution bauen. Sury (Debian, Ubuntu) trägt
# denselben Maintainer wie Debian und ist nur an der Version zu erkennen: gemessen
# am Paketindex von packages.sury.org („8.2.37-1+debsuryorg12.1+1“). Remi (Red-Hat-Familie):
# Vendor „Remi's RPM repository“ und „.remi“ im Release, gelesen aus den Paketseiten des
# Repositories, nicht an einem Server gemessen.
_REPO_PUBLISHERS = ("sury.org", "remi's rpm repository", "remirepo")
_REPO_VERSIONS = ("sury", ".remi")


def package_origin(publisher: str, version: str, os_name: str) -> str:
    """``distro``, ``repo`` oder ``unknown`` für ein Paket aus dpkg oder rpm."""
    who = publisher.casefold()
    what = version.casefold()
    if any(mark in who for mark in _REPO_PUBLISHERS) or any(m in what for m in _REPO_VERSIONS):
        return ORIGIN_REPO
    if not who.strip():
        return ORIGIN_UNKNOWN
    system = " ".join(os_name.casefold().split())
    for needle, mark in _DISTRO_MARKS:
        if system.startswith(needle):
            return ORIGIN_DISTRO if mark in who else ORIGIN_REPO
    return ORIGIN_UNKNOWN


# --- PHP aus den Paketen ------------------------------------------------------------------------
# Jede Erweiterung ist ein eigenes Paket; für die Laufzeit zählen nur diese. Debian nennt den
# Zweig im Namen (php8.2-fpm, libapache2-mod-php8.2), die Red-Hat-Familie nicht (php-fpm); Remi
# legt weitere Zweige daneben (php83-php-fpm).
_PHP_PARTS = ("common", "cli", "fpm", "cgi")
_PHP_DEBIAN = re.compile(r"^(?:php(\d+\.\d+)-(common|cli|fpm|cgi)|libapache2-mod-php(\d+\.\d+))$")
_PHP_RED_HAT = re.compile(r"^(?:php|php\d{2,3}-php)-(common|cli|fpm|cgi)$")


def _package_name(name: str) -> str:
    """dpkg nennt die Architektur mit: ``php8.2-fpm:amd64``."""
    return name.split(":", 1)[0].casefold()


def _upstream_version(version: str) -> str:
    """„1:8.2.25-1.el9“ → „8.2.25“: ohne Epoche und ohne den Teil des Paketbauers."""
    text = version.split(":", 1)[1] if re.match(r"^\d+:", version) else version
    match = re.match(r"^\d+(?:\.\d+)*", text)
    return match.group(0) if match else ""


@dataclass(frozen=True)
class _Packaged:
    runtime: Runtime
    default: bool
    """Der Zweig ohne Nummer im Namen (Red-Hat-Familie): Dazu gehört /etc/php-fpm.d."""


def _php_packages(software: Iterable[Software], os_name: str) -> list[_Packaged]:
    best: dict[tuple[str, str, bool], tuple[int, Runtime]] = {}
    # Debian und Ubuntu führen ein Paket „php-common“ ohne PHP darin (Version 2:93): Dort zählen
    # nur die Namen mit Zweig.
    dpkg = " ".join(os_name.casefold().split()).startswith(("debian", "ubuntu"))
    for item in software:
        name = _package_name(item.name)
        debian = _PHP_DEBIAN.match(name) if dpkg else None
        red_hat = None if dpkg else _PHP_RED_HAT.match(name)
        version = _upstream_version(item.version)
        cycle = cycle_of(PRODUCT_PHP, version)
        if debian is not None:
            # Der Zweig steht im Namen; die Version muss dazu passen.
            named = debian.group(1) or debian.group(3)
            if cycle != named:
                continue
            part = debian.group(2) or "module"
            source, default = SOURCE_DPKG, False
        elif red_hat is not None:
            if "." not in cycle:
                continue
            part = red_hat.group(1)
            source, default = SOURCE_RPM, name.startswith("php-")
        else:
            continue
        origin = package_origin(item.publisher, item.version, os_name)
        rank = _PHP_PARTS.index(part) if part in _PHP_PARTS else len(_PHP_PARTS)
        key = (cycle, origin, default)
        found = Runtime(PRODUCT_PHP, version, cycle, origin=origin, source=source)
        if key not in best or rank < best[key][0]:
            best[key] = (rank, found)
    return [_Packaged(runtime, key[2]) for key, (_, runtime) in sorted(best.items())]


def php_from_packages(software: Iterable[Software], os_name: str) -> tuple[Runtime, ...]:
    """Je Zweig und Herkunft ein Eintrag „PHP 8.2“ statt eines Pakets je Erweiterung."""
    return tuple(item.runtime for item in _php_packages(software, os_name))


# --- Zusammenführen -----------------------------------------------------------------------------
# Pakete der Distribution, zu denen eine Laufzeit aus einer Datei oder einem Ordner gehört.
# Namen: openjdk-17-jre-headless (Debian), java-17-openjdk-headless (Red-Hat-Familie),
# dotnet-runtime-8.0. Nicht an Servern gemessen.
_PACKAGED_PATHS = ("/usr/lib/jvm/", "/usr/lib/dotnet/", "/usr/lib64/dotnet/", "/usr/share/dotnet/")


def _package_for(runtime: Runtime, software: Iterable[Software]) -> Software | None:
    if not runtime.path.startswith(_PACKAGED_PATHS) or not runtime.cycle:
        return None
    for item in software:
        name = _package_name(item.name)
        if runtime.product == PRODUCT_JAVA:
            branch = "1.8.0" if runtime.cycle == "8" else runtime.cycle
            tokens = re.split(r"[^0-9a-z.]+", name)
            if "openjdk" in tokens and (branch in tokens or runtime.cycle in tokens):
                return item
        elif runtime.product == PRODUCT_DOTNET and name in (
            f"dotnet-runtime-{runtime.cycle}",
            f"aspnetcore-runtime-{runtime.cycle}",
        ):
            return item
    return None


def _joined(first: tuple[str, ...], second: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(key for key in USE_TITLES if key in first or key in second)


def _texts(first: str, second: str) -> str:
    parts = [part for part in (first, second) if part]
    return ", ".join(dict.fromkeys(parts))


def resolve(report: Report) -> tuple[Runtime, ...]:
    """Die Laufzeiten einer Meldung, wie das Portal sie speichert.

    Windows: wie gemeldet. Linux: PHP aus den Paketen, ergänzt um die Hinweise des Sammelteils
    (FPM-Pool, Apache-Modul, Vorgabe der Kommandozeile); Java und .NET bekommen die Herkunft
    des Pakets, zu dem ihr Ordner gehört.
    """
    reported = report.runtimes or ()
    if report.os_family != "linux":
        return _ordered(item for item in reported if item.cycle)
    packaged = _php_packages(report.software, report.os_name)
    hints = [item for item in reported if item.product == PRODUCT_PHP and not item.version]
    found: list[Runtime] = []
    used: set[int] = set()
    running = {
        service.name.casefold() for service in report.services if service.status == "Running"
    }
    for entry in packaged:
        runtime = entry.runtime
        for index, hint in enumerate(hints):
            if hint.cycle == runtime.cycle or (not hint.cycle and entry.default):
                used.add(index)
                runtime = replace(
                    runtime,
                    in_use=_joined(runtime.in_use, hint.in_use),
                    used_by=_texts(runtime.used_by, hint.used_by),
                )
        service = "php-fpm" if entry.default else f"php{runtime.cycle}-fpm"
        if "fpm" in runtime.in_use and service in running:
            runtime = replace(runtime, in_use=_joined(runtime.in_use, ("service",)))
        found.append(runtime)
    # Ein Hinweis ohne Paket (z. B. ein Pool einer selbst gebauten Version) bleibt stehen, mit
    # Zweig und ohne Version; ohne Zweig sagt er nichts.
    loose: dict[str, Runtime] = {}
    for index, hint in enumerate(hints):
        if index in used or not hint.cycle:
            continue
        known = loose.get(hint.cycle)
        loose[hint.cycle] = (
            hint
            if known is None
            else replace(
                known,
                in_use=_joined(known.in_use, hint.in_use),
                used_by=_texts(known.used_by, hint.used_by),
                path=known.path or hint.path,
            )
        )
    found.extend(loose.values())
    for item in reported:
        if item.product == PRODUCT_PHP and not item.version:
            continue
        package = _package_for(item, report.software)
        if package is not None and item.origin == ORIGIN_UNKNOWN:
            item = replace(
                item, origin=package_origin(package.publisher, package.version, report.os_name)
            )
        found.append(item)
    return _ordered(found)


def _ordered(runtimes: Iterable[Runtime]) -> tuple[Runtime, ...]:
    unique: dict[tuple[str, str, str, str], Runtime] = {}
    for item in runtimes:
        unique.setdefault((item.product, item.cycle, item.version, item.path.casefold()), item)
    return tuple(sorted(unique.values(), key=sort_key))


def sort_key(runtime: Runtime) -> tuple[str, tuple[int, ...], str, str]:
    return (runtime.product, runtime.numbers, runtime.version, runtime.path.casefold())


__all__ = [
    "CONTAINER_TITLES",
    "MAX_CONTAINERS",
    "MAX_RUNTIMES",
    "ORIGIN_DISTRO",
    "ORIGIN_MSI",
    "ORIGIN_OS",
    "ORIGIN_REPO",
    "ORIGIN_TITLES",
    "ORIGIN_UNKNOWN",
    "ORIGIN_ZIP",
    "PACKAGE_SOURCES",
    "PRODUCT_DOTNET",
    "PRODUCT_DOTNET_FRAMEWORK",
    "PRODUCT_JAVA",
    "PRODUCT_PHP",
    "PRODUCT_TITLES",
    "SOURCE_CONFIG",
    "SOURCE_DPKG",
    "SOURCE_RPM",
    "SOURCE_TITLES",
    "USE_TITLES",
    "Runtime",
    "Scan",
    "cycle_of",
    "framework_version",
    "numbers",
    "package_origin",
    "php_from_packages",
    "resolve",
    "sort_key",
]
