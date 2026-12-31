$ErrorActionPreference = 'Stop'
$dest = Join-Path $PSScriptRoot 'src-tauri/bin'
New-Item -ItemType Directory -Force $dest | Out-Null
function Install-PdmTool($Name,$Url,$Digest,$Executable,$LicenseUrl) {
    $tmp = Join-Path ([IO.Path]::GetTempPath()) ([guid]::NewGuid())
    New-Item -ItemType Directory $tmp | Out-Null
    try {
        Invoke-WebRequest $Url -OutFile "$tmp/archive.zip" -MaximumRetryCount 3
        if ((Get-FileHash "$tmp/archive.zip").Hash -ne $Digest) { throw "Checksum mismatch: $Name" }
        Expand-Archive "$tmp/archive.zip" -DestinationPath "$tmp/unpacked"
        $bin = @(Get-ChildItem "$tmp/unpacked" -Recurse -File -Filter $Executable)
        if ($bin.Count -ne 1) { throw "Missing tool $Name" }
        Copy-Item $bin[0].FullName "$dest/$Name.exe" -Force
        Invoke-WebRequest $LicenseUrl -OutFile "$dest/$Name-license.txt" -MaximumRetryCount 3
        & "$dest/$Name.exe" version
        if ($LASTEXITCODE) { throw "Cannot run $Name" }
    } finally { Remove-Item -LiteralPath $tmp -Recurse -Force }
}
Install-PdmTool restic 'https://github.com/restic/restic/releases/download/v0.20.0/restic_0.20.0_windows_amd64.zip' 'bba9061c3dce081701ab353ec8cb73a78be73b71a538aad560f2d1067602b7fe' 'restic_0.20.0_windows_amd64.exe' 'https://raw.githubusercontent.com/restic/restic/v0.20.0/LICENSE'
Install-PdmTool rclone 'https://github.com/rclone/rclone/releases/download/v1.76.1/rclone-v1.76.1-windows-amd64.zip' 'dd427474e0cdb8bf1461c742340c893f153ec7bede92e5c1c80659248ec1dfa8' 'rclone.exe' 'https://raw.githubusercontent.com/rclone/rclone/v1.76.1/COPYING'
