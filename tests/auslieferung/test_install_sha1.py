"""install.ps1 -DisableSha1CipherSuites (seit 3.72.0): Cipher-Suites mit SHA-1 abschalten.

Die Einstellung gilt für den ganzen Server, deshalb nur mit Schalter. Die Tests führen den
Abschnitt aus install.ps1 in Windows PowerShell 5.1 aus, mit Attrappen für alles, was Windows
liest oder ändert (Get-/Disable-TlsCipherSuite, Get-ItemProperty, Get-Command). Vor dem Lauf
prüft das Gerüst, dass Disable-TlsCipherSuite wirklich die Attrappe ist; am Rechner ändert sich
nichts. Nicht geprüft ist damit das echte Cmdlet auf einem Server.
"""

from __future__ import annotations

import base64
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent.parent
INSTALL = ROOT / "deploy/windows-iis/install.ps1"
POWERSHELL = (
    Path(os.environ.get("WINDIR", "C:/Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
)
needs_powershell = pytest.mark.skipif(
    not POWERSHELL.is_file(), reason="Windows PowerShell 5.1 fehlt (nur auf Windows prüfbar)"
)

TLS13, TLS12, OLD = (772,), (771,), (769, 770, 771)
# Vorgabe von Windows Server 2022 laut Microsoft, in dieser Reihenfolge:
# https://learn.microsoft.com/windows/win32/secauthn/tls-cipher-suites-in-windows-server-2022
SERVER_2022: list[tuple[str, tuple[int, ...]]] = [
    ("TLS_AES_256_GCM_SHA384", TLS13),
    ("TLS_AES_128_GCM_SHA256", TLS13),
    ("TLS_ECDHE_ECDSA_WITH_AES_256_GCM_SHA384", TLS12),
    ("TLS_ECDHE_ECDSA_WITH_AES_128_GCM_SHA256", TLS12),
    ("TLS_ECDHE_RSA_WITH_AES_256_GCM_SHA384", TLS12),
    ("TLS_ECDHE_RSA_WITH_AES_128_GCM_SHA256", TLS12),
    ("TLS_DHE_RSA_WITH_AES_256_GCM_SHA384", TLS12),
    ("TLS_DHE_RSA_WITH_AES_128_GCM_SHA256", TLS12),
    ("TLS_ECDHE_ECDSA_WITH_AES_256_CBC_SHA384", TLS12),
    ("TLS_ECDHE_ECDSA_WITH_AES_128_CBC_SHA256", TLS12),
    ("TLS_ECDHE_RSA_WITH_AES_256_CBC_SHA384", TLS12),
    ("TLS_ECDHE_RSA_WITH_AES_128_CBC_SHA256", TLS12),
    ("TLS_ECDHE_ECDSA_WITH_AES_256_CBC_SHA", OLD),
    ("TLS_ECDHE_ECDSA_WITH_AES_128_CBC_SHA", OLD),
    ("TLS_ECDHE_RSA_WITH_AES_256_CBC_SHA", OLD),
    ("TLS_ECDHE_RSA_WITH_AES_128_CBC_SHA", OLD),
    ("TLS_RSA_WITH_AES_256_GCM_SHA384", TLS12),
    ("TLS_RSA_WITH_AES_128_GCM_SHA256", TLS12),
    ("TLS_RSA_WITH_AES_256_CBC_SHA256", TLS12),
    ("TLS_RSA_WITH_AES_128_CBC_SHA256", TLS12),
    ("TLS_RSA_WITH_AES_256_CBC_SHA", OLD),
    ("TLS_RSA_WITH_AES_128_CBC_SHA", OLD),
    ("TLS_RSA_WITH_3DES_EDE_CBC_SHA", OLD),
    ("TLS_RSA_WITH_NULL_SHA256", TLS12),
    ("TLS_RSA_WITH_NULL_SHA", OLD),
]
SHA1 = [name for name, _ in SERVER_2022 if name.endswith("_SHA")]

HARNESS = r"""
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
function Out-Line([string] $Kind, $Text) {
    $bytes = [Text.Encoding]::UTF8.GetBytes([string] $Text)
    [Console]::Out.WriteLine($Kind + ' ' + [Convert]::ToBase64String($bytes))
}
function Write-Warning { param([Parameter(Position = 0)] $Message) Out-Line 'W' $Message }
function Write-Host { param([Parameter(Position = 0)] $Object) Out-Line 'H' $Object }
$script:suites = New-Object 'System.Collections.Generic.List[object]'
__SUITES__
$script:policy = __POLICY__
$script:failing = @(__FAILING__)
$script:missing = __MISSING__
# Wie das echte Cmdlet: eine Liste als ein Objekt, erst die Pipeline zerlegt sie.
function Get-TlsCipherSuite { , $script:suites }
function Disable-TlsCipherSuite {
    param([string] $Name)
    if ($Name -in $script:failing) { throw 'gescheitert' }
    Out-Line 'D' $Name
    $hit = @($script:suites | Where-Object { $_.Name -eq $Name })
    if ($hit.Count -eq 0) { throw 'unbekannt' }
    [void] $script:suites.Remove($hit[0])
}
function Enable-TlsCipherSuite { throw 'darf nicht laufen' }
function Get-ItemProperty {
    param($Path, $Name, $ErrorAction)
    Out-Line 'R' "$Path $Name"
    if ($null -ne $script:policy) { [pscustomobject] @{ Functions = $script:policy } }
}
$mocked = 'Get-TlsCipherSuite', 'Disable-TlsCipherSuite', 'Enable-TlsCipherSuite'
$mocked += 'Get-ItemProperty'
foreach ($name in $mocked) {
    $found = $ExecutionContext.InvokeCommand.GetCommand($name, 'All')
    if ($found.CommandType -ne 'Function') { exit 3 }
}
function Get-Command {
    param($Name, $ErrorAction)
    if (-not $script:missing) { $Name }
}
$language = 'System.Management.Automation.Language'
$ast = ($language + '.Parser' -as [type])::ParseFile('__INSTALL__', [ref] $null, [ref] $null)
$functions = $ast.FindAll({ param($n) $n.GetType().Name -eq 'FunctionDefinitionAst' -and
    $n.Name -in 'Select-Sha1CipherSuiteName', 'Get-Sha1CipherSuitePlan' }, $false)
$block = $ast.FindAll({ param($n) $n.GetType().Name -eq 'IfStatementAst' -and
    $n.Clauses[0].Item1.Extent.Text -eq '$DisableSha1CipherSuites' }, $false)
if (@($functions).Count -ne 2 -or @($block).Count -ne 1) { exit 4 }
foreach ($function in $functions) { . ([scriptblock]::Create($function.Extent.Text)) }
$logDir = '__LOGDIR__'
$DisableSha1CipherSuites = __SWITCH__
foreach ($run in 1..__RUNS__) {
    Out-Line 'N' $run
    . ([scriptblock]::Create($block[0].Extent.Text))
}
Out-Line 'E' (($script:suites | ForEach-Object { $_.Name }) -join ',')
"""


def run(
    tmp_path: Path,
    suites: list[tuple[str, tuple[int, ...]]],
    *,
    policy: str | None = None,
    failing: tuple[str, ...] = (),
    missing: bool = False,
    switch: bool = True,
    runs: int = 1,
) -> list[tuple[str, str]]:
    """Führt den Abschnitt aus; liefert (Art, Text) je Zeile. Arten: W Warnung, H Ausgabe,
    D Aufruf von Disable-TlsCipherSuite, R gelesener Registry-Wert, N Lauf, E Liste am Ende."""
    lines = "\n".join(
        f"$script:suites.Add([pscustomobject] @{{ Name = '{name}'; "
        f"Protocols = @({', '.join(map(str, protocols))}) }})"
        for name, protocols in suites
    )
    script = (
        HARNESS.replace("__SUITES__", lines)
        .replace("__POLICY__", "$null" if policy is None else f"'{policy}'")
        .replace("__FAILING__", ", ".join(f"'{name}'" for name in failing))
        .replace("__MISSING__", "$true" if missing else "$false")
        .replace("__SWITCH__", "$true" if switch else "$false")
        .replace("__RUNS__", str(runs))
        .replace("__INSTALL__", str(INSTALL))
        .replace("__LOGDIR__", str(tmp_path))
    )
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    result = subprocess.run(  # noqa: S603 - fester Pfad, eigener Text
        [str(POWERSHELL), "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
        capture_output=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stderr.decode("ascii", "replace")
    out = []
    for line in result.stdout.decode("ascii", "replace").splitlines():
        kind, _, value = line.partition(" ")
        out.append((kind, base64.b64decode(value).decode("utf-8")))
    return out


def of(lines: list[tuple[str, str]], kind: str) -> list[str]:
    return [text for line_kind, text in lines if line_kind == kind]


@needs_powershell
def test_disables_exactly_the_sha1_suites_and_reports_before_and_after(tmp_path: Path) -> None:
    lines = run(tmp_path, SERVER_2022)
    assert of(lines, "D") == SHA1
    assert len(SHA1) == 8
    remaining = [name for name, _ in SERVER_2022 if name not in SHA1]
    assert of(lines, "E") == [",".join(remaining)]
    # TLS 1.3 bleibt, und nichts mit SHA-256 oder SHA-384 wird angefasst.
    assert remaining[:2] == ["TLS_AES_256_GCM_SHA384", "TLS_AES_128_GCM_SHA256"]
    assert "TLS_RSA_WITH_NULL_SHA256" in remaining
    (warning,) = of(lines, "W")
    assert warning.startswith("8 Cipher-Suites mit SHA-1 abgeschaltet: " + ", ".join(SHA1) + ".")
    assert "ganzen Server" in warning
    assert "ein- und ausgehende Verbindungen" in warning
    assert "Wirksam sicher erst nach einem Neustart des Servers." in warning
    host = of(lines, "H")
    assert host[0] == "  Vorher aktiv (25): " + ", ".join(name for name, _ in SERVER_2022)
    assert host[1] == "  Jetzt aktiv (17): " + ", ".join(remaining)
    assert host[2].startswith("  Rückbau: die Befehle aus ")
    assert "Enable-TlsCipherSuite" in host[2]


@needs_powershell
def test_writes_the_state_for_the_way_back_before_changing(tmp_path: Path) -> None:
    run(tmp_path, SERVER_2022)
    (record,) = tmp_path.glob("tls-cipher-suites-*.txt")
    text = record.read_text(encoding="utf-8-sig").splitlines()
    names = [name for name, _ in SERVER_2022]
    assert [line[4:] for line in text if line.startswith("#   ")] == names
    # Aufsteigend an die alte Stelle: So entsteht wieder die Reihenfolge von vorher.
    commands = [line for line in text if not line.startswith("#")]
    assert commands == [
        f"Enable-TlsCipherSuite -Name {name} -Position {names.index(name)}" for name in SHA1
    ]
    assert (
        commands[0]
        == "Enable-TlsCipherSuite -Name TLS_ECDHE_ECDSA_WITH_AES_256_CBC_SHA -Position 12"
    )


@needs_powershell
def test_second_run_changes_nothing(tmp_path: Path) -> None:
    lines = run(tmp_path, SERVER_2022, runs=2)
    second = lines[lines.index(("N", "2")) :]
    assert of(second, "D") == []
    assert of(second, "W") == []
    assert of(second, "H") == ["Cipher-Suites mit SHA-1 waren schon abgeschaltet."]
    assert len(list(tmp_path.glob("tls-cipher-suites-*.txt"))) == 1


@needs_powershell
def test_without_the_switch_nothing_is_read_or_changed(tmp_path: Path) -> None:
    lines = run(tmp_path, SERVER_2022, switch=False)
    assert [kind for kind, _ in lines] == ["N", "E"]
    assert of(lines, "E") == [",".join(name for name, _ in SERVER_2022)]
    assert list(tmp_path.iterdir()) == []


@needs_powershell
def test_keeps_everything_when_no_suite_for_tls_12_would_remain(tmp_path: Path) -> None:
    """TLS 1.3, NULL und PSK allein reichen nicht: IIS könnte TLS 1.2 nicht mehr aushandeln."""
    suites = [
        ("TLS_AES_256_GCM_SHA384", TLS13),
        ("TLS_RSA_WITH_AES_256_CBC_SHA", OLD),
        ("TLS_RSA_WITH_NULL_SHA256", TLS12),
        ("TLS_PSK_WITH_AES_256_GCM_SHA384", TLS12),
    ]
    lines = run(tmp_path, suites)
    assert of(lines, "D") == []
    assert of(lines, "W") == [
        "Cipher-Suites mit SHA-1 nicht abgeschaltet: Danach bliebe keine Suite für TLS 1.2 übrig."
        " Nichts geändert."
    ]
    assert list(tmp_path.iterdir()) == []


@needs_powershell
@pytest.mark.parametrize(
    ("policy", "kind", "expected"),
    [
        (
            "TLS_ECDHE_RSA_WITH_AES_256_GCM_SHA384,TLS_ECDHE_RSA_WITH_AES_256_CBC_SHA_P256,"
            "TLS_RSA_WITH_AES_128_CBC_SHA",
            "W",
            "Cipher-Suites mit SHA-1 nicht abgeschaltet: Die Gruppenrichtlinie 'SSL Cipher Suite"
            " Order' legt die Liste fest und geht der lokalen Einstellung vor. Dort entfernen:"
            " TLS_ECDHE_RSA_WITH_AES_256_CBC_SHA_P256, TLS_RSA_WITH_AES_128_CBC_SHA",
        ),
        (
            "TLS_ECDHE_RSA_WITH_AES_256_GCM_SHA384,TLS_ECDHE_RSA_WITH_AES_128_CBC_SHA256",
            "H",
            "Cipher-Suites mit SHA-1: Die Gruppenrichtlinie 'SSL Cipher Suite Order' legt die"
            " Liste fest und enthält keine. Nichts geändert.",
        ),
    ],
)
def test_a_group_policy_wins_and_nothing_is_changed(
    tmp_path: Path, policy: str, kind: str, expected: str
) -> None:
    lines = run(tmp_path, SERVER_2022, policy=policy)
    assert of(lines, "D") == []
    assert of(lines, kind) == [expected]
    assert len(of(lines, "W")) + len(of(lines, "H")) == 1
    assert of(lines, "R") == [
        r"HKLM:\SOFTWARE\Policies\Microsoft\Cryptography\Configuration\SSL\00010002 Functions"
    ]
    assert list(tmp_path.iterdir()) == []


@needs_powershell
def test_missing_cmdlets_are_a_warning_not_an_abort(tmp_path: Path) -> None:
    lines = run(tmp_path, SERVER_2022, missing=True)
    assert of(lines, "D") == []
    assert of(lines, "W") == [
        "Cipher-Suites mit SHA-1 nicht abgeschaltet: Get-TlsCipherSuite und"
        " Disable-TlsCipherSuite (Modul TLS, ab Windows Server 2016) fehlen."
    ]


@needs_powershell
def test_a_failing_suite_is_named_and_the_others_still_go(tmp_path: Path) -> None:
    failing = "TLS_RSA_WITH_3DES_EDE_CBC_SHA"
    lines = run(tmp_path, SERVER_2022, failing=(failing,))
    assert of(lines, "D") == [name for name in SHA1 if name != failing]
    warnings = of(lines, "W")
    assert warnings[0] == f"Disable-TlsCipherSuite {failing} gescheitert (RuntimeException)."
    assert warnings[1].startswith("7 Cipher-Suites mit SHA-1 abgeschaltet: ")
    assert failing not in warnings[1]
    assert warnings[2] == f"Weiter aktiv trotz Versuch: {failing}"


@needs_powershell
def test_no_record_no_change(tmp_path: Path) -> None:
    """Lässt sich der Stand für den Rückbau nicht schreiben, bleibt alles, wie es ist."""
    lines = run(tmp_path / "fehlt", SERVER_2022)
    assert of(lines, "D") == []
    (warning,) = of(lines, "W")
    assert warning.startswith(
        "Cipher-Suites mit SHA-1 nicht abgeschaltet: Der Stand für den Rückbau"
    )
    assert warning.endswith("Nichts geändert.")


def test_the_switch_is_off_by_default_and_documented() -> None:
    text = INSTALL.read_text(encoding="utf-8-sig")
    assert "[switch] $DisableSha1CipherSuites," in text
    block = text[text.index("# --- 6b. Cipher-Suites mit SHA-1") :]
    block = block[: block.index('Write-Host "Fertig. Infrastruktur-Portal')]
    # Der dokumentierte Weg von Microsoft; kein Schreiben in die Registry, kein Hashes\SHA.
    assert "Disable-TlsCipherSuite -Name $suite" in block
    assert "https://learn.microsoft.com/windows-server/security/tls/manage-tls" in block
    for forbidden in ("New-ItemProperty", "Set-ItemProperty", "New-Item ", "Hashes", "SCHANNEL"):
        assert forbidden not in block, forbidden
    # Außerhalb des Abschnitts kommt der Schalter nur in Hilfe und Parametern vor.
    assert "TlsCipherSuite" not in text[: text.index("# --- 6b. Cipher-Suites mit SHA-1")]
    example = (ROOT / "deploy/windows-iis/install.config.example.psd1").read_text("utf-8-sig")
    assert "# DisableSha1CipherSuites = $true" in example
    guide = (ROOT / "deploy/windows-iis/ANLEITUNG.md").read_text(encoding="utf-8")
    assert "-DisableSha1CipherSuites" in guide
    assert "Enable-TlsCipherSuite" in guide
