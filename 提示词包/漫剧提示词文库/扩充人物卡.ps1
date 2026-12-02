# 批量扩人物卡：CSV → 出图 → 建卡 → 报告
#
#   .\扩充人物卡.ps1 -Csv .\人物清单.csv              只预演
#   .\扩充人物卡.ps1 -Csv .\人物清单.csv -Apply       真出图 + 真建卡
#   .\扩充人物卡.ps1 -Csv .\人物清单.csv -Apply -NoImages   只建卡（图已有）
#
# CSV 表头（UTF-8，逗号分隔；第一行必须是表头）：
#   姓名,人群,一句话,外形,服装,气质
#   沈青禾,女性中年,总是把茶沏得太浓的那个人,四十岁中国女性，鹅蛋脸…,藏青立领旗袍…,沉静不热络
#
# 出图配方来自 生成模板/9016（风格段一字不改 + 单人格 + 收尾 + 负向）。

[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$Csv,
    [string]$BaseUrl = 'http://127.0.0.1:8765',
    [string]$Size = '1728x2304',
    [string]$Model = 'doubao-seedream-5-5-261028',
    [string]$StyleKey = 'semi',
    [string]$RefImage = '',
    [switch]$Simple,
    [switch]$Apply,
    [switch]$NoImages,
    [switch]$SkipCards
)

$ErrorActionPreference = 'Stop'

# ---- 三段固定文本（与 9016 完全一致，改这里也要改 9016） ----
$LOCK = '只出一张图、一个人、半身（腰部以上），单张单人肖像，不是拼图、不是设定板、不是多格分镜。东亚面孔，中国人长相。'
$STYLE = '电影镜头下的 2.5D 半写实动漫角色（AI 漫剧成片）：二次元五官比例——眼睛大而圆长、虹膜大而亮、层次与高光清楚、上睫毛成束；鼻子极小、只留鼻梁一点高光；嘴小、唇形简化；脸颊平、下巴尖而干净；皮肤瓷白通透、柔光、无毛孔无油光、薄腮红；头发是极细发丝、边缘柔、带顺光光泽与轻微透光；服装是接近实拍的布料与呢料，褶皱柔和；环境半写实，浅景深与散景、柔和暖光加轮廓光、低对比、轻微空气雾；画面像电影镜头拍出来的动画，不是实拍，也不是扁平插画。'
$TAIL = '半身像，干净浅灰或奶油背景，柔和暖棚光加轮廓光，无文字、无水印。'
$NEG  = '写实真人五官，欧式大鼻，写实人脸，真人照片，实拍，真实毛孔，皮肤纹理，油光，2D 平涂，赛璐璐，粗线稿，插画风，色块头发，厚涂笔触，手办，盲盒，BJD 娃娃，塑料皮肤，玩具感，Q 版，二头身，夸张大头，高饱和糖果色，过曝，HDR，水印，文字，画风漂移，多格拼图，设定板，三视图，四宫格，分割画面，欧美面孔，西方人，白人，Pixar 风格，迪士尼动画，蓝眼睛，灰眼睛，绿眼睛，浅色虹膜'

if (-not (Test-Path $Csv)) { throw "找不到 CSV：$Csv" }
$rows = Get-Content $Csv -Raw -Encoding UTF8 | ConvertFrom-Csv
if (-not $rows) { throw "CSV 没有数据行：$Csv" }
$rows = @($rows)
Write-Host ""
Write-Host "  人物 $($rows.Count) 人  尺寸 $Size  模型 $Model  风格锁 $StyleKey" -ForegroundColor Cyan
Write-Host ""

function Invoke-Api($path, $body) {
    $json = $body | ConvertTo-Json -Depth 8 -Compress
    $bytes = [System.Text.Encoding]::UTF8.GetBytes($json)
    Invoke-RestMethod -Uri ($BaseUrl + $path) -Method Post -Body $bytes `
        -ContentType 'application/json; charset=utf-8' -TimeoutSec 300
}

$report = @()
$i = 0
foreach ($r in $rows) {
    $i++
    $name = [string]$r.姓名
    if (-not $name) { Write-Host "  第 $i 行没有姓名，跳过" -ForegroundColor Yellow; continue }
    $person = (@($r.外形, $r.服装, $r.气质) | Where-Object { $_ }) -join '，'

    # 给了 -RefImage 就走 9017 极简路线：参考图定画风，提示词只换人，一个字画风词都不写。
    # 没给参考图就走 9016 纯文生图路线（有天花板，见 9017 备注第四节）。
    if ($RefImage -or $Simple) {
        $prompt = "把人物换成：$person。半身像，正面站立，单人，中性浅灰背景。反向约束（画面不要出现）：文字，水印，多格拼图，设定板。"
    } else {
        $prompt = "$person。$LOCK$STYLE$TAIL" + "反向约束（画面不要出现）：$NEG。"
    }

    Write-Host ("  [{0}/{1}] {2}" -f $i, $rows.Count, $name) -ForegroundColor White

    $imageId = ''
    if ($Apply -and -not $NoImages) {
        try {
            $gen = @{ prompt = $prompt; size = $Size; model = $Model }
            if ($RefImage) { $gen.referenceMode = $true; $gen.referenceImageIds = @($RefImage) }
            $res = Invoke-Api '/api/generate/image' $gen
            $imageId = [string]$res.images[0].id
            Write-Host "        出图 $imageId" -ForegroundColor Green
        } catch {
            Write-Host "        出图失败：$($_.Exception.Message)" -ForegroundColor Red
        }
    }

    $characterId = ''
    if ($Apply -and -not $SkipCards) {
        $card = @{
            name       = $name
            people     = @([string]$r.人群)
            tags       = @($r.人群, '扩卡', '2026-12-03')
            oneLiner   = [string]$r.一句话
            appearance = $person
            outfit     = [string]$r.服装
            personality = [string]$r.气质
            notes      = '由 扩充人物卡.ps1 生成；配方见 提示词包/漫剧提示词文库/生成模板/9016。存卡前先过 9016 的六条验收。'
            styleKey   = $StyleKey
        }
        if ($imageId) { $card.imageIds = @($imageId); $card.baseImageId = $imageId }
        try {
            $res = Invoke-Api '/api/characters' $card
            $characterId = [string]$res.id
            Write-Host "        建卡 $characterId" -ForegroundColor Green
        } catch {
            Write-Host "        建卡失败：$($_.Exception.Message)" -ForegroundColor Red
        }
    }

    $report += [pscustomobject]@{
        姓名 = $name; 人群 = $r.人群; 图片 = $imageId; 人物卡 = $characterId; 提示词 = $prompt
    }
}

$out = Join-Path (Split-Path $Csv -Parent) ('扩卡报告-' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '.csv')
$report | Export-Csv -Path $out -NoTypeInformation -Encoding UTF8

Write-Host ""
if (-not $Apply) {
    Write-Host "  预演完毕，没有出图也没有建卡。确认后加 -Apply。" -ForegroundColor Yellow
    Write-Host "  （本脚本会自动花掉 API 配额：每人 1 张图）" -ForegroundColor DarkGray
} else {
    Write-Host "  完成。报告：$out" -ForegroundColor Green
}
Write-Host ""
