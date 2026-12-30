"""Die Stückliste eines Releases: vollständig, nur mit belegten Angaben, unterschrieben."""

from __future__ import annotations

import base64
import importlib.util
import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent.parent


def _module():
    spec = importlib.util.spec_from_file_location("stueckliste", ROOT / "deploy" / "stueckliste.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


LISTE = _module()
QUELLEN = LISTE.quellen
DATA = json.loads(LISTE.DATA.read_text(encoding="utf-8"))
SUM = "h1:" + base64.b64encode(bytes(range(32))).decode()


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Ohne Netz: Jede Quelle antwortet nicht, außer ein Test gibt Antworten vor."""
    answers: dict[str, bytes] = {}
    monkeypatch.setattr(QUELLEN, "fetch", lambda url: answers.get(url))
    return answers


def _go_program(path: Path, lines: str) -> None:
    def text(value: bytes) -> bytes:
        size, head = len(value), b""
        while size >= 0x80:
            head += bytes([size & 0x7F | 0x80])
            size >>= 7
        return head + bytes([size]) + value

    info = b"\xff Go buildinf:" + bytes([8, 2]) + bytes(16)
    frame = b"#" * 16
    path.parent.mkdir(parents=True, exist_ok=True)
    data = b"MZ" + bytes(500) + info + text(b"go1.27.5") + text(frame + lines.encode() + frame)
    path.write_bytes(data + bytes(50))


def _bom(components: list[dict], edges: dict[str, list[str]]) -> dict:
    return {
        "bomFormat": "CycloneDX",
        "specVersion": "1.6",
        "metadata": {
            "tools": {"components": [{"type": "application", "name": "trivy"}]},
            "component": {"bom-ref": "top", "type": "application", "name": "/home/runner/paket"},
        },
        "components": components,
        "dependencies": [{"ref": ref, "dependsOn": to} for ref, to in edges.items()],
    }


def _go_bom() -> dict:
    main = "github.com/grafana/grafana"
    program = "monitoring/grafana/bin/grafana.exe"
    components = [
        {"bom-ref": "exe", "type": "application", "name": program},
        {"bom-ref": "main", "type": "library", "name": main, "purl": f"pkg:golang/{main}"},
        {
            "bom-ref": "part",
            "type": "library",
            "name": f"{main}/pkg/plugins",
            "purl": f"pkg:golang/{main}/pkg/plugins",
        },
        *(
            {
                "bom-ref": name,
                "type": "library",
                "name": f"example.org/{name}",
                "version": "v1.0.0",
                "purl": f"pkg:golang/example.org/{name}@v1.0.0",
            }
            for name in ("summe", "datenbank", "ohne")
        ),
    ]
    children = ["part", "summe", "datenbank", "ohne"]
    edges = {"top": ["exe"], "exe": ["main"], "main": children, **{ref: [] for ref in children}}
    return _bom(components, edges)


def test_go_modules_are_read_from_the_program(tmp_path: Path) -> None:
    lines = f"path\tx\nmod\texample.org/a\t(devel)\ndep\texample.org/b\tv1.0.0\t{SUM}\n"
    lines += f"dep\texample.org/alt\tv1.0.0\n=>\texample.org/neu\tv2.0.0\t{SUM}\n"
    _go_program(tmp_path / "a.exe", lines)
    found = QUELLEN.go_modules(tmp_path / "a.exe")
    assert found["example.org/b", "v1.0.0"] == SUM
    assert found["example.org/neu", "v2.0.0"] == SUM
    assert QUELLEN.go_hash(SUM) == {"alg": "SHA-256", "content": bytes(range(32)).hex()}


def test_a_file_without_module_list_yields_nothing(tmp_path: Path) -> None:
    (tmp_path / "a.exe").write_bytes(b"MZ" + bytes(100))
    assert QUELLEN.go_modules(tmp_path / "a.exe") == {}


def test_go_hashes_come_from_program_then_database_then_file(tmp_path: Path, no_network) -> None:
    program = tmp_path / "monitoring/grafana/bin/grafana.exe"
    _go_program(program, f"dep\texample.org/summe\tv1.0.0\t{SUM}\n")
    other = "h1:" + base64.b64encode(bytes(32)).decode()
    answer = f"1\nexample.org/datenbank v1.0.0 {other}\n"
    no_network["https://sum.golang.org/lookup/example.org/datenbank@v1.0.0"] = answer.encode()
    data = _go_bom()
    bom = LISTE.Bom(data, tmp_path)
    LISTE.complete_go(bom, DATA)
    by_ref = bom.by_ref
    whole = QUELLEN.file_hash(program)
    assert by_ref["summe"]["hashes"][0]["content"] == bytes(range(32)).hex()
    assert by_ref["datenbank"]["hashes"][0]["content"] == bytes(32).hex()
    note = {"name": LISTE.HASH_OF, "value": "monitoring/grafana/bin/grafana.exe"}
    for ref in ("ohne", "part"):
        assert by_ref[ref]["hashes"] == [whole]
        assert note in by_ref[ref]["properties"]
    assert by_ref["exe"]["hashes"] == [whole]
    assert "properties" not in by_ref["exe"]
    grafana = LISTE.software_liste.versions()["monitoring:grafana"]
    assert {by_ref[ref]["version"] for ref in ("exe", "main", "part")} == {grafana}


def test_unknown_licenses_stay_open_and_are_reported(tmp_path: Path, no_network) -> None:
    """Kennt keine Quelle die Lizenz, wird keine erfunden."""
    base = "https://api.deps.dev/v3/systems/go/packages/example.org%2F"
    no_network[f"{base}summe/versions/v1.0.0"] = b'{"licenses": ["MIT"]}'
    no_network[f"{base}datenbank/versions/v1.0.0"] = b'{"licenses": ["non-standard"]}'
    bom = LISTE.Bom(_go_bom(), tmp_path)
    LISTE.complete_go_texts(bom, DATA)
    assert bom.by_ref["summe"]["licenses"] == [{"license": {"id": "MIT"}}]
    assert bom.by_ref["part"]["licenses"] == [{"license": {"id": "AGPL-3.0-only"}}]
    missing = LISTE.gaps(bom)["Lizenz"]
    assert "example.org/datenbank" in missing
    assert "example.org/ohne" in missing


@pytest.mark.parametrize("kind", ["windows", "docker"])
def test_listed_components_are_complete(tmp_path: Path, kind: str) -> None:
    """Jeder Eintrag aus der Softwareliste kommt mit Version, Lizenz, Hersteller und Kennung an."""
    for item in DATA["bestandteile"]:
        if kind in item.get("datei", {}):
            path = tmp_path / item["datei"][kind].replace("[0-9]*", "15").replace("*", "15")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"x")
    bom = LISTE.Bom(_bom([], {"top": []}), tmp_path)
    LISTE.head(bom, kind, "1.2.3")
    LISTE.add_listed(bom, kind, DATA)
    LISTE.add_editors(bom)
    names = [entry["name"] for entry in bom.components]
    assert {"Python", "SQLite", "draw.io", "@codemirror/view", "prosemirror-view"} <= set(names)
    assert ("PowerShell" in names) is (kind == "docker")
    # Die Prüfsummen der beiden Symbolpakete kämen aus dem Netz.
    assert LISTE.gaps(bom) == {"Prüfsumme": ["@phosphor-icons/core", "lucide-static"]}
    assert sorted(bom.edges["top"]) == sorted(entry["bom-ref"] for entry in bom.components)


def test_wheel_libraries_belong_to_the_shipped_tesserocr() -> None:
    """Neue Version von tesserocr: Versionen und Lizenzen in stueckliste.json nachtragen."""
    assert DATA["wheel"]["stand"] == LISTE.software_liste.versions()["ocr:tesserocr"]


def test_wheel_versions_are_not_claimed_for_another_release(tmp_path: Path) -> None:
    (tmp_path / DATA["wheel"]["ordner"]["windows"]).mkdir(parents=True)
    wheel = {"bom-ref": "w", "type": "library", "name": "tesserocr", "version": "0.0.1"}
    bom = LISTE.Bom(_bom([wheel], {"top": ["w"], "w": []}), tmp_path)
    LISTE.add_wheel(bom, "windows", DATA)
    added = [entry for entry in bom.components if entry is not wheel]
    assert len(added) == len(DATA["wheel"]["windows"])
    assert {entry["version"] for entry in added} == {LISTE.UNKNOWN}
    assert len(bom.edges["w"]) == len(added)


def test_makers_carry_no_mail_address() -> None:
    maker = LISTE._python_maker
    empty = dict.fromkeys(("Author", "Author-email", "Maintainer", "Maintainer-email"))
    both = {**empty, "Author-email": '"A. Beispiel" <a@example.org>, B <b@example.org>'}
    assert maker(both, "") == "A. Beispiel, B"
    only_mail = {**empty, "Author": "a@example.org"}
    assert maker(only_mail, "https://github.com/konto/paket") == "konto"


def test_license_forms() -> None:
    assert LISTE.license_entry("MIT") == [{"license": {"id": "MIT"}}]
    assert LISTE.license_entry("MIT OR ISC") == [{"expression": "MIT OR ISC"}]
    assert LISTE.license_entry("Public Domain") == [{"license": {"name": "Public Domain"}}]
    both = LISTE.license_entries(["MIT", "ISC OR 0BSD"])
    assert both == [{"expression": "MIT AND (ISC OR 0BSD)"}]


def test_module_owner() -> None:
    assert LISTE.go_owner("github.com/konto/paket/v2") == "konto"
    assert LISTE.go_owner("gopkg.in/yaml.v3") == "go-yaml"
    assert LISTE.go_owner("gopkg.in/konto/paket.v1") == "konto"
    assert LISTE.go_owner("example.org/paket") == "example.org"


@pytest.mark.skipif(not shutil.which("openssl"), reason="openssl fehlt")
def test_signature_covers_the_whole_file(tmp_path: Path) -> None:
    data = _bom([], {"top": []}) | {"note": "Zähler\n„1“"}
    LISTE.sign(data)
    value = data["signature"].pop("value")
    raw = base64.urlsafe_b64decode(data["signature"]["publicKey"]["x"] + "=")
    files = {name: tmp_path / name for name in ("key", "text", "value")}
    # Kopf eines öffentlichen Ed25519-Schlüssels im Format DER.
    files["key"].write_bytes(bytes.fromhex("302a300506032b6570032100") + raw)
    files["value"].write_bytes(base64.urlsafe_b64decode(value + "=="))

    def valid() -> bool:
        files["text"].write_bytes(LISTE.canonical_bytes(data))
        command = ["openssl", "pkeyutl", "-verify", "-rawin", "-pubin", "-keyform", "DER"]
        command += ["-inkey", files["key"], "-in", files["text"], "-sigfile", files["value"]]
        return subprocess.run(command, capture_output=True, check=False).returncode == 0  # noqa: S603

    assert valid()
    data["note"] = "geändert"
    assert not valid()


def test_release_completes_before_attesting() -> None:
    """Der Herkunftsnachweis muss für die ergänzten Dateien gelten."""
    text = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    steps = ["scan-type: rootfs", "deploy/stueckliste.py --art windows", "subject-path:"]
    places = [text.index(step) for step in steps]
    assert places == sorted(places)
    assert text.index("--art docker") < text.index("subject-path:")
