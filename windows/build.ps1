# SPDX-License-Identifier: GPL-3.0-or-later
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path "$PSScriptRoot\..").Path
$cache = "$root\build\win-dev"
$dest = "$root\build\win64"
$src = "$root\build\win-moonlight"
$commit = '064249bf8bb475c8580bc913a34aefb62ea8b811'
function Invoke-Checked {
    $program = $args[0]
    $arguments = $args[1..($args.Length - 1)]
    & $program @arguments
    if ($LASTEXITCODE -ne 0) { throw "$program failed: $LASTEXITCODE" }
}
if (Test-Path $src) { throw "Use a fresh build directory. Existing checkout: $src" }
if (Test-Path $dest) { throw "Move the previous output first: $dest" }
New-Item -ItemType Directory -Force $cache | Out-Null
Push-Location $root
try {
    Invoke-Checked git submodule update --init reference/openflydigi
    Invoke-Checked git -c core.autocrlf=false clone --no-checkout https://github.com/Nonary/moonlight-qt.git $src
    Set-Location $src
    Invoke-Checked git -c core.autocrlf=false checkout --detach $commit
    Invoke-Checked git submodule update --init --recursive
    Invoke-Checked git apply --ignore-space-change "$PSScriptRoot\moonlight.patch"
    Copy-Item "$root\src\MoonlightFeedbackExport.h","$root\src\SelectTouchpad.h","$root\src\AudioHaptics.h" app\streaming\input
    Invoke-Checked powershell.exe -NoProfile -File "$src\setup-deps.ps1"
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
    $batch.Remove($start, $end - $start) | Set-Content scripts\build-portable.bat -Encoding ASCII
    Invoke-Checked cmd.exe /c scripts\build-portable.bat Release x64
    $vs = & scripts\vswhere.exe -products "*" -latest -property installationPath
    if (!$vs) { throw 'Visual Studio 2022 C++ tools required' }
    Set-Location $cache
    $cmd = "call ""$vs\VC\Auxiliary\Build\vcvarsall.bat"" x64 && cl /EHsc /std:c++17 /MT /O2 /I""$root\src"" ""$PSScriptRoot\probe.cpp"" /Fe:probe.exe"
    Invoke-Checked cmd.exe /c $cmd
    Invoke-Checked curl.exe -fsSL https://www.python.org/ftp/python/3.12.10/python-3.12.10-embed-amd64.zip -o py.zip
    Invoke-Checked python -m pip download --only-binary=:all: --no-deps --platform win_amd64 --python-version 312 --abi cp312 --implementation cp hidapi==0.14.0.post4 numpy==2.2.6
    Set-Location "$root\reference\openflydigi\xhaptics"
    Invoke-Checked go build -trimpath -ldflags "-s -w" -o "$cache\hpss.exe" "$PSScriptRoot\hpss.go"
    $gonum = go list -m -f '{{.Dir}}' gonum.org/v1/gonum
    Copy-Item "$gonum\LICENSE" "$cache\Gonum-LICENSE.txt"
    Copy-Item "$(go env GOROOT)\LICENSE" "$cache\Go-LICENSE.txt"
    (Get-Content ..\LICENSES\MIT.txt -Raw).Replace('<year> <copyright holders>', '2026 Mikalai Kaliaha') | Set-Content "$cache\OpenFlydigi-MIT.txt" -Encoding UTF8
    Set-Location $cache
    Invoke-Checked python "$PSScriptRoot\package.py" $cache $dest
    Copy-Item "$src\build\deploy-x64-release" "$dest\Moonlight" -Recurse
    Copy-Item "$src\LICENSE" "$dest\Moonlight\LICENSE"
    Set-Location $dest
    if (!(Test-Path 'Moonlight\Moonlight.exe')) { throw 'Missing Moonlight.exe' }
    Invoke-Checked .\runtime\python.exe -X utf8 win_client.py selftest
    Invoke-Checked .\runtime\python.exe -X utf8 tests\test_windows_client.py
    Invoke-Checked .\runtime\python.exe -X utf8 tests\test_windows_web.py
} finally {
    Pop-Location
}
