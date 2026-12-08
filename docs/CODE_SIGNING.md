# 代码签名（Windows / macOS）

打包出来的 exe **没有签名**，所以 SmartScreen 和 UAC 会显示「未知发布者」。
签名解决的是这件事；它和「文件属性里的公司名」不是一回事（后者见
[`packaging/version_info.txt`](../packaging/version_info.txt)）。

## 先回答：必须公司名吗？个人算不算？

**个人可以，公司不是必须。** 证书主体有三种：

| 主体 | 需要的材料 | 证书上显示的名字 |
|---|---|---|
| **个人** | 身份证/护照 + 地址证明（部分 CA 还要手持照或视频核身） | 你的姓名（或个人工作室名，如果注册了个体户） |
| **个体户 / 工作室** | 营业执照（个体户即可） | 执照上的字号 |
| **公司** | 营业执照 + 电话/邮箱核验 | 公司全称 |

> 注意：证书主体名就是 SmartScreen 里显示的「发布者」。想显示「板砖工作室」而不是你的名字，就得有个体户/公司主体；用个人证书只能显示你本人姓名。

## 云签名：可行的选择

| 服务 | 主体 | 中国个人能否办 | 备注 |
|---|---|---|---|
| **国内 CA（沃通 / 亚洲诚信 / GDCA / 数安时代）** | 个人 / 企业 | ✅ 可以，身份证实名 | 人民币付款、开票方便；多数提供「云签名」客户端（证书在 CA 的 HSM 里，不落盘） |
| **SSL.com eSigner** | 个人（IV）/ OV / EV | ✅ 可以（需地址证明） | 云签名服务，CLI 叫 CodeSignTool；IV 证书便宜、EV 信誉起得快 |
| **Certum Code Signing in Cloud**（SimplySign） | 个人 / 企业 | ✅ 可以 | 欧洲 CA，云 HSM，价格较低 |
| **Azure Trusted Signing（原 Artifact Signing）** | 个人 / 组织 | ❌ 个人只支持**美国/加拿大**；组织要 3 年以上经营历史 | 便宜（$9.99/月）但中国大陆个人走不通 |
| **SignPath Foundation**（免费 OSS） | 开源项目 | ✅ 条件够可以 | 证书主体是 **SignPath Foundation**，发布者显示它，不是你；要求项目有公开仓库、许可、维护记录、签名策略页 |

结论：如果你要「发布者显示自己的名字」，**国内 CA 的个人代码签名 + 云签名**是最直接的；如果只是想消掉警告、且能接受发布者显示基金会，可以走 SignPath。

## 拿到证书之后：怎么签

### 1. 本机 PFX（最简单）

```powershell
pwsh packaging/windows/sign.ps1 -PfxPath .\cert.pfx -PfxPassword '***'
```

### 2. 证书已装在证书库（云签名客户端常这么做）

```powershell
pwsh packaging/windows/sign.ps1 -Thumbprint ABCDEF012345...
```

### 3. 没有证书，先试流程（自签名，只在本机可信）

```powershell
pwsh packaging/windows/sign.ps1 -SelfSigned -Subject 'CN=Banzhuan Drama Studio'
```

会把证书装进「受信任的根证书」，本机就能看到你自己签的名字；发给别人仍然提示未知发布者。

### 4. 云签名（SSL.com eSigner / Certum SimplySign / 国内 CA 客户端）

这些服务都有自己的客户端/CLI，流程是：

1. 用账号登录客户端，选择要签的文件；
2. 客户端把文件哈希发到云端，在 HSM 里签，回传签名；
3. 校验：`Get-AuthenticodeSignature out\板砖漫剧工坊\板砖漫剧工坊.exe`。

如果是 SSL.com，也可以用 `CodeSignTool` 在 CI 里签（见下一节）。

## CI 里签（GitHub Actions）

### 方案 A：PFX 存 Secrets

```yaml
- name: Sign
  if: ${{ secrets.WIN_PFX_BASE64 != '' }}
  shell: pwsh
  run: |
    $pfx = [Convert]::FromBase64String("${{ secrets.WIN_PFX_BASE64 }}")
    [IO.File]::WriteAllBytes("cert.pfx", $pfx)
    python -m pip install --upgrade pip
    # signtool 来自 Windows SDK，runner 自带
    & signtool sign /f cert.pfx /p "${{ secrets.WIN_PFX_PASSWORD }}" `
      /fd SHA256 /tr http://timestamp.digicert.com /td SHA256 `
      out\板砖漫剧工坊\板砖漫剧工坊.exe
    Remove-Item cert.pfx
```

### 方案 B：SignPath（免费 OSS）

1. 在 <https://signpath.org/apply> 申请；
2. 项目主页加「Code signing policy」一节（写明 SignPath Foundation 提供签名、团队角色）；
3. 用官方的 `signpath/github-action-submit-signing-request` 在构建后提交签名请求，人工审批后回传已签产物。

## 签名后检查

```powershell
Get-AuthenticodeSignature 'out\板砖漫剧工坊\板砖漫剧工坊.exe' | Format-List Status, SignerCertificate
```

- `Status: Valid` = 签名有效；
- 双击 exe，SmartScreen 的「发布者」应显示证书主体名；
- OV 证书首次发布仍可能提示，需要下载量积累信誉；EV 证书即时可信。

## macOS 同理

```bash
codesign --deep --force --options runtime --sign "Developer ID Application: XXX (TEAMID)" "板砖漫剧工坊.app"
xcrun notarytool submit ... && xcrun stapler staple ...
```

需要 Apple Developer Program（$99/年），没有的话 Gatekeeper 一样会拦。
