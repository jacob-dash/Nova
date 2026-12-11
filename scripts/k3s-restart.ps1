# Restart a workload in the k3s cluster (WSL2 distro "sphere") and wait until it is ready again.
# Used by Nova's sphere_app tool for apps that moved into the cluster (the gateway first).
#   powershell -File k3s-restart.ps1 -Namespace sphere -Kind statefulset -Name gateway
# A rolling restart: with two replicas one pod always serves. Exit code 0 when the rollout finished.
param(
    [Parameter(Mandatory = $true)][ValidatePattern('^[a-z0-9-]+$')][string]$Namespace,
    [Parameter(Mandatory = $true)][ValidateSet('deployment', 'statefulset', 'daemonset')][string]$Kind,
    [Parameter(Mandatory = $true)][ValidatePattern('^[a-z0-9-]+$')][string]$Name,
    [int]$TimeoutSeconds = 300
)
$ErrorActionPreference = 'Stop'

# Don't wake a stopped cluster: WSL would boot the distro and stop it again 15 s later.
$holder = Get-ScheduledTask -TaskName SphereCluster -ErrorAction SilentlyContinue
if (-not $holder -or $holder.State -ne 'Running') {
    Write-Output "The SphereCluster task is not running, so the cluster is down; start it first (Start-ScheduledTask SphereCluster)."
    exit 2
}
$target = "$Kind/$Name"
& wsl.exe -d sphere -u root -e k3s kubectl -n $Namespace rollout restart $target
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
& wsl.exe -d sphere -u root -e k3s kubectl -n $Namespace rollout status $target "--timeout=${TimeoutSeconds}s"
exit $LASTEXITCODE
