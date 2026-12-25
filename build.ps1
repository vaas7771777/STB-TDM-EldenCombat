[CmdletBinding()]
param(
    [ValidateSet('All','TDM','EldenCombat')][string]$Project = 'All',
    [string]$CMake = 'cmake',
    [string]$VcpkgRoot = $env:VCPKG_ROOT
)
$ErrorActionPreference = 'Stop'
if (-not $VcpkgRoot) { throw 'Set VCPKG_ROOT or pass -VcpkgRoot.' }
$toolchain = Join-Path $VcpkgRoot 'scripts/buildsystems/vcpkg.cmake'
if (-not (Test-Path -LiteralPath $toolchain)) { throw "Missing $toolchain" }
foreach ($name in @('TDM','EldenCombat')) {
    if ($Project -ne 'All' -and $Project -ne $name) { continue }
    $src = Join-Path $PSScriptRoot "src/$name"
    $build = Join-Path $PSScriptRoot "build/$name"
    if ($name -eq 'TDM') {
        $target = 'TrueDirectionalMovement'
        $dep = 'extern/CommonLibSSE'
        $options = @('-DVCPKG_TARGET_TRIPLET=x64-windows-static-md', '-DCOPY_OUTPUT=OFF',
            '-DCMAKE_MSVC_RUNTIME_LIBRARY=MultiThreadedDLL', '-DCMAKE_CXX_FLAGS=/EHsc /MP4 /W4')
    } else {
        $target = 'STB_EldenCombat'
        $dep = 'CommonLibSSE'
        $options = @('-DVCPKG_TARGET_TRIPLET=x64-windows-static', '-DSKYRIM_SUPPORT_AE=OFF')
    }
    if (-not (Test-Path -LiteralPath "$src/$dep/CMakeLists.txt")) { throw 'Run git submodule update --init first.' }
    & $CMake -S $src -B $build -G 'Visual Studio 18 2026' -A x64 "-DCMAKE_TOOLCHAIN_FILE=$toolchain" @options
    if ($LASTEXITCODE) { throw "CMake configure failed for $name" }
    & $CMake --build $build --config Release --target $target --parallel 5
    if ($LASTEXITCODE) { throw "Build failed for $name" }
}
