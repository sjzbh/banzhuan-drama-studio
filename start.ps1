# 工坊启动器
$ErrorActionPreference = "Stop"
Set-Location -LiteralPath $PSScriptRoot
Write-Host ""
Write-Host "  ◐  BANZHUAN DRAMA STUDIO" -ForegroundColor DarkYellow
Write-Host "  正在启动本地服务…" -ForegroundColor DarkGray
Write-Host ""
python .\server.py @args
