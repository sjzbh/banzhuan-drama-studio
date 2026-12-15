# 代码仓与重资产包的边界

板砖漫剧工坊采用“轻代码仓 + 可选重资产扩展包”的分发方式。

## Git 主仓（MIT）

主仓只保留：

- `darkroom/`、`web/`、`server.py` 等 MIT 代码；
- 测试、文档、少量轻量示例；
- 构建脚本与许可说明。

主仓**不要**提交：

- `vault/`（用户数据、生成内容、API Key）；
- `.mp4 / .mov / .wav / .mp3` 等大媒体（演示视频放 Release Assets 或图床）；
- 人物素材包、模型文件（`.onnx / .pt / .safetensors` 等）以及第三方生成物；
- 本机调试截图与一次性补丁脚本。

这些规则由 `.gitignore` + CI 兜底；演示素材与重资产请通过 Release 或独立仓库分发。

## 重资产扩展包

扩展包应独立发布，并在包内附一份 `assets-manifest.json`：

```json
{
  "pack": "example-pack",
  "version": "0.3.0",
  "items": [
    {
      "id": "character-001",
      "relativePath": "characters/001.md",
      "license": "CC-BY-4.0",
      "source": "原创角色设定；参考图由作者用 Seedream 生成",
      "consent": "不包含真人肖像/声纹",
      "redistributable": true
    }
  ],
  "models": [
    {
      "id": "lora-example",
      "license": "需逐项填写上游模型许可",
      "sourceUrl": "https://..."
    }
  ]
}
```

每个条目要写清许可、来源、是否含真人肖像/声纹、是否允许再分发。不能确认许可的
资产不进入公开扩展包。语音克隆参考音频还需单独的授权记录（`consent`）。

## 生成内容与第三方模型

- 本项目代码是 MIT；Seedream / Seedance / DeepSeek / Seed-Audio 输出受各自平台条款约束；
- 代码仓库不默认授予生成内容的商业再分发权；
- 扩展包发布前按 [packaging/FFMPEG-NOTICE.txt](../packaging/FFMPEG-NOTICE.txt) 一并保留
  FFmpeg GPLv3 文本与版本说明。
