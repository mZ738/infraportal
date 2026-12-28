"""Die fremden Module des Editors der Dokumentation passen zu ihrem Manifest."""

from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path

ROOT = Path(__file__).parent.parent.parent
MANIFEST = json.loads((ROOT / "deploy" / "editor-vendor.json").read_text(encoding="utf-8"))
STATIC = ROOT / "src" / "infraportal" / "docs" / "static"


def _module():
    spec = importlib.util.spec_from_file_location(
        "editor_vendor", ROOT / "deploy" / "editor_vendor.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


VENDOR = _module()


def test_vendored_files_match_the_manifest() -> None:
    """Jede Datei unter static/vendor steht mit ihrer Prüfsumme im Manifest, keine fehlt."""
    assert VENDOR.check() == 0


def test_the_editor_imports_exactly_the_vendored_versions() -> None:
    """Ein Versionssprung im Manifest ohne Anpassung im Editor (oder umgekehrt) fällt auf."""
    names = {VENDOR.file_name(entry) for entry in MANIFEST["module"]}
    script = (STATIC / "wysiwyg.js").read_text(encoding="utf-8")
    imported = set(re.findall(r'from "\./vendor/([^"]+)"', script))
    assert imported
    assert imported <= names
    sheets = {VENDOR.file_name(entry) for entry in MANIFEST["stile"]}
    page = (STATIC.parent / "templates" / "edit.html").read_text(encoding="utf-8")
    assert set(re.findall(r"/static/vendor/([^\"]+\.css)", page)) == sheets


def test_every_module_is_free_software_and_listed() -> None:
    """Nur MIT; die Softwareliste nennt beide mit der Version des Manifests."""
    assert {entry["lizenz"] for group in ("module", "stile") for entry in MANIFEST[group]} == {
        "MIT"
    }
    listed = (ROOT / "src" / "infraportal" / "lizenzen" / "software-liste.md").read_text(
        encoding="utf-8"
    )
    versions = {entry["name"]: entry["version"] for entry in MANIFEST["module"]}
    assert f"| markdown-it | {versions['markdown-it']} |" in listed
    assert f"| {versions['prosemirror-view']} |" in listed


def test_rewrite_points_bare_imports_at_the_neighbour_file() -> None:
    names = {"prosemirror-model": "prosemirror-model-1.0.0.js"}
    source = "import { Node } from 'prosemirror-model';\nimport x from \"./lokal.js\";\n"
    assert VENDOR.rewrite(source, names, "test") == (
        "import { Node } from './prosemirror-model-1.0.0.js';\nimport x from \"./lokal.js\";\n"
    )


CODE_MANIFEST = json.loads((ROOT / "deploy" / "codeeditor-vendor.json").read_text(encoding="utf-8"))
CODE_STATIC = ROOT / "src" / "infraportal" / "git" / "static"


def test_code_editor_imports_exactly_the_vendored_versions() -> None:
    """Der Code-Editor der Anwendung Git (seit 3.64.0) lädt nur Dateien aus seinem Manifest, und
    jede Datei dort wird gebraucht: direkt vom Editor oder von einem anderen Modul."""
    names = {VENDOR.file_name(entry) for entry in CODE_MANIFEST["module"]}
    script = (CODE_STATIC / "code-editor.js").read_text(encoding="utf-8")
    imported = set(re.findall(r'from "\./vendor/([^"]+)"', script))
    assert imported
    assert imported <= names
    used = set(imported)
    for name in names:
        source = (CODE_STATIC / "vendor" / name).read_text(encoding="utf-8")
        used |= set(re.findall(r"""from\s*['"]\./([^'"]+)['"]""", source))
    assert used == names


def test_code_editor_modules_are_mit_and_listed() -> None:
    assert {entry["lizenz"] for entry in CODE_MANIFEST["module"]} == {"MIT"}
    listed = (ROOT / "src" / "infraportal" / "lizenzen" / "software-liste.md").read_text(
        encoding="utf-8"
    )
    view = next(e for e in CODE_MANIFEST["module"] if e["name"] == "@codemirror/view")
    assert f"| {view['version']} |" in listed


def test_scoped_packages_get_flat_file_names() -> None:
    entry = {"name": "@codemirror/view", "version": "6.0.0", "datei": "dist/index.js"}
    assert VENDOR.file_name(entry) == "codemirror-view-6.0.0.js"
    mode = {
        **entry,
        "name": "@codemirror/legacy-modes",
        "als": "@codemirror/legacy-modes/mode/yaml",
    }
    assert VENDOR.file_name(mode) == "codemirror-legacy-modes-mode-yaml-6.0.0.js"


# --- Erkennung neuer Versionen durch Renovate (seit 3.64.0) ----------------------------------

RENOVATE = json.loads((ROOT / "renovate.json").read_text(encoding="utf-8"))


def _manager(pattern: str) -> dict:
    return next(m for m in RENOVATE["customManagers"] if pattern in m["managerFilePatterns"][0])


def test_renovate_finds_every_editor_module_with_its_version() -> None:
    manager = _manager("editor-vendor")
    files = [p.strip("/").replace("\\.", ".").strip("^$") for p in manager["managerFilePatterns"]]
    assert files == ["deploy/editor-vendor.json", "deploy/codeeditor-vendor.json"]
    # Renovate nutzt benannte Gruppen in JavaScript-Schreibweise.
    pattern = re.compile(manager["matchStrings"][0].replace("(?<", "(?P<"))
    for name in files:
        text = (ROOT / name).read_text(encoding="utf-8")
        data = json.loads(text)
        wanted = [
            (entry["name"], entry["version"])
            for group in ("module", "stile")
            for entry in data.get(group, [])
        ]
        found = [(m["depName"], m["currentValue"]) for m in pattern.finditer(text)]
        assert found == wanted


def test_renovate_reads_the_powershell_version() -> None:
    manager = _manager("pwsh")
    pin = json.loads((ROOT / "deploy" / "pwsh.json").read_text(encoding="utf-8"))
    text = (ROOT / "deploy" / "pwsh.json").read_text(encoding="utf-8")
    found = re.findall(manager["matchStrings"][0].replace("(?<", "(?P<"), text)
    assert found == [pin["version"]]
    extract = manager["extractVersionTemplate"].replace("(?<", "(?P<")
    assert re.match(extract, f"v{pin['version']}")["version"] == pin["version"]
    rule = next(r for r in RENOVATE["packageRules"] if r.get("groupName") == "PowerShell")
    allowed = re.compile(rule["allowedVersions"].strip("/"))
    assert allowed.match(pin["version"])
    assert not allowed.match("7.7.0")


def test_retarget_moves_editors_to_the_manifest_version() -> None:
    entries = [
        {"name": "@codemirror/view", "version": "6.50.0", "datei": "dist/index.js"},
        {"name": "prosemirror-view", "version": "1.50.0", "datei": "style/prosemirror.css"},
        {"name": "prosemirror-view", "version": "1.50.0", "datei": "dist/index.js"},
    ]
    source = (
        'import { EditorView } from "./vendor/codemirror-view-6.44.3.js";\n'
        'import x from "./vendor/prosemirror-view-1.44.3.js";\n'
        '<link href="/static/vendor/prosemirror-view-1.44.3.css?v=1">\n'
        'import y from "./vendor/prosemirror-view-extra-1.0.0.js";\n'
    )
    assert VENDOR.retarget(source, entries) == (
        'import { EditorView } from "./vendor/codemirror-view-6.50.0.js";\n'
        'import x from "./vendor/prosemirror-view-1.50.0.js";\n'
        '<link href="/static/vendor/prosemirror-view-1.50.0.css?v=1">\n'
        'import y from "./vendor/prosemirror-view-extra-1.0.0.js";\n'
    )


def _pwsh_pins():
    spec = importlib.util.spec_from_file_location("pwsh_pins", ROOT / "deploy" / "pwsh_pins.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_pwsh_checksum_is_read_from_the_release_list() -> None:
    pins = _pwsh_pins()
    listing = (
        f"{'a' * 64} *powershell-7.6.99-linux-arm64.tar.gz\r\n"
        f"{'B' * 64} *powershell-7.6.99-linux-x64.tar.gz\r\n"
        f"{'c' * 64} *powershell-7.6.99-linux-x64-fxdependent.tar.gz\r\n"
    )
    raw = b"\xff\xfe" + listing.encode("utf-16-le")
    assert pins.sums_from_list(pins.decode(raw), "7.6.99") == {"linux-x64": "b" * 64}


def test_pwsh_missing_version_changes_nothing() -> None:
    import pytest

    with pytest.raises(ValueError, match=r"steht nicht in hashes\.sha256"):
        _pwsh_pins().sums_from_list(f"{'a' * 64} *powershell-7.6.1-linux-x64.tar.gz\n", "7.6.2")


def test_pwsh_archive_address_follows_the_version() -> None:
    spec = importlib.util.spec_from_file_location("fetch_pwsh", ROOT / "deploy" / "fetch_pwsh.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.archive_url("7.6.11") == (
        "https://github.com/PowerShell/PowerShell/releases/download/v7.6.11/"
        "powershell-7.6.11-linux-x64.tar.gz"
    )
