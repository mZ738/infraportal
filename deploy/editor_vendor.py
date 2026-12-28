"""Fremde JavaScript-Module der Editoren: holen und prüfen.

Zwei Editoren bauen auf fremden Modulen:

- Dokumentation (src/infraportal/docs/static/wysiwyg.js): ProseMirror und markdown-it,
  Manifest deploy/editor-vendor.json, Dateien unter src/infraportal/docs/static/vendor/.
- Git (src/infraportal/git/static/code-editor.js, seit 3.64.0): CodeMirror, Manifest
  deploy/codeeditor-vendor.json, Dateien unter src/infraportal/git/static/vendor/.

Das Portal hat keinen Build-Schritt für JavaScript. Deshalb liegen die Module unverändert im Repo,
je Modul genau eine Datei mit der Version im Namen. Geändert wird nur eines: Importe wie
``from 'prosemirror-model'`` zeigen auf die Nachbardatei
(``from './prosemirror-model-1.25.13.js'``), weil ein Browser nackte Paketnamen nicht auflöst.
Bei Paketen mit Bereich wird aus ``@codemirror/view`` die Datei ``codemirror-view-<Version>.js``.
Braucht ein Editor mehrere Dateien aus einem Paket, nennt ``als`` je Eintrag den Pfad, unter dem
sie importiert wird
(``@codemirror/legacy-modes/mode/yaml``).

    python deploy/editor_vendor.py --check     prüft die Dateien im Repo gegen die Manifeste
    python deploy/editor_vendor.py --holen     lädt die Pakete aus der npm-Registry (Prüfsumme
                                                des Pakets aus dem Manifest), schreibt die Dateien,
                                                trägt deren SHA-256 ins Manifest ein, löscht Dateien
                                                alter Versionen und zieht die Dateinamen in den
                                                Editoren nach (Importe, Stylesheets)
    python deploy/editor_vendor.py --pins      prüft ``integrity`` gegen die Registry, Exit 1 bei
                                                Abweichung; mit ``--write`` eintragen

Neue Version (seit 3.64.0 öffnet Renovate dafür einen Pull Request, der nur ``version`` hebt):
``--pins --write``, dann ``--holen``, dann ``python deploy/software_liste.py``. Im Pull Request
von Renovate erledigt das der Workflow ``monitoring-pins.yml``. Ein neues Paket: Eintrag mit
Name, Version und Lizenz anlegen, dieselben drei Schritte, Lizenz in deploy/software-liste.json
prüfen.

``integrity`` kommt bei ``--pins --write`` aus der Registry, also von derselben Stelle wie das
Paket. Das schützt nicht vor einer Version, die schon beim Veröffentlichen manipuliert war, aber
davor, dass sich eine einmal eingetragene Version später ändert: npm erlaubt kein Überschreiben,
und ``--holen`` prüft jedes Paket gegen den Wert im Manifest.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import re
import sys
import tarfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = ROOT / "deploy" / "editor-vendor.json"
TARGET = ROOT / "src" / "infraportal" / "docs" / "static" / "vendor"
CODE_MANIFEST = ROOT / "deploy" / "codeeditor-vendor.json"
CODE_TARGET = ROOT / "src" / "infraportal" / "git" / "static" / "vendor"
# Je Editor: Manifest, Ordner der Dateien und die Dateien, die sie mit Namen laden.
SETS = (
    (
        MANIFEST,
        TARGET,
        (TARGET.parent / "wysiwyg.js", TARGET.parent.parent / "templates" / "edit.html"),
    ),
    (CODE_MANIFEST, CODE_TARGET, (CODE_TARGET.parent / "code-editor.js",)),
)
REGISTRY = "https://registry.npmjs.org"
# Nicht nach einem Anführungszeichen: In mode/python.js steht "import" als Wort einer Liste.
_IMPORT = re.compile(r"""(?<!['"])(\bfrom\s*|\bimport\s*)(['"])([^'"./][^'"]*)\2""")


def load(manifest: Path = MANIFEST) -> dict:
    return json.loads(manifest.read_text(encoding="utf-8"))


def _save(manifest: Path, data: dict) -> None:
    """Manifest schreiben; die Zeilenenden der Datei bleiben (editor-vendor.json hat CRLF)."""
    crlf = b"\r\n" in manifest.read_bytes() if manifest.exists() else False
    text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    manifest.write_bytes((text.replace("\n", "\r\n") if crlf else text).encode("utf-8"))


def specifier(entry: dict[str, str]) -> str:
    """Der Name, unter dem die Datei importiert wird."""
    return entry.get("als") or entry["name"]


def file_name(entry: dict[str, str]) -> str:
    suffix = Path(entry["datei"]).suffix
    base = specifier(entry).lstrip("@").replace("/", "-")
    return f"{base}-{entry['version']}{'.css' if suffix == '.css' else '.js'}"


def rewrite(source: str, names: dict[str, str], where: str) -> str:
    """Nackte Paketnamen in Importen durch die Nachbardatei ersetzen; unbekannte sind ein Fehler."""

    def swap(match: re.Match[str]) -> str:
        name = match.group(3)
        if name not in names:
            raise SystemExit(f"{where}: Import von {name!r} steht nicht im Manifest")
        return f"{match.group(1)}{match.group(2)}./{names[name]}{match.group(2)}"

    return _IMPORT.sub(swap, source)


def _member(blob: bytes, path: str) -> bytes:
    with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as tar:
        handle = tar.extractfile(f"package/{path}")
        if handle is None:
            raise SystemExit(f"{path}: nicht im Paket")
        return handle.read()


def _download(entry: dict[str, str]) -> bytes:
    name, version = entry["name"], entry["version"]
    url = f"{REGISTRY}/{name}/-/{name.rsplit('/', 1)[-1]}-{version}.tgz"
    with urllib.request.urlopen(url, timeout=120) as response:  # noqa: S310 (feste Adresse)
        blob = response.read()
    algorithm, expected = entry["integrity"].split("-", 1)
    found = base64.b64encode(hashlib.new(algorithm, blob).digest()).decode()
    if found != expected:
        raise SystemExit(f"{name} {version}: Prüfsumme des Pakets passt nicht zum Manifest")
    return blob


def retarget(source: str, entries: list[dict[str, str]]) -> str:
    """Dateinamen anderer Versionen in einem Editor auf die Version im Manifest setzen."""
    for entry in entries:
        name = file_name(entry)
        suffix = name.rsplit(".", 1)[1]
        base = name[: -len(f"-{entry['version']}.{suffix}")]
        pattern = re.compile(rf"(?<![\w.-]){re.escape(base)}-\d[0-9A-Za-z.+-]*?\.{suffix}\b")
        source = pattern.sub(name, source)
    return source


def _fetch_set(manifest: Path, target: Path, users: tuple[Path, ...]) -> None:
    data = load(manifest)
    names = {specifier(e): file_name(e) for e in data["module"]}
    target.mkdir(parents=True, exist_ok=True)
    blobs: dict[str, bytes] = {}
    for group in ("module", "stile"):
        for entry in data.get(group, []):
            key = f"{entry['name']}@{entry['version']}"
            blob = blobs.get(key) or _download(entry)
            blobs[key] = blob
            raw = _member(blob, entry["datei"])
            if group == "module":
                text = rewrite(raw.decode("utf-8"), names, specifier(entry))
                raw = text.replace("\r\n", "\n").encode("utf-8")
            (target / file_name(entry)).write_bytes(raw)
            entry["sha256"] = hashlib.sha256(raw).hexdigest()
            print(f"{file_name(entry)}  {len(raw)} Bytes")
    _save(manifest, data)
    entries = [*data["module"], *data.get("stile", [])]
    wanted = {file_name(entry) for entry in entries}
    for old in sorted(p for p in target.iterdir() if p.is_file() and p.name not in wanted):
        old.unlink()
        print(f"gelöscht: {old.name}")
    for user in users:
        before = user.read_bytes()
        after = retarget(before.decode("utf-8"), entries).encode("utf-8")
        if after != before:
            user.write_bytes(after)
            print(f"nachgezogen: {user.relative_to(ROOT).as_posix()}")


def fetch() -> int:
    for manifest, target, users in SETS:
        _fetch_set(manifest, target, users)
    return 0


def _registry_integrity(name: str, version: str) -> str:
    url = f"{REGISTRY}/{name}/{version}"
    with urllib.request.urlopen(url, timeout=60) as response:  # noqa: S310 (feste Adresse)
        return json.load(response)["dist"]["integrity"]


def pins(write: bool) -> int:
    """``integrity`` je Paket und Version mit der Registry abgleichen, bei ``write`` eintragen."""
    differ = 0
    for manifest, _target, _users in SETS:
        data = load(manifest)
        known: dict[tuple[str, str], str] = {}
        for group in ("module", "stile"):
            for entry in data.get(group, []):
                key = (entry["name"], entry["version"])
                if key not in known:
                    known[key] = _registry_integrity(*key)
                if entry.get("integrity") != known[key]:
                    differ += 1
                    print(f"{entry['name']} {entry['version']}: integrity weicht ab")
                    entry["integrity"] = known[key]
        if write:
            _save(manifest, data)
    if not differ:
        print("integrity: alle Pakete passen zur Registry")
    return 0 if write or not differ else 1


def _check_set(manifest: Path, target: Path) -> list[str]:
    data = load(manifest)
    wanted = {}
    for group in ("module", "stile"):
        for entry in data.get(group, []):
            wanted[file_name(entry)] = entry.get("sha256", "")
    where = target.relative_to(ROOT).as_posix()
    problems = []
    for name, digest in sorted(wanted.items()):
        path = target / name
        if not path.is_file():
            problems.append(f"fehlt: {where}/{name}")
        elif hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            problems.append(f"weicht vom Manifest ab: {where}/{name}")
    present = {p.name for p in target.iterdir() if p.is_file()} if target.is_dir() else set()
    problems += [
        f"steht nicht im Manifest: {where}/{name}" for name in sorted(present - set(wanted))
    ]
    if not problems:
        print(f"{where}: {len(wanted)} Dateien passen zum Manifest")
    return problems


def check() -> int:
    problems = [line for manifest, target, _ in SETS for line in _check_set(manifest, target)]
    for line in problems:
        print(line)
    return 1 if problems else 0


def main(argv: list[str]) -> int:
    if argv == ["--holen"]:
        return fetch()
    if argv and argv[0] == "--pins" and set(argv[1:]) <= {"--write"}:
        return pins("--write" in argv)
    if argv in ([], ["--check"]):
        return check()
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
