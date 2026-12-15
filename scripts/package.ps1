param(
    [string]$Python = '.venv\Scripts\python.exe',
    [string]$Wix = 'build\wix\wix.exe'
)
$ErrorActionPreference = 'Stop'
Push-Location (Split-Path -Parent $PSScriptRoot)
try {
    $pythonExe = (Resolve-Path -LiteralPath $Python).Path
    $wixExe = (Resolve-Path -LiteralPath $Wix).Path
    $packageDll = Join-Path $PWD 'build\package\auralis_audio.dll'
    & "$PSScriptRoot\build-audio.ps1" -Output $packageDll
    & $pythonExe -m PyInstaller --noconfirm --clean --onedir --windowed `
        --name Auralis --paths . --distpath dist --workpath build\frozen --specpath build `
        --add-binary "$packageDll;auralis" `
        --add-data "$PWD\auralis\data\headphones.json;auralis/data" `
        scripts\launch_desktop.py
    if ($LASTEXITCODE -ne 0) { throw 'Failed to freeze Auralis.' }
    $payload = (Resolve-Path -LiteralPath dist\Auralis).Path
    $notices = Join-Path $payload 'Notices'
    New-Item -ItemType Directory -Force -Path $notices | Out-Null
    Copy-Item -LiteralPath docs\DATA_AND_LICENSES.md,docs\PRIVACY.md -Destination $notices
    $null = @'
from importlib.metadata import distributions
from pathlib import Path
import shutil
import sys

destination = Path(sys.argv[1])
for dist in distributions():
    name = dist.metadata['Name']
    for item in dist.files or ():
        upper = item.name.upper()
        if '.dist-info' not in str(item) or not upper.startswith(('LICENSE', 'COPYING', 'NOTICE', 'COPYRIGHT')):
            continue
        target = destination / name / item.name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(dist.locate_file(item), target)
python_license = Path(sys.base_prefix, 'LICENSE.txt')
if python_license.is_file():
    shutil.copyfile(python_license, destination / 'Python-LICENSE.txt')
'@ | & $pythonExe - $notices
    if ($LASTEXITCODE -ne 0) { throw 'Failed to gather bundled license notices.' }
    $msi = Join-Path $PWD 'dist\Auralis-0.1.0-x64.msi'
    & $wixExe build scripts\installer.wxs -arch x64 -d "Payload=$payload" -out $msi
    if ($LASTEXITCODE -ne 0) { throw 'Failed to build the Windows MSI.' }
    Get-FileHash -Algorithm SHA256 -LiteralPath $msi
} finally {
    Pop-Location
}
