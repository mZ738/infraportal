#Requires -Version 7.0
# Seit 3.39.3 PowerShell 7: Windows PowerShell 5.1 entpackt das Grafana-ZIP nicht, drei Pfade
# kommen im Temp-Ordner über 259 Zeichen. Auf dem Server läuft install.ps1
# weiter mit 5.1.
<#
.SYNOPSIS
    Baut das eigenständige Windows-Paket (ZIP) für den Betrieb hinter IIS.

.DESCRIPTION
    Läuft auf einem Build-Rechner mit Internetzugang und installiertem 64-Bit-Python derselben
    Minor-Version (z. B. in der CI). Das Ergebnis enthält das offizielle "Embeddable Python" von
    python.org, alle Abhängigkeiten und die Installationsskripte. Auf dem Server muss weder
    Python installiert noch etwas aus dem Internet geladen werden. Fehlen dort die IIS-Module
    URL Rewrite und ARR, lädt man sie vorher mit iis\iis-module-laden.ps1 bei Microsoft.

    Das Embeddable-Python wird anhand des SHA-256-Werts aus dem offiziellen python.org-Manifest
    (windows-<Version>.json) geprüft; optional zusätzlich gegen einen fest hinterlegten Wert.

.EXAMPLE
    .\deploy\windows-iis\build-package.ps1 -PythonExe python
#>
[CmdletBinding()]
param(
    [string] $PythonVersion = "3.15.3",
    [string] $PythonExe = "python",
    [string] $OutputDirectory = "",
    # Optional: erwarteter SHA-256 des Embeddable-ZIPs (zusätzliche Absicherung).
    [string] $ExpectedPythonSha256 = ""
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"

# Erst hier: Unter powershell.exe -File ist $PSScriptRoot in den param-Vorgaben noch leer.
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
if (-not $OutputDirectory) { $OutputDirectory = Join-Path $repoRoot "dist" }

function Invoke-Checked {
    param([string] $FilePath, [string[]] $Arguments)
    & $FilePath @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "Befehl fehlgeschlagen ($LASTEXITCODE): $FilePath $($Arguments -join ' ')"
    }
}

# --- Build-Python prüfen ------------------------------------------------------------------
$probe = & $PythonExe -c "import sys, platform; print(sys.version_info.major, sys.version_info.minor, platform.architecture()[0])"
if ($LASTEXITCODE -ne 0) { throw "Python ($PythonExe) ist nicht ausführbar." }
$major, $minor, $arch = $probe.Trim().Split(" ")
$wantedMinor = ($PythonVersion.Split(".")[0..1]) -join "."
if ("$major.$minor" -ne $wantedMinor -or $arch -ne "64bit") {
    throw "Build-Python muss $wantedMinor (64 Bit) sein, gefunden: $major.$minor $arch"
}

# --- Version der Anwendung ------------------------------------------------------------------
$initFile = Join-Path $repoRoot "src\infraportal\__init__.py"
$versionMatch = Select-String -Path $initFile -Pattern '__version__\s*=\s*"([^"]+)"'
if (-not $versionMatch) { throw "Version in $initFile nicht gefunden." }
$appVersion = $versionMatch.Matches[0].Groups[1].Value

$packageName = "infraportal-windows-x64-$appVersion"
$OutputDirectory = [System.IO.Path]::GetFullPath($OutputDirectory)
$stage = Join-Path $OutputDirectory $packageName
$zipPath = "$stage.zip"
if (Test-Path $stage) { Remove-Item $stage -Recurse -Force }
if (Test-Path $zipPath) { Remove-Item $zipPath -Force }
New-Item -ItemType Directory -Path $stage | Out-Null

$work = Join-Path ([System.IO.Path]::GetTempPath()) ("infraportal-build-" + [guid]::NewGuid())
New-Item -ItemType Directory -Path $work | Out-Null
try {
    # --- Embeddable Python laden und prüfen ------------------------------------------------
    $manifestUrl = "https://www.python.org/ftp/python/$PythonVersion/windows-$PythonVersion.json"
    Write-Host "Lade Python-Manifest $manifestUrl"
    $manifest = Invoke-RestMethod -Uri $manifestUrl -UseBasicParsing
    $entry = $manifest.versions |
        Where-Object { $_.id -like "pythonembed-*-64" -and $_.'sort-version' -eq $PythonVersion } |
        Select-Object -First 1
    if (-not $entry) { throw "Embeddable-Paket für $PythonVersion (x64) nicht im Manifest gefunden." }
    $manifestHash = $entry.hash.sha256.ToLowerInvariant()
    if ($ExpectedPythonSha256 -and $ExpectedPythonSha256.ToLowerInvariant() -ne $manifestHash) {
        throw "SHA-256 im Manifest weicht vom erwarteten Wert ab."
    }

    $embedZip = Join-Path $work "python-embed.zip"
    Write-Host "Lade $($entry.url)"
    Invoke-WebRequest -Uri $entry.url -OutFile $embedZip -UseBasicParsing
    $actualHash = (Get-FileHash -Path $embedZip -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($actualHash -ne $manifestHash) {
        throw "Prüfsumme des Embeddable-Pythons stimmt nicht (erwartet $manifestHash, ist $actualHash)."
    }
    Write-Host "Embeddable Python $PythonVersion geprüft (SHA-256 $actualHash)"

    $pythonDir = Join-Path $stage "python"
    Expand-Archive -Path $embedZip -DestinationPath $pythonDir

    # SQLite tauschen: python.org liefert 3.50. Version und Prüfsumme: deploy/sqlite.json
    Invoke-Checked $PythonExe @((Join-Path $repoRoot "deploy\fetch_sqlite.py"), "dll-win-x64", $pythonDir)
    $sqliteVersion = (Get-Content (Join-Path $repoRoot "deploy\sqlite.json") -Raw | ConvertFrom-Json).version

    # Suchpfad: Standardbibliothek, Python-Ordner, ..\site-packages; "import site" aktiviert .pth.
    # Dazu ..\texterkennung: der Ordner der Bibliothek tesserocr. Fehlt er auf dem Server
    # (install.ps1 -SkipOcr), stört der Eintrag nicht.
    $pthFile = Get-ChildItem -Path $pythonDir -Filter "python*._pth" | Select-Object -First 1
    if (-not $pthFile) { throw "._pth-Datei im Embeddable-Paket nicht gefunden." }
    $stdlibZip = Get-ChildItem -Path $pythonDir -Filter "python*.zip" | Select-Object -First 1
    @($stdlibZip.Name, ".", "..\site-packages", "..\texterkennung", "import site") |
        Set-Content -Path $pthFile.FullName -Encoding ascii

    # --- Abhängigkeiten und Anwendung ------------------------------------------------------
    $sitePackages = Join-Path $stage "site-packages"
    New-Item -ItemType Directory -Path $sitePackages | Out-Null
    Invoke-Checked $PythonExe @(
        "-m", "pip", "install", "--disable-pip-version-check", "--no-input", "--no-compile",
        "--only-binary=:all:", "--require-hashes", "--target", $sitePackages,
        "--requirement", (Join-Path $repoRoot "requirements.txt")
    )
    # setuptools baut im Repo-Ordner und übernimmt Reste aus dessen Ordner "build": Gelöschte
    # Dateien landeten sonst weiter im Paket (gefunden bei 1.23.0, combobox.js und permalink.js).
    $staleBuild = Join-Path $repoRoot "build"
    if (Test-Path $staleBuild) { Remove-Item -Recurse -Force $staleBuild }
    Invoke-Checked $PythonExe @(
        "-m", "pip", "install", "--disable-pip-version-check", "--no-input", "--no-compile",
        "--no-deps", "--target", $sitePackages, $repoRoot
    )
    # Derselbe Bau hinterlässt src\infraportal.egg-info. Liegt es dort, findet pytest (src im
    # Suchpfad) diese Metadaten vor denen im .venv, und die Lizenz fehlt (gefunden bei 3.65.0).
    $staleEggInfo = Join-Path $repoRoot "src\infraportal.egg-info"
    if (Test-Path $staleEggInfo) { Remove-Item -Recurse -Force $staleEggInfo }
    # --- Texterkennung der Dokumentation (abwählbar) ---------------------------------------
    # Die Bibliothek tesserocr (bringt Tesseract als DLL mit, kein Programm) und die deutschen
    # Sprachdaten aus tessdata_best liegen in einem eigenen Ordner neben site-packages:
    # install.ps1 kopiert ihn oder lässt ihn mit -SkipOcr weg und entfernt einen vorhandenen.
    # Version und Prüfsummen: deploy\texterkennung\requirements.txt und deploy\tessdata.json.
    $ocrDir = Join-Path $stage "texterkennung"
    New-Item -ItemType Directory -Path $ocrDir | Out-Null
    Invoke-Checked $PythonExe @(
        "-m", "pip", "install", "--disable-pip-version-check", "--no-input", "--no-compile",
        "--only-binary=:all:", "--require-hashes", "--target", $ocrDir,
        "--requirement", (Join-Path $repoRoot "deploy\texterkennung\requirements.txt")
    )
    Invoke-Checked $PythonExe @((Join-Path $repoRoot "deploy\fetch_tessdata.py"), (Join-Path $ocrDir "tessdata"))
    # --- PSScriptAnalyzer für die Hinweise im Editor der Anwendung Git -----------------------
    # Nur das Modul (Skripte und DLLs, kein Programm); PowerShell stellt der Server. Version und
    # Prüfsumme: deploy\psscriptanalyzer.json.
    $moduleDir = Join-Path $stage "powershell-module"
    Invoke-Checked $PythonExe @((Join-Path $repoRoot "deploy\fetch_pwsh.py"), "--analyzer", (Join-Path $moduleDir "PSScriptAnalyzer"))
    # --- draw.io für Zeichnungen in der Dokumentation ----------------------------------------
    # Nur Dateien für den Browser, kein Programm. Version, Auswahl und Prüfsumme:
    # deploy\drawio.json.
    $drawioDir = Join-Path $stage "drawio"
    Invoke-Checked $PythonExe @((Join-Path $repoRoot "deploy\fetch_drawio.py"), $drawioDir)
    # Herkunft für die Seite Info. Ohne git bleiben die Angaben dort "unbekannt".
    $buildCommit = ""
    if (Get-Command git -ErrorAction SilentlyContinue) {
        $buildCommit = (& git -C $repoRoot rev-parse HEAD 2>$null | Out-String).Trim()
    }
    $buildDate = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ")
    [System.IO.File]::WriteAllText(
        (Join-Path $sitePackages "infraportal\_build.json"),
        ('{{"commit":"{0}","date":"{1}"}}' -f $buildCommit, $buildDate),
        (New-Object System.Text.ASCIIEncoding)
    )
    # Betriebshandbuch (seit 3.58.0): entsteht aus der Doku dieses Stands und liegt danach im
    # Paket (Seite Info). Die Werkzeuge dafür kommen nicht ins Paket.
    $handbookTools = Join-Path $work "handbuch-tools"
    Invoke-Checked $PythonExe @(
        "-m", "pip", "install", "--disable-pip-version-check", "--no-input", "--no-compile",
        "--only-binary=:all:", "--require-hashes", "--target", $handbookTools,
        "--requirement", (Join-Path $repoRoot "deploy\handbuch\requirements.txt")
    )
    $oldPythonPath = $env:PYTHONPATH
    try {
        $env:PYTHONPATH = "$handbookTools;$sitePackages"
        Invoke-Checked $PythonExe @(
            (Join-Path $repoRoot "deploy\handbuch.py"),
            "--output", (Join-Path $sitePackages "infraportal\betriebshandbuch.pdf")
        )
    }
    finally {
        $env:PYTHONPATH = $oldPythonPath
    }
    # Vorkompilieren: der Dienst darf im Programmordner nicht schreiben. olefile 0.47 liefert mit
    # olefile2.py eine nie importierte Python-2-Datei mit, an der compileall abbricht (seit 1.39.0
    # über pymsi im Paket); sie bleibt unübersetzt.
    Invoke-Checked $PythonExe @("-m", "compileall", "-q", "-j", "0", "-x", "[\\/]olefile[\\/]olefile2\.py$", $sitePackages)
    Invoke-Checked $PythonExe @("-m", "compileall", "-q", $ocrDir)
    # pip --target legt Startprogramme nach site-packages\bin; sie verweisen auf das Python des
    # Paketbaus und taugen im Paket nicht. Seit 3.71.0 fällt der Ordner wieder ganz weg: In 3.70.1
    # und 3.70.2 blieb darin ruff.exe; die Hinweise im Git-Editor kommen jetzt von pyflakes (reines
    # Python). Das Paket soll keine ausführbare Datei aus einer Python-Abhängigkeit enthalten.
    Get-ChildItem -Path $sitePackages -Directory -Filter "bin" | Remove-Item -Recurse -Force
    Get-ChildItem -Path $ocrDir -Directory -Filter "bin" | Remove-Item -Recurse -Force
    $strayExe = @(Get-ChildItem -Path $sitePackages, $ocrDir, $moduleDir, $drawioDir -Recurse -File -Filter "*.exe")
    if ($strayExe.Count -gt 0) {
        throw "Ausfuehrbare Dateien in site-packages, texterkennung, powershell-module oder drawio: $($strayExe.FullName -join ', ')"
    }

    # --- Skripte und Vorlagen --------------------------------------------------------------
    foreach ($file in "install.ps1", "uninstall.ps1", "auto-update.ps1", "ad-log-pruefen.ps1", "portal.env.example", "web.config.template", "install.config.example.psd1", "README.md", "ANLEITUNG.md") {
        Copy-Item -Path (Join-Path $PSScriptRoot $file) -Destination $stage
    }
    # Seit 4.6.0: Wartungsseite fuer HTTP 502, gemeinsam mit dem Docker-Weg in deploy/wartung.
    Copy-Item -Path (Join-Path $PSScriptRoot "..\wartung\wartung.html") -Destination $stage
    Set-Content -Path (Join-Path $stage "VERSION") -Value $appVersion -Encoding ascii

    # --- Sammelskripte (seit 2.16.0; vorher fehlten sie im Paket) ---------------------------
    # Für einen Verwaltungsrechner: system-abfrage.ps1 (Windows), linux-abfrage.py und
    # linux-abfrage.sh (Linux). install.ps1 fasst den Ordner nicht an.
    $scriptDir = Join-Path $stage "skripte"
    New-Item -ItemType Directory -Path $scriptDir | Out-Null
    # Seit 3.8.0 dazu securitycenter-test.ps1: prüft die API des Security Center ohne das Portal.
    # Seit 3.13.0 dazu hana-abfrage.py: meldet den Zustand von HANA-Datenbanken (Anwendung SAP).
    foreach ($file in "system-abfrage.ps1", "linux-abfrage.py", "linux-abfrage.sh", "securitycenter-test.ps1", "hana-abfrage.py", "portal-uebergabe.ps1", "lizenzen-melden.ps1") {
        Copy-Item -Path (Join-Path $repoRoot "deploy\skripte\$file") -Destination $scriptDir
    }

    # --- Grafana-Dashboards (seit 2.14.0) --------------------------------------------------
    # Nur zum Mitnehmen: install.ps1 fasst den Ordner nicht an.
    $grafanaDir = Join-Path $stage "grafana"
    New-Item -ItemType Directory -Path $grafanaDir | Out-Null
    foreach ($pattern in "datenquelle.yaml", "dashboards.yaml", "README.md") {
        Copy-Item -Path (Join-Path $repoRoot "deploy\grafana\$pattern") -Destination $grafanaDir
    }
    # Seit 3.38.0 liegen die Dashboards im Paket des Portals (für das mitgelieferte Grafana).
    Copy-Item -Path (Join-Path $repoRoot "src\infraportal\monitoring\dashboards\portal-*.json") -Destination $grafanaDir

    # --- IIS-Erweiterungen von Microsoft ---------------------------------------------------
    # URL Rewrite und ARR liegen nicht im Paket. iis-module-laden.ps1 lädt sie bei Bedarf direkt bei
    # Microsoft und prüft SHA-256 und Signatur; Quelle, Version und SHA-256: deploy/iis-modules.json
    $iisDir = Join-Path $stage "iis"
    New-Item -ItemType Directory -Path $iisDir | Out-Null
    Copy-Item -Path (Join-Path $repoRoot "deploy\iis-modules.json") -Destination $iisDir
    Copy-Item -Path (Join-Path $PSScriptRoot "iis-module-laden.ps1") -Destination $iisDir
    Copy-Item -Path (Join-Path $PSScriptRoot "iis-LIZENZ.txt") -Destination (Join-Path $iisDir "LIZENZ.txt")

    # --- Prometheus und Alertmanager (seit 3.0.0) ------------------------------------------
    # Offizielle Windows-Programme aus den GitHub-Releases; Version und SHA-256:
    # deploy/monitoring-bundle.json. install.ps1 startet sie als Aufgaben unter LOKALER DIENST.
    $monitoringDir = Join-Path $stage "monitoring"
    New-Item -ItemType Directory -Path $monitoringDir | Out-Null
    $bundlePinFile = Join-Path $repoRoot "deploy\monitoring-bundle.json"
    $bundlePin = Get-Content $bundlePinFile -Raw -Encoding UTF8 | ConvertFrom-Json
    foreach ($component in $bundlePin.components) {
        $file = "$($component.name)-$($component.version).windows-amd64.zip"
        $url = "https://github.com/$($component.repo)/releases/download/v$($component.version)/$file"
        # Seit 3.38.0 Grafana (OSS, AGPLv3, unverändert): eigene Download-Adresse statt GitHub.
        if ($component.PSObject.Properties.Name -contains "download") {
            $url = $component.download.Replace("{version}", $component.version)
        }
        $zip = Join-Path $work $file
        Write-Host "Lade $url"
        Invoke-WebRequest -Uri $url -OutFile $zip -UseBasicParsing
        $componentHash = (Get-FileHash -Path $zip -Algorithm SHA256).Hash.ToLowerInvariant()
        if ($componentHash -ne $component.sha256) {
            throw "Prüfsumme von $file stimmt nicht (erwartet $($component.sha256), ist $componentHash). Nach einem Versionssprung: python deploy/monitoring_pins.py --write"
        }
        $unpacked = Join-Path $work "$($component.name)-entpackt"
        Expand-Archive -Path $zip -DestinationPath $unpacked
        $inner = Get-ChildItem -Path $unpacked -Directory | Select-Object -First 1
        Move-Item -Path $inner.FullName -Destination (Join-Path $monitoringDir $component.name)
        if ($component.name -eq "grafana") {
            # AGPLv3, Abschnitt 6 d: neben dem Programm sagen, wo der Quellcode liegt. Die
            # Lizenz selbst (LICENSE) liegt dem Ordner aus dem offiziellen Paket schon bei.
            $sourceNote = @(
                "Grafana OSS $($component.version), unverändert aus $url",
                "Lizenz: GNU Affero General Public License v3 (LICENSE in diesem Ordner).",
                "Quellcode genau dieser Version: https://github.com/grafana/grafana/tree/v$($component.version)",
                "Das Infrastruktur-Portal liefert Grafana nur mit; es ändert Grafana nicht."
            ) -join "`r`n"
            [System.IO.File]::WriteAllText((Join-Path (Join-Path $monitoringDir "grafana") "QUELLCODE.txt"), "$sourceNote`r`n", (New-Object System.Text.UTF8Encoding($false)))
        }
        Write-Host "$($component.name) $($component.version) geprüft (SHA-256 $componentHash)"
    }
    Copy-Item -Path $bundlePinFile -Destination $monitoringDir

    # --- Starter der vier Programme --------------------------------------------------------
    # Eigene Kopie des Python: Liefen sie über das Python des Portals, müsste jedes Update sie
    # beenden, um es zu ersetzen. runlogged.py braucht nur die Standardbibliothek; ohne SQLite
    # und OpenSSL bleibt der Starter gleich, wenn das Paket nur diese tauscht.
    $starterDir = Join-Path $monitoringDir "starter"
    Copy-Item -Path $pythonDir -Destination $starterDir -Recurse
    Remove-Item -Path (Join-Path $starterDir "*") -Include "sqlite3.dll", "_sqlite3.pyd", "_ssl.pyd", "_hashlib.pyd", "libssl-*.dll", "libcrypto-*.dll"
    @($stdlibZip.Name, ".") | Set-Content -Path (Join-Path $starterDir $pthFile.Name) -Encoding ascii
    Copy-Item -Path (Join-Path $repoRoot "src\infraportal\runlogged.py") -Destination $starterDir

    # Daran erkennt install.ps1, welches Programm ein Update ersetzen muss: bei den vieren die
    # Prüfsumme des Downloads (sie kommen unverändert ins Paket), beim Starter die seiner Dateien.
    $programs = [ordered]@{}
    foreach ($component in $bundlePin.components) {
        $programs[$component.name] = [ordered]@{ version = $component.version; stand = $component.sha256 }
    }
    $starterFiles = [string[]] @(Get-ChildItem -Path $starterDir -Recurse -File -Force | ForEach-Object {
            "$($_.FullName.Substring($starterDir.Length + 1)) $((Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash)"
        })
    [Array]::Sort($starterFiles, [StringComparer]::Ordinal)
    $hasher = [System.Security.Cryptography.SHA256]::Create()
    $starterHash = [BitConverter]::ToString($hasher.ComputeHash([System.Text.Encoding]::UTF8.GetBytes($starterFiles -join "`n"))).Replace("-", "").ToLowerInvariant()
    $programs["starter"] = [ordered]@{ version = $PythonVersion; stand = $starterHash }
    [System.IO.File]::WriteAllText((Join-Path $monitoringDir "programme.json"), (ConvertTo-Json -InputObject $programs), (New-Object System.Text.UTF8Encoding($false)))

    # --- Selbsttest des Pakets -------------------------------------------------------------
    $packagedPython = Join-Path $pythonDir "python.exe"
    Invoke-Checked $packagedPython @("-c", "import infraportal, infraportal.web, cryptography, sqlite3; assert sqlite3.sqlite_version == '$sqliteVersion', sqlite3.sqlite_version; print('Paket-Selbsttest ok', infraportal.__version__, 'SQLite', sqlite3.sqlite_version)")

    # Starter: läuft ohne den Rest des Pakets und reicht den Rückgabewert des Programms durch.
    Invoke-Checked (Join-Path $starterDir "python.exe") @((Join-Path $starterDir "runlogged.py"), "--", (Join-Path $env:SystemRoot "System32\cmd.exe"), "/d", "/c", "exit 0")

    # Texterkennung: Die Bibliothek lädt mit dem Python des Pakets (DLLs, Suchpfad) und startet
    # mit den mitgelieferten Sprachdaten.
    Invoke-Checked $packagedPython @("-c", "from infraportal.docs import ocr; found = ocr.find_library('deu'); assert found is not None, 'tesserocr oder deu.traineddata fehlt'; print('Paket-Selbsttest ok Texterkennung:', ocr.describe(found))")

    # PSScriptAnalyzer: Das Portal findet das Modul des Pakets, und es liefert Hinweise.
    Invoke-Checked $packagedPython @("-c", "from infraportal.git import lint; assert lint.BUNDLED_MODULE.is_file(), lint.BUNDLED_MODULE; found = lint.lint('a.ps1', 'gci'); assert found.hints, found.note; print('Paket-Selbsttest ok PSScriptAnalyzer:', found.hints[0].rule)")

    Compress-Archive -Path (Join-Path $stage "*") -DestinationPath $zipPath
    $zipHash = (Get-FileHash -Path $zipPath -Algorithm SHA256).Hash.ToLowerInvariant()
    # Mit LF, damit auch sha256sum -c unter Linux die Datei lesen kann.
    [System.IO.File]::WriteAllText("$zipPath.sha256", "$zipHash  $packageName.zip`n", (New-Object System.Text.ASCIIEncoding))
    Write-Host "Paket erstellt: $zipPath"
    Write-Host "SHA-256: $zipHash"
}
finally {
    Remove-Item -Path $work -Recurse -Force -ErrorAction SilentlyContinue
}
