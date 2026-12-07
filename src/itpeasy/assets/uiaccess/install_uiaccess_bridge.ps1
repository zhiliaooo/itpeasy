param(
    [string]$PythonExe = "",
    [string]$RepoRoot = "",
    [string]$InstallDir = "C:\Program Files\itpeasy",
    [string]$CertCN = "itpeasy Local UIAccess"
)

$ErrorActionPreference = "Stop"

Get-Process -Name "itpeasy-bridge-uiaccess" -ErrorAction SilentlyContinue | Stop-Process -Force

$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw "Please run this installer as Administrator (or via 'itpeasy bridge install')."
}

if (-not $PythonExe) {
    $pyCmd = Get-Command python -ErrorAction SilentlyContinue
    if (-not $pyCmd) {
        throw "python executable not found on PATH. Pass -PythonExe <path>."
    }
    $PythonExe = $pyCmd.Source
}
if (-not (Test-Path $PythonExe)) {
    throw "Python executable not found at: $PythonExe"
}

if (-not $RepoRoot) {
    $candidateRoot = Join-Path $PSScriptRoot "..\.."
    if (Test-Path (Join-Path $candidateRoot "itp.py")) {
        $RepoRoot = (Resolve-Path $candidateRoot).Path.TrimEnd('\')
    }
} else {
    $RepoRoot = $RepoRoot.TrimEnd('\')
}

$csc = "C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
if (-not (Test-Path $csc)) {
    throw "Required .NET Framework compiler not found at: $csc"
}

$pyProbe = @'
import importlib.util, json, os, site, sys
from pathlib import Path

ver = f"python{sys.version_info.major}{sys.version_info.minor}.dll"
dll_candidates = [
    Path(sys.base_prefix) / ver,
    Path(sys.executable).with_name(ver),
]
dll = next((str(p) for p in dll_candidates if p.is_file()), str(dll_candidates[0]))

spec = importlib.util.find_spec("itpeasy")
extra_paths = []
if spec is not None and spec.origin:
    pkg_parent = str(Path(spec.origin).resolve().parent.parent)
    extra_paths.append(pkg_parent)
for sp in (site.getsitepackages() if hasattr(site, "getsitepackages") else []):
    if sp and os.path.isdir(sp) and sp not in extra_paths:
        extra_paths.append(sp)

data_dir = os.environ.get("ITP_DATA_DIR") or str(Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local")) / "itpeasy")
print(json.dumps({
    "base_prefix": sys.base_prefix,
    "dll": dll,
    "module_installed": spec is not None,
    "python_path": os.pathsep.join(extra_paths),
    "data_dir": data_dir,
}))
'@

$pyInfoJson = & $PythonExe -c $pyProbe
$pyInfo = $pyInfoJson | ConvertFrom-Json
if (-not (Test-Path $pyInfo.dll)) {
    throw "Python DLL not found at: $($pyInfo.dll)"
}

$entryMode = "module"
$pythonPath = $pyInfo.python_path
if (-not $pyInfo.module_installed) {
    if ($RepoRoot -and (Test-Path (Join-Path $RepoRoot "src\itpeasy\__init__.py"))) {
        $srcDir = Join-Path $RepoRoot "src"
        if ($pythonPath) {
            $pythonPath = "$srcDir;$pythonPath"
        } else {
            $pythonPath = $srcDir
        }
        $entryMode = "module"
    } elseif ($RepoRoot -and (Test-Path (Join-Path $RepoRoot "itp.py"))) {
        $entryMode = "script"
    } else {
        throw "Could not locate installed 'itpeasy' package or repository checkout."
    }
}

New-Item -ItemType Directory -Force -Path $InstallDir | Out-Null
$exeOut = Join-Path $InstallDir "itpeasy-bridge-uiaccess.exe"
$cfgOut = Join-Path $InstallDir "bridge_host.cfg"
$manifestPath = Join-Path $PSScriptRoot "uiaccess.manifest"
$csPath = Join-Path $PSScriptRoot "ItpEasyBridgeHost.cs"
$workDir = $pyInfo.data_dir
$logFile = Join-Path $workDir "logs\bridge.log"

Write-Host "Compiling $exeOut ..."
& $csc /nologo /target:winexe /platform:x64 /optimize+ "/win32manifest:$manifestPath" "/out:$exeOut" "$csPath"
if ($LASTEXITCODE -ne 0) {
    throw "csc.exe failed with exit code $LASTEXITCODE"
}

$cfgLines = @(
    "entry_mode=$entryMode",
    "python_home=$($pyInfo.base_prefix)",
    "python_dll=$($pyInfo.dll)",
    "python_path=$pythonPath",
    "work_dir=$workDir",
    "log_file=$logFile"
)
if ($RepoRoot) {
    $cfgLines += "repo_root=$RepoRoot"
}
[System.IO.File]::WriteAllLines($cfgOut, $cfgLines, (New-Object System.Text.UTF8Encoding($false)))

$subject = "CN=$CertCN"
$cert = Get-ChildItem Cert:\LocalMachine\My | Where-Object { $_.Subject -eq $subject -and $_.HasPrivateKey } | Sort-Object NotAfter -Descending | Select-Object -First 1
if (-not $cert) {
    Write-Host "Creating self-signed code-signing certificate ($subject) ..."
    $cert = New-SelfSignedCertificate -Subject $subject -Type CodeSigningCert -CertStoreLocation "Cert:\LocalMachine\My" -KeyExportPolicy Exportable -HashAlgorithm SHA256 -NotAfter (Get-Date).AddYears(5)
}

$cerTemp = Join-Path $env:TEMP ("itpeasy_uiaccess_" + [Guid]::NewGuid().ToString("N") + ".cer")
try {
    Export-Certificate -Cert $cert -FilePath $cerTemp | Out-Null
    Import-Certificate -FilePath $cerTemp -CertStoreLocation "Cert:\LocalMachine\Root" | Out-Null
    Import-Certificate -FilePath $cerTemp -CertStoreLocation "Cert:\LocalMachine\TrustedPublisher" | Out-Null
} finally {
    Remove-Item -Force -ErrorAction SilentlyContinue $cerTemp
}

Write-Host "Signing $exeOut ..."
$sig = Set-AuthenticodeSignature -FilePath $exeOut -Certificate $cert -HashAlgorithm SHA256
if ($sig.Status -ne "Valid") {
    throw "Code signature status is '$($sig.Status)': $($sig.StatusMessage)"
}

Write-Host ""
Write-Host "SUCCESS: UIAccess host installed and signed at $exeOut"
Write-Host "  - Entry mode: $entryMode"
Write-Host "  - Log file  : $logFile"
Write-Host "  - No boot autostart or scheduled task was created."
Write-Host "  - Signature status: $($sig.Status)"
