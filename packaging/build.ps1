param([string]$InnoCompiler = "")
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
Push-Location $projectRoot
try {
    $python = Join-Path $projectRoot '.venv\Scripts\python.exe'
    if (!(Test-Path -LiteralPath $python)) { throw 'Create .venv and install requirements-build.txt first.' }
    & $python packaging/generate_icon.py
    if ($LASTEXITCODE -ne 0) { throw 'Icon generation failed.' }
    $version = & $python packaging/version_info.py build/version_info.txt
    if ($LASTEXITCODE -ne 0) { throw 'Version resource generation failed.' }
    & $python -m PyInstaller --noconfirm --clean --windowed --onedir --name SmartFileOrganizer --icon smart_sorter/assets/organizer.ico --version-file build/version_info.txt --add-data 'smart_sorter/assets:smart_sorter/assets' --hidden-import pypdf desktop_launcher.pyw
    if ($LASTEXITCODE -ne 0) { throw 'App build failed.' }
    if (!$InnoCompiler) {
        $candidates = @((Join-Path $projectRoot '.tools\InnoSetup\ISCC.exe'), "$env:LOCALAPPDATA\Programs\Inno Setup 7\ISCC.exe", "${env:ProgramFiles}\Inno Setup 7\ISCC.exe", "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe")
        $InnoCompiler = $candidates | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
    }
    if (!$InnoCompiler) { throw 'Pass -InnoCompiler with the path to ISCC.exe.' }
    & $InnoCompiler "/DAppVersion=$version" packaging/installer.iss
    if ($LASTEXITCODE -ne 0) { throw 'Installer compilation failed.' }
    Write-Host "Built release\SmartFileOrganizer-Setup-$version.exe"
} finally { Pop-Location }
