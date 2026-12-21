# Reports this PC's whole-machine load to the Sphere status page, once a minute.
#
# Runs on another PC that hosts part of the Sphere stack, as the scheduled task SpherePcReport (setup-pc-report.ps1
# installs it). It dials out to https://<status host>/status/api/pcs/report with a sphere API key; nothing is
# opened on this PC. What it sends is numbers and the label chosen at setup: CPU % (averaged over the minute),
# memory used and total, per NVIDIA GPU its load and video memory, per fixed drive its letter, free and total
# space, and the uptime. No process, user, host or network names.
#
# Settings are config.json next to the key (default %ProgramData%\sphere-pc-report): label, url.
# The key is key.dat there, encrypted for this machine (DPAPI, LocalMachine) and readable by SYSTEM and
# Administrators only. Run by hand with -Once to send one report and print the answer, or -Print to only
# show the report it would send (no key, no network).
param([string]$Home_ = (Join-Path $env:ProgramData 'sphere-pc-report'), [switch]$Once, [switch]$Print)
$ErrorActionPreference = 'Stop'
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
Add-Type -AssemblyName System.Security

$log = Join-Path $Home_ 'report.log'
function Write-Log([string]$text) {
    $line = '{0:yyyy-MM-dd HH:mm:ss} {1}' -f (Get-Date), $text
    if ($Print) {
    Get-Report @() | ConvertTo-Json -Depth 4
    exit
}

if ($Once) { Write-Host $line }
    try {
        if ((Test-Path $log) -and (Get-Item $log).Length -gt 256KB) { Move-Item $log "$log.old" -Force }
        Add-Content -Path $log -Value $line -Encoding UTF8
    } catch { }
}

if ($Print) {
    $label = 'print'
} else {
    $config = Get-Content (Join-Path $Home_ 'config.json') -Raw | ConvertFrom-Json
    $sealed = [IO.File]::ReadAllBytes((Join-Path $Home_ 'key.dat'))
    $key = [Text.Encoding]::UTF8.GetString(
        [Security.Cryptography.ProtectedData]::Unprotect($sealed, $null, [Security.Cryptography.DataProtectionScope]::LocalMachine))
    $url = ([string]$config.url).TrimEnd('/') + '/status/api/pcs/report'
    $label = [string]$config.label
}

function Get-CpuSample {
    (Get-CimInstance Win32_PerfFormattedData_PerfOS_Processor -Filter "Name='_Total'").PercentProcessorTime
}

function Find-NvidiaSmi {
    $known = Join-Path $env:SystemRoot 'System32\nvidia-smi.exe'
    if (Test-Path $known) { return $known }
    $found = Get-Command nvidia-smi.exe -ErrorAction SilentlyContinue
    if ($found) { return $found.Source }
    return $null
}
$smi = Find-NvidiaSmi

function Get-Gpus {
    if (-not $smi) { return @() }
    try {
        $lines = & $smi '--query-gpu=utilization.gpu,memory.used,memory.total' '--format=csv,noheader,nounits' 2>$null
        return @($lines | Select-Object -First 4 | ForEach-Object {
            $f = $_ -split ',' | ForEach-Object { $_.Trim() }
            $n = @($f | ForEach-Object { $v = 0.0; if ([double]::TryParse($_, [Globalization.NumberStyles]::Float, [Globalization.CultureInfo]::InvariantCulture, [ref]$v)) { $v } else { $null } })
            @{ util_percent = $n[0]; vram_used_mb = $n[1]; vram_total_mb = $n[2] }
        })
    } catch { return @() }
}

function Get-Report([double[]]$cpu) {
    $os = Get-CimInstance Win32_OperatingSystem
    $cs = Get-CimInstance Win32_ComputerSystem
    $totalMb = [math]::Round($os.TotalVisibleMemorySize / 1024, 1)
    $disks = @(Get-CimInstance Win32_LogicalDisk -Filter 'DriveType=3' | Where-Object { $_.Size -gt 0 } |
        Select-Object -First 12 | ForEach-Object {
            @{ drive = $_.DeviceID.Substring(0, 1).ToUpper(); free_mb = [math]::Round($_.FreeSpace / 1MB, 1); total_mb = [math]::Round($_.Size / 1MB, 1) }
        })
    $load = if ($cpu.Count) { ($cpu | Measure-Object -Average).Average } else { Get-CpuSample }
    @{
        label = $label
        cpu_percent = [math]::Round([math]::Min(100, [math]::Max(0, $load)), 2)
        cores = [int]$cs.NumberOfLogicalProcessors
        mem_total_mb = $totalMb
        mem_used_mb = [math]::Round(($os.TotalVisibleMemorySize - $os.FreePhysicalMemory) / 1024, 1)
        uptime_seconds = [math]::Round(((Get-Date) - $os.LastBootUpTime).TotalSeconds)
        gpus = @(Get-Gpus)
        disks = $disks
    }
}

function Send-Report($report) {
    $body = $report | ConvertTo-Json -Depth 4 -Compress
    try {
        $answer = Invoke-RestMethod -Method Post -Uri $url -Body ([Text.Encoding]::UTF8.GetBytes($body)) -ContentType 'application/json' `
            -Headers @{ Authorization = "Bearer $key" } -UserAgent 'sphere-pc-report/1' -TimeoutSec 20 -UseBasicParsing
        return "ok ($($answer.id))"
    } catch {
        $code = $null
        if ($_.Exception.Response) { $code = [int]$_.Exception.Response.StatusCode }
        # 401 is a refused key, or the gateway's bot check answering for the page (the report route must be
        # in its exempt list, see README.md)
        if ($code -eq 401) { return 'refused (401): the API key was refused, or the gateway does not exempt the report route from its bot check' }
        if ($code) { return "failed (HTTP $code)" }
        return "failed ($($_.Exception.GetType().Name))"
    }
}

if ($Print) {
    Get-Report @() | ConvertTo-Json -Depth 4
    exit
}

if ($Once) {
    Write-Log ('sent: ' + (Send-Report (Get-Report @())))
    exit
}

Write-Log "started, reporting as '$label'"
$last = ''
while ($true) {
    # CPU is sampled every 10 s and averaged, so the minute's figure is not one instant's.
    $samples = New-Object System.Collections.Generic.List[double]
    for ($i = 0; $i -lt 6; $i++) {
        try { $samples.Add([double](Get-CpuSample)) } catch { }
        Start-Sleep -Seconds 10
    }
    try { $result = Send-Report (Get-Report $samples.ToArray()) } catch { $result = "failed ($($_.Exception.GetType().Name))" }
    # One log line when the outcome changes, not one a minute.
    $kind = ($result -split ' ')[0]
    if ($kind -ne $last) { Write-Log $result; $last = $kind }
}
