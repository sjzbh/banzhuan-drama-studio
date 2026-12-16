# 板砖漫剧工坊 v0.3.0

这是一个以 **稳定交付** 为主的整改版本。

## 重点变化

- **持久任务队列**：`registry.sqlite` 新增 WAL 模式的 `jobs` 表；后台 Worker 负责
  视频/分镜/短视频收片，页面关闭或重启后可自动续接。`GET /api/jobs` 可查询状态。
- **前端原生 ES Modules**：主工作台拆为 `web/assets/modules/`，顶栏新增持久任务
  状态指示；短视频台同样模块化。
- **后端模块化**：HTTP 路由按领域拆到 `darkroom/routes/`；`pipeline.py` 按
  ingest/director/storyboard/casting/render/qa 拆到 `darkroom/drama/`。
- **Provider 弹性**：统一 `quota_exhausted / content_blocked / timeout / auth_error`
  分类，超时/5xx 抖动退避；设置页可配文本与生图主备通道。
- **配音边界收敛**：整集配音固定常规模式，`split` 只作单句「精修」；文档明确
  「逐字可控配音与音色一致」不承诺口型同步。
- **MCP Server**：`python -m darkroom.mcp_server --vault <vault>` 接入外部 Agent。
- **打包与文档**：内置 FFmpeg GPLv3 文本与源码说明；README 瘦身为 3 分钟最小 Demo；
  修正本机绝对路径与 Windows 启动编码问题。

## 测试与限制

- Linux CI 运行 compileall、unittest、JS 语法/模块图与 API 文档漂移检查。
- 单元测试使用 Fake Ark / Fake DeepSeek；另做了真实 Key 冒烟：
  DeepSeek 直连、失效主 Key 后自动切换 Ark 文本、ComfyUI 不可达时自动切换
  Seedream 生图。
- 75 秒全流程演示视频已上传 Release Asset，可直接在 README 播放；
  镜头表与录制边界见 `docs/DEMO.md`。

完整变更见 [CHANGELOG.md](../CHANGELOG.md)。
