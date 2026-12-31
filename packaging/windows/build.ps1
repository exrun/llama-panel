# Build the Windows portable bundle (dist\llama-panel\ + zip) with PyInstaller.
# Usage (from the repository root, after `pip install PySide6-Essentials pyinstaller`):
#   pwsh packaging\windows\build.ps1
$ErrorActionPreference = "Stop"

$Root = Resolve-Path (Join-Path $PSScriptRoot "..\..")
Set-Location $Root

python -m PyInstaller --noconfirm --clean packaging\llama-panel.spec
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed" }

$exe = Join-Path $Root "dist\llama-panel\llama-panel.exe"
if (-not (Test-Path $exe)) { throw "build failed: $exe not found" }
$hipLauncher = Join-Path $Root "dist\llama-panel\llama-panel-hip-launcher.exe"
if (-not (Test-Path $hipLauncher)) { throw "build failed: $hipLauncher not found" }

# Headless smoke test (renders every page to PNG via the offscreen platform plugin).
$selftestOut = Join-Path $Root "dist\selftest"
if (Test-Path $selftestOut) { Remove-Item -Recurse -Force $selftestOut }
$env:QT_QPA_PLATFORM = "offscreen"
$proc = Start-Process -FilePath $exe -ArgumentList @("--selftest", "--out", $selftestOut) -PassThru -Wait
if ($proc.ExitCode -ne 0) { throw "selftest failed with exit code $($proc.ExitCode)" }
if (-not (Test-Path (Join-Path $selftestOut "selftest.json"))) { throw "selftest did not produce selftest.json" }
if (-not (Test-Path (Join-Path $selftestOut "presets.png"))) { throw "selftest did not render pages" }

$version = (python -c "import sys; sys.path.insert(0, '.'); import llama_panel; print(llama_panel.__version__)").Trim()
$zip = Join-Path $Root "dist\llama-panel-$version-windows-x64.zip"
if (Test-Path $zip) { Remove-Item $zip }
Compress-Archive -Path (Join-Path $Root "dist\llama-panel") -DestinationPath $zip
Write-Host "Built: $zip"
