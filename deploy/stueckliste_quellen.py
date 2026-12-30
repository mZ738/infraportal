"""Belegquellen für die Stückliste (deploy/stueckliste.py): Prüfsummen, Lizenzen, Hersteller.

Aus den Dateien selbst: die Modulliste, die jedes Go-Programm in sich trägt, und Prüfsummen von
Dateien. Aus dem Netz, nur öffentliche Verzeichnisse und nur mit Namen und Version öffentlicher
Pakete:

- deps.dev: Lizenzen der Go- und NuGet-Pakete
- sum.golang.org: Prüfsummen der Go-Module
- go.dev: Prüfsumme des Quellarchivs der Go-Standardbibliothek
- deb.debian.org, security.debian.org: Prüfsummen der Debian-Pakete
- api.nuget.org: Hersteller der NuGet-Pakete
- registry.npmjs.org: Prüfsummen der eingebetteten Symbole

Antwortet eine Quelle nicht oder kennt sie ein Paket nicht, fehlt die Angabe; geraten wird nichts.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import lzma
import re
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import quote

Module = tuple[str, str]
"""Name und Version eines Pakets, so wie sie in der Stückliste stehen."""

_BUILDINFO = b"\xff Go buildinf:"
_ATTEMPTS = 3


def fetch(url: str) -> bytes | None:
    """Inhalt der Adresse; None, wenn es sie nicht gibt oder der Server nicht antwortet."""
    for _ in range(_ATTEMPTS):
        try:
            request = urllib.request.Request(url, headers={"User-Agent": "sbom-builder"})  # noqa: S310
            with urllib.request.urlopen(request, timeout=60) as response:  # noqa: S310 (feste Server)
                return response.read()
        except urllib.error.HTTPError as error:
            if error.code in (404, 410):
                return None
        except OSError:
            continue
    return None


def _json(url: str) -> dict:
    data = fetch(url)
    return json.loads(data) if data else {}


def _each[K, V](ask: Callable[[K], V], keys: Iterable[K]) -> dict[K, V]:
    """Fragt nebeneinander und behält nur, worauf es eine Antwort gab."""
    todo = sorted(set(keys))
    with ThreadPoolExecutor(max_workers=16) as pool:
        return {key: value for key, value in zip(todo, pool.map(ask, todo), strict=True) if value}


# --- Dateien --------------------------------------------------------------------------------


def file_hash(path: Path) -> dict[str, str]:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while block := handle.read(1 << 20):
            digest.update(block)
    return {"alg": "SHA-256", "content": digest.hexdigest()}


def from_base64(alg: str, text: str) -> dict[str, str] | None:
    """Prüfsumme aus der Schreibweise von npm, NuGet und Go (Base64) in die von CycloneDX."""
    try:
        return {"alg": alg, "content": base64.b64decode(text, validate=True).hex()}
    except (binascii.Error, ValueError):
        return None


def _varint(data: bytes, at: int) -> tuple[int, int]:
    value = shift = 0
    while True:
        byte = data[at]
        at += 1
        value |= (byte & 0x7F) << shift
        shift += 7
        if byte < 0x80:
            return value, at


def go_modules(path: Path) -> dict[Module, str]:
    """Modul und Version → Prüfsumme (``h1:…``, sonst leer) aus einem Go-Programm.

    Dieselben Angaben zeigt ``go version -m``. Ein ersetztes Modul (``=>``) steht unter dem Namen
    und der Version, die wirklich eingebaut sind.
    """
    data = path.read_bytes()
    at = data.find(_BUILDINFO)
    while at >= 0:
        # Kennung, Zeigergröße, Schalter (Bit 2: Texte stehen direkt dahinter), ab 32 die Texte.
        if at + 32 < len(data) and data[at + 15] & 2:
            size, start = _varint(data, at + 32)
            version = data[start : start + size]
            size, text = _varint(data, start + size)
            if version.startswith(b"go1"):
                # Je 16 Byte Rahmen um die Modulliste.
                return _module_lines(data[text + 16 : text + size - 16].decode("utf-8"))
        at = data.find(_BUILDINFO, at + 1)
    return {}


def _module_lines(text: str) -> dict[Module, str]:
    found: dict[Module, str] = {}
    for line in text.splitlines():
        kind, *rest = line.split("\t")
        if kind in ("mod", "dep", "=>") and len(rest) >= 2:
            found[rest[0], rest[1]] = rest[2] if len(rest) > 2 else ""
    return found


def go_hash(checksum: str) -> dict[str, str] | None:
    """``h1:`` ist ein SHA-256 über die Dateiliste des Moduls, in Base64."""
    return from_base64("SHA-256", checksum[3:]) if checksum.startswith("h1:") else None


# --- Netz -----------------------------------------------------------------------------------


def licenses(system: str, modules: Iterable[Module]) -> dict[Module, list[str]]:
    """Lizenzen laut deps.dev; ``system`` ist ``go`` oder ``nuget``."""

    def ask(module: Module) -> list[str]:
        name, version = (quote(part, safe="") for part in module)
        url = f"https://api.deps.dev/v3/systems/{system}/packages/{name}/versions/{version}"
        return [entry for entry in _json(url).get("licenses", []) if entry != "non-standard"]

    return _each(ask, modules)


def go_sums(modules: Iterable[Module]) -> dict[Module, dict[str, str]]:
    """Prüfsummen aus der öffentlichen Prüfsummendatenbank von Go."""

    def ask(module: Module) -> dict[str, str] | None:
        # Großbuchstaben schreibt die Datenbank als ! und Kleinbuchstabe.
        name, version = (
            quote(re.sub("[A-Z]", lambda m: "!" + m[0].lower(), part), safe="/!") for part in module
        )
        lines = (fetch(f"https://sum.golang.org/lookup/{name}@{version}") or b"").decode()
        for line in lines.splitlines():
            if line.startswith(f"{module[0]} {module[1]} h1:"):
                return go_hash(line.rsplit(" ", 1)[1])
        return None

    return _each(ask, modules)


def go_releases() -> dict[str, dict[str, str]]:
    """Go-Version (``1.27.5``) → SHA-256 des Quellarchivs, das die Standardbibliothek enthält."""
    data = fetch("https://go.dev/dl/?mode=json&include=all")
    return {
        release["version"].removeprefix("go"): {"alg": "SHA-256", "content": entry["sha256"]}
        for release in json.loads(data or b"[]")
        for entry in release["files"]
        if entry["kind"] == "source" and entry["sha256"]
    }


def debian_hashes(codename: str) -> dict[Module, dict[str, str]]:
    """Paket und Version → SHA-256 der .deb-Datei aus den Paketlisten von Debian (amd64)."""
    found = {}
    for base in (
        f"https://deb.debian.org/debian/dists/{codename}",
        f"https://deb.debian.org/debian/dists/{codename}-updates",
        f"https://security.debian.org/debian-security/dists/{codename}-security",
    ):
        packed = fetch(f"{base}/main/binary-amd64/Packages.xz")
        if not packed:
            continue
        for block in lzma.decompress(packed).decode("utf-8").split("\n\n"):
            fields = dict(re.findall(r"^(Package|Version|SHA256): (.*)$", block, re.MULTILINE))
            if len(fields) == 3:
                digest = {"alg": "SHA-256", "content": fields["SHA256"]}
                found[fields["Package"], fields["Version"]] = digest
    return found


def nuget_authors(packages: Iterable[Module]) -> dict[Module, str]:
    def ask(package: Module) -> str:
        name, version = (quote(part.lower(), safe="") for part in package)
        url = f"https://api.nuget.org/v3-flatcontainer/{name}/{version}/{name}.nuspec"
        match = re.search(rb"<authors>([^<]+)</authors>", fetch(url) or b"")
        return match[1].decode("utf-8").strip() if match else ""

    return _each(ask, packages)


def npm_hashes(packages: Iterable[Module]) -> dict[Module, dict[str, str]]:
    def ask(package: Module) -> dict[str, str] | None:
        name, version = package
        entry = _json(f"https://registry.npmjs.org/{quote(name, safe='@')}/{version}")
        integrity = entry.get("dist", {}).get("integrity", "")
        return from_base64("SHA-512", integrity.removeprefix("sha512-")) if integrity else None

    return _each(ask, packages)
