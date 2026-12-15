# LoRA：登记、数据集、训练、挂载

> 2026-11-29 新增。之前 `docs/P1_BIBLE.md` 写的是「LoRA 数据集只负责导出，不训练」，
> 现在补上了后半截：数据集 → 训练包 → 可插拔训练器 → 登记 → 挂到人物卡。

---

## 一、它解决什么

参考图锁身份能到 80%，再往上要么接受漂移，要么把身份固化进权重。
这一层就是把「这个人」从**每次生成时的临时凭证**变成**模型先验**。

界面上的表达是**人物卡**：卡面仍然是那张角色图，背后换成了 LoRA。
点人物卡里的「挂载 LoRA」，选一个文件，卡就变成 LoRA 版；解绑就回到参考图。

> 出图链路没有改。当前图片仍是 Seedream 云端接口，它不接受自定义权重，
> 所以这一层是**身份登记与交付**，不是本地推理。真要在生成时吃 LoRA，
> 需要接本地 ComfyUI 后端（`G:\ComfyUI` 已在跑 SDXL，见 tie-in 一节）。

---

## 二、数据落在哪

```
vault/
  loras/
    loras.json              # 登记表（id / 文件 / 触发词 / 底模 / 角色）
    jobs.json               # 训练任务（最多留 40 条）
    logs/<job>.log          # 训练器输出
    <seq>-<name>.safetensors
  exports/lora/<characterId>/
    images/001.png + 001.txt     # kohya 认的图 + 打标
    metadata.jsonl               # 同上的机器可读版
    manifest.json                # 触发词、张数、repeats、来源图
    train.toml                   # sd-scripts 配置
    train.cmd / train.sh         # 双击就跑
    README.md
```

`vault/loras/` 里丢进去的 `.safetensors`，点「重新扫描」就会自动登记。
登记时只读 safetensors 头（8 字节长度 + JSON），不加载权重，所以几 GB 的文件也是秒级。

---

## 三、打标规则（和旧版导出不同）

旧的 `bible.export_lora` 把名字、外观、画风、人群全塞进每张图的 caption。
新实现**只写「这张图和别的图不一样的地方」**：

```
char0015，turnaround view，three-quarter view，侧脸，微笑
```

- ✅ 写：角度、表情、服装、「这是哪张」
- ❌ 不写：名字、脸型、身材、发型、颜色描述

原因：这些正是要固化进权重的东西。写进打标，模型会以为它们是**被文字喊出来**的，
换个描述就崩，训完还要靠提示词才能出脸。

可选 `withStyle` 会把画风也写进打标——只有确定这个 LoRA 只服务一种画风时才开。

### 数据集自检

`dataset()` 会返回 `warnings`，工作台会逐条弹出来：

| 情况 | 提示 |
|---|---|
| < 6 张 | 几乎一定过拟合，先补三视图和表情 |
| < 15 张 | 能试，但角度和表情越散越稳 |
| 打标全一样 | 模型分不出角度差异 |
| 全是普通参考图 | 没有三视图/表情，泛化会差 |

---

## 四、训练器是可插拔的外部命令

**本机没有 kohya / sd-scripts**，所以默认状态是「只备数据集」。
在工作台 →「训练器」里填一行命令，就能一键开训：

```
accelerate launch sdxl_train_network.py --config_file {config}
```

占位符：`{dataset}` `{output}` `{config}` `{name}`。
命令用 `cwd=<数据集目录>` 起子进程，输出写 `vault/loras/logs/<job>.log`。

三个设置项（存在 vault `settings.json`，**不暴露在设置页**，只走工作台弹窗）：

| 键 | 作用 |
|---|---|
| `lora_trainer` | 训练命令；留空 = 没装 |
| `lora_base_model` | 写进 `train.toml` 的底模；留空用本机 ComfyUI 的 SDXL |
| `lora_comfy_dir` | 训完想拷进 ComfyUI 的 loras 目录；留空自动探测 |

自动探测的安装位置：`G:\kohya_ss`、`D:\kohya_ss`、`G:\sd-scripts`、`~/kohya_ss`、
`~/sd-scripts`，找 `sdxl_train_network.py` / `train_network.py`。

---

## 五、接口

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/loras` | 列表 + 统计 + 数据目录 + ComfyUI loras 目录 |
| POST | `/api/loras/scan` | 扫描 `vault/loras/` 登记新文件 |
| POST | `/api/loras/import` | `{path, name?}` 复制进来并登记 |
| GET/PUT | `/api/loras/settings` | 训练器三项设置 |
| GET | `/api/loras/jobs` | 训练任务与日志尾巴 |
| GET/PUT/DELETE | `/api/loras/{id}` | 单条（DELETE 加 `?file=1` 连文件一起删） |
| POST/DELETE | `/api/characters/{id}/lora` | 挂 / 解绑（body `{loraId, strength}`） |
| POST | `/api/characters/{id}/lora/dataset` | 备数据集 |
| POST | `/api/characters/{id}/lora/train` | 起训练任务 |
| GET | `/api/workbench` | 工作台聚合：人物 / 场景 / 道具 / LoRA / 训练器 |

人物卡的 `GET` 与 `PUT` 响应里都带 `lora` 字段（绑定记录或 `null`）；
`/api/characters` 列表里的每一条也带，卡片渲染时靠它决定要不要显示 `LoRA` 角标。

---

## 六、人物卡上的表现

卡片外观**不变**：仍然是封面图 + 名字 + 标签。

- 列表：右上角多一个 `LoRA` 角标
- 详情：资产码下面多一段「LORA / 身份模型」
  - 未挂载 → 一个「挂载 LoRA」按钮
  - 已挂载 → 徽标 + 名字 + 触发词/底模/大小 + 强度滑杆（0.20–1.50）+ 换一个 / 解绑
  - 文件丢了 → 红字提示去工作台重新导入

强度存在人物卡的 `LoRA强度:` 一行，绑定 id 存在 `LoRA:` 一行：

```
LoRA: lora-0001
LoRA强度: 0.80
```

---

## 七、工作台

资产卡页右上角的「工作台」，三栏：

| 栏 | 内容 | 能做什么 |
|---|---|---|
| CAST / 人物 | 参考图数、数据集、LoRA 三个就绪度灯 | 备数据集、挂/换 LoRA |
| SCENE / 场景 | 空镜有没有、几张 | 出空镜 / 重出（花一次 Seedream） |
| PROP / 道具 | 有没有图 | — |
| LORA / 权重 | 登记表 | 导入、看归属 |

顶栏显示训练器状态和总量，`refresh` 重新拉。

---

## 八、和 ComfyUI 的衔接（下一步）

`G:\ComfyUI` 在 8188 跑着 SDXL，`comfyui-deep-dive/ark_local_shim.py` 已经能把
暗房的 `/images/generations` 请求转成 ComfyUI 任务。要让 LoRA 真的参与出图：

1. 在 shim 的 workflow 里插 `LoraLoader` 节点
2. shim 从请求里读 `lora` 字段（现在没有，要加）
3. 暗房 `ImageGenerationService` 把 `character.lora` 带进请求体

本次没做，是因为出图链路是现成能跑的，动它有回归风险（已和用户确认先只做绑定与记录）。

---

## 九、测试

```powershell
cd <workspace>\prompt-darkroom
python -c "from darkroom.lora import LoraService; ..."   # 见提交说明
```

端到端跑过一次：扫描假 safetensors → 登记（读出 `ss_base_model_version` /
`ss_tag_frequency` / `ss_network_dim`）→ 挂到 c0001 → 人物卡写入 →
`/api/characters` 带出 lora → 解绑。数据集生成、场景/道具工作台、导入去重、
删文件都验过。
