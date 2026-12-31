$ErrorActionPreference = 'Stop'
Set-Location (Join-Path $PSScriptRoot '..')
$modules = (Select-String -Path Scripts/build.sh -Pattern '^for pyfile in (.+); do').Matches.Groups[1].Value.Split(' ')
if ($modules.Count -ne 21) { throw 'Check backend module manifest' }
$imports = $modules | ForEach-Object { '--hidden-import=' + [IO.Path]::GetFileNameWithoutExtension($_) }
$name = 'PDM-M9.0-SelfCheck-x64'
python -m PyInstaller --clean --noconfirm --onedir --noupx --copy-metadata tzdata --name $name --paths Backend @imports Windows/selfcheck.py
if ($LASTEXITCODE) { throw 'PyInstaller failed' }
Copy-Item LICENSE,Windows/README.txt "dist/$name/"
Compress-Archive -Path "dist/$name" -DestinationPath "dist/$name.zip" -Force
$test = Join-Path ([IO.Path]::GetTempPath()) ("PDM 中文 " + [guid]::NewGuid())
try {
    Expand-Archive "dist/$name.zip" -DestinationPath $test
    & "$test/$name/$name.exe" --ci
    if ($LASTEXITCODE) { throw 'Packaged self-check failed' }
} finally {
    if (Test-Path $test) { Remove-Item -LiteralPath $test -Recurse -Force }
}
$hash = (Get-FileHash "dist/$name.zip" -Algorithm SHA256).Hash.ToLowerInvariant()
# macOS shasum treats the CR in a Windows line ending as part of the filename.
"$hash  $name.zip`n" | Set-Content dist/SHA256SUMS.txt -Encoding ascii -NoNewline
