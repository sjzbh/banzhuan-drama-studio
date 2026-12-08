# 人物素材包（压缩存放，看图不解压）

> 解决的问题：手里有 5677 张三视图 PNG，22.8 GB，散在 `vault/prompts/` 里既占地方又开不快。
> 目标：**磁盘上收成一个包、体积降一个数量级，界面上照样一张张点开看。**

---

## 一、结论先说

**不要做「随时解压」的工具。** 解压到临时目录再让浏览器读，是最差的一条路：

| 做法 | 第一次看一张图 | 磁盘 | 清理 |
| --- | --- | --- | --- |
| 解压整包到临时目录 | 解 2.4 GB（几十秒） | 多一份 2.4 GB | 要清，还要防并发打架 |
| 每次看都解压一次 | 每张都要写盘再读 | 反复写 | 要清 |
| **后端从包里按偏移读这一张** | **毫秒级，直接回字节** | **0 额外占用** | **不用清** |

浏览器要的只是「一张图的字节流」。后端 `seek` 到这张图的 offset、读出来、塞进 HTTP 响应即可——
**没有任何解压步骤**，更不需要把包摊开。

---

## 二、为什么「打个 zip」没用

PNG 本身就是 deflate 压缩过的。实测（本机 24 张随机抽样）：

| 存法 | 全量体积 | 相对原图 |
| --- | --- | --- |
| PNG 原样 | 22.8 GB | — |
| 塞进 zip（deflate） | ≈22.3 GB | −2% |
| 无损 WebP | ≈16.6 GB | −27% |
| **WebP q90** | **≈2.4 GB** | **−90%** |
| WebP q88 | ≈1.8 GB | −92% |

所以「压缩」的实质是**换编码**，不是「打个包」。7z 的高压缩比只对文本有效，对已压缩的图片无效；
solid 块还会把「读一张」变成「解压一整块」，正好跟「随时看」相反。

---

## 三、包长什么样

每个一级目录一个包，放在 `vault/packs/`：

```
vault/packs/
  200-个古代乡村人物资料卡-提示词.zip
  7套国漫3D风格人物.zip
  ...
```

zip 内部（**ZIP_STORED，不二次压缩**，这样才能随机 seek）：

```
manifest.json          索引：分组 + 每张图的 offset/尺寸/宽高/crc/命名
full/<id>.webp         q90，原始像素尺寸（1672×941 / 3344×1882）
thumb/<id>.webp        720 宽，q80（网格页只拉这个，约 25–40 KB）
prompt/<id>.json       {"pos": "正向提示词", "neg": "负面提示词"}
```

`<id>` 形如 `g01-0001`（分组序号 + 角色序号）。分区里一张图对应一个角色，
所以「角色卡」= 三视图 + 这一个角色的正向/负面提示词。

因为它是**标准 zip**，哪天想手工翻，7-Zip / 资源管理器直接打开就行；不依赖本程序。

---

## 四、后端怎么读（零解压）

- `darkroom/packs.py`：`PackService` 持有每个包的 `ZipFile` 句柄，`manifest.json` 只在启动/包变更时读一次。
- 取图：`PackService.blob(pack_id, "full/g01-0001.webp")` → 按 entry 偏移读出字节。
  白名单校验 entry 名（只允许 manifest 里登记过的条目），不做路径拼接。
- 路由：
  - `GET /api/packs` — 包列表（标题 / 张数 / 体积 / 分组）
  - `GET /api/packs/{id}/items?group=&cat=&q=&offset=&limit=` — 分页 + 检索（编号、分类、提示词全文）
  - `GET /media/pack/{id}/full|thumb|prompt/{key}` — 直接回字节，带 `ETag`，命中返回 304
- 缓存：`Cache-Control: public, max-age=86400` + `ETag`（crc32+长度）。翻回去的那张图走浏览器磁盘缓存，0 请求。

---

## 五、前端

「资产库」新增分区 **人物素材**（`data-library-tab="packs"`）：

- 左侧/顶部：包选择（多包时）+ 分组筛选
- 网格：缩略图 + 名称 + 一行提示词摘要 + 尺寸
- 点开：右侧详情 = 整张三视图（原尺寸）+ 正向/负面提示词（各带「复制」）

卡片名称是从提示词里抽出来的短标签（`猎户男主` / `寒门书生` / `退伍农夫`），
摘要是该角色的定位句（`猎户男主，26岁左右，农家发家主线`）。

---

## 六、命令

```powershell
# 只扫描、报告配对情况（不写盘）
python tools/pack_tool.py plan --src "<一个一级目录>"

# 单包：转码 + 打包
python tools/pack_tool.py build --src "<一个一级目录>" --out vault\packs --workers 6

# 校验：整包每个条目 CRC/长度 + 抽样解码与 PSNR 比对
python tools/pack_tool.py verify --pack vault\packs\xxx.zip --src "<一个一级目录>" --sample 24

# 校验通过后删除原图（会把清空的叶子目录一起收掉，保留顶层目录与 txt）
python tools/pack_tool.py prune --pack vault\packs\xxx.zip --src "<一个一级目录>"

# 批量：逐目录 打包 → 校验 → 删原图，账本写 vault\packs\_build.jsonl
python tools/pack_all.py --root "<2800 大全>" --out vault\packs --workers 6 --prune
```

**安全阀**：`pack_all.py` 只有在校验满足全部条件时才删原图——
条目齐全、每个条目的 CRC 与字节数对得上、抽样 PSNR ≥ 33 dB、源文件都在。
任何一条不满足，这个目录的原图原样留着，并在账本里记 `ok: false`。

空目录会被收掉，`提示词/` 里的 txt 会保留（它们才是提示词的原始出处）。

---

## 七、实测数据（本机，Windows / Python 3.10）

| 项 | 数值 |
| --- | --- |
| 源 | 5677 张 PNG / 22.77 GB |
| 包 | 14 个 zip，合计约 2.8 GB |
| 压缩比 | 约 8× |
| 转码速度 | 6 线程约 10–11 张/秒（全量约 9 分钟） |
| 质量 | WebP q90 抽样 PSNR 40.4–42.0 dB（一般 40 dB 以上肉眼不可分） |
| 单张响应 | 缩略图 25–40 KB、大图 250–350 KB，均从包内直接读出 |

---

## 八、以后加新素材

1. 新目录丢进 `vault/prompts/` 或任意位置；
2. `python tools/pack_tool.py build --src "<新目录>" --out "G:\板砖漫剧工坊\vault\packs"`；
3. 界面上点「重新扫描」，新包就出来了（`/api/packs` 会按目录里的 zip 重新枚举）。

如果要重做某个包（换质量/换缩略图宽度），直接重跑 build 覆盖同名 zip 即可；
manifest 里的 `created` 与条目的 crc 会一起变，前端缓存按 ETag 自然失效。
