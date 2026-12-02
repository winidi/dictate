# Installs the TEST variant of the Dictate installer into a scratch folder,
# runs the installed app's --selftest with its own settings/data folders,
# uninstalls it and checks that nothing is left. A real Dictate on this PC
# (its install, settings, models, shortcuts) is not touched.
#
#   powershell -ExecutionPolicy Bypass -File packaging\windows\test-installer.ps1 `
#       -Setup packaging\dist\Dictate-Test-Setup-0.9.0.exe -Scratch C:\temp\dictate-test `
#       [-ModelDir "$env:LOCALAPPDATA\Dictate\models\parakeet-primeline-onnx"]
#
# -ModelDir links an existing Parakeet model into the scratch data folder
# (directory junction, removed again with rmdir) instead of downloading 640 MB.
# Exit code 0 when every check passed.
param(
    [Parameter(Mandatory = $true)][string]$Setup,
    [Parameter(Mandatory = $true)][string]$Scratch,
    [string]$ModelDir = ""
)
$ErrorActionPreference = "Stop"
$AppId = "{B9FA682C-3A17-4010-8EAD-22E617391AA6}_is1"   # dictate.iss, TestBuild
$UninstKey = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\$AppId"
$Setup = (Resolve-Path $Setup).Path
New-Item -ItemType Directory -Force $Scratch | Out-Null
$Scratch = (Resolve-Path $Scratch).Path
$AppDir = Join-Path $Scratch "app"
$Roaming = Join-Path $Scratch "roaming"
$Local = Join-Path $Scratch "local"
$Junction = Join-Path $Local "Dictate\models\parakeet-primeline-onnx"
$failures = @()
function Check([string]$name, [bool]$ok, [string]$info = "") {
    $mark = if ($ok) { "OK  " } else { "FAIL" }
    Write-Host ("  [{0}] {1} {2}" -f $mark, $name, $info)
    if (-not $ok) { $script:failures += $name }
}

# Shortcuts of a real Dictate must stay exactly as they are.
$shortcuts = @((Join-Path ([Environment]::GetFolderPath("Programs")) "Dictate.lnk"),
               (Join-Path ([Environment]::GetFolderPath("Startup")) "Dictate.lnk"),
               (Join-Path ([Environment]::GetFolderPath("Desktop")) "Dictate.lnk"),
               (Join-Path ([Environment]::GetFolderPath("Programs")) "Brepper Dictate.lnk"),
               (Join-Path ([Environment]::GetFolderPath("Startup")) "Brepper Dictate.lnk"),
               (Join-Path ([Environment]::GetFolderPath("Desktop")) "Brepper Dictate.lnk"))
function Stamp { $shortcuts | ForEach-Object { if (Test-Path $_) { "$_|$((Get-Item $_).LastWriteTimeUtc.Ticks)" } else { "$_|-" } } }
$before = Stamp

New-Item -ItemType Directory -Force $Roaming, (Join-Path $Local "Dictate\models") | Out-Null
if ($ModelDir) {
    if (-not (Test-Path $Junction)) { cmd /c mklink /J "$Junction" "$ModelDir" | Out-Null }
}

try {
    Write-Host "1 Install (silent) into $AppDir"
    $p = Start-Process $Setup -ArgumentList "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/DIR=`"$AppDir`"", "/LOG=`"$Scratch\install.log`"" -Wait -PassThru
    Check "setup exit code 0" ($p.ExitCode -eq 0) "($($p.ExitCode))"
    Check "Dictate.exe installed" (Test-Path (Join-Path $AppDir "Dictate.exe"))
    Check "uninstall entry in HKCU" (Test-Path $UninstKey)
    if (Test-Path $UninstKey) {
        $e = Get-ItemProperty $UninstKey
        Write-Host "     $($e.DisplayName) $($e.DisplayVersion), $($e.InstallLocation)"
    }
    $size = (Get-ChildItem $AppDir -Recurse -File | Measure-Object Length -Sum).Sum / 1MB
    Write-Host ("     installed size {0:N0} MB" -f $size)

    Write-Host "2 Selftest of the installed app (APPDATA/LOCALAPPDATA in $Scratch)"
    $saved = @{ APPDATA = $env:APPDATA; LOCALAPPDATA = $env:LOCALAPPDATA }
    $env:APPDATA = $Roaming
    $env:LOCALAPPDATA = $Local
    try {
        $report = Join-Path $Scratch "selftest.txt"
        $p = Start-Process (Join-Path $AppDir "Dictate.exe") -ArgumentList "--selftest", "--out", "`"$report`"" -Wait -PassThru -WindowStyle Hidden
    } finally {
        $env:APPDATA = $saved.APPDATA
        $env:LOCALAPPDATA = $saved.LOCALAPPDATA
    }
    if (Test-Path $report) { Get-Content $report -Encoding UTF8 | ForEach-Object { Write-Host "     $_" } }
    Check "selftest exit code 0" ($p.ExitCode -eq 0) "($($p.ExitCode))"

    Write-Host "3 Uninstall (silent)"
    $unins = Join-Path $AppDir "unins000.exe"
    Start-Process $unins -ArgumentList "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/LOG=`"$Scratch\uninstall.log`"" -Wait
    # The uninstaller hands over to a copy of itself in %TEMP% and returns early.
    $deadline = (Get-Date).AddSeconds(90)
    while (((Test-Path $UninstKey) -or (Test-Path (Join-Path $AppDir "Dictate.exe"))) -and (Get-Date) -lt $deadline) {
        Start-Sleep -Milliseconds 500
    }
    Start-Sleep -Seconds 2
    Check "uninstall entry removed" (-not (Test-Path $UninstKey))
    $left = if (Test-Path $AppDir) { @(Get-ChildItem $AppDir -Recurse -Force) } else { @() }
    Check "install folder empty or gone" ($left.Count -eq 0) ($(if ($left.Count) { "$($left.Count) items left" } else { "" }))
    Check "real Dictate shortcuts unchanged" (((Stamp) -join ";") -eq ($before -join ";"))
} finally {
    if (Test-Path $Junction) { cmd /c rmdir "$Junction" | Out-Null }
}

Write-Host ""
if ($failures.Count) { Write-Host "FAILED: $($failures -join ', ')"; exit 1 }
Write-Host "ALL CHECKS PASSED"
exit 0
