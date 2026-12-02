# 把「生成模板」导入工坊正式库 vault/prompts/
#
#   .\导入.ps1                 只预演，不复制
#   .\导入.ps1 -Apply          复制进去
#   .\导入.ps1 -Apply -Renumber  编号已被占用时自动顺延（9001 → 下一可用序号）
#
# 设计：默认 dry-run。任何情况下都不删东西，不覆盖已有文件（重名会跳过并报告）。

[CmdletBinding()]
param(
    [string]$Vault = (Join-Path $env:LOCALAPPDATA 'BanzhuanStudio\vault'),
    [switch]$Apply,
    [switch]$Renumber
)

$ErrorActionPreference = 'Stop'
$src = Join-Path $PSScriptRoot '生成模板'
$dst = Join-Path $Vault 'prompts'

if (-not (Test-Path $src)) { throw "找不到源目录：$src" }
if (-not (Test-Path $dst)) { throw "找不到目标目录：$dst（工坊正式库还没初始化？先用启动器开一次）" }

$files = Get-ChildItem $src -Filter '*.md' | Sort-Object Name
if ($files.Count -eq 0) { throw "源目录没有 md 文件：$src" }

# 目标库现状：已占用的编号 / 序号 / 文件名
$existing = @{}
$existingSeq = @{}
$maxSeq = 0
foreach ($f in Get-ChildItem $dst -Filter '*.md') {
    $existing[$f.Name] = $true
    if ($f.Name -match '^(\d+)') {
        $n = [int]$Matches[1]
        $existingSeq[$n] = $f.Name
        if ($n -gt $maxSeq) { $maxSeq = $n }
    }
}

Write-Host ""
Write-Host "  源：$src  ($($files.Count) 条)" -ForegroundColor Cyan
Write-Host "  目标：$dst" -ForegroundColor Cyan
Write-Host "  库内现有最大序号：$maxSeq" -ForegroundColor DarkGray
Write-Host ""

$plan = @()
$nextSeq = $maxSeq + 1

foreach ($f in $files) {
    $text = Get-Content $f.FullName -Raw -Encoding UTF8
    $seq = $null; $id = $null
    if ($text -match '(?m)^序号:\s*(\d+)') { $seq = [int]$Matches[1] }
    if ($text -match '(?m)^编号:\s*(\S+)')  { $id  = $Matches[1] }

    $conflict = $false
    $why = @()

    if ($existing.ContainsKey($f.Name)) { $conflict = $true; $why += '同名文件已存在' }
    if ($null -ne $seq -and $existingSeq.ContainsKey($seq)) { $conflict = $true; $why += "序号 $seq 已被 $($existingSeq[$seq]) 占用" }
    if ($null -eq $seq) { $conflict = $true; $why += '解析不出序号' }

    $newSeq = $seq
    $newName = $f.Name
    if ($conflict -and $Renumber) {
        $newSeq = $nextSeq; $nextSeq++
        $newName = ($f.Name -replace '^\d+', ('{0:d4}' -f $newSeq))
        $why += "→ 改为 $newSeq"
        $conflict = $false
    }

    $plan += [pscustomobject]@{
        File    = $f.Name
        Seq     = $seq
        Id      = $id
        NewSeq  = $newSeq
        NewName = $newName
        Blocked = $conflict
        Why     = ($why -join ' / ')
    }
}

$plan | Format-Table File, Seq, NewSeq, Blocked, Why -AutoSize

$ok   = ($plan | Where-Object { -not $_.Blocked }).Count
$bad  = ($plan | Where-Object { $_.Blocked }).Count

Write-Host ""
Write-Host "  可导入 $ok 条" -ForegroundColor Green -NoNewline
if ($bad -gt 0) { Write-Host "，受阻 $bad 条（加 -Renumber 可自动顺延）" -ForegroundColor Yellow } else { Write-Host "" }

if (-not $Apply) {
    Write-Host ""
    Write-Host "  预演完毕，没有动任何文件。确认无误后加 -Apply 执行。" -ForegroundColor Yellow
    Write-Host "  提醒：导入后删 prompts/9*.md 即可完整撤回，不影响 0001–0044。" -ForegroundColor DarkGray
    Write-Host ""
    return
}

$copied = 0
foreach ($p in $plan) {
    if ($p.Blocked) { Write-Host "  跳过 $($p.File)（$($p.Why)）" -ForegroundColor DarkGray; continue }

    $srcPath = Join-Path $src $p.File
    $text = Get-Content $srcPath -Raw -Encoding UTF8
    $text = $text -replace '(?m)^序号:\s*\d+', "序号: $('{0:d4}' -f $p.NewSeq)"
    $text = $text -replace '(?m)^编号:\s*\S+', "编号: p$('{0:d4}' -f $p.NewSeq)"

    $dstPath = Join-Path $dst $p.NewName
    if (Test-Path $dstPath) { Write-Host "  跳过 $($p.NewName)（已存在）" -ForegroundColor DarkGray; continue }
    Set-Content -Path $dstPath -Value $text -Encoding UTF8 -NoNewline
    $copied++
}

Write-Host ""
Write-Host "  已导入 $copied 条到 $dst" -ForegroundColor Green
Write-Host "  回到工坊刷新页面即可看到（store.py 会自己重扫）。" -ForegroundColor DarkGray
Write-Host ""
