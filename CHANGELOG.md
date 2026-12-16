# Changelog

## v0.3.0 — 整改版（2026-12-15）

### 止血
- 清理工作树：删除 `patch_refvideo*.py`、运行日志与未引用过程截图；一次性
  `_patch_*.py` 从工作区根目录移入本地 `_work/legacy-patch-scripts-20261215/`。
- `.gitignore` 禁止 mp4/mov/wav/mp3 等媒体、`docs/_*.png`、`patch_*.py`、`_patch_*.py`
  再进入 Git；删除 19 个未被引用的 docs 图片。
- `reference_video` 的 provider 半成品从 `main` 收回，原型保留在
  `feature/reference-video` 分支；v0.3.0 不夹带未闭环功能。
- 版本号统一到 0.3.0。

### 工程底座
- CI：新增 Linux `linux-test`（compileall、623 条 unittest、node --check、前端模块图、
  API 文档漂移）；打包 workflow 的 windows/macos job 依赖同一套测试。
- 持久任务队列：`registry.sqlite` WAL + `jobs` 表 + 独立 Worker；覆盖库视频、
  分镜视频、短视频，启动时从磁盘恢复未完成任务。
- 任务队列端到端回归：`tests/test_jobs_e2e.py` 用 Fake Ark + 真实 `server.py`
  进程验证「worker 关闭 → 任务持久化 → 杀进程 → 重启 → 自动收片」；
  前端顶栏新增「任务」状态，只查询 `/api/jobs`。
- 拆分：路由迁到 `darkroom/routes/`（ manifest 204 条路径 / 246 个方法-路径对）；
  `pipeline.py` 595 KB → 54.5 KB + `darkroom/drama/` 六个阶段；
  `app.js` 768 KB → 0.3 KB 入口 + 12 个 ES modules；`shorts.js` 同样模块化。
- API 文档：`tools/check_api_docs.py` 从 AST 生成 manifest 和本文件索引；
  `GET /api` 也读取同一份 manifest。
- Provider：错误分类、带抖动指数退避、文本/生图主备路由、旧路径清理。

### 产品收敛
- 整集配音固定常规模式；`split` 只在单句「精修」按钮触发。
- README 明确“逐字可控配音与音色一致，不承诺口型同步”；新增 LIPSYNC 路线。
- 同场自动衔接开关（默认关）：同拍多镜自动串成长镜头链，换拍重起新链。
- MCP stdio Server（工具 11 个，资源 3 个 + 3 个资源模板）与测试。
- 便携版补 FFmpeg GPLv3 全文/来源说明；启动日志去特殊字符并做安全控制台编码。
- 重写 README 为 3 分钟最小 Demo；长版说明移至 `docs/README-FULL.md`。

### 已知未完成 / 未验证
- 60–90 秒演示视频：已录制并上传 Release（75 秒，真实已完成项目走查 + 真实成片片段；
  详细的“未实时重生成”边界见 `docs/DEMO.md`）。
- `awesome-*` 收录 PR：已提交三份，等待维护者审核（awesome-ai-drama #5、
  awesome-ai-short-drama #9、awesome-manyu #5）。
- 真实付费 API 冒烟：已用真实 Key 验证 DeepSeek 直连与主备路由（文本/生图）；
  据 2026-12-16 账户状态，Agent Plan 的图像/视频额度已耗尽，语言模型及其他模型
  仍有额度；后续真实生图/视频需恢复额度，或配置普通方舟 Key 走主备回退。
- 浏览器自动化：演示录制已用 Chrome headless + CDP 跑通；前端回归仍保留
  `node --check` + ESM 图链接/求值测试，UI 自动化未纳入默认 CI。

### 仓库历史
- 2026-12-16：用 `git filter-repo` 从所有 refs 移除 27 个已不再使用的历史媒体路径
  （各路径最大版本合计约 29 MB），保留当前文档/演示仍在引用的资产；随后强推
  `main` 与 `v0.1.0` / `v0.2.0` / `v0.3.0` 标签。旧克隆需重新 fetch/rebase。
