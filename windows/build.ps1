# SPDX-License-Identifier: GPL-3.0-or-later
param(
    [switch]$Offline,
    [string]$OutputDir,
    [string]$MoonlightDir,
    [switch]$TestTray
)
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path "$PSScriptRoot\..").Path
$cache = "$root\build\win-dev"
$dest = "$root\build\win64"
$src = "$root\build\win-moonlight"
if ($Offline) { $dest = "$root\build\win64-offline" }
if ($OutputDir) { $dest = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($OutputDir) }
$commit = '064249bf8bb475c8580bc913a34aefb62ea8b811'
function Invoke-Checked {
    $program = $args[0]
    $arguments = $args[1..($args.Length - 1)]
    & $program @arguments
    if ($LASTEXITCODE -ne 0) { throw "$program failed: $LASTEXITCODE" }
}
if ($Offline -and $MoonlightDir) { throw 'Choose either -Offline or -MoonlightDir' }
if ($MoonlightDir) {
    $MoonlightDir = (Resolve-Path -LiteralPath $MoonlightDir).Path
    if ($dest.StartsWith($MoonlightDir.TrimEnd('\') + '\', [StringComparison]::OrdinalIgnoreCase)) {
        throw 'OutputDir must be outside MoonlightDir'
    }
    foreach ($name in 'Moonlight.exe', 'LICENSE') {
        if (!(Test-Path -LiteralPath "$MoonlightDir\$name" -PathType Leaf)) { throw "Missing $name in $MoonlightDir" }
    }
} elseif (!$Offline -and (Test-Path $src)) {
    throw "Use a fresh build directory. Existing checkout: $src"
}
if (Test-Path $dest) { throw "Move the previous output first: $dest" }
New-Item -ItemType Directory -Force $cache | Out-Null
Push-Location $root
try {
    Invoke-Checked git submodule update --init reference/openflydigi
    if (!$Offline -and !$MoonlightDir) {
        Invoke-Checked git -c core.autocrlf=false clone --no-checkout https://github.com/Nonary/moonlight-qt.git $src
        Set-Location $src
        Invoke-Checked git -c core.autocrlf=false checkout --detach $commit
        Invoke-Checked git submodule update --init --recursive
        Invoke-Checked git apply --ignore-space-change "$PSScriptRoot\moonlight.patch"
        if (!(Select-String -Quiet -SimpleMatch 'xhaptics_feedback::exportAudioHaptics' -Path app\streaming\audio\audio.cpp)) {
            throw 'Moonlight feedback patch did not reach the source tree'
        }
        Copy-Item "$root\src\MoonlightFeedbackExport.h","$root\src\SelectTouchpad.h","$root\src\AudioHaptics.h" app\streaming\input
        # Only the x64 archive from this revision's setup-deps.ps1 is needed.
        $deps = "$cache\moonlight-deps-v8-x64.zip"
        $sha = '9f906c7e4c10ce41bda3c9b499f74c5a4b07f37ddea84e5d871e1c681267a3a0'
        if (!(Test-Path $deps) -or (Get-FileHash $deps).Hash -ne $sha) {
            Invoke-Checked curl.exe -fsSL --retry 2 https://github.com/moonlight-stream/moonlight-qt-deps/releases/download/v8/Windows-x64.zip -o $deps
            if ((Get-FileHash $deps).Hash -ne $sha) { throw 'Invalid Moonlight x64 dependencies' }
        }
        New-Item -ItemType Directory -Force libs\windows | Out-Null
        Invoke-Checked tar.exe -xf $deps -C libs\windows
        # Build Tools is a separate VS product. Portable builds do not need WiX.
        $batch = Get-Content scripts\build-arch.bat -Raw
        $batch = $batch.Replace('%VSWHERE% -latest','%VSWHERE% -products * -latest').Replace('jom.exe %BUILD_CONFIG%', 'jom.exe -j 8 %BUILD_CONFIG%')
        # Skip debug symbol archival (7-Zip) for the portable build.
        $start = $batch.IndexOf('echo Saving PDBs')
        $end = $batch.IndexOf('echo Copying DLL dependencies')
        if ($start -lt 0 -or $end -le $start) { throw 'Upstream symbol packaging has changed' }
        $batch = $batch.Remove($start, $end - $start)
        $start = $batch.IndexOf('echo Building MSI')
        $end = $batch.IndexOf('echo Copying application binary')
        if ($start -lt 0 -or $end -le $start) { throw 'Upstream packaging script has changed' }
        $batch = $batch.Remove($start, $end - $start)
        # We consume the deployment tree directly. Avoid a redundant upstream ZIP.
        $start = $batch.IndexOf('powershell -NoProfile -Command "Compress-Archive')
        $end = $batch.IndexOf('echo Build successful')
        if ($start -lt 0 -or $end -le $start) { throw 'Upstream portable ZIP step has changed' }
        $batch.Remove($start, $end - $start) | Set-Content scripts\build-portable.bat -Encoding ASCII
        Invoke-Checked cmd.exe /c scripts\build-portable.bat Release x64
        $MoonlightDir = "$src\build\deploy-x64-release"
        Copy-Item "$src\LICENSE" "$MoonlightDir\LICENSE"
    }
    $finder = "${env:ProgramFiles(x86)}\Microsoft Visual Studio\Installer\vswhere.exe"
    $vs = & $finder -products '*' -version '[17.0,18.0)' -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -latest -property installationPath
    if (!$vs) { throw 'Visual Studio 2022 C++ tools required' }
    Set-Location $cache
    $cmd = "call ""$vs\VC\Auxiliary\Build\vcvarsall.bat"" x64 && cl /EHsc /std:c++17 /MT /O2 /I""$root\src"" ""$PSScriptRoot\probe.cpp"" /Fe:probe.exe"
    Invoke-Checked cmd.exe /c $cmd
    if (!(Test-Path py.zip)) {
        Invoke-Checked curl.exe -fsSL --retry 2 https://www.python.org/ftp/python/3.12.10/python-3.12.10-embed-amd64.zip -o py.zip.part
        Move-Item py.zip.part py.zip
    }
    if (!(Test-Path 'hidapi-0.14.0.post4-cp312-cp312-win_amd64.whl') -or !(Test-Path 'numpy-2.2.6-cp312-cp312-win_amd64.whl')) {
        Invoke-Checked python -m pip download --only-binary=:all: --no-deps --platform win_amd64 --python-version 312 --abi cp312 --implementation cp hidapi==0.14.0.post4 numpy==2.2.6
    }
    Set-Location "$root\reference\openflydigi\xhaptics"
    Invoke-Checked go build -trimpath -ldflags "-s -w" -o "$cache\hpss.exe" "$PSScriptRoot\hpss.go"
    $gonum = go list -m -f '{{.Dir}}' gonum.org/v1/gonum
    if ($LASTEXITCODE -ne 0 -or !$gonum) { throw 'Cannot locate Gonum module' }
    # The Go module cache gives copied licenses the read-only attribute.
    Copy-Item "$gonum\LICENSE" "$cache\Gonum-LICENSE.txt" -Force
    Copy-Item "$(go env GOROOT)\LICENSE" "$cache\Go-LICENSE.txt" -Force
    (Get-Content ..\LICENSES\MIT.txt -Raw).Replace('<year> <copyright holders>', '2026 Mikalai Kaliaha') | Set-Content "$cache\OpenFlydigi-MIT.txt" -Encoding UTF8
    Set-Location $cache
    Invoke-Checked python "$PSScriptRoot\package.py" $cache $dest
    if (!$Offline) {
        # A used portable tree also contains pairing keys, host metadata and logs.
        # Copy only the x64 deployment files and Qt runtime directories.
        $runtimeDirs = 'iconengines','imageformats','networkinformation','platforms','qml','tls','translations'
        $runtimeFiles = 'Moonlight.exe','LICENSE','gamecontrollerdb.txt','portable.dat','portable.dat.inactive','qt.conf'
        New-Item -ItemType Directory "$dest\Moonlight" | Out-Null
        Get-ChildItem -LiteralPath $MoonlightDir | Where-Object {
            if ($_.PSIsContainer) { $_.Name -in $runtimeDirs }
            else { $_.Name -in $runtimeFiles -or $_.Extension -eq '.dll' }
        } | Copy-Item -Destination "$dest\Moonlight" -Recurse
        if (!(Test-Path "$dest\Moonlight\Moonlight.exe")) { throw 'Missing Moonlight.exe' }
    }
    Set-Location $dest
    Invoke-Checked .\runtime\python.exe -X utf8 win_client.py selftest
    Invoke-Checked .\runtime\python.exe -X utf8 tests\test_windows_client.py
    Invoke-Checked .\runtime\python.exe -X utf8 tests\test_windows_web.py
    if ($TestTray) {
        Invoke-Checked .\runtime\python.exe -X utf8 "$PSScriptRoot\smoke_tray.py"
    }
} finally {
    Pop-Location
}
