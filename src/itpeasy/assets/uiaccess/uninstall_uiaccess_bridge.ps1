param(
    [string]$InstallDir = "C:\Program Files\itpeasy",
    [string]$CertCN = "itpeasy Local UIAccess"
)

$ErrorActionPreference = "Stop"

$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw "Please run this uninstaller as Administrator (via uninstall_uiaccess_bridge.bat)."
}

try {
    Invoke-RestMethod -Uri "http://127.0.0.1:17890/api/shutdown" -Method Post -Body "{}" -ContentType "application/json" -TimeoutSec 2 | Out-Null
    Start-Sleep -Milliseconds 500
} catch {
}

Get-Process -Name "itpeasy-bridge-uiaccess" -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue

if (Test-Path $InstallDir) {
    Remove-Item -Recurse -Force $InstallDir
    Write-Host "Removed $InstallDir"
}

$subject = "CN=$CertCN"
foreach ($store in @("Cert:\LocalMachine\My", "Cert:\LocalMachine\Root", "Cert:\LocalMachine\TrustedPublisher")) {
    Get-ChildItem $store | Where-Object { $_.Subject -eq $subject } | ForEach-Object {
        Remove-Item -Path $_.PSPath -Force
        Write-Host "Removed certificate from $store ($($_.Thumbprint))"
    }
}

Write-Host "SUCCESS: UIAccess host and local signing certificates removed."
