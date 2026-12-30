"""draw.io im Windows-Paket und im Docker-Image: Auswahl, Prüfsumme, Ablage."""

from __future__ import annotations

import importlib.util
import io
import json
import re
import tarfile
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).parent.parent.parent
DEPLOY = ROOT / "deploy"
PIN = json.loads((DEPLOY / "drawio.json").read_text(encoding="utf-8"))


def fetcher() -> ModuleType:
    spec = importlib.util.spec_from_file_location("fetch_drawio", DEPLOY / "fetch_drawio.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_pin_names_version_and_checksum() -> None:
    assert re.fullmatch(r"\d+\.\d+\.\d+", PIN["version"])
    assert re.fullmatch(r"[0-9a-f]{64}", PIN["sha256"])
    assert PIN["url"].startswith("https://codeload.github.com/jgraph/drawio/")


def test_selection_leaves_out_what_is_not_needed() -> None:
    wanted = fetcher().wanted
    assert wanted("js/app.min.js", PIN)
    assert wanted("img/lib/azure2/compute/Virtual_Machine.svg", PIN)
    assert wanted("img/LICENSE", PIN)
    assert not wanted("js/integrate.min.js", PIN)
    assert not wanted("templates/network/a.xml", PIN)
    assert not wanted("img/lib/atlassian/x.svg", PIN)


def test_a_wrong_checksum_writes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    module = fetcher()
    archive = io.BytesIO()
    with tarfile.open(fileobj=archive, mode="w:gz") as tar:
        entry = tarfile.TarInfo(f"drawio-{PIN['version']}/{PIN['webapp']}index.html")
        entry.size = 6
        tar.addfile(entry, io.BytesIO(b"falsch"))
    monkeypatch.setattr(
        module.urllib.request, "urlopen", lambda url, timeout: io.BytesIO(archive.getvalue())
    )
    assert module.main(tmp_path / "ziel") == 1
    assert not (tmp_path / "ziel").exists()


def test_package_and_image_bring_the_folder() -> None:
    build = (DEPLOY / "windows-iis" / "build-package.ps1").read_text(encoding="utf-8-sig")
    install = (DEPLOY / "windows-iis" / "install.ps1").read_text(encoding="utf-8-sig")
    docker = (DEPLOY / "docker" / "Dockerfile").read_text(encoding="utf-8")
    assert r"deploy\fetch_drawio.py" in build
    assert install.count('"drawio"') == 2
    assert "COPY --from=build /opt/drawio /opt/drawio" in docker
    assert "DRAWIO_DIR=/opt/drawio" in docker
