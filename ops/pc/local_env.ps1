# Load the paper/demo keys a local session needs (the Alpaca MCP server, ops.pc.alpaca) from GCP Secret Manager into
# the Windows user environment. Values are never printed or written to a file in the repo. Paper/demo keys only
# (AGENTS.md "Execution safety"); production venue keys and tokens stay on the VM.
#
# Usage (after `gcloud auth login` once):   powershell -File ops/pc/local_env.ps1
# Undo:                                      powershell -File ops/pc/local_env.ps1 -Remove
# Restart Claude Code (or the IDE) afterwards so it sees the new variables.
param([switch]$Remove, [string]$Project = 'example-gcp-project')
$ErrorActionPreference = 'Stop'
$names = 'ALPACA_STRATEGY_KEY', 'ALPACA_STRATEGY_SECRET'
# A fresh install is not on this shell's PATH until the next sign-in: fall back to the default install folder.
$gcloud = (Get-Command gcloud -ErrorAction SilentlyContinue).Source
if (-not $gcloud) { $gcloud = "$env:LOCALAPPDATA\Google\Cloud SDK\google-cloud-sdk\bin\gcloud.cmd" }
foreach ($n in $names) {
    if ($Remove) {
        [Environment]::SetEnvironmentVariable($n, $null, 'User')
        Write-Output "$n removed"
        continue
    }
    $v = (& $gcloud secrets versions access latest --secret=$n --project=$Project 2>$null)
    if ($LASTEXITCODE -ne 0 -or -not $v) { throw "could not read $n from Secret Manager (run gcloud auth login first)" }
    [Environment]::SetEnvironmentVariable($n, ($v | Out-String).Trim(), 'User')
    Write-Output "$n set ($(($v | Out-String).Trim().Length) chars)"
}
