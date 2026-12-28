"""Git, Editor (3.65.0): BOM für PowerShell, Hinweis auf Zugangsdaten, Vorschau, Entwurf."""

from __future__ import annotations

import codecs
import re

import pytest
from fastapi.testclient import TestClient

from infraportal.docs.store import diff as docs_diff
from infraportal.git.credentials import report, scan
from infraportal.git.store import line_diff
from infraportal.git.web.edit import bom_offer, describe, new_file_format, to_bytes

from .test_seiten import World, as_user, create, upload, world  # noqa: F401 (Fixture)

BOM = codecs.BOM_UTF8

# Erfundene Werte; keiner davon ist irgendwo gültig.
TREFFER = [
    ('$password = "Sommer2026!"', "Kennwort als Wert"),
    ("$dbPassword = 'abcd1234'", "Kennwort als Wert"),
    (
        '$cred = ConvertTo-SecureString "Sommer2026!" -AsPlainText -Force',
        "Kennwort für ConvertTo-SecureString",
    ),
    ('Connect-Thing -Server x -Password "abcd1234"', "Kennwort als Parameter"),
    ("password: hunter22", "Kennwort als Wert"),
    ("  api_key = abcdefgh123", "Kennwort als Wert"),
    ("export CLIENT_SECRET=abcdefgh123", "Kennwort als Wert"),
    ('{"token": "abcdefgh123"}', "Kennwort als Wert"),
    ("Server=db;User Id=sa;Password=abcd1234;", "Kennwort in Verbindungszeichenfolge"),
    ("https://admin:abcd1234@example.org/pfad", "Kennwort in einer Adresse"),
    ("-----BEGIN OPENSSH PRIVATE KEY-----", "privater Schlüssel"),
    ("ghp_" + "a" * 36, "GitHub-Token"),
    ("glpat-" + "b" * 20, "GitLab-Token"),
    ("AKIA" + "C" * 16, "AWS-Schlüssel"),
]

KEINE = [
    "$password = Read-Host -AsSecureString",
    '$secretName = "Kennwort_im_Tresor"',
    '$tokenUrl = "https://login.example/token"',
    "max_tokens: 100",
    "password: !secret db_pw",
    "password: ${DB_PASSWORD}",
    'password: "{{ vault_pw }}"',
    "# password: hunter22",
    "password: changeme",
    "password_policy: strict",
    "$password = $env:DB_PW",
    "-----BEGIN PUBLIC KEY-----",
    "Password = <dein Kennwort>",
    "token: xxx",
    "Get-Thing -Token $token",
]


# --- Zugangsdaten -----------------------------------------------------------------------------


@pytest.mark.parametrize(("line", "kind"), TREFFER)
def test_zugangsdaten_werden_erkannt(line: str, kind: str) -> None:
    found = scan(f"# Kopf\n{line}\n")
    assert [(f.line, f.kind) for f in found] == [(2, kind)]
    assert found[0].column >= 1
    assert found[0].end > found[0].column


@pytest.mark.parametrize("line", KEINE)
def test_platzhalter_und_verweise_sind_keine_zugangsdaten(line: str) -> None:
    assert scan(line) == []


def test_meldung_nennt_nie_den_wert() -> None:
    text = 'Connect-Thing -Password "abcd1234"\n$api_key = "wxyz9876"\n'
    found = scan(text)
    assert len(found) == 2
    lines = report([("a/b.ps1", f) for f in found])
    joined = "\n".join(lines) + " ".join(f.message for f in found) + str(found[0].as_dict())
    assert "abcd1234" not in joined
    assert "wxyz9876" not in joined
    assert "a/b.ps1:1:" in joined
    assert "a/b.ps1:2:" in joined


def test_hoechstens_zwanzig_fundstellen() -> None:
    text = "".join(f'$password{i} = "abcd{i:04d}"\n' for i in range(50))
    assert len(scan(text)) == 20


# --- Kodierung und Zeilenenden ------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Get-Info.ps1", (True, True)),
        ("a/Modul.psm1", (True, True)),
        ("start.cmd", (False, True)),
        ("start.bat", (False, True)),
        ("a.sh", (False, False)),
        ("notiz.md", (False, False)),
        ("Format.ps1xml", (False, False)),
    ],
)
def test_format_neuer_dateien(name: str, expected: tuple[bool, bool]) -> None:
    assert new_file_format(name) == expected


def test_neue_powershell_datei_mit_bom_und_crlf() -> None:
    assert to_bytes("Write-Host 'Grüße'\nexit 0\n", None, name="a.ps1") == (
        BOM + "Write-Host 'Grüße'\r\nexit 0\r\n".encode()
    )
    # Mit #! (pwsh unter Linux) nie ein BOM: Der Kernel erkennt die Zeile sonst nicht.
    assert to_bytes("#!/usr/bin/env pwsh\nexit 0\n", None, name="a.ps1") == (
        b"#!/usr/bin/env pwsh\r\nexit 0\r\n"
    )
    assert to_bytes("echo 1\n", None, name="a.cmd") == b"echo 1\r\n"
    assert to_bytes("echo 1\n", None, name="a.sh") == b"echo 1\n"


def test_bestehende_datei_bleibt_wie_sie_war() -> None:
    assert to_bytes("a\nb", b"x\r\ny") == b"a\r\nb"
    assert to_bytes("a\nb", BOM + b"x\ny") == BOM + b"a\nb"
    assert to_bytes("a\nb", b"x\ny", add_bom=True) == BOM + b"a\nb"


def test_bom_angebot_nur_fuer_powershell_ohne_bom() -> None:
    assert bom_offer("a.ps1", "Write-Host 'Grüße'\n".encode()) is True
    assert bom_offer("a.ps1", b"Get-Date\n") is False
    assert bom_offer("a.ps1", BOM + b"Get-Date\n") is None
    assert bom_offer("a.ps1", b"#!/usr/bin/env pwsh\n") is None
    assert bom_offer("a.yml", "ä: 1\n".encode()) is None


def test_beschreibung_der_datei() -> None:
    assert describe(BOM + b"a\r\nb") == "UTF-8 mit BOM, CRLF"
    assert describe(b"a\nb") == "UTF-8 ohne BOM, LF"
    assert describe(b"a") == "UTF-8 ohne BOM, eine Zeile"


# --- Vergleich ------------------------------------------------------------------------------


def test_entfernte_zeile_mit_zwei_strichen_bleibt_im_vergleich() -> None:
    """Bis 3.64.1 fiel eine entfernte Zeile „-- …“ (im Vergleich „--- …“) heraus."""
    lines = line_diff("SELECT 1;\n-- alt\nSELECT 2;\n", "SELECT 1;\nSELECT 2;\n")
    assert ("-", "-- alt") in lines
    added = line_diff("a\n", "a\n++ neu\n")
    assert ("+", "++ neu") in added


def test_entfernte_trennlinie_bleibt_im_vergleich_der_dokumentation() -> None:
    lines = docs_diff("# Titel\n\n---\n\nText\n", "# Titel\n\nText\n")
    assert [(line.kind, line.text) for line in lines if line.kind == "del"] == [
        ("del", "---"),
        ("del", ""),
    ]


# --- Seiten ---------------------------------------------------------------------------------


def test_neue_powershell_datei_im_browser(world: tuple[TestClient, World]) -> None:  # noqa: F811
    client, w = world
    token = as_user(client, "anna")
    create(client, token)
    form = client.get("/git/r/skripte/new").text
    assert "PowerShell-Dateien bekommen CRLF und UTF-8 mit BOM" in form
    data = {
        "csrf_token": token,
        "folder": "",
        "filename": "Get-Info.ps1",
        "content": "Write-Host 'Grüße'\nexit 0\n",
        "comment": "Neu",
        "expected": w.head("skripte"),
    }
    done = client.post("/git/r/skripte/new", data=data, follow_redirects=False)
    assert done.status_code == 303
    stored = w.store.read(w.repo_id("skripte"), ("Get-Info.ps1",)).data
    assert stored == BOM + "Write-Host 'Grüße'\r\nexit 0\r\n".encode()


def test_bom_ergaenzen_beim_bearbeiten(world: tuple[TestClient, World]) -> None:  # noqa: F811
    client, w = world
    token = as_user(client, "anna")
    create(client, token)
    upload(client, w, token, {"a.ps1": "Write-Host 'Grüße'\n".encode()})
    form = client.get("/git/r/skripte/edit/a.ps1").text
    assert "Diese Datei: UTF-8 ohne BOM, LF." in form
    assert re.search(r'name="bom" value="1"[^>]* checked', form)
    data = {
        "csrf_token": token,
        "content": "Write-Host 'Grüße'\nexit 0\n",
        "comment": "BOM",
        "expected": w.head("skripte"),
        "bom": "1",
    }
    done = client.post("/git/r/skripte/edit/a.ps1", data=data, follow_redirects=False)
    assert done.status_code == 303
    stored = w.store.read(w.repo_id("skripte"), ("a.ps1",)).data
    assert stored == BOM + "Write-Host 'Grüße'\nexit 0\n".encode()
    again = client.get("/git/r/skripte/edit/a.ps1").text
    assert "Diese Datei: UTF-8 mit BOM, LF." in again
    assert 'name="bom"' not in again


def test_zugangsdaten_beim_speichern(world: tuple[TestClient, World]) -> None:  # noqa: F811
    client, w = world
    token = as_user(client, "anna")
    create(client, token)
    upload(client, w, token, {"a.ps1": b"Get-Date\n"})
    data = {
        "csrf_token": token,
        "content": 'Get-Date\n$password = "abcd1234"\n',
        "comment": "Mit Kennwort",
        "expected": w.head("skripte"),
    }
    answer = client.post("/git/r/skripte/edit/a.ps1", data=data)
    assert answer.status_code == 409
    assert "1 mögliche Zugangsdaten im Klartext" in answer.text
    warning = answer.text.split('class="flash warning git-problems"', 1)[1].split("</div>", 1)[0]
    assert "Zeile 2, Spalte 14" in warning
    assert "abcd1234" not in warning
    assert 'name="force" value="1"' in answer.text
    assert 'data-dirty="1"' in answer.text
    assert w.store.read(w.repo_id("skripte"), ("a.ps1",)).data == b"Get-Date\n"
    done = client.post(
        "/git/r/skripte/edit/a.ps1", data={**data, "force": "1"}, follow_redirects=False
    )
    assert done.status_code == 303


def test_pruefen_meldet_zugangsdaten_fuer_jede_datei(world: tuple[TestClient, World]) -> None:  # noqa: F811
    client, _ = world
    token = as_user(client, "anna")
    create(client, token)
    check = {"csrf_token": token, "content": "token: abcdefgh123\n", "filename": ".env"}
    answer = client.post("/git/r/skripte/check", data=check).json()
    assert answer["available"] is False
    assert answer["secrets"] == [
        {
            "line": 1,
            "column": 8,
            "end": 19,
            "message": "Kennwort als Wert im Klartext? Zugangsdaten gehören nicht ins Repository.",
        }
    ]


def test_vorschau_der_aenderungen(world: tuple[TestClient, World]) -> None:  # noqa: F811
    client, w = world
    token = as_user(client, "anna")
    create(client, token)
    upload(client, w, token, {"a.ps1": b"eins\r\nzwei\r\ndrei\r\n"})
    before = w.head("skripte")
    form = {"csrf_token": token, "content": "eins\nZWEI\ndrei\n", "filename": "a.ps1"}
    answer = client.post("/git/r/skripte/preview", data=form).json()
    assert answer["added"] == 1
    assert answer["removed"] == 1
    assert ["-", "zwei"] in answer["lines"]
    assert ["+", "ZWEI"] in answer["lines"]
    assert answer["note"] == "Gespeichert als UTF-8 ohne BOM, CRLF wie bisher."
    with_bom = client.post("/git/r/skripte/preview", data={**form, "bom": "1"}).json()
    assert with_bom["note"] == "Gespeichert mit BOM; bisher UTF-8 ohne BOM, CRLF."
    same = client.post(
        "/git/r/skripte/preview", data={**form, "content": "eins\nzwei\ndrei\n"}
    ).json()
    assert same["lines"] == []
    assert same["note"].startswith("Keine Änderung")
    new = client.post(
        "/git/r/skripte/preview", data={**form, "filename": "neu/b.cmd", "content": "echo 1\n"}
    ).json()
    assert new["lines"][-1] == ["+", "echo 1"]
    assert new["note"] == "Neue Datei. Gespeichert als UTF-8 ohne BOM, CRLF."
    assert w.head("skripte") == before
    bert = as_user(client, "bert")
    denied = client.post("/git/r/skripte/preview", data={**form, "csrf_token": bert})
    assert denied.status_code == 403


def test_entwurf_wird_nach_dem_speichern_freigegeben(world: tuple[TestClient, World]) -> None:  # noqa: F811
    client, w = world
    token = as_user(client, "anna")
    create(client, token)
    upload(client, w, token, {"a.md": b"alt\n"})
    form = client.get("/git/r/skripte/edit/a.md").text
    assert 'name="draft" value=""' in form
    assert "data-dirty" not in form
    data = {
        "csrf_token": token,
        "content": "neu\n",
        "comment": "Neu",
        "expected": w.head("skripte"),
        "draft": "a1b2c3d4e5f6",
    }
    done = client.post("/git/r/skripte/edit/a.md", data=data, follow_redirects=False)
    assert done.headers["location"] == "/git/r/skripte/blob/a.md?msg=edited&saved=a1b2c3d4e5f6"
    page = client.get(done.headers["location"]).text
    assert "draft-clear.js" in page
    assert "draft-clear.js" not in client.get("/git/r/skripte/blob/a.md").text
    # Eine Kennung in anderer Form kommt nicht in die Adresse.
    data = {**data, "content": "neuer\n", "expected": w.head("skripte"), "draft": "<x>"}
    done = client.post("/git/r/skripte/edit/a.md", data=data, follow_redirects=False)
    assert done.headers["location"] == "/git/r/skripte/blob/a.md?msg=edited"
