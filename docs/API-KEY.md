# 火山方舟 API Key 存储说明

> 当前状态：**本应用尚未配置 API Key**。  
> 本机也尚未生成密钥文件 `vault/.secrets.json`。

## 推荐方式：在工坊里填写

1. 打开 <http://127.0.0.1:8765/>
2. 点右上角 **齿轮**，或右侧“接口设置”
3. 在 **ARK API KEY** 输入框粘贴火山方舟 Key
4. 点“保存设置”

保存后，密钥会自动写入：

```text
G:\harness\banzhuan-drama-studio\vault\.secrets.json
```

文件内容格式如下（**不要把真实 Key 发给别人或提交到 git**）：

```json
{
  "apiKey": "你的火山方舟 API Key"
}
```

页面和 API 都**不会**把 Key 返回给浏览器；浏览器只会看到“已配置 / 未配置”。Key 由本地服务端在调用 Seedream / Seedance 时使用。

## 方式二：环境变量（优先级更高）

在启动服务前设置：

```powershell
$env:ARK_API_KEY = "你的火山方舟 API Key"
cd G:\harness\banzhuan-drama-studio
python server.py --no-browser
```

也支持：

```powershell
$env:VOLC_ARK_API_KEY = "你的火山方舟 API Key"
```

环境变量存在时，会覆盖 `vault/.secrets.json` 里的值。页面会显示“来源：环境变量”。

## 方式三：手动编辑密钥文件

创建：

```text
G:\harness\banzhuan-drama-studio\vault\.secrets.json
```

写入：

```json
{
  "apiKey": "你的火山方舟 API Key"
}
```

必须是合法 JSON；保存后不需要重启服务，下一次调用即时生效。

## 获取 API Key

火山方舟控制台：

- API Key 管理：<https://console.volcengine.com/ark/region:cn-beijing/apiKey>
- 官方获取 Key 文档：<https://docs.volcengine.com/docs/ark/api-key?lang=zh>
- 本应用使用的模型默认值：
  - Seedream：`doubao-seedream-4-5-251128`
  - Seedance：`doubao-seedance-1-5-pro-251215`

先在方舟控制台开通对应模型，再创建 API Key。

## 验证是否配置成功

打开：

```text
http://127.0.0.1:8765/api/settings
```

看到 `"hasApiKey": true` 即配置成功。工坊右上角也会显示 **ARK READY**。

也可以直接测试：

```powershell
Invoke-RestMethod http://127.0.0.1:8765/api/settings | ConvertTo-Json
```

## 清除 Key

- 在工坊的设置弹窗中勾选“清除已保存的密钥”，保存；或
- 删除 `vault/.secrets.json`；或
- 如果使用环境变量，清除环境变量并重启服务。

环境变量的优先级高于本机文件，因此只删文件而环境变量还在时，密钥仍会被使用。

## 安全提示

- 本应用默认只监听 `127.0.0.1`，没有登录系统，只适合本机单人使用。
- `vault/.secrets.json` 是明文文件，注意磁盘权限、备份和截图。
- 不要把 Key 写进提示词、`taxonomy.json`、图片元数据、README 或任何提交到 git 的文件。
- 如果 Key 曾经出现在聊天、截图或公开仓库中，请立即在方舟控制台吊销并重新生成。
- 本应用有独立密钥文件，**不读取** DeepSeek Harness 的 Seedream 插件配置。
  - 如果你也要配置 Harness 自带的 Seedream 工具，对应文件是：
    `C:\Users\30244\.dsh\seedream\config.json`
  - 两个地方的 Key 各自独立；目前该插件也尚未配置。

## 实际调用时花谁的钱？

示例库、程序化占位图、页面浏览和本地检索都不调用收费接口。只有你配置 Key 并在出图台点击“生成影像”/“生成视频”时，才会请求你自己的火山方舟账号，费用按你的方舟额度结算。
