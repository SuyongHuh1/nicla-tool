[CmdletBinding()]
param(
    [string]$NiclaPort,
    [string]$UnoPort,
    [string]$UnoLedPins,
    [string]$Python,
    [ValidateRange(0, 3)][int]$Settle = 1,
    [ValidateRange(0, 1000)][int]$Probe = 0,
    [switch]$ActiveLow,
    [switch]$ShowPorts
)

$ErrorActionPreference = 'Stop'
if (-not $ShowPorts) {
    if (-not $NiclaPort -or -not $UnoPort -or -not $UnoLedPins) {
        throw 'Provide -NiclaPort COMx -UnoPort COMy -UnoLedPins "7,8", or use -ShowPorts.'
    }
    if ($NiclaPort -eq $UnoPort -or $UnoLedPins -notmatch '^\s*\d+\s*(,\s*\d+\s*)?$') {
        throw 'Use distinct COM ports and one or two comma-separated UNO pins.'
    }
    $pins = @($UnoLedPins -split ',' | ForEach-Object { [int]$_ })
    if (($pins.Count -eq 2 -and $pins[0] -eq $pins[1]) -or
        ($pins | Where-Object { $_ -lt 2 -or $_ -gt 13 })) {
        throw 'Use distinct LED control pins in the UNO D2-D13 range.'
    }
}

$venv = Join-Path $PSScriptRoot '.venv\wet-edge'
$venvPython = Join-Path $venv 'Scripts\python.exe'
$ready = Join-Path $venv '.usb-dependencies-v1'
if (-not (Test-Path -LiteralPath $venvPython -PathType Leaf)) {
    $created = $false
    if ($Python) {
        & $Python -m venv $venv
        $created = $LASTEXITCODE -eq 0
    } elseif (Get-Command py.exe -ErrorAction SilentlyContinue) {
        & py.exe -3 -m venv $venv
        $created = $LASTEXITCODE -eq 0
    }
    if (-not $Python -and -not $created -and (Get-Command python.exe -ErrorAction SilentlyContinue)) {
        & python.exe -m venv $venv
        $created = $LASTEXITCODE -eq 0
    }
    if (-not $created) { throw 'Install Python 3 for Windows or pass -Python with the path to python.exe.' }
}
if (-not (Test-Path -LiteralPath $ready -PathType Leaf)) {
    & $venvPython -m pip install 'numpy>=1.24' 'opencv-python>=4.8' 'pyserial>=3.5'
    if ($LASTEXITCODE -ne 0) { throw 'Could not install the live viewer dependencies.' }
    New-Item -ItemType File -Path $ready -Force | Out-Null
}

if ($ShowPorts) {
    & $venvPython -m serial.tools.list_ports -v
    exit $LASTEXITCODE
}

$viewer = Join-Path $PSScriptRoot 'laptop\wet_edge_viewer.py'
$viewerArgs = @($viewer, '--mode', 'pair', '--port', $NiclaPort, '--uno', $UnoPort,
                '--settle', $Settle, '--probe', $Probe, '--uno-led-pin') + $pins
if ($ActiveLow) { $viewerArgs += '--uno-active-low' }
& $venvPython @viewerArgs
exit $LASTEXITCODE
