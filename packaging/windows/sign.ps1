# 给 exe 做 Authenticode 签名（本机 PFX / 证书库 / 云签名工具都支持）
#
# 本机 PFX：
#   pwsh packaging/windows/sign.ps1 -PfxPath .\cert.pfx -PfxPassword '***'
#
# 证书已装进当前用户证书库（云签名客户端常这么做）：
#   pwsh packaging/windows/sign.ps1 -Thumbprint ABCDEF...
#
# 自签名（只在本机可信，用来验证流程）：
#   pwsh packaging/windows/sign.ps1 -SelfSigned -Subject 'CN=Banzhuan Drama Studio'
#
# 只签不打包：-Target 指定一个 exe；不指定就签 out/板砖漫剧工坊 下的主 exe。

param(
    [string]$Target = "",
    [string]$PfxPath = "",
    [string]$PfxPassword = "",
    [string]$Thumbprint = "",
    [switch]$SelfSigned,
    [string]$Subject = "CN=Banzhuan Drama Studio, O=Banzhuan Drama Studio",
    [string]$TimestampUrl = "http://timestamp.digicert.com"
)

$ErrorActionPreference = "Stop"

function Resolve-Signtool {
    $cmd = Get-Command signtool.exe -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    $kits = Get-ChildItem "C:\Program Files (x86)\Windows Kits\10\bin" -Directory -ErrorAction SilentlyContinue |
        Sort-Object Name -Descending
    foreach ($kit in $kits) {
        $candidate = Join-Path $kit.FullName "x64\signtool.exe"
        if (Test-Path $candidate) { return $candidate }
    }
    return $null
}

function Resolve-Targets {
    if ($Target) { return @(Get-Item -LiteralPath $Target) }
    $root = Join-Path $PSScriptRoot "..\..\out\板砖漫剧工坊"
    if (-not (Test-Path $root)) { throw "找不到构建产物：$root（先 PyInstaller 打包，或用 -Target 指定 exe）" }
    $exe = Get-ChildItem $root -Filter "*.exe" | Where-Object { $_.Name -notmatch "unins" } | Select-Object -First 1
    if (-not $exe) { throw "out/板砖漫剧工坊 下没有 exe" }
    return @($exe)
}

$targets = Resolve-Targets
if (-not $targets) { throw "没有要签名的文件" }

$cert = $null
$signtool = Resolve-Signtool

if ($PfxPath) {
    if (-not (Test-Path $PfxPath)) { throw "找不到 PFX：$PfxPath" }
    $secure = ConvertTo-SecureString $PfxPassword -AsPlainText -Force
    $cert = Get-PfxCertificate -FilePath $PfxPath -Password $secure
}

if (-not $cert -and $Thumbprint) {
    $clean = ($Thumbprint -replace "[^0-9A-Fa-f]", "").ToUpper()
    $cert = Get-ChildItem Cert:\CurrentUser\My -CodeSigningCert |
        Where-Object { $_.Thumbprint -eq $clean } | Select-Object -First 1
    if (-not $cert) {
        $cert = Get-ChildItem Cert:\LocalMachine\My -CodeSigningCert |
            Where-Object { $_.Thumbprint -eq $clean } | Select-Object -First 1
    }
    if (-not $cert) { throw "证书库里找不到指纹为 $clean 的代码签名证书" }
}

if ($SelfSigned) {
    $cert = Get-ChildItem Cert:\CurrentUser\My -CodeSigningCert |
        Where-Object { $_.Subject -eq $Subject } | Select-Object -First 1
    if (-not $cert) {
        $cert = New-SelfSignedCertificate `
            -Type CodeSigningCert `
            -Subject $Subject `
            -CertStoreLocation "Cert:\CurrentUser\My" `
            -NotAfter (Get-Date).AddYears(3)
    }
    $rootPath = "Cert:\CurrentUser\Root"
    if (-not (Test-Path (Join-Path $rootPath $cert.Thumbprint))) {
        try {
            Export-Certificate -Cert $cert -FilePath (Join-Path $env:TEMP "banzhuan-code.cer") | Out-Null
            Import-Certificate -FilePath (Join-Path $env:TEMP "banzhuan-code.cer") -CertStoreLocation $rootPath | Out-Null
            Write-Host "已把自签名证书装入「受信任的根证书」（本机有效）"
        } catch {
            Write-Warning "证书没能装进受信任根，签名仍然成功，但本机也会提示未知发布者：$($_.Exception.Message)"
        }
    }
}

if (-not $cert) {
    throw "没有可用的签名证书：给 -PfxPath / -Thumbprint / -SelfSigned 之一"
}

Write-Host "签名证书：$($cert.Subject)  (到期 $($cert.NotAfter.ToString('yyyy-MM-dd')))"

foreach ($file in $targets) {
    Write-Host "签名：$($file.FullName)"
    if ($signtool) {
        if ($cert.PSObject.Properties.Name -contains "Thumbprint") {
            & $signtool sign /sha1 $cert.Thumbprint /fd SHA256 /tr $TimestampUrl /td SHA256 $file.FullName
        } else {
            & $signtool sign /f $PfxPath /p $PfxPassword /fd SHA256 /tr $TimestampUrl /td SHA256 $file.FullName
        }
        if ($LASTEXITCODE -ne 0) { throw "signtool 签名失败（退出码 $LASTEXITCODE）" }
    } else {
        # 没有 Windows SDK 时用 PowerShell 自带的签名实现（不写入时间戳）
        Set-AuthenticodeSignature -FilePath $file.FullName -Certificate $cert -HashAlgorithm SHA256 | Out-Null
        Write-Warning "没有 signtool，用 Set-AuthenticodeSignature 签名（无时间戳）。装上 Windows SDK 可加时间戳。"
    }
    $check = Get-AuthenticodeSignature -FilePath $file.FullName
    Write-Host "  状态：$($check.Status)  签名者：$($check.SignerCertificate.Subject)"
}
