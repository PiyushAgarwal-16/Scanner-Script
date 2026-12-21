<#
.SYNOPSIS
    Checks scanner drivers on Windows, installs any bundled offline drivers from
    the `drivers\` folder, checks TWAIN DSM (twaindsm.dll), detects connected
    USB scanners (Ricoh fi-8170 and other common brands), and optionally installs
    NAPS2 (universal WIA / eSCL / TWAIN companion for Watch Folder mode).

.PARAMETER CheckOnly
    Report status only; do not install drivers, run pnputil, or open browsers.

.PARAMETER DriversDir
    Path containing optional offline `.inf`, `.msi`, or `.exe` vendor driver files.
    Defaults to `<script dir>\drivers`.

.PARAMETER NonInteractive
    Skip interactive prompts (used for automated/CI checks).
#>
[CmdletBinding()]
param(
    [switch]$CheckOnly,
    [string]$DriversDir = "",
    [switch]$NonInteractive
)

$ErrorActionPreference = "Continue"

function Test-IsAdmin {
    try {
        $id = [Security.Principal.WindowsIdentity]::GetCurrent()
        $principal = New-Object Security.Principal.WindowsPrincipal($id)
        return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    } catch {
        return $false
    }
}

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
if ([string]::IsNullOrWhiteSpace($DriversDir)) {
    $DriversDir = Join-Path $ScriptDir "drivers"
}

$VendorCatalog = [ordered]@{
    "04C5" = @{
        Name  = "Ricoh / Fujitsu fi & SP Series"
        Url   = "https://www.pfu.ricoh.com/global/scanners/fisp/dl/"
        Note  = "For Ricoh fi-8170 with this 64-bit app, choose 'PaperStream IP (TWAIN x64)'."
    }
    "05CA" = @{
        Name  = "Ricoh"
        Url   = "https://support.ricoh.com/"
        Note  = "Download the 64-bit TWAIN driver package for your model."
    }
    "04B8" = @{
        Name  = "Epson"
        Url   = "https://support.epson.com/"
        Note  = "Install Epson Scan 2 / TWAIN driver for your model."
    }
    "04A9" = @{
        Name  = "Canon"
        Url   = "https://www.usa.canon.com/support"
        Note  = "Install the Canon TWAIN / CaptureOnTouch driver for your model."
    }
    "1083" = @{
        Name  = "Canon Electronics (imageFORMULA)"
        Url   = "https://www.usa.canon.com/support"
        Note  = "Install the imageFORMULA TWAIN driver for your model."
    }
    "04F9" = @{
        Name  = "Brother"
        Url   = "https://support.brother.com/"
        Note  = "Install the Brother Full Driver & Software Package (includes TWAIN/WIA)."
    }
    "03F0" = @{
        Name  = "HP"
        Url   = "https://support.hp.com/drivers"
        Note  = "Install HP Universal Scan or full-feature software for your model."
    }
    "040A" = @{
        Name  = "Kodak / Kodak Alaris"
        Url   = "https://www.kodakalaris.com/en-us/b2b/support"
        Note  = "Install the Kodak Alaris TWAIN driver for your series."
    }
    "0638" = @{
        Name  = "Avision"
        Url   = "https://www.avision.com/"
        Note  = "Install the Avision TWAIN driver for your model."
    }
    "04DA" = @{
        Name  = "Panasonic"
        Url   = "https://panasonic.net/cns/scanner/"
        Note  = "Install the Panasonic Image Capture / TWAIN driver for your model."
    }
}

Write-Host "==========================================================" -ForegroundColor Cyan
Write-Host " Answer Booklet Scanner - Windows Driver Setup & Check" -ForegroundColor Cyan
Write-Host "==========================================================" -ForegroundColor Cyan
Write-Host "OS Architecture : $([Environment]::Is64BitOperatingSystem | ForEach-Object { if ($_) { '64-bit' } else { '32-bit' } })"
Write-Host "Administrator   : $(Test-IsAdmin)"
Write-Host "Drivers Folder  : $DriversDir"
Write-Host ""

# ------------------------------------------------------------------ 1. TWAIN check
Write-Host "[1/4] Checking TWAIN Data Source Manager & installed drivers..." -ForegroundColor Yellow
$WinDir = $env:WINDIR
if ([string]::IsNullOrWhiteSpace($WinDir)) { $WinDir = "C:\Windows" }

# Handle 32-bit PowerShell running on 64-bit Windows (WoW64 redirects System32 -> SysWOW64)
$IsWow64 = [Environment]::Is64BitOperatingSystem -and -not [Environment]::Is64BitProcess
$Sys64Dir = if ($IsWow64) { Join-Path $WinDir "Sysnative" } else { Join-Path $WinDir "System32" }
$PnpUtil = Join-Path $Sys64Dir "pnputil.exe"
if (-not (Test-Path $PnpUtil)) {
    $cmdPnp = Get-Command pnputil.exe -ErrorAction SilentlyContinue
    if ($cmdPnp) { $PnpUtil = $cmdPnp.Source }
}

$Dsm64 = Join-Path $Sys64Dir "twaindsm.dll"
$Dsm32 = Join-Path $WinDir "SysWOW64\twaindsm.dll"
$HasDsm64 = Test-Path $Dsm64
$HasDsm32 = Test-Path $Dsm32

$BridgeExe = Join-Path $ScriptDir "twain_bridge_x86.exe"
if (-not (Test-Path $BridgeExe)) {
    $BridgeExe = Join-Path (Split-Path -Parent $ScriptDir) "_internal\windows\twain_bridge_x86.exe"
}
$HasBridge = Test-Path $BridgeExe

Write-Host ("  64-bit twaindsm.dll (System32) : {0}" -f ($(if ($HasDsm64) { "FOUND" } else { "MISSING" })))
Write-Host ("  32-bit twaindsm.dll (SysWOW64) : {0}" -f ($(if ($HasDsm32) { "FOUND" } else { "missing (only needed for 32-bit apps)" })))
Write-Host ("  Bundled 32-bit TWAIN bridge    : {0}" -f ($(if ($HasBridge) { "FOUND" } else { "not bundled" })))

$Twain64Dir = Join-Path $WinDir "twain_64"
$Twain32Dir = Join-Path $WinDir "twain_32"
$Ds64 = @()
$Ds32 = @()
if (Test-Path $Twain64Dir) {
    $Ds64 = @(Get-ChildItem -Path $Twain64Dir -Recurse -Filter "*.ds" -ErrorAction SilentlyContinue)
}
if (Test-Path $Twain32Dir) {
    $Ds32 = @(Get-ChildItem -Path $Twain32Dir -Recurse -Filter "*.ds" -ErrorAction SilentlyContinue)
}

Write-Host ("  64-bit TWAIN drivers (.ds)     : {0}" -f $Ds64.Count)
foreach ($d in $Ds64) { Write-Host ("    - " + $d.FullName) }
Write-Host ("  32-bit TWAIN drivers (.ds)     : {0}" -f $Ds32.Count)
foreach ($d in $Ds32) { Write-Host ("    - " + $d.FullName) }

if ($Ds64.Count -eq 0 -and $Ds32.Count -gt 0) {
    Write-Host ""
    if ($HasBridge) {
        Write-Host "  INFO: 32-bit TWAIN drivers were found (e.g. PaperStream IP)." -ForegroundColor Green
        Write-Host "  Answer Booklet Scanner can use them directly via the bundled 32-bit bridge!" -ForegroundColor Green
        Write-Host "  Choose 'TWAIN' mode inside the app and click 'Detect'." -ForegroundColor Green
    } else {
        Write-Host "  NOTE: Only 32-bit TWAIN drivers were found." -ForegroundColor Magenta
        Write-Host "  Install 64-bit TWAIN drivers (e.g. PaperStream IP (TWAIN x64))," -ForegroundColor Magenta
        Write-Host "  or use Watch Folder mode with PaperStream Capture / NAPS2." -ForegroundColor Magenta
    }
}
Write-Host ""

# ------------------------------------------------------------------ 2. USB scanner detection
Write-Host "[2/4] Scanning connected USB devices for known scanner vendors..." -ForegroundColor Yellow
$DetectedVendors = @()
try {
    $Devices = Get-CimInstance -ClassName Win32_PnPEntity -ErrorAction Stop |
        Where-Object { $_.DeviceID -match "VID_([0-9A-Fa-f]{4})" }
    foreach ($dev in $Devices) {
        if ($dev.DeviceID -match "VID_([0-9A-Fa-f]{4})&PID_([0-9A-Fa-f]{4})") {
            $vid = $Matches[1].ToUpper()
            $pidHex = $Matches[2].ToUpper()
            if ($VendorCatalog.Contains($vid)) {
                $info = $VendorCatalog[$vid]
                $label = $dev.Name
                if ($vid -eq "04C5" -and $pidHex -eq "15FF") {
                    $label = "Ricoh / Fujitsu fi-8170 ($label)"
                }
                $status = if ($dev.Status) { $dev.Status } else { "Unknown" }
                Write-Host ("  FOUND: {0}  [VID_{1}&PID_{2}, Status={3}]" -f $label, $vid, $pidHex, $status) -ForegroundColor Green
                if ($DetectedVendors -notcontains $vid) { $DetectedVendors += $vid }
            }
        }
    }
} catch {
    Write-Host ("  Could not query USB devices: {0}" -f $_.Exception.Message) -ForegroundColor DarkYellow
}

if ($DetectedVendors.Count -eq 0) {
    Write-Host "  No known USB scanner VID detected (plug in and power on your scanner)."
}
Write-Host ""

# ------------------------------------------------------------------ 3. Local offline drivers
Write-Host "[3/4] Checking bundled offline driver packages in: $DriversDir" -ForegroundColor Yellow
$InfFiles = @()
$MsiFiles = @()
$ExeFiles = @()
if (Test-Path $DriversDir) {
    $InfFiles = @(Get-ChildItem -Path $DriversDir -Recurse -Filter "*.inf" -File -ErrorAction SilentlyContinue)
    $MsiFiles = @(Get-ChildItem -Path $DriversDir -Recurse -Filter "*.msi" -File -ErrorAction SilentlyContinue)
    $ExeFiles = @(Get-ChildItem -Path $DriversDir -Recurse -Filter "*.exe" -File -ErrorAction SilentlyContinue)
}

Write-Host ("  Found: {0} INF, {1} MSI, {2} EXE package(s)." -f $InfFiles.Count, $MsiFiles.Count, $ExeFiles.Count)

if (-not $CheckOnly -and ($InfFiles.Count + $MsiFiles.Count + $ExeFiles.Count) -gt 0) {
    if (-not (Test-IsAdmin)) {
        Write-Host "  WARNING: Not running as Administrator. Driver installation may fail or prompt for UAC." -ForegroundColor Magenta
    }
    foreach ($inf in $InfFiles) {
        Write-Host ("  Installing INF via pnputil: " + $inf.Name) -ForegroundColor Cyan
        if (Test-Path $PnpUtil) {
            & $PnpUtil /add-driver "$($inf.FullName)" /install
        } else {
            Write-Host "    WARNING: pnputil.exe not found on this system." -ForegroundColor DarkYellow
        }
    }
    foreach ($msi in $MsiFiles) {
        Write-Host ("  Installing MSI silently: " + $msi.Name) -ForegroundColor Cyan
        $p = Start-Process -FilePath "msiexec.exe" -ArgumentList @("/i", "`"$($msi.FullName)`"", "/qn", "/norestart") -Wait -PassThru
        Write-Host ("    Exit code: " + $p.ExitCode)
    }
    foreach ($exe in $ExeFiles) {
        if ($NonInteractive) {
            Write-Host ("  Skipping interactive EXE in NonInteractive mode: " + $exe.Name)
        } else {
            Write-Host ("  Launching vendor installer: " + $exe.Name) -ForegroundColor Cyan
            Start-Process -FilePath $exe.FullName -Wait
        }
    }
}
Write-Host ""

# ------------------------------------------------------------------ 4. Guidance & optional helpers
Write-Host "[4/4] Official Driver Links & Optional Tools" -ForegroundColor Yellow

$Naps2Exe = @(
    "$env:ProgramFiles\NAPS2\NAPS2.exe",
    "${env:ProgramFiles(x86)}\NAPS2\NAPS2.exe"
) | Where-Object { Test-Path $_ } | Select-Object -First 1
Write-Host ("  NAPS2 companion (WIA/eSCL/TWAIN): {0}" -f ($(if ($Naps2Exe) { "INSTALLED ($Naps2Exe)" } else { "not installed" })))
Write-Host ""

Write-Host "  Official vendor driver portals:"
foreach ($vid in $VendorCatalog.Keys) {
    $v = $VendorCatalog[$vid]
    $mark = if ($DetectedVendors -contains $vid) { " [CONNECTED]" } else { "" }
    Write-Host ("    - {0}{1}: {2}" -f $v.Name, $mark, $v.Url)
    if ($DetectedVendors -contains $vid -or $vid -eq "04C5") {
        Write-Host ("        Tip: {0}" -f $v.Note) -ForegroundColor Gray
    }
}

if (-not $HasDsm64) {
    Write-Host ""
    Write-Host "  64-bit TWAIN DSM (twaindsm.dll): https://github.com/twain/twain-dsm/releases" -ForegroundColor Cyan
    Write-Host "  Copy the 64-bit twaindsm.dll into C:\Windows\System32\ (or install a 64-bit vendor package that includes it)." -ForegroundColor Gray
}

if (-not $CheckOnly -and -not $NonInteractive) {
    Write-Host ""
    $ansScan = Read-Host "Run Windows hardware rescan (pnputil /scan-devices) for PnP/WIA drivers? [y/N]"
    if ($ansScan -match "^[Yy]") {
        if (Test-Path $PnpUtil) {
            & $PnpUtil /scan-devices
        } else {
            Write-Host "  WARNING: pnputil.exe not found. Open Device Manager -> Action -> Scan for hardware changes." -ForegroundColor DarkYellow
        }
    }

    if ($DetectedVendors -contains "04C5" -and $Ds64.Count -eq 0 -and -not ($HasBridge -and $Ds32.Count -gt 0)) {
        $ansRicoh = Read-Host "Open Ricoh fi-8170 PaperStream IP (TWAIN x64) download page? [Y/n]"
        if ($ansRicoh -notmatch "^[Nn]") {
            Start-Process $VendorCatalog["04C5"].Url
        }
    } else {
        foreach ($vid in $DetectedVendors) {
            if ($Ds64.Count -eq 0) {
                $ansV = Read-Host ("Open official driver page for {0}? [y/N]" -f $VendorCatalog[$vid].Name)
                if ($ansV -match "^[Yy]") {
                    Start-Process $VendorCatalog[$vid].Url
                }
            }
        }
    }

    if (-not $HasDsm64) {
        $ansDsm = Read-Host "Open TWAIN Working Group twain-dsm releases page? [y/N]"
        if ($ansDsm -match "^[Yy]") {
            Start-Process "https://github.com/twain/twain-dsm/releases"
        }
    }

    if (-not $Naps2Exe -and (Get-Command winget -ErrorAction SilentlyContinue)) {
        $ansNaps = Read-Host "Install NAPS2 via winget (free universal WIA/eSCL/TWAIN tool for Watch Folder mode)? [y/N]"
        if ($ansNaps -match "^[Yy]") {
            & winget install --id Cyanfish.NAPS2 -e --accept-package-agreements --accept-source-agreements
        }
    }
}

Write-Host ""
Write-Host "Done." -ForegroundColor Green
