# Third-party notices — Kunpeng Director vendored build

本目录包含 Kunpeng Director 0.2.0（MIT，Copyright (c) 2026 Qiaopengfei）的预构建
插件产物。上游在构建时把以下依赖打进了 `dist/mcp-server.js` 或 `dist/web/`；
各依赖的许可证全文见 `licenses/` 下对应文件。

## 上游

| 组件 | 版本 | 许可证 | 许可证文件 |
| --- | --- | --- | --- |
| Kunpeng Director（core / mcp-server / web） | 0.2.0 | MIT | `LICENSE` |

## 服务端预构建包（`dist/mcp-server.js`）

| 组件 | 版本 | 许可证 | 许可证文件 |
| --- | --- | --- | --- |
| `@modelcontextprotocol/sdk` | 1.29.0 | MIT | `licenses/modelcontextprotocol-sdk-1.29.0.txt` |
| `zod` | 4.4.3 | MIT | `licenses/zod-4.4.3.txt` |
| `zod-to-json-schema` | 3.25.2 | ISC | `licenses/zod-to-json-schema-3.25.2.txt` |
| `ajv` | 8.20.0 | MIT | `licenses/ajv-8.20.0.txt` |
| `ajv-formats` | 3.0.1 | MIT | `licenses/ajv-formats-3.0.1.txt` |
| `fast-deep-equal` | 3.1.3 | MIT | `licenses/fast-deep-equal-3.1.3.txt` |
| `fast-uri` | 3.1.3 | BSD-3-Clause | `licenses/fast-uri-3.1.3.txt` |
| `json-schema-traverse` | 1.0.0 | MIT | `licenses/json-schema-traverse-1.0.0.txt` |
| `nanoid` | 3.x / 5.1.16 | MIT | `licenses/nanoid-5.1.16.txt` |

## 浏览器舞台预构建包（`dist/web/assets/`）

| 组件 | 版本 | 许可证 | 许可证文件 |
| --- | --- | --- | --- |
| `react` | 18.3.1 | MIT | `licenses/react-18.3.1.txt` |
| `react-dom` | 18.3.1 | MIT | `licenses/react-dom-18.3.1.txt` |
| `three` | 0.184.0 | MIT | `licenses/three-0.184.0.txt` |
| `lucide-react` | 0.468.0 | ISC | `licenses/lucide-react-0.468.0.txt` |

说明：以上清单覆盖预构建产物内通过 `node_modules` 路径/源码注释和
`package-lock.json` 可确认的第三方依赖；上游自身的 `@kunpeng-director/core`
与 `@kunpeng-director/web` 随主许可证 MIT 一并提供。
