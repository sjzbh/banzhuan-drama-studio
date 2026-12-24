# Kunpeng Director（vendored 预构建插件）

板砖漫剧工坊的 3D 白模片场（Previs）使用 Kunpeng Director 的**预构建插件产物**，
由本地 Python 服务作为可选 sidecar 启动，不修改上游源码。

| 项 | 值 |
| --- | --- |
| 上游 | <https://github.com/pengfeiqiao/kunpeng-director> |
| 版本 | 0.2.0 |
| 来源 commit | `1c629c943f533271ba64a9c13437b23ab65ce6c9` |
| 许可证 | MIT（见 `LICENSE`，Copyright (c) 2026 Qiaopengfei） |
| 复制范围 | `plugins/kunpeng-director/dist/`（`mcp-server.js` 与 `web/`） |
| 本地修改 | 无；仅按原样复制预构建产物并补充依赖许可证清单 |

## 运行要求

- Node.js **20+**（开发机验证：v22.22.2；不需要 `npm install`）
- 仅 MP4 导出需要系统安装 `ffmpeg` / `ffprobe`；白模舞台编辑与浏览器内截帧不需要
- 只监听 `127.0.0.1`，数据目录由 `KUNPENG_DIRECTOR_HOME` 指向当前集的
  `vault/previs/<episodeId>/`，不访问任何远程服务

## 启动方式

```bash
KUNPENG_DIRECTOR_HOME=/path/to/vault/previs/ep-xxx \
  node vendor/kunpeng-director/dist/mcp-server.js --http 4318
```

启动后浏览器打开 `http://127.0.0.1:4318/` 即为 3D 舞台；HTTP 接口：

- `GET /api/health`
- `GET /api/project`（返回 `{project, runtime, catalog, health, agent_rules}`）
- `POST /api/command`（`{name, arguments}`）
- `POST /api/render/jobs` 等渲染任务接口（需要 ffmpeg）

板砖不会把该目录加入前端构建，也不从前端直接调用 MCP；Python 侧只负责写入
`project.json`、拉起/停止 sidecar 并把舞台 URL 暴露给「06 预演」卡。

## 第三方依赖

`dist/mcp-server.js` 与 `dist/web/assets/*` 内已由上游打包了若干 MIT/ISC/BSD
依赖（MCP SDK、zod、ajv、React、three.js、lucide-react 等）。逐项版本、许可证
与许可证全文见 `THIRD_PARTY_NOTICES.md` 和 `licenses/`。
