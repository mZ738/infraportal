"""Erzeugt die Softwareliste: alle Software, die das Portal braucht und mitbringt.

    python deploy/software_liste.py            # src/infraportal/lizenzen/ neu schreiben
    python deploy/software_liste.py --check    # nur prüfen, Exit 1 bei Abweichung

Zweck, Lizenz und Quelle je Eintrag stehen in deploy/software-liste.json. Die Versionen stehen
dort nicht: Sie kommen aus den Dateien, nach denen die Pakete gebaut werden (requirements.txt,
deploy/sqlite.json, deploy/monitoring-bundle.json, deploy/iis-modules.json, Dockerfile,
build-package.ps1, deploy/handbuch/requirements.txt, deploy/texterkennung/requirements.txt,
deploy/tessdata.json, deploy/drawio.json). So kann die Liste keine andere Version nennen als die
ausgelieferte.

Nach jeder neuen, entfallenen oder gehobenen Software einmal laufen lassen. Der Test
tests/auslieferung/test_software_liste.py scheitert, solange Liste und Quellen auseinanderlaufen.
Die Liste ist zugleich Anhang des Betriebshandbuchs (deploy/handbuch.py).
"""

from __future__ import annotations

import json
import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "deploy" / "software-liste.json"
TARGET = ROOT / "src" / "infraportal" / "lizenzen" / "software-liste.md"
_PIN = re.compile(r"^(?P<name>[A-Za-z0-9._-]+)==(?P<version>[^\s;\\]+)")


def canonical(name: str) -> str:
    """Paketname in der Schreibweise von PyPI (PEP 503)."""
    return re.sub(r"[-_.]+", "-", name).lower()


def pinned(path: Path) -> dict[str, str]:
    """Paket und Version je Zeile ``name==version`` einer Anforderungsdatei."""
    found = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        match = _PIN.match(line.strip())
        if match:
            found[match["name"]] = match["version"]
    return found


def direct_dependencies() -> set[str]:
    """Die Pakete, die das Portal selbst nennt (pyproject.toml), kanonisch geschrieben."""
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    return {
        canonical(re.split(r"[<>=!~;\[ ]", entry, maxsplit=1)[0])
        for entry in project["dependencies"]
    }


def _search(path: Path, pattern: str) -> re.Match[str]:
    match = re.search(pattern, path.read_text(encoding="utf-8-sig"), re.MULTILINE)
    if not match:
        raise SystemExit(f"{path.relative_to(ROOT).as_posix()}: Muster {pattern!r} nicht gefunden")
    return match


def versions() -> dict[str, str]:
    """Die Versionen, auf die software-liste.json mit einem Schlüssel verweist."""
    deploy = ROOT / "deploy"
    image = _search(
        deploy / "docker" / "Dockerfile",
        r"^FROM python:(?P<tag>[^@\s]+)@sha256:(?P<digest>[0-9a-f]{64})\s*$",
    )
    found = {
        "windows-python": _search(
            deploy / "windows-iis" / "build-package.ps1",
            r'^\s*\[string\]\s*\$PythonVersion\s*=\s*"(?P<version>[0-9.]+)"',
        )["version"],
        "docker-python": f"{image['tag']} (Digest sha256:{image['digest'][:12]}…)",
        "sqlite": json.loads((deploy / "sqlite.json").read_text(encoding="utf-8"))["version"],
        "docker-pwsh": json.loads((deploy / "pwsh.json").read_text(encoding="utf-8"))["version"],
        "pssa": json.loads((deploy / "psscriptanalyzer.json").read_text(encoding="utf-8"))[
            "version"
        ],
    }
    bundle = json.loads((deploy / "monitoring-bundle.json").read_text(encoding="utf-8"))
    for component in bundle["components"]:
        found[f"monitoring:{component['name']}"] = component["version"]
    modules = json.loads((deploy / "iis-modules.json").read_text(encoding="utf-8"))
    for module in modules["modules"]:
        found[f"iis:{module['name']}"] = module["productVersion"]
    vendor = json.loads((deploy / "editor-vendor.json").read_text(encoding="utf-8"))
    # ProseMirror steht als ein Eintrag in der Liste, mit der Version von prosemirror-view.
    for module in vendor["module"]:
        if module["name"] in ("prosemirror-view", "markdown-it"):
            found[f"editor:{module['name']}"] = module["version"]
    code = json.loads((deploy / "codeeditor-vendor.json").read_text(encoding="utf-8"))
    # CodeMirror ebenso als ein Eintrag, mit der Version von @codemirror/view (seit 3.64.0).
    for module in code["module"]:
        if module["name"] == "@codemirror/view":
            found[f"codeeditor:{module['name']}"] = module["version"]
    for name, version in pinned(deploy / "handbuch" / "requirements.txt").items():
        found[f"bau:{name}"] = version
    # Texterkennung der Dokumentation: die abwählbare Bibliothek und ihre Sprachdaten.
    for name, version in pinned(deploy / "texterkennung" / "requirements.txt").items():
        found[f"ocr:{name}"] = version
    found["drawio"] = json.loads((deploy / "drawio.json").read_text(encoding="utf-8"))["version"]
    found["ocr:tessdata"] = json.loads((deploy / "tessdata.json").read_text(encoding="utf-8"))[
        "version"
    ]
    return found


def _cell(text: str) -> str:
    return text.replace("|", "\\|")


def _link(url: str) -> str:
    shown = re.sub(r"^https?://(www\.)?", "", url).rstrip("/")
    return f"[{shown}]({url})"


def _table(head: list[str], rows: list[list[str]]) -> list[str]:
    lines = ["| " + " | ".join(head) + " |", "|" + "|".join("---" for _ in head) + "|"]
    lines += ["| " + " | ".join(_cell(value) for value in row) + " |" for row in rows]
    return [*lines, ""]


def _sentence(text: str) -> str:
    return text if text.endswith((".", "!", "?")) else text + "."


def _python_rows(data: dict[str, dict[str, str]], pins: dict[str, str], names: list[str]):
    rows = []
    for name in names:
        entry = data[name]
        notes = [f"Nur unter {entry['nur']}."] if "nur" in entry else []
        notes += [entry["info"]] if entry.get("info") else []
        rows.append(
            [name, pins[name], entry["lizenz"], _sentence(entry["zweck"]), " ".join(notes),
             _link(entry["quelle"])]
        )  # fmt: skip
    return rows


def _resolved(entry: dict[str, str], known: dict[str, str]) -> str:
    return known.get(entry["version"], entry["version"])


def _rows(entries: list[dict[str, str]], known: dict[str, str], variant: bool = False):
    """Zeilen der Tabellen außerhalb der Python-Pakete; ``variant`` ergänzt Docker/Windows."""
    rows = []
    for entry in entries:
        notes = [f"Auslieferung: {entry['art']}."] if "art" in entry else []
        notes += [entry["info"]] if entry.get("info") else []
        row = [entry["name"], _resolved(entry, known)]
        row += [entry["wo"]] if variant else []
        row += [entry["lizenz"], _sentence(entry["zweck"]), " ".join(notes), _link(entry["quelle"])]
        rows.append(row)
    return rows


PERMISSIVE = frozenset(
    {
        "MIT", "MIT-0", "MIT-CMU", "ISC", "Apache-2.0", "BSD-2-Clause", "BSD-3-Clause",
        "PSF-2.0", "Public Domain", "Apache-2.0 OR BSD-3-Clause",
    }
)  # fmt: skip
"""Lizenzen ohne Auflagen über den Lizenzhinweis hinaus. Jede andere Lizenz braucht in
software-liste.json das Feld ``auflage``: was sie im Einsatz verlangt."""


def _all_entries(data: dict) -> list[tuple[str, dict[str, str]]]:
    found = list(data["python"].items())
    for group in GROUPS:
        found += [(entry["name"], entry) for entry in data[group]]
    return found


GROUPS = ("laufzeit", "windows", "monitoring", "daten", "bau")


def render() -> str:
    data = json.loads(DATA.read_text(encoding="utf-8"))
    pins = pinned(ROOT / "requirements.txt")
    known = versions()
    packages: dict[str, dict[str, str]] = data["python"]
    if set(packages) != set(pins):
        missing = sorted(set(pins) - set(packages))
        stale = sorted(set(packages) - set(pins))
        raise SystemExit(
            "deploy/software-liste.json passt nicht zu requirements.txt: "
            f"fehlt {missing}, überzählig {stale}"
        )
    direct = direct_dependencies()
    own = sorted((n for n in packages if canonical(n) in direct), key=str.lower)
    transitive = sorted((n for n in packages if canonical(n) not in direct), key=str.lower)

    out = [
        "# Softwareliste",
        "",
        "<!-- Erzeugt von deploy/software_liste.py aus deploy/software-liste.json und den",
        "     Versionsdateien. Nicht von Hand ändern: Quelle anpassen, Skript laufen lassen. -->",
        "",
        "Alle Software, die das Portal zum Laufen braucht und die mit dem Windows-Paket oder dem",
        "Docker-Image kommt oder von der Installation eingerichtet wird. Das Portal lädt im",
        "Betrieb nichts nach: Was hier steht, ist im Paket oder im Image enthalten. Ausnahme:",
        "die beiden IIS-Erweiterungen von Microsoft lädt man vor der ersten Installation selbst.",
        "",
        "Die Versionen gelten für genau den Stand des Portals, zu dem diese Liste gehört. Lizenzen",
        "der Python-Pakete stammen aus den Angaben der Pakete selbst.",
        "",
        "## Laufzeit",
        "",
    ]
    tail = ["Lizenz", "Zweck im Portal", "Hinweise", "Quelle"]
    out += _table(
        ["Software", "Version", "Variante", *tail], _rows(data["laufzeit"], known, variant=True)
    )
    out += [
        "## Python-Pakete",
        "",
        f"{len(pins)} Pakete, in beiden Varianten dieselben Versionen. Sie werden beim Bau mit",
        "Prüfsummen installiert (`requirements.txt`, `pip install --require-hashes`) und liegen",
        "fertig im Paket und im Image.",
        "",
        f"### Vom Portal direkt genutzt ({len(own)})",
        "",
    ]
    head = ["Paket", "Version", *tail]
    out += _table(head, _python_rows(packages, pins, own))
    out += [
        f"### Von diesen Paketen mitgebracht ({len(transitive)})",
        "",
    ]
    out += _table(head, _python_rows(packages, pins, transitive))
    out += [
        "## Nur Windows: IIS",
        "",
    ]
    out += _table(["Software", "Version", *tail], _rows(data["windows"], known))
    out += [
        "## Monitoring",
        "",
        "Eigenständige Programme neben dem Portal. Windows: Ordner `monitoring` im Paket, als",
        "geplante Aufgaben eingerichtet. Docker: eigene Container aus den offiziellen Images, in",
        "`docker-compose.yml` mit Version und Digest festgelegt.",
        "",
    ]
    out += _table(["Software", "Version", *tail], _rows(data["monitoring"], known))
    out += [
        "## Eingebettete Daten und Schriften",
        "",
    ]
    out += _table(["Bestandteil", "Version", *tail], _rows(data["daten"], known))
    out += [
        "## Nur beim Paketbau",
        "",
        "Werkzeuge, die das Betriebshandbuch als PDF erzeugen. Sie laufen beim Bau des Pakets und",
        "des Images und werden nicht ausgeliefert.",
        "",
    ]
    out += _table(["Paket", "Version", *tail], _rows(data["bau"], known))
    entries = _all_entries(data)
    plain = sum(1 for _, entry in entries if entry["lizenz"] in PERMISSIVE)
    out += [
        "## Lizenzen im Einsatz",
        "",
        f"Von {len(entries)} Einträgen stehen {plain} unter einer freizügigen Lizenz (MIT, BSD,",
        "Apache-2.0, PSF, ISC, gemeinfrei): Nutzung auch im Unternehmen ohne Vertrag und ohne",
        "Kosten, verlangt ist nur der Lizenzhinweis. Für keinen Eintrag ist ein eigener",
        "kostenpflichtiger Vertrag nötig. Die übrigen haben Auflagen oder Voraussetzungen:",
        "",
    ]
    out += _table(
        ["Software", "Lizenz", "Was sie verlangt"],
        [
            [name, entry["lizenz"], entry["auflage"]]
            for name, entry in entries
            if entry["lizenz"] not in PERMISSIVE
        ],
    )
    out += [
        "Nicht in dieser Liste stehen die Systeme, an die das Portal angebunden wird (Active",
        "Directory, Azure DevOps, Automic, Security Center, Mailserver): Sie werden nicht",
        "mitgeliefert und brauchen ihre eigenen Lizenzen. Diese Einordnung ist eine technische",
        "Übersicht und ersetzt keine rechtliche Prüfung.",
        "",
    ]
    out += [
        "## Pflege dieser Liste",
        "",
        "Die Liste wird erzeugt, nicht geschrieben:",
        "",
        "1. Neue oder entfallene Software in `deploy/software-liste.json` nachziehen: Zweck im",
        "   Portal, Lizenz, Quelle und, wenn die Lizenz nicht freizügig ist, was sie verlangt",
        "   (`auflage`). Versionen stehen dort nicht.",
        "2. `python deploy/software_liste.py` schreibt diese Datei neu.",
        "3. Die Tests in `tests/auslieferung/test_software_liste.py` scheitern, solange ein Paket",
        "   aus `requirements.txt` fehlt, eine Lizenz nicht zu den Angaben des installierten",
        "   Pakets passt oder diese Datei nicht dem erzeugten Stand entspricht.",
        "",
        "Lizenztexte und Pflichtangaben zu den ausgelieferten Programmen stehen in",
        "`THIRD_PARTY_NOTICES.md`.",
        "",
    ]
    return "\n".join(out)


def main(argv: list[str]) -> int:
    text = render()
    if "--check" in argv:
        current = TARGET.read_text(encoding="utf-8") if TARGET.exists() else ""
        if current.replace("\r\n", "\n") != text:
            print(f"{TARGET.name} ist nicht aktuell: python deploy/software_liste.py")
            return 1
        print(f"{TARGET.name} ist aktuell")
        return 0
    TARGET.write_text(text, encoding="utf-8", newline="\n")
    print(f"{TARGET.relative_to(ROOT).as_posix()} geschrieben")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
