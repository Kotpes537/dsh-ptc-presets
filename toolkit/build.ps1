$ErrorActionPreference = 'Stop'
Set-Location (Join-Path $PSScriptRoot '..')
$python = (Resolve-Path 'dist/toolenv/Scripts/python.exe').Path
if (!(Test-Path 'presets/local-plugins/ptc-astra/smart-routing.mjs') -or !(Test-Path 'tests/smart-routing.mjs')) {
    throw 'Локальные файлы умной маршрутизации отсутствуют.'
}
$env:PYTHONUTF8 = "1"
$env:PYTHONDONTWRITEBYTECODE = "1"
$cached = "dist/astra63-20261212/all.zip"
$archiveArgs = @()
if (Test-Path $cached) { $archiveArgs = @("--archive", $cached) }
& $python toolkit/prepare.py @archiveArgs --output dist/netkach-assets/payload.zip
if ($LASTEXITCODE) { throw 'Ошибка подготовки ресурсов' }
$env:TOOLKIT_PAYLOAD = (Resolve-Path 'dist/netkach-assets/payload.zip').Path
& $python -m unittest discover -s tests -p 'test_toolkit*.py'
if ($LASTEXITCODE) { throw 'Ошибка тестов установщика' }
& $python -m PyInstaller --clean --noconfirm --onefile --windowed --name DSH-Netkach-Toolkit --specpath dist/netkach-spec --workpath dist/netkach-work --paths addons/research-manager --add-data "$($env:TOOLKIT_PAYLOAD);." toolkit/app.py
if ($LASTEXITCODE) { throw 'Ошибка PyInstaller' }
Get-FileHash dist/DSH-Netkach-Toolkit.exe -Algorithm SHA256
