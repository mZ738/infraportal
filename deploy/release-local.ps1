#Requires -Version 7.0
# Seit 3.39.3 PowerShell 7: Windows PowerShell 5.1 entpackt das Grafana-ZIP nicht, drei Pfade
# kommen im Temp-Ordner über 259 Zeichen. Auf dem Server läuft install.ps1
# weiter mit 5.1.
<#
.SYNOPSIS
    Erstellt ein Release lokal statt über GitHub Actions (z. B. wenn das Actions-Kontingent
    aufgebraucht ist). Ergebnis wie .github/workflows/release.yml: Windows-Paket mit Prüfsumme,
    Docker-Image in der GitHub Container Registry und GitHub-Release mit Tag v<Version>.

.DESCRIPTION
    Voraussetzungen auf dem Build-Rechner (Windows):
      - 64-Bit-Python 3.15 mit den Entwicklungsabhängigkeiten (seit 3.39.3; dieselbe Minor-Version
        wie das Python im Paket, build-package.ps1 prüft das)
        (python -m pip install -r requirements.txt; python -m pip install -e ".[dev]")
      - Docker (Linux-Container), git und die GitHub CLI (gh), angemeldet mit
        Berechtigung write:packages: gh auth refresh -s write:packages

    Ablauf: Stand prüfen (main, sauber, aktuell, Version passt, Release existiert noch nicht),
    Tests, Sicherheit (pip-audit, gitleaks falls installiert), Windows-Paket bauen, Docker-Image bauen, nach Rückfrage Image veröffentlichen und
    Release anlegen. Vor der Rückfrage wird nichts veröffentlicht.

    Hinweis: Das Anlegen des Tags startet auch release.yml. Dieser Lauf bricht ab, weil das
    Release dann bereits existiert; das ist erwartet.

.EXAMPLE
    .\deploy\release-local.ps1 -Version 1.23.0
#>
[CmdletBinding(SupportsShouldProcess, ConfirmImpact = "High")]
param(
    [Parameter(Mandatory)]
    [ValidatePattern('^\d+\.\d+\.\d+$')]
    [string] $Version,
    [string] $PythonExe = "python",
    # Nur wenn die Tests unmittelbar vorher auf demselben Stand gelaufen sind.
    [switch] $SkipTests
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"

$appName = "infraportal"
$repository = "mZ738/infraportal"
$image = "ghcr.io/" + $repository.ToLowerInvariant()
$tag = "v$Version"
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path

function Invoke-Checked {
    param([string] $FilePath, [string[]] $Arguments)
    & $FilePath @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "Befehl fehlgeschlagen ($LASTEXITCODE): $FilePath $($Arguments -join ' ')"
    }
}

function Get-Output {
    # Ausgabe eines Befehls; Fehler führen zum Abbruch.
    param([string] $FilePath, [string[]] $Arguments)
    $output = & $FilePath @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "Befehl fehlgeschlagen ($LASTEXITCODE): $FilePath $($Arguments -join ' ')"
    }
    return (($output | Out-String).Trim())
}

function Test-Command {
    # $true, wenn der Befehl mit Exit-Code 0 endet (Ausgaben werden verworfen).
    param([string] $FilePath, [string[]] $Arguments)
    $previous = $ErrorActionPreference
    $ErrorActionPreference = "Continue"   # Windows PowerShell 5.1: stderr nicht als Fehler werten
    try {
        & $FilePath @Arguments *> $null
        return ($LASTEXITCODE -eq 0)
    }
    finally {
        $ErrorActionPreference = $previous
    }
}

Push-Location $repoRoot
try {
    # --- 1. Werkzeuge ---------------------------------------------------------------------
    foreach ($tool in "git", "gh", "docker", $PythonExe) {
        if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) { throw "$tool wurde nicht gefunden." }
    }
    if (-not (Test-Command "gh" @("auth", "status"))) { throw "GitHub CLI ist nicht angemeldet: gh auth login" }
    if (-not (Test-Command "docker" @("info"))) { throw "Docker läuft nicht." }

    # --- 2. Stand prüfen ------------------------------------------------------------------
    $branch = Get-Output "git" @("rev-parse", "--abbrev-ref", "HEAD")
    if ($branch -ne "main") { throw "Releases nur von main (aktuell: $branch)." }
    $dirty = Get-Output "git" @("status", "--porcelain")
    if ($dirty) { throw "Arbeitskopie hat Änderungen:`n$dirty" }
    Invoke-Checked "git" @("fetch", "--quiet", "origin", "main")
    $commit = Get-Output "git" @("rev-parse", "HEAD")
    $remote = Get-Output "git" @("rev-parse", "origin/main")
    if ($commit -ne $remote) { throw "main ist nicht auf dem Stand von origin/main (git pull)." }

    $initFile = Join-Path $repoRoot "src\infraportal\__init__.py"
    $versionMatch = Select-String -Path $initFile -Pattern '^__version__ = "([^"]+)"$'
    if (-not $versionMatch) { throw "Version in $initFile nicht gefunden." }
    $codeVersion = $versionMatch.Matches[0].Groups[1].Value
    if ($codeVersion -ne $Version) {
        throw "Version $Version passt nicht zu src/infraportal/__init__.py ($codeVersion). Version zuerst per Pull Request anheben."
    }
    if (Test-Command "gh" @("release", "view", $tag, "--repo", $repository)) { throw "Release $tag existiert bereits." }
    if (Test-Command "git" @("ls-remote", "--exit-code", "--tags", "origin", "refs/tags/$tag")) {
        throw "Tag $tag existiert bereits auf origin."
    }
    Write-Host "Release $tag von $commit"

    # --- 3. Tests -------------------------------------------------------------------------
    if ($SkipTests) {
        Write-Warning "Tests übersprungen (-SkipTests)."
    }
    else {
        Invoke-Checked $PythonExe @("-m", "ruff", "check", ".")
        Invoke-Checked $PythonExe @("-m", "ruff", "format", "--check", ".")
        Invoke-Checked $PythonExe @("-m", "pyright", "--pythonpath", $PythonExe)
        Invoke-Checked (Join-Path (Split-Path $PythonExe) "lint-imports") @()
        Invoke-Checked $PythonExe @("-m", "pytest", "-q", "-W", "error", "-n", "auto")
    }

    # --- 3a. Sicherheit (läuft auch mit -SkipTests, zusammen unter 30 s) --
    # Bekannte Lücken in den Abhängigkeiten, auch der abwählbaren Texterkennung.
    Invoke-Checked $PythonExe @(
        "-m", "pip_audit", "-r", "requirements.txt", "-r", "deploy/texterkennung/requirements.txt",
        "--no-deps", "--disable-pip"
    )
    # Secrets in der ganzen Historie; Ausnahmen stehen in .gitleaks.toml und .gitleaksignore.
    # gitleaks ist ein Programm nur auf dem Build-Rechner (winget install Gitleaks.Gitleaks),
    # es kommt in kein Paket. Fehlt es, wird gewarnt statt abgebrochen.
    if (Get-Command "gitleaks" -ErrorAction SilentlyContinue) {
        Invoke-Checked "gitleaks" @("git", "--no-banner", "--redact=100", ".")
    }
    else {
        Write-Warning "gitleaks nicht gefunden: die Historie wurde nicht auf Secrets geprüft."
    }

    # -WhatIf gilt nur für das Veröffentlichen in Schritt 6. Gebaut und geprüft wird wirklich:
    # New-Item und Get-FileHash beachten die geerbte Einstellung sonst und liefern nichts.
    $whatIfBefore = $WhatIfPreference
    $WhatIfPreference = $false
    # --- 4. Windows-Paket -----------------------------------------------------------------
    $dist = Join-Path $repoRoot "dist"
    & (Join-Path $repoRoot "deploy\windows-iis\build-package.ps1") -PythonExe $PythonExe -OutputDirectory $dist
    $zipName = "$appName-windows-x64-$Version.zip"
    $zipPath = Join-Path $dist $zipName
    $shaPath = "$zipPath.sha256"
    if (-not (Test-Path $zipPath) -or -not (Test-Path $shaPath)) { throw "Paket $zipName wurde nicht erzeugt." }
    $expectedHash = ((Get-Content $shaPath -Raw).Trim() -split "\s+")[0]
    $actualHash = (Get-FileHash -Path $zipPath -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($expectedHash -ne $actualHash) { throw "Prüfsumme von $zipName stimmt nicht." }

    # --- 5. Docker-Image bauen ------------------------------------------------------------
    Invoke-Checked "docker" @(
        "build", "--pull",
        "--file", "deploy/docker/Dockerfile",
        "--tag", "${image}:$Version",
        "--tag", "${image}:latest",
        "--label", "org.opencontainers.image.source=https://github.com/$repository",
        "--label", "org.opencontainers.image.version=$Version",
        "--label", "org.opencontainers.image.revision=$commit",
        "--build-arg", "BUILD_COMMIT=$commit",
        "--build-arg", "BUILD_DATE=$((Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ'))",
        "."
    )

    $WhatIfPreference = $whatIfBefore

    # --- 6. Veröffentlichen (nach Rückfrage) ----------------------------------------------
    if (-not $PSCmdlet.ShouldProcess("$repository", "Image ${image}:$Version und Release $tag veröffentlichen")) {
        Write-Host "Nichts veröffentlicht. Paket: $zipPath"
        return
    }
    $login = Get-Output "gh" @("api", "user", "--jq", ".login")
    # Token nur über stdin weitergeben (nicht als Argument, nicht in der Ausgabe), und zwar direkt
    # von Programm zu Programm: Eine Pipeline von Windows PowerShell kann eine BOM voranstellen,
    # ghcr.io antwortet dann mit "denied".
    cmd.exe /c "gh auth token | docker login ghcr.io --username $login --password-stdin"
    if ($LASTEXITCODE -ne 0) { throw "Anmeldung bei ghcr.io fehlgeschlagen." }
    try {
        Invoke-Checked "docker" @("push", "${image}:$Version")
        Invoke-Checked "docker" @("push", "${image}:latest")
    }
    finally {
        # docker login legt den Zugang sonst unverschlüsselt in config.json ab.
        docker logout ghcr.io | Out-Null
    }

    $notes = Join-Path ([System.IO.Path]::GetTempPath()) "$appName-release-notes.md"
    $notesText = @"
## Installation

**Docker:** ``${image}:$Version`` (siehe README.md)

**Windows Server / IIS:** ``$zipName`` herunterladen, Prüfsumme mit der ``.sha256``-Datei vergleichen, entpacken und ``install.ps1`` ausführen (siehe deploy/windows-iis/README.md). Fehlen auf dem Server URL Rewrite und ARR (erste Installation), vorher ``iis\iis-module-laden.ps1`` ausführen; das Paket enthält die Installationsprogramme von Microsoft nicht. Für ein Update dasselbe mit dem neuen Paket.

"@
    [System.IO.File]::WriteAllText($notes, $notesText, (New-Object System.Text.UTF8Encoding($false)))
    try {
        Invoke-Checked "gh" @(
            "release", "create", $tag,
            "--repo", $repository,
            "--target", $commit,
            "--title", "$appName $Version",
            "--notes-file", $notes,
            "--generate-notes",
            $zipPath, $shaPath
        )
    }
    finally {
        Remove-Item $notes -ErrorAction SilentlyContinue
    }
    Write-Host ""
    Write-Host "Fertig: Release $tag mit $zipName, Image ${image}:$Version"
}
finally {
    Pop-Location
}
