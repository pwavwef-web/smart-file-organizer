param([string]$InnoCompiler = "", [switch]$SkipTests)
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
Push-Location $projectRoot
try {
    $python = Join-Path $projectRoot '.venv\Scripts\python.exe'
    if (!(Test-Path -LiteralPath $python)) { throw 'Create .venv and install requirements-build.txt first.' }
    if (!$SkipTests) {
        # A release is only built from code whose tests pass.
        & $python -m unittest discover -s tests -q
        if ($LASTEXITCODE -ne 0) { throw 'Tests failed; no release was built. Fix them, or pass -SkipTests for a local experiment.' }
    }
    & $python packaging/generate_icon.py
    if ($LASTEXITCODE -ne 0) { throw 'Icon generation failed.' }
    $version = & $python packaging/version_info.py build/version_info.txt
    if ($LASTEXITCODE -ne 0) { throw 'Version resource generation failed.' }
    & $python -m PyInstaller --noconfirm --clean --windowed --onedir --name SmartFileOrganizer --icon smart_sorter/assets/organizer.ico --version-file build/version_info.txt --add-data 'smart_sorter/assets:smart_sorter/assets' --hidden-import pypdf --hidden-import anthropic desktop_launcher.pyw
    if ($LASTEXITCODE -ne 0) { throw 'App build failed.' }
    # Smoke test: the frozen app must import everything it needs before it is packaged.
    & (Join-Path $projectRoot 'dist\SmartFileOrganizer\SmartFileOrganizer.exe') --self-check | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "The built app failed its self-check (exit code $LASTEXITCODE)." }
    if (!$InnoCompiler) {
        $candidates = @((Join-Path $projectRoot '.tools\InnoSetup\ISCC.exe'), "$env:LOCALAPPDATA\Programs\Inno Setup 7\ISCC.exe", "${env:ProgramFiles}\Inno Setup 7\ISCC.exe", "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe")
        $InnoCompiler = $candidates | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
    }
    if (!$InnoCompiler) { throw 'Pass -InnoCompiler with the path to ISCC.exe.' }
    & $InnoCompiler "/DAppVersion=$version" packaging/installer.iss
    if ($LASTEXITCODE -ne 0) { throw 'Installer compilation failed.' }
    $installer = Join-Path $projectRoot "release\SmartFileOrganizer-Setup-$version.exe"
    $hash = (Get-FileHash -LiteralPath $installer -Algorithm SHA256).Hash.ToLowerInvariant()
    Set-Content -LiteralPath "$installer.sha256" -Value "$hash  SmartFileOrganizer-Setup-$version.exe" -Encoding ascii
    Write-Host "Built release\SmartFileOrganizer-Setup-$version.exe"
    Write-Host "SHA-256 $hash"
} finally { Pop-Location }
