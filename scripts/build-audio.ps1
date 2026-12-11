param([switch]$Debug, [string]$Output)
$ErrorActionPreference = 'Stop'
$project = Split-Path -Parent $PSScriptRoot
$vswhere = Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio\Installer\vswhere.exe'
$vs = & $vswhere -latest -products '*' -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
if (-not $vs) { throw 'Visual Studio Build Tools with Desktop development with C++ are required.' }
$toolchain = Join-Path $vs 'Common7\Tools\VsDevCmd.bat'
$source = Join-Path $project 'native\audio.cpp'
$output = if ($Output) { [System.IO.Path]::GetFullPath($Output) } else { Join-Path $project 'auralis\auralis_audio.dll' }
$build = Join-Path $project 'build'
$flags = if ($Debug) { '/Od /Zi' } else { '/O2 /DNDEBUG' }
New-Item -ItemType Directory -Path $build -Force | Out-Null
New-Item -ItemType Directory -Path (Split-Path -Parent $output) -Force | Out-Null
Push-Location $build
try {
    cmd.exe /d /c ('call "{0}" -no_logo -arch=x64 && cl /nologo /std:c++20 /EHsc /W4 /LD /MT {1} "{2}" /link /OUT:"{3}" ole32.lib uuid.lib avrt.lib cfgmgr32.lib' -f $toolchain, $flags, $source, $output)
    if ($LASTEXITCODE -ne 0) { throw 'Native audio build failed.' }
} finally {
    Pop-Location
}
