[CmdletBinding()]
param(
    [string]$Python,
    [string]$Output
)

$ErrorActionPreference = 'Stop'
if (-not $Output) {
    $Output = Join-Path $PSScriptRoot ("training_runs\wet_edge_v1_" + (Get-Date -Format 'yyyyMMdd_HHmmss_fff'))
}
$venv = Join-Path $PSScriptRoot '.venv\wet-edge-training'
$venvPython = Join-Path $venv 'Scripts\python.exe'
$requirements = Join-Path $PSScriptRoot 'laptop\requirements-wet-edge.txt'
if (-not (Test-Path -LiteralPath $venvPython -PathType Leaf)) {
    if ($Python) {
        & $Python -m venv $venv
    } else {
        & py.exe -3.12 -m venv $venv
    }
    if ($LASTEXITCODE -ne 0) {
        throw 'Install Python 3.12 or specify -Python with the path to python.exe.'
    }
}

& $venvPython -m pip install --disable-pip-version-check -r $requirements
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

$entry = Join-Path $PSScriptRoot 'laptop\reproduce_wet_edge.py'
& $venvPython $entry --output $Output
exit $LASTEXITCODE
