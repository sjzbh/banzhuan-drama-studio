# 开源项目调研记录

日期：2026-11-22

## 目标

提示词存储、分类检索、可视化编辑、Seedream 出图、图片分类检索、Seedance 图生视频。要求优先搜索开源项目，能改则改。

## 搜索结果与评估

### 1. orangewoker/ai-prompt-library（AI-Lib）

- 地址：https://github.com/orangewoker/ai-prompt-library
- License：MIT
- 技术栈：FastAPI + React + Docker；Web、Windows 客户端、浏览器扩展、ComfyUI 节点
- 能力：图片/提示词绑定、图片反推、分类、搜索、生图 API、Provider Key 服务端保存、zip 导入导出
- 缺项：分类是有限层级；没有 Seedance 视频任务；没有按序号的可手改 Markdown 文件。
- 结论：**产品结构最接近，作为主要参考**。没有直接 fork 的原因：引入 Docker + Node + 账号/权限体系才能运行，对当前“单机、双击即用、提示词文件可手改”的目标过重；而且它的分类模型和 Seedance 流程需要重写，所留下的可复用部分反而主要是交互概念。

### 2. ComfyAssets/ComfyUI_PromptManager

- 地址：https://github.com/ComfyAssets/ComfyUI_PromptManager
- 能力：提示词标签/搜索/收藏、图片画廊、批量打标、仪表盘。
- 结论：ComfyUI 插件形态，依赖 ComfyUI；适合借鉴画廊和标签管理，不适合作为独立素材库基座。

### 3. jsh135790/AIGC-Gallery

- 地址：https://github.com/jsh135790/AIGC-Gallery
- License：GPL-3.0
- 技术栈：Vue 3，本地浏览器、PNG 元数据。
- 能力：AI 图片画廊、艺术家提示词库、PNG 元数据解析。
- 缺项：不下服务端，不接生成接口，不做任务队列。
- 结论：GPL 与本地浏览器架构不适合作为本项目的派生基座。

### 4. EddieTYP/image-prompt-library

- 地址：https://github.com/EddieTYP/image-prompt-library
- License：AGPL-3.0
- 技术栈：React + FastAPI + SQLite。
- 能力：本地优先的图片提示词库、生成、保存、标签与集合。
- 缺项：AGPL 会显著影响后续分发选择；没有多维度分类和 Seedance。
- 结论：作为检索和图片管理思路参考；不直接复用代码。

### 5. chrysogonus/prompt-maker-studio

- 地址：https://github.com/chrysogonus/prompt-maker-studio
- License：Apache-2.0
- 技术栈：FastAPI + Next.js + MCP。
- 能力：模板化提示词、变量、版本、MCP server。
- 缺项：偏文本与工具集成，不管理图片/视频生成成果。
- 结论：不匹配当前目标。

## 最终方案

为了不把时间花在删除一个重型项目的大部分功能上，本项目采用**原创轻量实现**：

- 仅 Python 标准库 + Pillow；无 Node 构建，无数据库服务；
- 提示词是人工可读的 `.md`，图片/视频是编号文件 + JSON sidecar；
- 分类维度在 `taxonomy.json` 与 UI 中都可扩展；
- 检索在内存中构建 BM25 + 256 维字符哈希向量；
- Provider Key 只放在服务端，浏览器只看到配置状态；
- Seedream 与 Seedance 都由后端代理、落盘归档；
- 前端是原生 ES modules + CSS，不依赖框架。

借鉴了 AI-Lib 及 PromptManager 的以下产品思路：

- 图文长期绑定，而不是生成完就丢；
- 分类是检索的骨架，不是装饰；
- Provider Key 服务端保存，不对浏览器暴露；
- 生成结果必须本地落盘才算成功。

代码没有从上述项目复制。原项目各自保留版权与许可证；本项目的许可证见根目录 `LICENSE`。

## 官方接口资料

- Seedream 图片生成：https://docs.volcengine.com/docs/ark/image-generation-api?lang=zh
- Seedance 创建视频任务：https://docs.volcengine.com/docs/ark/create-video-generation-task-api?lang=zh
- Seedance 查询视频任务：https://docs.volcengine.com/docs/ark/get-video-generation-task-api?lang=zh
- 社区 curl 参考：https://github.com/lovensky1992-wk/seedance-video/blob/main/references/curl-api-reference.md
- 火山方舟控制台：https://console.volcengine.com/ark
