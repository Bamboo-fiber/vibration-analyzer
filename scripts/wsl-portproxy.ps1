<#
  wsl-portproxy.ps1 — forward Wi-Fi UDP frames from the Windows host into WSL.

  Why: WSL2 runs behind NAT. The ESP32 on the LAN can send to the Windows
  host address, but it cannot reach the 172.x address of the WSL VM. This
  script tells Windows to listen on UDP 5005 and forward every datagram to
  the WSL VM, and opens the firewall for that port.

  Usage (administrator PowerShell):
      powershell -ExecutionPolicy Bypass -File scripts\wsl-portproxy.ps1
      powershell -ExecutionPolicy Bypass -File scripts\wsl-portproxy.ps1 -Port 5005
      powershell -ExecutionPolicy Bypass -File scripts\wsl-portproxy.ps1 -Remove

  Re-run after `wsl --shutdown`: the WSL address changes, the rule does not.
#>
[CmdletBinding()]
param(
    [int]$Port = 5005,
    [string]$Distro = "Ubuntu",
    [switch]$Remove
)

$ErrorActionPreference = "Stop"

function Assert-Admin {
    $id = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($id)
    if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        throw "Administrator rights required: open PowerShell as administrator and run this again."
    }
}

Assert-Admin

$ruleName = "WSL vibration-analyzer UDP $Port"

if ($Remove) {
    netsh interface portproxy delete v4tov4 listenport=$Port listenaddress=0.0.0.0 2>$null | Out-Null
    Remove-NetFirewallRule -DisplayName $ruleName -ErrorAction SilentlyContinue
    Write-Host "Removed portproxy and firewall rule for UDP $Port." -ForegroundColor Yellow
    exit 0
}

# Address of the WSL VM as seen from Windows: `wsl hostname -I` in the distro.
$wslIp = (& wsl.exe -d $Distro -- hostname -I) -split '\s+' | Where-Object { $_ -match '^\d+\.\d+\.\d+\.\d+$' } | Select-Object -First 1
if (-not $wslIp) {
    throw "Could not determine the WSL address. Is the '$Distro' distro running?"
}

$hostIps = Get-NetIPAddress -AddressFamily IPv4 |
    Where-Object {
        $_.IPAddress -ne '127.0.0.1' -and
        $_.AddressState -eq 'Preferred' -and
        $_.InterfaceAlias -notmatch 'vEthernet|Loopback|Bluetooth|VMware|Virtual|WSL'
    } |
    Select-Object -ExpandProperty IPAddress

Write-Host "WSL VM address : $wslIp"
Write-Host "Host addresses : $($hostIps -join ', ')"
Write-Host "Forwarding     : UDP $Port -> ${wslIp}:$Port"

# One rule per host address keeps the listening sockets on real interfaces only.
netsh interface portproxy delete v4tov4 listenport=$Port listenaddress=0.0.0.0 2>$null | Out-Null
netsh interface portproxy add v4tov4 listenport=$Port listenaddress=0.0.0.0 `
    connectport=$Port connectaddress=$wslIp | Out-Null

if (-not (Get-NetFirewallRule -DisplayName $ruleName -ErrorAction SilentlyContinue)) {
    New-NetFirewallRule -DisplayName $ruleName -Direction Inbound -Action Allow `
        -Protocol UDP -LocalPort $Port -Profile Private,Domain | Out-Null
    Write-Host "Firewall rule '$ruleName' added." -ForegroundColor Green
} else {
    Write-Host "Firewall rule '$ruleName' already present." -ForegroundColor Green
}

Write-Host ""
Write-Host "Done. In the analyzer's device tab, 'Use my IP' should show a host address" -ForegroundColor Cyan
Write-Host "marked 'windows host'; put that address in the board's target IP field." -ForegroundColor Cyan
netsh interface portproxy show v4tov4
