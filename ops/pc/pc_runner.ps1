# The PC runner's keep-alive (#2066, docs/operations/local-pc.md "CI runner"). A logon task runs this loop hidden:
# it keeps WSL Ubuntu-24.04 up (WSL stops a distro soon after its last wsl.exe process ends, and the runners with it),
# and every $Every seconds it logs how many `pc` runners GitHub lists online. Every pull-request CI job runs on `pc`
# with no fallback (#3478), so while the PC is off those runs queue. It uses the owner's own gh login on Windows, which
# the WSL `runner` user cannot reach.
# A second task, weekly (Sunday 04:00, or when the PC is next on), runs -Refresh: once no `pc` runner is busy it pipes a
# registration token into the installed `desk-pc-runner.sh refresh`, which re-registers every runner on a fresh folder,
# so a job that tampered with a runner's files does not outlive the week (#2078). It retries every 10 min for 6 hours.
#
# Register (once):  powershell -File ops/pc/pc_runner.ps1 -Register     (at logon and every 5 min if not running, hidden; and weekly)
# Run in a window:  powershell -File ops/pc/pc_runner.ps1                (or -Refresh for one refresh now)
# Remove:           powershell -File ops/pc/pc_runner.ps1 -Unregister
param([switch]$Register, [switch]$Unregister, [switch]$Refresh, [string]$Distro = 'Ubuntu-24.04',
      [string]$Repo = 'example-owner/polymarket-research-desk', [int]$Every = 60)
$ErrorActionPreference = 'Stop'
$task = 'Desk PC runner heartbeat'
$refreshTask = 'Desk PC runner weekly refresh'
$deskLocal = Join-Path $env:USERPROFILE 'desk-local'
if ($Register) {
    # The tasks run a copy outside any checkout, like ops/pc/pc_loop.ps1.
    New-Item -ItemType Directory -Force $deskLocal | Out-Null
    $copy = Join-Path $deskLocal 'pc_runner.ps1'
    Copy-Item -LiteralPath $PSCommandPath -Destination $copy -Force
    # Restart-on-failure fires only when the task cannot start, not when its running loop is killed (0xC000013A on
    # 2026-11-13, #2549). So a second trigger fires every 5 minutes for ever: it starts the loop if it is not running,
    # and IgnoreNew drops it while it is, so a killed heartbeat is back within 5 minutes.
    $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit ([TimeSpan]::Zero) `
        -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -MultipleInstances IgnoreNew `
        -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
    $run = "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$copy`" -Distro $Distro -Repo $Repo -Every $Every"
    $triggers = @((New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME),
                  (New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes 5)))
    Register-ScheduledTask -TaskName $task -Action (New-ScheduledTaskAction -Execute 'powershell.exe' -Argument $run) `
        -Trigger $triggers -Settings $settings -Force | Out-Null
    $weekly = New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Hours 7) `
        -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
    Register-ScheduledTask -TaskName $refreshTask -Settings $weekly -Force `
        -Action (New-ScheduledTaskAction -Execute 'powershell.exe' -Argument "$run -Refresh") `
        -Trigger (New-ScheduledTaskTrigger -Weekly -DaysOfWeek Sunday -At '04:00') | Out-Null
    Start-ScheduledTask -TaskName $task
    Write-Output "registered '$task' (at logon, re-started within 5 min if killed) and started it; registered '$refreshTask' (Sundays 04:00)"
    exit 0
}
if ($Unregister) {
    Unregister-ScheduledTask -TaskName $task -Confirm:$false
    Unregister-ScheduledTask -TaskName $refreshTask -Confirm:$false -ErrorAction SilentlyContinue
    Write-Output "removed '$task' and '$refreshTask'; once WSL stops, pull-request CI runs queue until the PC runners are back"
    exit 0
}
$logs = Join-Path $deskLocal 'logs'; New-Item -ItemType Directory -Force $logs | Out-Null
$log = Join-Path $logs 'pc-runner.log'
function Log([string]$m) { Add-Content -LiteralPath $log -Value "$((Get-Date).ToUniversalTime().ToString('s'))Z $m" }
if ($Refresh) {
    for ($try = 1; $try -le 36; $try++) {
        $runners = (& gh api "repos/$Repo/actions/runners?per_page=100" | Out-String | ConvertFrom-Json).runners
        $busy = @($runners | Where-Object { $_.busy -and ($_.labels.name -contains 'pc') }).Count
        if ($LASTEXITCODE -eq 0 -and $busy -eq 0) {
            # The token goes through the pipe only: never a variable that is logged, never argv.
            & gh api -X POST "repos/$Repo/actions/runners/registration-token" --jq .token |
                & wsl.exe -d $Distro -u root -- bash /usr/local/sbin/desk-pc-runner.sh refresh | Out-Null
            if ($LASTEXITCODE -eq 0) { Log 'weekly refresh: runners re-registered on fresh folders'; exit 0 }
            Log "weekly refresh: exit $LASTEXITCODE (3 = a job started); retrying"
        }
        Start-Sleep -Seconds 600
    }
    Log 'weekly refresh: the runners stayed busy for 6 hours; next week'
    exit 1
}
$keep = $null
$last = ''
while ($true) {
    if ($null -eq $keep -or $keep.HasExited) {
        $keep = Start-Process -FilePath 'wsl.exe' -ArgumentList @('-d', $Distro, '-u', 'root', '--', 'sleep', 'infinity') `
            -WindowStyle Hidden -PassThru
        Log "keep-alive started (pid $($keep.Id))"
    }
    $state = 'error'
    try {
        # Filtered here, not with --jq: Windows PowerShell 5.1 strips the double quotes a jq string needs.
        $runners = (& gh api "repos/$Repo/actions/runners?per_page=100" | Out-String | ConvertFrom-Json).runners
        $online = @($runners | Where-Object { $_.status -eq 'online' -and ($_.labels.name -contains 'pc') }).Count
        if ($LASTEXITCODE -eq 0) {
            $state = if ($online -gt 0) { "online ($online pc runners)" } else { 'no pc runner online: CI runs queue' }
        }
    } catch { $state = "error: $($_.Exception.Message)" }
    if ($state -ne $last) { Log $state; $last = $state }
    Start-Sleep -Seconds $Every
}
