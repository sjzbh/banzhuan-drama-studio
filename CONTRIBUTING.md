# Contributing

## 先跑检查

```bash
python -m pip install -r requirements-dev.txt
python -m compileall -q darkroom server.py tests tools/check_api_docs.py
python -m unittest discover -s tests -p "test_*.py"
python tools/check_api_docs.py
node --experimental-vm-modules tools/check_frontend_modules.mjs
```

## 改哪里

- 新 HTTP 路由：`darkroom/routes/{core,shorts,publish,assets,drama,voice}.py`，不要往
  `http_api.py` 的 `_handle_api` 里加路由块。改完运行
  `python tools/check_api_docs.py --write` 更新 manifest 与 docs/API.md。
- 漫剧流水线阶段：`darkroom/drama/{ingest,director,storyboard,casting,render,qa}.py`。
- 前端：`web/assets/modules/`；`app.js` / `shorts.js` 只是入口。新面板放对应模块或
  新模块，并通过 import/export 连接。
- 持久任务：`darkroom/jobs.py`；不要再引入“页面轮询才算收片”的路径。
- Provider 重试/路由：`darkroom/errors.py` + `providers.py`；错误必须带可分类的
  `code` 与 `retryable`。

## 禁止

- 一次性字符串替换补丁脚本（`patch_*.py` / `_patch_*.py`）；
- 把 `.mp4`、大截图、模型或 API Key 提交进 Git；
- 写死某个人的盘符或作者本机绝对路径；
- 让测试调用真实付费 API；使用 Fake Ark / Fake DeepSeek。

## 提交前

- 更新 `darkroom/__init__.py`、`packaging/version_info.txt` 与 workflow 里的版本号；
- 文档与代码同提交；
- 变更用户可见行为时在 `docs/` 留下实测边界，不只写“已支持”。
