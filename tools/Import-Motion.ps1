# Run from the STB workspace. Input HKX files are read only.
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$Skeleton,
    [Parameter(Mandatory)][string[]]$Clips,
    [string]$Map,
    [string]$Output,
    [string]$Tarnished = 'E:\games\SkyrimTSW\EldenRingSandbox\tarnished',
    [string]$Python = 'E:\prog\blender\5.3\python\bin\python.exe',
    [switch]$Stb,
    [switch]$Rebuild
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$work = Join-Path $root 'build\fromsoft'
$viewer = Join-Path $work 'stb-motion.exe'
if (!$Output) {
    $Output = Join-Path $work ('bank-' + (Get-Date -Format 'yyyyMMdd-HHmmss-fff'))
}
if (Test-Path -LiteralPath $Output) { throw "Choose a new bank directory ($Output already exists)" }

if ($Rebuild -or !(Test-Path -LiteralPath $viewer)) {
    $chain = Join-Path (Split-Path -Parent $Tarnished) 'toolchain'
    $saved = @{}
    foreach ($key in 'Path','CARGO_HOME','CARGO_TARGET_DIR','RUSTUP_HOME','TARNISHED_DIR') {
        $saved[$key] = [Environment]::GetEnvironmentVariable($key)
    }
    try {
        $env:TARNISHED_DIR = $Tarnished
        $env:CARGO_TARGET_DIR = Join-Path $work 'target'
        if (Test-Path -LiteralPath "$chain\cargo\bin\cargo.exe") {
            $env:CARGO_HOME = Join-Path $chain 'cargo'
            $env:RUSTUP_HOME = Join-Path $chain 'rustup'
            $env:Path = "$chain\cargo\bin;$env:Path"
        }
        & cargo build --locked --offline --manifest-path "$PSScriptRoot\motion-viewer\Cargo.toml"
        if ($LASTEXITCODE) { throw 'Viewer build failed. Check the Rust and Bevy cache.' }
        Copy-Item -LiteralPath "$env:CARGO_TARGET_DIR\debug\stb-motion.exe" -Destination $viewer -Force
    }
    finally {
        foreach ($key in $saved.Keys) { [Environment]::SetEnvironmentVariable($key, $saved[$key]) }
    }
}

$options = @('--tarnished', $Tarnished, '--skeleton', $Skeleton, '--out', $Output)
if ($Map) { $options += @('--map', $Map) }
& $Python -X utf8 -B "$PSScriptRoot\motion_bank.py" @options -- @Clips
if ($LASTEXITCODE) { throw 'Motion import failed' }
& $viewer $Output --check
if ($LASTEXITCODE) { throw 'Bevy rejected the bank' }
if ($Stb) {
    foreach ($file in Get-ChildItem -LiteralPath $Output -Filter 'source-*.npz' -File) {
        $target = Join-Path $Output ($file.Name.Replace('source-', 'stb-'))
        & $Python -X utf8 -B "$PSScriptRoot\motion_to_stb.py" $file.FullName --out $target
        if ($LASTEXITCODE) { throw "STB pre-IK check failed on $($file.Name)" }
    }
}
Write-Output "Bank: $Output"
Write-Output "& '$viewer' '$Output'"
