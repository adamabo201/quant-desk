# The owner PC's unattended loops, scheduled by Windows Task Scheduler and run inside WSL Ubuntu-24.04 from the
# Desktop repo through its WSL path, -Repo (docs/operations/local-pc.md): the weekly research loop (ADR 0034, `claude -p`
# with the research routine's prompt and a tool allowlist that can open PRs and nothing else, and only when
# lab/experiments/QUEUE.md has a ready idea), the weekly idea loop (ADR 0036, the local model proposes at most 5,
# `ops/pc/research_local.sh ideas` develops; no Claude call), the nightly ratings (#2478; no Claude call) and the
# weekly OKX funding pull (#3652; no Claude call, no PR). The loop body is ops/pc/pc_loop.sh as it is on origin/develop
# at run time.
# Logs: %USERPROFILE%\desk-local\logs\<research|ideas|ratings|okx-pull>-<UTC>.log
#
# Register (once):   powershell -File ops/pc/pc_loop.ps1 -Register      (research Wednesdays 08:00, ideas Tuesdays 04:30,
#                    ratings nightly 02:30, okx-pull Mondays 04:00; from WSL: powershell.exe -File "$(wslpath -w ops/pc/pc_loop.ps1)" -Register)
# Run now:           powershell -File ops/pc/pc_loop.ps1                 (or -Ideas, -Ratings, -OkxPull)
# Remove:            powershell -File ops/pc/pc_loop.ps1 -Unregister
param([switch]$Register, [switch]$Unregister, [switch]$Ideas, [switch]$Ratings, [switch]$OkxPull, [int]$MaxTurns = 120,
      [string]$User = 'owner', [string]$Repo = '')
$ErrorActionPreference = 'Stop'
# -Repo is the checkout's WSL path. Unset, it is the main checkout this script sits in (a .git folder on a drive;
# -Register bakes it into the tasks, which run a copy outside any checkout), else the owner's Windows checkout.
if (-not $Repo) {
    $root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
    $Repo = if ($root -match '^[A-Za-z]:\\' -and (Test-Path -PathType Container (Join-Path $root '.git'))) {
        '/mnt/' + $root.Substring(0, 1).ToLower() + ($root.Substring(2) -replace '\\', '/')
    } else { '/mnt/c/Users/owner/Documents/projects/polymarket-research-desk' }
}
$task = 'Desk research loop'
$ideasTask = 'Desk idea loop'
$ratingsTask = 'Desk ratings loop'
$okxTask = 'Desk OKX funding pull'
if ($Register) {
    # The tasks run a copy outside any checkout, so a branch switch in the repo never changes what they run.
    $deskLocal = Join-Path $env:USERPROFILE 'desk-local'; New-Item -ItemType Directory -Force $deskLocal | Out-Null
    $copy = Join-Path $deskLocal 'pc_loop.ps1'
    Copy-Item -LiteralPath $PSCommandPath -Destination $copy -Force
    $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -WakeToRun -ExecutionTimeLimit (New-TimeSpan -Hours 3)
    $run = "-NoProfile -ExecutionPolicy Bypass -File `"$copy`" -User $User -Repo $Repo"
    Register-ScheduledTask -TaskName $task -Action (New-ScheduledTaskAction -Execute 'powershell.exe' -Argument $run) `
        -Trigger (New-ScheduledTaskTrigger -Weekly -DaysOfWeek Wednesday -At 08:00) -Settings $settings -Force | Out-Null
    Register-ScheduledTask -TaskName $ideasTask -Action (New-ScheduledTaskAction -Execute 'powershell.exe' -Argument "$run -Ideas") `
        -Trigger (New-ScheduledTaskTrigger -Weekly -DaysOfWeek Tuesday -At 04:30) -Settings $settings -Force | Out-Null
    Register-ScheduledTask -TaskName $ratingsTask -Action (New-ScheduledTaskAction -Execute 'powershell.exe' -Argument "$run -Ratings") `
        -Trigger (New-ScheduledTaskTrigger -Daily -At 02:30) -Settings $settings -Force | Out-Null
    Register-ScheduledTask -TaskName $okxTask -Action (New-ScheduledTaskAction -Execute 'powershell.exe' -Argument "$run -OkxPull") `
        -Trigger (New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday -At 04:00) -Settings $settings -Force | Out-Null
    Write-Output "registered '$task' (Wednesdays 08:00), '$ideasTask' (Tuesdays 04:30, after the ratings), '$ratingsTask' (nightly 02:30) and '$okxTask' (Mondays 04:00) for WSL user $User in $Repo; all run if missed and wake the PC"; return
}
if ($Unregister) {
    foreach ($t in $task, $ideasTask, $ratingsTask, $okxTask) { Unregister-ScheduledTask -TaskName $t -Confirm:$false -ErrorAction SilentlyContinue }
    Write-Output "removed '$task', '$ideasTask', '$ratingsTask' and '$okxTask'"; return
}

$mode = if ($Ideas) { 'ideas' } elseif ($Ratings) { 'ratings' } elseif ($OkxPull) { 'okx-pull' } else { 'research' }
$stamp = (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmZ')
$logs = Join-Path $env:USERPROFILE 'desk-local\logs'; New-Item -ItemType Directory -Force $logs | Out-Null
$log = Join-Path $logs "$mode-$stamp.log"
# No double quotes inside: Windows PowerShell 5.1 mangles them on the way to a native program.
$inner = "[ -e $Repo/.git ] || { echo 'no desk checkout at $Repo; re-register with -Repo set to the repo WSL path' >&2; exit 3; }; export DESK_REPO=$Repo && cd $Repo && git fetch -q origin develop && exec bash <(git show origin/develop:ops/pc/pc_loop.sh) $mode $MaxTurns"
# Windows PowerShell 5.1 turns a native program's stderr lines into errors; under 'Stop' the first warning would
# end the run. Log them instead.
$ErrorActionPreference = 'Continue'
& wsl.exe -d Ubuntu-24.04 -u $User -- bash -lc $inner *>> $log
$code = $LASTEXITCODE
"== exit $code" | Out-File -Append -Encoding utf8 $log
# The loop's code is the task's: Task Scheduler's "Last Run Result" shows a failed run instead of 0x0.
exit $code
