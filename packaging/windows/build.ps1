# Builds the Windows installer for Dictate.
#
#   powershell -ExecutionPolicy Bypass -File packaging\windows\build.ps1 [-Version 1.2.3] [-Test|-WithTest] [-SkipInstaller] [-Python python.exe]
#
# -Python uses that interpreter as it is (packages already installed, as in CI)
# instead of creating .build-venv.
#
#   1. a build venv (.build-venv) with requirements.txt + server/requirements-server.txt + PyInstaller
#   2. icons and version file in packaging\build
#   3. PyInstaller one-folder bundle in packaging\dist\Dictate
#   4. Inno Setup: packaging\dist\Dictate-Setup-<version>.exe
#      (-Test: packaging\dist\Dictate-Test-Setup-<version>.exe, see dictate.iss)
#
# Needs Python 3.12 (uv or the py launcher) and Inno Setup 6 (ISCC.exe in
# .tools\innosetup, Program Files, or $env:ISCC). No admin rights.
param(
    [string]$Version = "",
    [switch]$Test,        # only the test variant
    [switch]$WithTest,    # the real installer and the test variant
    [switch]$SkipInstaller,
    [string]$Python = ""
)
$ErrorActionPreference = "Stop"
$Root = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$Build = Join-Path $Root "packaging\build"
$Dist = Join-Path $Root "packaging\dist"
New-Item -ItemType Directory -Force $Build, $Dist | Out-Null
Set-Location $Root

# --- version: -Version, $env:DICTATE_VERSION, a v* tag on HEAD, else 0.0.0 -------
if (-not $Version) { $Version = $env:DICTATE_VERSION }
if (-not $Version) {
    try {
        $ErrorActionPreference = "Continue"
        $tag = (git -C $Root tag --points-at HEAD 2>$null) | Where-Object { $_ -match '^v\d' } | Select-Object -First 1
        if ($tag -match '^v(.+)$') { $Version = $Matches[1] }
    } catch {
    } finally {
        $ErrorActionPreference = "Stop"
    }
}
if (-not $Version) { $Version = "0.0.0" }
[IO.File]::WriteAllText((Join-Path $Build "dictate_version.txt"), $Version)
Write-Host "Dictate $Version"

# --- build venv --------------------------------------------------------------
if (-not $Python) {
    $Venv = Join-Path $Root ".build-venv"
    $Python = Join-Path $Venv "Scripts\python.exe"
    if (-not (Test-Path $Python)) {
        if (Get-Command uv -ErrorAction SilentlyContinue) {
            uv venv --python 3.12 $Venv
        } else {
            py -3.12 -m venv $Venv
        }
        if (-not $?) { throw "creating $Venv failed" }
    }
    $reqs = @("-r", (Join-Path $Root "requirements.txt"), "-r", (Join-Path $Root "server\requirements-server.txt"), "pyinstaller")
    if (Get-Command uv -ErrorAction SilentlyContinue) {
        uv pip install --quiet --python $Python @reqs
    } else {
        & $Python -m pip install --quiet --upgrade pip
        & $Python -m pip install --quiet @reqs
    }
    if (-not $?) { throw "installing the packages failed" }
}

# --- icons + bundle -------------------------------------------------------------
& $Python (Join-Path $Root "packaging\make_icons.py") $Build
if (-not $?) { throw "drawing the icons failed" }
& $Python -m PyInstaller (Join-Path $Root "packaging\dictate.spec") --noconfirm --log-level WARN `
    --distpath $Dist --workpath (Join-Path $Build "pyi")
if (-not $?) { throw "PyInstaller failed" }
Write-Host "Bundle: $Dist\Dictate"
if ($SkipInstaller) { exit 0 }

# --- Inno Setup ----------------------------------------------------------------
$Iscc = $env:ISCC
foreach ($c in @((Join-Path $Root ".tools\innosetup\ISCC.exe"),
                 "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
                 "$env:ProgramFiles\Inno Setup 6\ISCC.exe",
                 "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe")) {
    if (-not $Iscc -and (Test-Path $c)) { $Iscc = $c }
}
if (-not $Iscc) { throw "ISCC.exe not found: install Inno Setup 6 or set `$env:ISCC" }
# Windows version resources take numbers only: 1.2.3-beta1 -> 1.2.3
$NumVersion = if ($Version -match '^(\d+(\.\d+){0,3})') { $Matches[1] } else { "0.0.0" }
$variants = if ($WithTest) { @($false, $true) } elseif ($Test) { @($true) } else { @($false) }
foreach ($isTest in $variants) {
    $defines = @("/Q", "/DAppVersion=$Version", "/DNumVersion=$NumVersion", "/DSourceDir=$Dist\Dictate",
                 "/DBuildDir=$Build", "/DOutputDir=$Dist")
    if ($isTest) { $defines += "/DTestBuild" }
    & $Iscc @defines (Join-Path $PSScriptRoot "dictate.iss")
    if (-not $?) { throw "Inno Setup failed" }
    $name = if ($isTest) { "Dictate-Test-Setup-$Version.exe" } else { "Dictate-Setup-$Version.exe" }
    $setup = Join-Path $Dist $name
    Write-Host ("Installer: {0}  ({1:N1} MB)" -f $setup, ((Get-Item $setup).Length / 1MB))
}
