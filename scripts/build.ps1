$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")
if (!(Test-Path ".venv\Scripts\python.exe")) { py -3.12 -m venv .venv }
if ($LASTEXITCODE -ne 0) { throw "Python environment creation failed." }
$python = ".\.venv\Scripts\python.exe"
& $python -m pip install -r requirements.txt "pyinstaller>=6.14,<7"
if ($LASTEXITCODE -ne 0) { throw "Dependency installation failed." }
& $python -m unittest discover -s tests -v
if ($LASTEXITCODE -ne 0) { throw "Tests failed." }
& $python -m PyInstaller --noconfirm --clean --onedir --windowed --name MatterProxy --collect-submodules bleak --collect-submodules winrt --collect-submodules websockets launcher.py
if ($LASTEXITCODE -ne 0) { throw "Build failed." }
Write-Host "Run dist\MatterProxy\MatterProxy.exe (keep the entire folder)."
