<#
.SYNOPSIS
  Build the standalone 1-click Flare for Windows installer (Tauri v2 + bundled signed Python 3.13 brain) + SHA256SUMS.txt.

.DESCRIPTION
  1. Stages the signed python.org embeddable Python 3.13 brain into `src-tauri\brain\` (reusing
     `clients/windows/packaging/build-msi.ps1` if not already staged) and syncs the latest `src/freefall`.
  2. Builds the React/Vite UI and Tauri v2 NSIS 1-click installer (`Flare_<ver>_x64-setup.exe`)
     with `src-tauri\tauri.standalone.conf.json` so `brain\` is packaged directly inside the installer.
  3. Generates `SHA256SUMS.txt` alongside the installer for GitHub Releases verification.

.EXAMPLE
  pwsh clients/windows-app/packaging/build-desktop-installer.ps1 -HostPython python
#>
param(
  [string] $HostPython = "python",
  [switch] $SkipBrainStage
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

$Here = $PSScriptRoot
$AppDir = (Resolve-Path -LiteralPath (Join-Path $Here "..")).Path
$Root = (Resolve-Path -LiteralPath (Join-Path $AppDir "..\..")).Path
$TargetRoot = if ($env:CARGO_TARGET_DIR) { $env:CARGO_TARGET_DIR } else { Join-Path $Root "clients\target" }
$DestBrain = Join-Path $AppDir "src-tauri\brain"

if (-not $SkipBrainStage) {
  Write-Host "1/3 Stage signed embeddable Python brain -> $DestBrain"
  $BrainStage = Join-Path $Root "clients\windows\packaging\out\stage\brain"
  if (-not (Test-Path -LiteralPath (Join-Path $BrainStage "python\python.exe"))) {
    Write-Host "Running clients/windows/packaging/build-msi.ps1 to stage the verified signed brain..."
    & (Join-Path $Root "clients\windows\packaging\build-msi.ps1") -HostPython $HostPython
    if ($LASTEXITCODE -ne 0) { throw "brain staging failed" }
  }
  if (Test-Path -LiteralPath $DestBrain) { Remove-Item -LiteralPath $DestBrain -Recurse -Force }
  Copy-Item -LiteralPath $BrainStage -Destination $DestBrain -Recurse
  $SitePkg = Join-Path $DestBrain "python\Lib\site-packages\freefall"
  if (Test-Path -LiteralPath $SitePkg) { Remove-Item -LiteralPath $SitePkg -Recurse -Force }
  Copy-Item -LiteralPath (Join-Path $Root "src\freefall") -Destination $SitePkg -Recurse
  Get-ChildItem $DestBrain -Recurse -Directory -Filter "__pycache__" -ErrorAction SilentlyContinue | Remove-Item -Recurse -Force
}

Write-Host "2/3 Build standalone Flare NSIS 1-click installer"
Push-Location $AppDir
try {
  npm run build
  if ($LASTEXITCODE -ne 0) { throw "frontend build failed" }
  npx tauri build --bundles nsis --config src-tauri/tauri.standalone.conf.json
  if ($LASTEXITCODE -ne 0) { throw "tauri standalone build failed" }
} finally {
  Pop-Location
}

Write-Host "3/3 Generate SHA256SUMS.txt"
$NsisDir = Join-Path $TargetRoot "release\bundle\nsis"
$Setup = Get-ChildItem -Path $NsisDir -Filter "*-setup.exe" | Sort-Object LastWriteTime -Descending | Select-Object -First 1
if (-not $Setup) { throw "No NSIS setup installer found in $NsisDir" }
$Hash = (Get-FileHash -LiteralPath $Setup.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
$SumPath = Join-Path $NsisDir "SHA256SUMS.txt"
[System.IO.File]::WriteAllText($SumPath, "$Hash  $($Setup.Name)`n", (New-Object System.Text.UTF8Encoding($false)))
Write-Host "Done: $($Setup.FullName) ($([math]::Round($Setup.Length / 1MB, 2)) MB)"
Write-Host "SHA256: $Hash -> $SumPath"
