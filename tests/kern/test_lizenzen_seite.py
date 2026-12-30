"""Seite „Lizenzen“ (seit 3.58.0): Link in der Fußzeile, Lizenz des Portals, Softwareliste."""

from __future__ import annotations

import re
import tomllib
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infraportal import __version__, notices
from infraportal.config import load_settings

from ..conftest import base_env, login, make_client

ROOT = Path(__file__).parent.parent.parent
ADDRESS = "/info/licenses"


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    with make_client(load_settings(base_env(tmp_path))) as client:
        yield client


def test_files_are_in_the_package() -> None:
    assert (notices.FOLDER / notices.SOFTWARE_LIST).is_file()
    assert (notices.FOLDER / notices.THIRD_PARTY).is_file()
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert "lizenzen/*.md" in project["tool"]["setuptools"]["package-data"]["infraportal"]


def test_own_license_comes_with_the_installation() -> None:
    text = notices.own_license()
    assert text.startswith("MIT License")
    assert "Copyright (c)" in text
    assert text == (ROOT / "LICENSE").read_text(encoding="utf-8").strip()


def test_image_build_takes_the_license_along() -> None:
    """Ohne die Datei im Bau fehlt die Lizenz in den Metadaten, die Seite zeigt sie dann nicht."""
    dockerfile = (ROOT / "deploy" / "docker" / "Dockerfile").read_text(encoding="utf-8")
    copies = [line.split() for line in dockerfile.splitlines() if line.startswith("COPY ")]
    assert any("LICENSE" in words and "pyproject.toml" in words for words in copies)
    ignored = (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
    assert "LICENSE" not in ignored


def test_footer_links_the_page(client: TestClient) -> None:
    login(client)
    assert f'<a href="{ADDRESS}">Lizenzen</a></footer>' in client.get("/info").text.replace(
        ' · <a href="/about">Hinweise</a>', ""
    )


def test_page_shows_all_three_parts(client: TestClient) -> None:
    login(client)
    page = client.get(ADDRESS)
    assert page.status_code == 200
    text = page.text
    assert "MIT License" in text
    assert "<h2>Softwareliste</h2>" in text
    assert "<h2>Fremde Bestandteile</h2>" in text
    assert "Lizenzen im Einsatz" in text
    assert "GNU Affero General Public License" in text
    assert "&lt;!--" not in text
    assert "Erzeugt von deploy/software_liste.py" not in text


def test_license_texts_are_folded_and_the_software_list_stays_open(client: TestClient) -> None:
    """Seit 2026-12-23: Name, Version und Lizenzart in der Zeile, der Volltext bei Klick."""
    login(client)
    text = client.get(ADDRESS).text
    own = text[text.index('id="portal"') : text.index('id="softwareliste"')]
    assert '<details class="license-text">' in own
    assert "· MIT License</span>" in own
    assert own.index("<summary>") < own.index('<pre class="code">') < own.index("</details>")
    software = text[text.index('id="softwareliste"') : text.index('id="fremde-bestandteile"')]
    assert "<details" not in software
    assert '<table class="api">' in software
    third = text[text.index('id="fremde-bestandteile"') :]
    assert third.count('<details class="license-text">') == third.count("</details>") >= 3
    assert " open" not in "".join(
        part.split(">", 1)[0] for part in text.split("<details")[1:] if "license-text" in part
    )


def test_render_folds_each_section_with_its_license_kind() -> None:
    html = str(
        notices.render(
            "# Titel\n\nVorweg.\n\n## Gruppe\n\n### Paket A (`a` 1.2.3)\n\nMIT License\n\n"
            "Copyright <b>\n\n### Paket B\n\nOhne Lizenzzeile.\n\n## Danach\n\nText.\n",
            fold_texts=True,
        )
    )
    assert (
        '<details class="license-text">\n<summary>Paket A (<code>a</code> 1.2.3)'
        ' <span class="muted license-kind">· MIT License</span></summary>' in html
    )
    assert '<details class="license-text">\n<summary>Paket B</summary>' in html
    assert html.count("<details") == html.count("</details>") == 2
    assert html.index("</details>", html.index("Paket B")) < html.index("<h3>Danach</h3>")
    assert "Copyright &lt;b&gt;" in html
    assert "<h4>" not in html
    assert "<details" not in str(notices.render("### Paket A\n\nMIT License\n"))


def test_open_without_login_but_without_versions(client: TestClient) -> None:
    """Die Anmeldeseite verrät den Stand des Portals nicht, also auch diese Seite nicht."""
    assert f'<a href="{ADDRESS}">Lizenzen</a>' in client.get("/login").text
    page = client.get(ADDRESS, follow_redirects=False)
    assert page.status_code == 200
    text = page.text
    assert '<a href="/login">Zur Anmeldung</a>' in text
    assert 'href="/info"' not in text
    for kept in ("MIT License", "fastapi", "LGPL-3.0", "github.com/fastapi/fastapi", "ProseMirror"):
        assert kept in text
    assert "<th>Version</th>" not in text
    pins = re.findall(
        r"^[\w.\-\[\]]+==([^\s;]+)", (ROOT / "requirements.txt").read_text("utf-8"), re.MULTILINE
    )
    assert len(pins) > 30
    assert not [pin for pin in (*pins, __version__) if pin.count(".") >= 2 and pin in text]


def test_shortened_page_keeps_every_software_and_link(client: TestClient) -> None:
    public = client.get(ADDRESS).text
    login(client)
    full = client.get(ADDRESS).text
    assert "<th>Version</th>" in full
    assert public.count("<tr>") == full.count("<tr>")
    assert public.count('<details class="license-text">') == full.count(
        '<details class="license-text">'
    )
    links = set(re.findall(r'href="(https://[^"]+)"', public))
    assert links
    assert links <= set(re.findall(r'href="(https://[^"]+)"', full))


def test_versions_without_login_when_an_admin_shows_them(tmp_path: Path) -> None:
    env = {**base_env(tmp_path), "LOGIN_SHOW_VERSION": "true"}
    with make_client(load_settings(env)) as client:
        assert "<th>Version</th>" in client.get(ADDRESS).text


def test_render_keeps_text_safe_and_drops_dead_links() -> None:
    html = str(
        notices.render(
            "# Titel\n\n<script>x</script> [Datei](docs/x.md) und [Quelle](https://example.com/a)\n\n"
            "| A | B |\n|---|---|\n| 1 | `c` |\n"
        )
    )
    assert "<h2>Titel</h2>" in html
    assert "<script>" not in html
    assert "docs/x.md" not in html
    assert "Datei" in html
    assert '<a href="https://example.com/a" rel="noopener noreferrer">Quelle</a>' in html
    assert '<div class="table-scroll">\n<table class="api">' in html
    assert html.count("</div>") == 1
