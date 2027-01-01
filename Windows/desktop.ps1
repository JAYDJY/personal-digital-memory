$ErrorActionPreference = 'Stop'
Set-Location (Join-Path $PSScriptRoot '..')
function Confirm-Step { if ($LASTEXITCODE -ne 0) { throw "Command failed: $LASTEXITCODE" } }
$modules = (Select-String -Path Scripts/build.sh -Pattern '^for pyfile in (.+); do').Matches.Groups[1].Value.Split(' ')
$imports = $modules | ForEach-Object { '--hidden-import=' + [IO.Path]::GetFileNameWithoutExtension($_) }
./Windows/tools.ps1
$env:PDM_BUNDLED_BIN_DIR = (Resolve-Path Windows/src-tauri/bin).Path
python Windows/test_storage_win.py
Confirm-Step
New-Item -ItemType Directory -Force Windows/src-tauri/ChromeExtension | Out-Null
Copy-Item ChromeExtension/* Windows/src-tauri/ChromeExtension -Recurse -Force
python -m PyInstaller --collect-all pypdfium2_raw --copy-metadata pypdf --copy-metadata striprtf --copy-metadata zstandard --hidden-import win32timezone --hidden-import win32com.shell.shell --clean --noconfirm --onedir --noupx --copy-metadata tzdata --name pdm-engine --paths Backend @imports Windows/engine.py
Confirm-Step
New-Item -ItemType Directory -Force Windows/src-tauri/engine | Out-Null
Copy-Item dist/pdm-engine/* Windows/src-tauri/engine -Recurse -Force
Set-Location Windows
python test_engine.py src-tauri/engine/pdm-engine.exe
Confirm-Step
npm ci --no-audit --no-fund
Confirm-Step
npm run tauri -- build --bundles nsis -- --locked
Confirm-Step
$release = 'src-tauri/target/release'
$name = 'PDM-M9.1-Portable-x64'
New-Item -ItemType Directory -Path "dist/$name" | Out-Null
Copy-Item "$release/pdm-desktop.exe",../LICENSE,Desktop.txt "dist/$name/"
Copy-Item src-tauri/engine,src-tauri/bin,src-tauri/ChromeExtension "dist/$name/" -Recurse
Copy-Item "$release/bundle/nsis/*setup.exe" dist/PDM-M9.1-Setup-x64.exe
Compress-Archive "dist/$name" "dist/$name.zip"
$test = Join-Path ([IO.Path]::GetTempPath()) ("PDM 桌面 " + [guid]::NewGuid())
Expand-Archive "dist/$name.zip" -DestinationPath $test
python test_engine.py "$test/$name/engine/pdm-engine.exe"
Confirm-Step
function Test-Desktop([string]$Folder) {
$proc = Start-Process "$Folder/pdm-desktop.exe" -PassThru
try {
    for ($i=0; $i -lt 30; $i++) {
        Start-Sleep 1
        $proc.Refresh()
        if ($proc.HasExited) { throw 'App stopped before GUI launched' }
        if ($proc.MainWindowTitle -like '*M9*') { break }
    }
    if ($proc.MainWindowTitle -notlike '*M9*') { throw 'Window not found' }
    Write-Output $proc.MainWindowTitle
    foreach ($part in 'bin/restic.exe','bin/rclone.exe','ChromeExtension/manifest.json','engine/pdm-engine.exe') {
        if (!(Test-Path "$Folder/$part")) {throw "Missing: $part"}
    }
    Start-Sleep 2
    $workers = Get-CimInstance Win32_Process -Filter "ParentProcessId = $($proc.Id)" |
        Where-Object { $_.Name -eq 'pdm-engine.exe' -and $_.CommandLine -match '--background' }
    if (!$workers) { throw 'Desktop background worker is not running' }
} finally {
    if (!$proc.HasExited) { Stop-Process -Id $proc.Id -Force; $proc.WaitForExit() }
}
}
# Install only on the disposable Actions runner.
if ($env:GITHUB_ACTIONS -eq "true") {
    Test-Desktop "$test/$name"
    $installed = Join-Path $env:RUNNER_TEMP ("Installed-" + [guid]::NewGuid())
    $setup = Start-Process "dist/PDM-M9.1-Setup-x64.exe" -ArgumentList "/S /D=$installed" -PassThru -Wait
    if ($setup.ExitCode -ne 0) { throw "Setup failed" }
    Test-Desktop $installed
}
$lines = Get-FileHash "dist/$name.zip",dist/PDM-M9.1-Setup-x64.exe | ForEach-Object { $_.Hash.ToLowerInvariant() + '  ' + (Split-Path $_.Path -Leaf) }
($lines -join "`n") + "`n" | Set-Content dist/SHA256SUMS.txt -Encoding ascii -NoNewline
