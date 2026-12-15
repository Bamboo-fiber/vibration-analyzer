# Run ESP-IDF tools against firmware/esp32 from anywhere in this repo.
#
# Examples (from the repo root):
#   .\scripts\idf.ps1 build
#   .\scripts\idf.ps1 flash monitor
#   .\scripts\idf.ps1 -Port COM7 flash monitor
#   .\scripts\idf.ps1 monitor
#
# It activates the ESP-IDF v5.4.5 PowerShell environment in a clean child
# PowerShell and runs `idf.py -C firmware\esp32 ...`, so:
#   - the caller never has to cd into the firmware directory or deactivate a
#     project venv/conda first (a venv's Activate.ps1 would otherwise restore
#     the pre-venv PATH when the IDF profile activates its own venv, wiping
#     the IDF toolchain such as cmake from PATH);
#   - the caller's shell environment (active .venv, prompt, PATH) is untouched.
param(
    [Parameter(ValueFromRemainingArguments = $true)][string[]]$AllArgs
)

$ErrorActionPreference = 'Stop'

$root = Split-Path -Parent $PSScriptRoot
$fw   = Join-Path $root 'firmware\esp32'
$idfProfile = 'C:\Espressif\tools\Microsoft.v5.4.5.PowerShell_profile.ps1'

if (-not (Test-Path $fw)) {
    Write-Error "Firmware directory not found: $fw"
}
if (-not (Test-Path $idfProfile)) {
    Write-Error "ESP-IDF profile not found: $idfProfile"
}

# Tolerate backticks accidentally pasted around a command, e.g. `build`.
$AllArgs = @($AllArgs | ForEach-Object { $_.Trim('`') } | Where-Object { $_ -ne '' })

# -Port <name> is consumed here; everything else goes to idf.py unchanged.
$Port = 'COM5'
$IdfArgs = @()
for ($i = 0; $i -lt $AllArgs.Count; $i++) {
    if ($AllArgs[$i] -eq '-Port' -and ($i + 1) -lt $AllArgs.Count) {
        $Port = $AllArgs[$i + 1]
        $i++
    } else {
        $IdfArgs += $AllArgs[$i]
    }
}

if ($IdfArgs.Count -eq 0) {
    $IdfArgs = @('--help')
}

$needsPort = $false
$hasPort = $false
foreach ($a in $IdfArgs) {
    if ($a -in @('flash', 'flash-only', 'monitor', 'app-flash')) { $needsPort = $true }
    if ($a -eq '-p' -or $a -eq '--port') { $hasPort = $true }
}

$argsOut = @('-C', $fw)
if ($needsPort -and -not $hasPort) {
    $argsOut += @('-p', $Port)
}
$argsOut += $IdfArgs

# Pass arguments to the child through the environment (arbitrary quoting safe).
$prevJson = $env:WB_IDF_ARGS_JSON
$env:WB_IDF_ARGS_JSON = ConvertTo-Json -InputObject @($argsOut) -Compress

# Clean child shell: strip venv markers so the IDF profile's own venv
# activation cannot "deactivate" back to a PATH without the IDF toolchain.
$child = @"
foreach (`$n in 'VIRTUAL_ENV','VIRTUAL_ENV_PROMPT','_OLD_VIRTUAL_PATH','_OLD_VIRTUAL_PATH_BACKUP','CONDA_PREFIX','CONDA_DEFAULT_ENV','CONDA_PROMPT_MODIFIER') {
    Remove-Item -Path "Env:`$n" -ErrorAction SilentlyContinue
}
. '$idfProfile' *> `$null
`$payload = ConvertFrom-Json `$env:WB_IDF_ARGS_JSON
`$idfArgs = @(`$payload)
& idf.py @idfArgs
exit `$LASTEXITCODE
"@

$encoded = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($child))
try {
    & powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -EncodedCommand $encoded
    $rc = $LASTEXITCODE
} finally {
    $env:WB_IDF_ARGS_JSON = $prevJson
}
exit $rc
