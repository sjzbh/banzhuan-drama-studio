# 开一个工坊（只允许一个实例，固定生产库）
#
# 规则：
#   1. 8765 已经开着 → 只打开浏览器，不再起第二个进程
#   2. 没开 → 先把残留的 server.py 进程清掉，再用「生产库」启动唯一一个
#   3. 数据固定用 %LOCALAPPDATA%\BanzhuanStudio\vault（不靠默认值，避免又指到仓库测试库）
#
# 用法：.\开一个工坊.ps1            # 启动（或复用）并在浏览器打开
#       .\开一个工坊.ps1 -NoOpen    # 只启动 / 只检查，不开浏览器
#       .\开一个工坊.ps1 -KeepStray # 不清残留实例（默认会清）
param(
    [switch]$NoOpen,
    [switch]$KeepStray,
    [switch]$CleanStray,
    [int]$Port = 8765
)

$ErrorActionPreference = "Stop"
Set-Location -LiteralPath $PSScriptRoot

$url  = "http://127.0.0.1:$Port"
$data = Join-Path $env:LOCALAPPDATA "BanzhuanStudio\vault"

function Test-Studio([string]$Base) {
    try {
        $r = Invoke-WebRequest -Uri "$Base/api/stats" -TimeoutSec 3 -UseBasicParsing
        return ($r.StatusCode -eq 200)
    } catch {
        return $false
    }
}

function Get-StudioServers {
    Get-CimInstance Win32_Process -Filter "Name='python.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -match '(?<!mcp_)(?<!_)server\.py' } |
        Select-Object ProcessId, CommandLine
}

# ---- 1. 已经开着就只开浏览器 ----
if (Test-Studio $url) {
    Write-Host ""
    Write-Host "  工坊已经开着：$url" -ForegroundColor DarkYellow
    $stray = @(Get-StudioServers)
    if ($stray.Count -gt 1) {
        Write-Host "  注意：后台还有 $($stray.Count) 个 server.py 进程，建议关掉重复的：" -ForegroundColor Yellow
        foreach ($s in $stray) {
            $ports = if ($s.CommandLine -match '--port\s+(\d+)') { "端口 $($Matches[1])" } else { "无 --port" }
            Write-Host ("    PID {0}  {1}" -f $s.ProcessId, $ports) -ForegroundColor DarkGray
        }
        Write-Host "  想一次清干净：.\开一个工坊.ps1 -CleanStray -NoOpen" -ForegroundColor DarkGray
        if ($CleanStray) {
            $ownerPid = (Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue |
                         Select-Object -ExpandProperty OwningProcess -First 1)
            foreach ($s in $stray) {
                if ($s.ProcessId -eq $ownerPid) { continue }
                if ($s.CommandLine -match 'server\.py') {
                    try { Stop-Process -Id $s.ProcessId -Force -ErrorAction Stop; Write-Host "  已停 PID $($s.ProcessId)" -ForegroundColor DarkGray } catch {}
                }
            }
        }
    }
    Write-Host "  直接给你打开，不会再起第二个。" -ForegroundColor DarkGray
    Write-Host ""
    if (-not $NoOpen) { Start-Process $url }
    exit 0
}

# ---- 2. 没开：先清残留，再启动 ----
if (-not $KeepStray) {
    $stray = @(Get-StudioServers)
    if ($stray.Count -gt 0) {
        Write-Host ""
        Write-Host "  清理残留的 server.py 进程（之前会话留下的）：" -ForegroundColor Yellow
        foreach ($s in $stray) {
            try {
                Stop-Process -Id $s.ProcessId -Force -ErrorAction Stop
                Write-Host ("    已停 PID {0}" -f $s.ProcessId) -ForegroundColor DarkGray
            } catch {
                Write-Host ("    停不掉 PID {0}：{1}" -f $s.ProcessId, $_.Exception.Message) -ForegroundColor DarkGray
            }
        }
        Start-Sleep -Seconds 2
    }
}

if (-not (Test-Path -LiteralPath $data)) {
    Write-Host "  数据目录不存在：$data" -ForegroundColor Red
    exit 1
}

Write-Host ""
Write-Host "  ◐  板砖漫剧工坊" -ForegroundColor DarkYellow
Write-Host "  地址：$url" -ForegroundColor DarkGray
Write-Host "  数据：$data" -ForegroundColor DarkGray
Write-Host ""

python .\server.py --port $Port --vault $data
