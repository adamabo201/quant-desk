# A live view of the owner's PC while local work runs: the loaded Ollama models, GPU memory and load, and the
# production desk's /healthz. Read-only; it changes nothing. Ctrl+C to stop.
#
# Usage:   powershell -File ops/pc/local_watch.ps1            (every 3 s)
#          powershell -File ops/pc/local_watch.ps1 -Every 10
param([int]$Every = 3)
$ollama = (Get-Command ollama -ErrorAction SilentlyContinue).Source
if (-not $ollama) { $ollama = "$env:LOCALAPPDATA\Programs\Ollama\ollama.exe" }
$Host.UI.RawUI.WindowTitle = 'Desk: local watch'
$health = '(not read yet)'; $lastHealth = [datetime]::MinValue
while ($true) {
    if (((Get-Date) - $lastHealth).TotalSeconds -ge 30) {
        try {
            $h = Invoke-RestMethod https://example.com/healthz -TimeoutSec 10
            $health = "ok=$($h.ok)  commit=$($h.source)  trader=$($h.liveness.status)  heartbeat=$($h.heartbeat)"
        } catch { $health = "unreachable: $($_.Exception.Message)" }
        $lastHealth = Get-Date
    }
    $gpu = (nvidia-smi --query-gpu=memory.used,memory.total,utilization.gpu,temperature.gpu --format=csv,noheader) -split ',\s*'
    Clear-Host
    Write-Output "Desk local watch  $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')   (Ctrl+C to stop)"
    Write-Output ''
    Write-Output "GPU     $($gpu[0]) of $($gpu[1]) used, load $($gpu[2]), $($gpu[3]) C"
    Write-Output "Prod    $health"
    Write-Output ''
    Write-Output 'Ollama models loaded (unloaded after 5 idle minutes):'
    & $ollama ps
    Write-Output ''
    Write-Output 'Ollama models on disk:'
    & $ollama list
    Start-Sleep -Seconds $Every
}
