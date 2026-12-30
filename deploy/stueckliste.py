"""Ergänzt eine Stückliste (SBOM, CycloneDX) von Trivy um das, was Trivy nicht einträgt.

    python deploy/stueckliste.py --art windows --version 1.2.3 --ordner <Paket> <Datei.cdx.json>
    python deploy/stueckliste.py --art docker  --version 1.2.3 --ordner <Image>  <Datei.cdx.json>

``--ordner`` ist das entpackte Windows-Paket bzw. das Dateisystem des Images. Ergänzt werden

- Autor, Entstehungsphase, Name und Version des Portals,
- Bestandteile, die Trivy nicht erkennt (Python, SQLite, draw.io, die Editoren, die Bibliotheken
  der Texterkennung), aus deploy/software-liste.json und deploy/stueckliste.json,
- je Bestandteil Hersteller, Lizenz, Prüfsumme, Version und Kennung (deploy/stueckliste_quellen.py),
- eine eingebettete Signatur (JSF, Ed25519).

Der Schlüssel der Signatur entsteht für jede Stückliste neu und wird danach verworfen. Sie zeigt,
dass die Datei seit dem Bau unverändert ist. Dass sie aus dem Release dieses Repositorys stammt,
belegt der Herkunftsnachweis von GitHub: ``gh attestation verify <Datei> --repo mZ738/infraportal``.

Eine Prüfsumme gilt für den Bestandteil selbst. Hat er keine eigene (Module aus dem Quellbaum von
Grafana, in PDF oder Programm eingebettetes), ist es die der Datei, in der er steckt; die nennt
dann die Eigenschaft ``infraportal:hash-of``.

Bleibt eine Angabe offen, meldet das Skript sie als Warnung und bricht nicht ab: Das Image ist zu
diesem Zeitpunkt schon veröffentlicht.
"""

from __future__ import annotations

import argparse
import base64
import json
import re
import subprocess
import sys
import tempfile
import uuid
from collections.abc import Iterator
from email.parser import HeaderParser
from pathlib import Path
from urllib.parse import quote, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))

import software_liste
import stueckliste_quellen as quellen

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "deploy" / "stueckliste.json"
REPOSITORY = "mZ738/infraportal"
HASH_OF = "infraportal:hash-of"
UNKNOWN = "unknown"
_SPDX_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9.+-]*")
_HOSTS_WITH_OWNER = ("github.com", "gitlab.com", "bitbucket.org", "codeberg.org")

type Component = dict


def license_entry(text: str) -> list[dict]:
    """Eine Lizenzangabe in der Form von CycloneDX: Kennung, Ausdruck oder freier Name."""
    if _SPDX_ID.fullmatch(text):
        return [{"license": {"id": text}}]
    parts = re.split(r" (?:AND|OR|WITH) ", text)
    if len(parts) > 1 and all(_SPDX_ID.fullmatch(part) for part in parts):
        return [{"expression": text}]
    return [{"license": {"name": text}}]


def license_entries(found: list[str]) -> list[dict]:
    """Mehrere Funde als Liste; mit einem Ausdruck darunter nur als ein gemeinsamer Ausdruck."""
    if len(found) > 1 and any(" " in entry for entry in found):
        return [{"expression": " AND ".join(f"({e})" if " " in e else e for e in found)}]
    return [part for entry in found for part in license_entry(entry)]


def longest_prefix(table: dict[str, str], path: str) -> str:
    """Der Wert zum längsten Anfang des Modulpfads, an Schrägstrichen getrennt."""
    parts = path.split("/")
    for size in range(len(parts), 0, -1):
        if value := table.get("/".join(parts[:size])):
            return value
    return ""


def go_owner(path: str) -> str:
    """Herausgeber laut Modulpfad: das Konto beim Hoster, sonst die Domain des Moduls."""
    parts = path.split("/")
    if parts[0] in _HOSTS_WITH_OWNER and len(parts) > 1:
        return parts[1]
    if parts[0] == "gopkg.in" and len(parts) > 1:
        # gopkg.in/paket.v1 ist github.com/go-paket/paket, gopkg.in/konto/paket.v1 das Konto.
        return parts[1] if len(parts) > 2 else "go-" + re.sub(r"\.v\d+$", "", parts[1])
    return parts[0]


def _first(root: Path, pattern: str) -> Path | None:
    return next(iter(sorted(root.glob(pattern))), None)


def python_version(library: Path, series: str) -> str:
    """Die volle Version aus libpython: Das Image heißt nur nach der Reihe (``3.15-slim``)."""
    pattern = rb"\0(" + re.escape(series).encode() + rb"\.\d+)\0"
    match = re.search(pattern, library.read_bytes())
    return match[1].decode("ascii") if match else series


class Bom:
    """Die Stückliste mit Zugriff über ``bom-ref`` und den Abhängigkeiten dazu."""

    def __init__(self, data: dict, root: Path) -> None:
        self.data = data
        self.root = root
        self.components: list[Component] = data["components"]
        self.by_ref = {entry["bom-ref"]: entry for entry in self.components}
        self.edges = {
            entry["ref"]: entry.setdefault("dependsOn", []) for entry in data["dependencies"]
        }
        self.top = data["metadata"]["component"]["bom-ref"]

    def of_type(self, kind: str) -> Iterator[Component]:
        for entry in self.components:
            if entry.get("purl", "").startswith(f"pkg:{kind}/"):
                yield entry

    def named(self, name: str) -> Component | None:
        return next((entry for entry in self.components if entry["name"] == name), None)

    def add(self, entry: Component, parent: str) -> None:
        entry["bom-ref"] = str(uuid.uuid4())
        self.components.append(entry)
        self.by_ref[entry["bom-ref"]] = entry
        self.edges[entry["bom-ref"]] = children = []
        self.data["dependencies"].append({"ref": entry["bom-ref"], "dependsOn": children})
        self.edges.setdefault(parent, []).append(entry["bom-ref"])

    def below(self, ref: str) -> list[Component]:
        seen: set[str] = set()
        todo = [ref]
        while todo:
            for child in self.edges.get(todo.pop(), []):
                if child not in seen and child in self.by_ref:
                    seen.add(child)
                    todo.append(child)
        return [self.by_ref[child] for child in sorted(seen)]

    def hash_file(self, entry: Component, path: Path, *, inside: bool = False) -> None:
        """Prüfsumme der Datei; ``inside``: Der Bestandteil steckt nur in ihr."""
        entry["hashes"] = [quellen.file_hash(path)]
        if inside:
            shown = path.relative_to(self.root).as_posix()
            entry.setdefault("properties", []).append({"name": HASH_OF, "value": shown})


# --- Kopf -----------------------------------------------------------------------------------


def head(bom: Bom, kind: str, version: str) -> None:
    metadata = bom.data["metadata"]
    maker = {"name": "infraportal", "url": [f"https://github.com/{REPOSITORY}"]}
    metadata["authors"] = [{"name": f"infraportal ({REPOSITORY})"}]
    metadata["supplier"] = maker
    metadata["lifecycles"] = [{"phase": "post-build"}]
    tool = {"type": "application", "name": "infraportal stueckliste.py", "version": version}
    metadata["tools"].setdefault("components", []).append(tool)
    main = metadata["component"]
    main.update(version=version, supplier=maker, licenses=license_entry("MIT"))
    if kind == "windows":
        main["name"] = "infraportal"
        main["purl"] = f"pkg:github/{REPOSITORY}@v{version}"


# --- Bestandteile, die Trivy nicht erkennt --------------------------------------------------


def add_listed(bom: Bom, kind: str, data: dict) -> None:
    """Die Einträge unter ``bestandteile``, mit Version und Lizenz aus der Softwareliste."""
    listed = json.loads(software_liste.DATA.read_text(encoding="utf-8"))
    known = software_liste.versions()
    entries = {entry["name"]: entry for group in ("laufzeit", "daten") for entry in listed[group]}
    fetched = {}
    for item in data["bestandteile"]:
        if item.get("nur", kind) != kind:
            continue
        source = entries[item["liste"]]
        # „3.15.3-slim (Digest …)“ und „Release 2026.2“: nur die Nummer.
        number = re.search(r"\d+(?:\.\d+)+", known.get(source["version"], source["version"]))
        version = number[0] if number else UNKNOWN
        path = _first(bom.root, item["datei"][kind]) if "datei" in item else None
        if item["liste"].startswith("Python (Image") and path:
            version = python_version(path, version)
        name = item.get("name", source["name"])
        entry: Component = {
            "type": "library",
            "supplier": {"name": item["hersteller"]},
            "name": name,
            "version": version,
            "licenses": license_entry(item.get("lizenz", source["lizenz"])),
            "purl": item.get("purl", f"pkg:npm/{quote(name)}@{version}").format(version=version),
        }
        if "cpe" in item:
            entry["cpe"] = item["cpe"].format(version=version)
        bom.add(entry, bom.top)
        if item.get("npm"):
            fetched[name, version] = entry
        elif path:
            bom.hash_file(entry, path, inside=path.suffix == ".pdf")
        if child := bom.named(item.get("enthaelt", "")):
            bom.edges[entry["bom-ref"]].append(child["bom-ref"])
            for key in ("version", "purl", "supplier", "licenses"):
                child[key] = entry[key]
            bom.hash_file(child, bom.root / child["name"])
    for package, digest in quellen.npm_hashes(fetched).items():
        fetched[package]["hashes"] = [digest]


def add_editors(bom: Bom) -> None:
    """Die JavaScript-Module beider Editoren, je npm-Paket ein Eintrag."""
    seen = set()
    for file in ("editor-vendor.json", "codeeditor-vendor.json"):
        for module in json.loads((ROOT / "deploy" / file).read_text(encoding="utf-8"))["module"]:
            name, version = module["name"], module["version"]
            if (name, version) in seen:
                continue
            seen.add((name, version))
            digest = quellen.from_base64("SHA-512", module["integrity"].removeprefix("sha512-"))
            maker = "Marijn Haverbeke" if name != "markdown-it" else "markdown-it"
            entry: Component = {
                "type": "library",
                "supplier": {"name": maker},
                "name": name,
                "version": version,
                "licenses": license_entry(module["lizenz"]),
                "purl": f"pkg:npm/{quote(name)}@{version}",
            }
            if digest:
                entry["hashes"] = [digest]
            bom.add(entry, bom.top)


def add_wheel(bom: Bom, kind: str, data: dict) -> None:
    """Die Bibliotheken im Wheel von tesserocr, unter dessen Eintrag."""
    parent = bom.named("tesserocr")
    folder = _first(bom.root, data["wheel"]["ordner"][kind])
    if not parent or not folder:
        return
    current = parent["version"] == data["wheel"]["stand"]
    for item in data["wheel"][kind]:
        version = item["version"] if current else UNKNOWN
        name = re.sub(r"[^a-z0-9]+", "-", item["name"].lower()).strip("-")
        entry: Component = {
            "type": "library",
            "supplier": {"name": item["hersteller"]},
            "name": item["name"],
            "version": version,
            "licenses": license_entry(item["lizenz"]),
            "purl": f"pkg:generic/{name}@{version}",
        }
        if current:
            entry |= {key: item[key] for key in ("purl", "cpe") if key in item}
        bom.add(entry, parent["bom-ref"])
        if path := _first(folder, item["datei"]):
            bom.hash_file(entry, path)


# --- Angaben zu den vorhandenen Einträgen ---------------------------------------------------


def complete_go(bom: Bom, data: dict) -> None:
    """Go-Programme und ihre Module: Version, Kennung, Prüfsumme, Lizenz, Hersteller."""
    grafana = software_liste.versions()["monitoring:grafana"]
    open_sums: dict[quellen.Module, list[tuple[Component, Path]]] = {}
    releases = quellen.go_releases() if any(bom.of_type("golang")) else {}
    programs = [e for e in bom.components if e["type"] == "application" and "purl" not in e]
    for program in programs:
        path = bom.root / program["name"]
        modules = quellen.go_modules(path) if path.is_file() else {}
        direct = bom.edges.get(program["bom-ref"], [])
        if not modules or len(direct) != 1:
            continue
        main = bom.by_ref[direct[0]]
        main.setdefault("version", grafana)
        program["version"] = main["version"]
        program["purl"] = f"{main['purl'].partition('@')[0]}@{main['version']}"
        bom.hash_file(program, path)
        for entry in bom.below(program["bom-ref"]):
            name = entry["name"]
            own = name == main["name"] or name.startswith((main["name"] + "/", "./"))
            if own:
                entry.setdefault("version", main["version"])
                part = name.removeprefix("./")
                entry.setdefault("purl", f"{main['purl']}#{part}")
            module = (name, entry.get("version", ""))
            if name == "stdlib":
                if digest := releases.get(module[1].removeprefix("v")):
                    entry["hashes"] = [digest]
            elif digest := quellen.go_hash(modules.get(module, "")):
                entry["hashes"] = [digest]
            elif own:
                bom.hash_file(entry, path, inside=True)
            else:
                open_sums.setdefault(module, []).append((entry, path))
        program["licenses"] = license_entry(
            longest_prefix(data["lizenzen"]["golang"], main["name"]) or UNKNOWN
        )
        program["supplier"] = _go_supplier(main["name"], data)
    sums = quellen.go_sums(open_sums)
    for module, places in open_sums.items():
        for entry, path in places:
            if module in sums:
                entry["hashes"] = [sums[module]]
            else:
                bom.hash_file(entry, path, inside=True)


def _go_supplier(path: str, data: dict) -> dict[str, str]:
    return {"name": longest_prefix(data["hersteller"]["golang"], path) or go_owner(path)}


def _go_path(entry: Component) -> str:
    """Der Modulpfad; ein örtlich ersetztes Modul (``./pkg/…``) zählt zu seinem Programm."""
    if entry["name"].startswith("./"):
        return entry["purl"].removeprefix("pkg:golang/").partition("@")[0]
    return entry["name"]


def complete_go_texts(bom: Bom, data: dict) -> None:
    table = data["lizenzen"]["golang"]
    asked = []
    for entry in bom.of_type("golang"):
        path = _go_path(entry)
        entry.setdefault("supplier", _go_supplier(path, data))
        if entry.get("licenses"):
            continue
        if fixed := longest_prefix(table, path):
            entry["licenses"] = license_entry(fixed)
        else:
            asked.append(entry)
    _ask_licenses("go", asked)


def _ask_licenses(system: str, entries: list[Component]) -> None:
    found = quellen.licenses(system, [(e["name"], e.get("version", "")) for e in entries])
    for entry in entries:
        if names := found.get((entry["name"], entry.get("version", ""))):
            entry["licenses"] = license_entries(names)


def complete_python(bom: Bom) -> None:
    """Hersteller der Python-Pakete aus ihren eigenen Angaben (METADATA)."""
    listed = json.loads(software_liste.DATA.read_text(encoding="utf-8"))["python"]
    sources = {software_liste.canonical(name): entry["quelle"] for name, entry in listed.items()}
    makers = {}
    for path in bom.root.rglob("*.dist-info/METADATA"):
        info = HeaderParser().parsestr(path.read_text(encoding="utf-8", errors="replace"))
        name = software_liste.canonical(info["Name"])
        makers[name] = _python_maker(info, sources.get(name, ""))
    for entry in bom.of_type("pypi"):
        name = software_liste.canonical(entry["name"])
        if name == "infraportal":
            entry["supplier"] = bom.data["metadata"]["supplier"]
        elif maker := makers.get(name):
            entry["supplier"] = {"name": maker}


def _python_maker(info, source: str) -> str:
    """Name ohne E-Mail-Adresse; nennt das Paket keinen, das Konto seiner Quelle."""
    for field in ("Author", "Author-email", "Maintainer", "Maintainer-email"):
        names = re.sub(r"<[^>]*>|\S+@\S+", "", str(info[field] or ""))
        names = re.sub(r"\s*,[\s,]*", ", ", names.replace('"', "")).strip(" ,\n")
        if names and names not in ("UNKNOWN", "A lot of people"):
            return names
    path = urlparse(source).path.strip("/").split("/")
    return path[0] if path[0] else urlparse(source).netloc


def complete_nuget(bom: Bom) -> None:
    entries = [entry for entry in bom.of_type("nuget") if not entry.get("hashes")]
    listing = _first(bom.root, "opt/microsoft/powershell/pwsh.deps.json")
    libraries = json.loads(listing.read_text(encoding="utf-8"))["libraries"] if listing else {}
    authors = quellen.nuget_authors([(e["name"], e["version"]) for e in entries])
    for entry in entries:
        checksum = libraries.get(f"{entry['name']}/{entry['version']}", {}).get("sha512", "")
        digest = quellen.from_base64("SHA-512", checksum.removeprefix("sha512-"))
        if checksum and digest:
            entry["hashes"] = [digest]
        elif listing:
            own = listing.with_name(entry["name"] + ".dll")
            bom.hash_file(entry, own if own.is_file() else listing, inside=not own.is_file())
        if author := authors.get((entry["name"], entry["version"])):
            entry["supplier"] = {"name": author}
    _ask_licenses("nuget", [entry for entry in entries if not entry.get("licenses")])


def complete_debian(bom: Bom, data: dict) -> None:
    release = bom.root / "usr" / "lib" / "os-release"
    if not release.is_file():
        return
    text = release.read_text(encoding="utf-8")
    codename = re.search(r"^VERSION_CODENAME=(\w+)$", text, re.MULTILINE)
    digests = quellen.debian_hashes(codename[1]) if codename else {}
    for entry in bom.of_type("deb"):
        if digest := digests.get((entry["name"], entry["version"])):
            entry["hashes"] = [digest]
        elif path := _first(bom.root, f"var/lib/dpkg/info/{entry['name']}*.md5sums"):
            bom.hash_file(entry, path, inside=True)
        if not entry.get("licenses") and (fixed := data["lizenzen"]["deb"].get(entry["name"])):
            entry["licenses"] = license_entry(fixed)
    for entry in bom.components:
        if entry["type"] == "operating-system":
            entry["supplier"] = {"name": "Debian Project", "url": ["https://www.debian.org/"]}
            entry["licenses"] = license_entry("Debian-Pakete je eigene Lizenz")
            entry["purl"] = f"pkg:generic/{entry['name']}@{entry['version']}"
            bom.hash_file(entry, release, inside=True)


# --- Prüfen, unterschreiben, schreiben ------------------------------------------------------


def gaps(bom: Bom) -> dict[str, list[str]]:
    """Je Angabe die Bestandteile, denen sie fehlt."""
    linked = set(bom.edges)
    checks = {
        "Hersteller": lambda e: e.get("supplier", {}).get("name"),
        "Prüfsumme": lambda e: e.get("hashes"),
        "Kennung": lambda e: e.get("purl") or e.get("cpe"),
        "Lizenz": lambda e: e.get("licenses") and UNKNOWN not in json.dumps(e["licenses"]),
        "Version": lambda e: e.get("version", UNKNOWN) != UNKNOWN,
        "Abhängigkeiten": lambda e: e["bom-ref"] in linked,
    }
    return {
        title: missing
        for title, present in checks.items()
        if (missing := [entry["name"] for entry in bom.components if not present(entry)])
    }


def canonical_bytes(data: dict) -> bytes:
    """Die Schreibweise, über die unterschrieben wird (JCS, RFC 8785).

    Gilt für diese Dateien: Schlüssel in ASCII, Zahlen nur ganz.
    """
    text = json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return text.encode("utf-8")


def _openssl(*arguments: str | Path) -> bytes:
    command = ["openssl", *map(str, arguments)]
    return subprocess.run(command, check=True, capture_output=True).stdout  # noqa: S603


def _base64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def sign(data: dict) -> None:
    """Eingebettete Signatur nach JSF mit einem Schlüssel nur für diese Datei."""
    with tempfile.TemporaryDirectory() as folder:
        key, text = Path(folder) / "key.pem", Path(folder) / "text"
        _openssl("genpkey", "-algorithm", "ed25519", "-out", key)
        public = _openssl("pkey", "-in", key, "-pubout", "-outform", "DER")[-32:]
        data["signature"] = {
            "algorithm": "Ed25519",
            "publicKey": {"kty": "OKP", "crv": "Ed25519", "x": _base64url(public)},
        }
        text.write_bytes(canonical_bytes(data))
        value = _openssl("pkeyutl", "-sign", "-rawin", "-inkey", key, "-in", text)
    data["signature"]["value"] = _base64url(value)


def complete(data: dict, kind: str, version: str, root: Path) -> dict[str, list[str]]:
    """Ergänzt ``data`` an Ort und Stelle; zurück kommt, was offen blieb."""
    own = json.loads(DATA.read_text(encoding="utf-8"))
    bom = Bom(data, root)
    head(bom, kind, version)
    # Zuerst die Einträge von Trivy: Danach kommen welche dazu, die schon vollständig sind.
    complete_go(bom, own)
    complete_go_texts(bom, own)
    complete_python(bom)
    complete_nuget(bom)
    complete_debian(bom, own)
    add_listed(bom, kind, own)
    add_editors(bom)
    add_wheel(bom, kind, own)
    return gaps(bom)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Stückliste von Trivy ergänzen")
    parser.add_argument("--art", choices=("windows", "docker"), required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--ordner", type=Path, required=True)
    parser.add_argument("datei", type=Path)
    options = parser.parse_args(argv)
    data = json.loads(options.datei.read_text(encoding="utf-8"))
    missing = complete(data, options.art, options.version, options.ordner)
    sign(data)
    text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    options.datei.write_text(text, encoding="utf-8", newline="\n")
    print(f"{options.datei.name}: {len(data['components'])} Bestandteile")
    for title, names in missing.items():
        shown = ", ".join(names[:20]) + (" …" if len(names) > 20 else "")
        print(f"::warning::{options.datei.name}: {title} fehlt bei {len(names)}: {shown}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
