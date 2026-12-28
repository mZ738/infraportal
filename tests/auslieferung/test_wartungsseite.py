"""Seit 4.6.0: Wartungsseite für IIS (HTTP 502) und für einen Proxy vor dem Docker-Container."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).parent.parent.parent
PAGE = ROOT / "deploy/wartung/wartung.html"
IIS = ROOT / "deploy/windows-iis"


def test_page_stands_alone() -> None:
    """Das Portal läuft nicht, wenn die Seite gebraucht wird: keine Datei von dort, nichts aus
    dem Internet, nur ASCII (Umlaute als Entitäten), und sie lädt sich selbst neu."""
    raw = PAGE.read_bytes()
    assert raw.isascii()
    text = raw.decode("ascii")
    assert '<meta http-equiv="refresh" content="15">' in text
    assert '<html lang="de">' in text
    assert not re.search(r"""(?:src|href)\s*=""", text)
    assert "@import" not in text
    assert "url(" not in text
    assert "Das Portal ist gleich wieder da" in text


def test_iis_shows_it_for_502_only() -> None:
    template = (IIS / "web.config.template").read_text("utf-8")
    block = re.search(r"<httpErrors .*?</httpErrors>", template, re.DOTALL)
    assert block
    # Auto: Antworten des Portals selbst (404-Seite, 503 bei belegter Datenbank) bleiben.
    assert re.findall(r"<[^!/][^>]*>", block.group(0)) == [
        '<httpErrors errorMode="Custom" existingResponse="Auto">',
        '<remove statusCode="502" />',
        '<error statusCode="502" path="wartung.html" responseMode="File" />',
    ]


def test_installer_and_package_carry_the_page() -> None:
    install = (IIS / "install.ps1").read_text("utf-8-sig")
    required = re.search(r"foreach \(\$required in ([^)]*)\)", install)
    assert required
    assert '"wartung.html"' in required.group(1)
    copied = re.search(r'foreach \(\$file in ("install\.ps1"[^)]*)\)', install)
    assert copied
    assert '"wartung.html"' in copied.group(1)
    assert (
        'Copy-Item -Path (Join-Path $packageRoot "wartung.html") '
        '-Destination (Join-Path $SiteDirectory "wartung.html") -Force'
    ) in install
    build = (IIS / "build-package.ps1").read_text("utf-8-sig")
    assert 'Copy-Item -Path (Join-Path $PSScriptRoot "..\\wartung\\wartung.html")' in build


def test_nginx_answers_503_with_the_page() -> None:
    conf = (ROOT / "deploy/wartung/nginx.conf").read_text("utf-8")
    assert "error_page 503 /wartung.html;" in conf
    assert "return 503;" in conf
    assert "add_header Retry-After 30 always;" in conf
