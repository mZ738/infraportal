"""Angaben aus einer Installer-Datei lesen, ohne sie auszuführen.

- MSI: Property-Tabelle mit ``pymsi`` (reines Python, seit Python 3.13 gibt es kein ``msilib``).
- EXE: numerische Dateiversion und Texte der Versionsressource mit ``pefile``; die Art des
  Installers (NSIS, Inno Setup, InstallShield) am eingebetteten Manifest oder an einer Kennung.

Gelesen wird eine lokale Kopie; der Scanner lädt die Datei dafür aus der Freigabe.
"""

from __future__ import annotations

import mmap
import warnings
from dataclasses import dataclass
from pathlib import Path

from ..guids import normalize_guid
from . import versions

KIND_MSI = "msi"
KIND_NSIS = "nsis"
KIND_INNO = "inno"
KIND_INSTALLSHIELD = "installshield"
KIND_EXE = "exe"
"""EXE ohne erkannte Installer-Art."""

KIND_TITLES = {
    KIND_MSI: "MSI",
    KIND_NSIS: "NSIS",
    KIND_INNO: "Inno Setup",
    KIND_INSTALLSHIELD: "InstallShield",
    KIND_EXE: "EXE (Art unbekannt)",
}
EXTENSIONS = (".msi", ".exe")
_MARKERS = (
    (b"Nullsoft", KIND_NSIS),
    (b"Inno Setup", KIND_INNO),
    (b"InstallShield", KIND_INSTALLSHIELD),
)
_MARKER_WINDOW = 4 * 1024 * 1024
"""So weit vom Dateianfang wird nach einer Kennung gesucht (NSIS: bei 189 KB gemessen)."""
_MAX_TEXT = 200


class InstallerError(Exception):
    """Die Datei ist kein lesbarer Installer; die Meldung enthält keine Dateiinhalte."""


@dataclass(frozen=True)
class InstallerInfo:
    kind: str
    version: versions.Version | None
    product_name: str = ""
    publisher: str = ""
    product_code: str = ""
    upgrade_code: str = ""

    @property
    def is_msi(self) -> bool:
        return self.kind == KIND_MSI


def _clean(value: object) -> str:
    return " ".join(str(value or "").split())[:_MAX_TEXT]


def read(path: Path) -> InstallerInfo:
    suffix = path.suffix.lower()
    if suffix == ".msi":
        return _read_msi(path)
    if suffix == ".exe":
        return _read_exe(path)
    raise InstallerError("Nur .msi und .exe")


def _read_msi(path: Path) -> InstallerInfo:
    # Spät: nur nötig, wenn die Anwendung Software läuft. pymsi 0.0.0rc1 legt beim Import ein
    # array("u") an, das Python 3.13 als veraltet meldet (gemessen).
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        from pymsi.package import Package

    # Seit 2.5.1 öffnet das Portal die Datei selbst: pymsi.Package(Pfad) ließ sie offen, wenn
    # das Lesen scheiterte. Unter Windows blieb dann die Zwischenkopie im Temp-Ordner liegen.
    try:
        with (
            path.open("rb") as handle,
            mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ) as view,
        ):
            try:
                package = Package(view)
            except Exception as exc:
                raise InstallerError(f"MSI nicht lesbar ({type(exc).__name__})") from exc
            try:
                table = package.get("Property")
                if table is None:
                    raise ValueError("keine Property-Tabelle")
                properties = {str(row["Property"]): str(row["Value"] or "") for row in table}
            except Exception as exc:
                raise InstallerError(
                    f"Property-Tabelle nicht lesbar ({type(exc).__name__})"
                ) from exc
            finally:
                package.close()
    except (OSError, ValueError) as exc:  # leere Datei: mmap lehnt Länge 0 ab
        raise InstallerError(f"MSI nicht lesbar ({type(exc).__name__})") from exc
    return InstallerInfo(
        kind=KIND_MSI,
        version=versions.parse(properties.get("ProductVersion", "")),
        product_name=_clean(properties.get("ProductName")),
        publisher=_clean(properties.get("Manufacturer")),
        product_code=normalize_guid(properties.get("ProductCode", "")),
        upgrade_code=normalize_guid(properties.get("UpgradeCode", "")),
    )


def _read_exe(path: Path) -> InstallerInfo:
    import pefile  # spät: nur nötig, wenn die Anwendung Software läuft

    try:
        pe = pefile.PE(str(path), fast_load=True)
    except Exception as exc:
        raise InstallerError(f"Keine Windows-Programmdatei ({type(exc).__name__})") from exc
    try:
        pe.parse_data_directories(
            directories=[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_RESOURCE"]]
        )
        version = None
        fixed = getattr(pe, "VS_FIXEDFILEINFO", None)
        if fixed:
            info = fixed[0]
            numbers = (
                info.FileVersionMS >> 16,
                info.FileVersionMS & 0xFFFF,
                info.FileVersionLS >> 16,
                info.FileVersionLS & 0xFFFF,
            )
            version = numbers if any(numbers) else None
        strings: dict[str, str] = {}
        for group in getattr(pe, "FileInfo", None) or []:
            for entry in group:
                for table in getattr(entry, "StringTable", []):
                    for name, value in table.entries.items():
                        strings.setdefault(
                            name.decode("utf-8", "replace"), value.decode("utf-8", "replace")
                        )
        manifest = _manifest(pe)
    except Exception as exc:
        raise InstallerError(f"Versionsangaben nicht lesbar ({type(exc).__name__})") from exc
    finally:
        pe.close()
    if version is None:
        version = versions.parse(strings.get("FileVersion", ""))
    return InstallerInfo(
        kind=_exe_kind(path, manifest),
        version=version,
        product_name=_clean(strings.get("ProductName") or strings.get("FileDescription")),
        publisher=_clean(strings.get("CompanyName")),
    )


def _manifest(pe: object) -> bytes:
    for kind in getattr(getattr(pe, "DIRECTORY_ENTRY_RESOURCE", None), "entries", []):
        if kind.id != 24:  # RT_MANIFEST
            continue
        for name in kind.directory.entries:
            for language in name.directory.entries:
                data = language.data.struct
                return pe.get_data(data.OffsetToData, min(data.Size, 64 * 1024))  # type: ignore[attr-defined]
    return b""


def _exe_kind(path: Path, manifest: bytes) -> str:
    for marker, kind in _MARKERS:
        if marker in manifest:
            return kind
    with path.open("rb") as handle:
        head = handle.read(_MARKER_WINDOW)
    for marker, kind in _MARKERS:
        if marker in head:
            return kind
    return KIND_EXE
