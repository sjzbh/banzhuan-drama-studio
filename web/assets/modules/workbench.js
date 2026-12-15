/* workbench module — split from the former app.js. Maintain this file directly. */
import { $, debounce, escapeAttr, escapeHtml, pad, setBusy } from "./utils.js";
import { api, state } from "./store.js";
import { closeModal, confirmDialog, openModal, toast } from "./ui.js";
import { refreshCastGridPreservingScroll, renderCastDetail, selectCharacter, setView } from "./library.js";
import { renderAssetDetail, renderFilm } from "./film.js";

export function loraStrength(value) {
  return Number(value || 0).toFixed(2);
}

export function castLoraBlock(card) {
  const lora = card.lora;
  const note = lora
    ? `${lora.missing ? "文件丢了" : escapeHtml(lora.baseModel || "未知底模")} · ${escapeHtml(lora.sizeLabel || "")}`
    : "未挂载 · 出图仍用参考图";
  const head = `<div class="char-section-head"><span class="mini-label">LORA / 身份模型</span><span class="char-identity-note">${note}</span></div>`;
  if (!lora) {
    return `<div class="char-section char-lora">
      ${head}
      <div class="char-lora-empty">
        <span class="char-lora-mark">▣</span>
        <p>把这张卡的身份换成权重文件。卡面还是一张角色图。</p>
        <button type="button" class="button button-ghost" data-cast-action="pick-lora">挂载 LoRA ↗</button>
      </div>
    </div>`;
  }
  return `<div class="char-section char-lora is-mounted">
    ${head}
    <div class="char-lora-main">
      <span class="char-lora-badge">LORA</span>
      <div class="char-lora-copy">
        <b>${escapeHtml(lora.name || lora.id)}</b>
        <small>${escapeHtml(lora.trigger || "无触发词")} · ${escapeHtml(lora.id)}</small>
      </div>
      <div class="char-lora-actions">
        <button type="button" class="text-link" data-cast-action="pick-lora">换一个 ↗</button>
        <button type="button" class="text-link" data-cast-action="unmount-lora">解绑</button>
      </div>
    </div>
    <label class="char-lora-strength">
      <span>强度</span>
      <input type="range" id="cast-lora-strength" min="0.2" max="1.5" step="0.05" value="${loraStrength(lora.strength)}" aria-label="LoRA 强度">
      <b id="cast-lora-strength-value">${loraStrength(lora.strength)}</b>
    </label>
    ${lora.missing ? `<p class="char-hint is-warn">这个文件不在数据目录里，去工作台重新导入。</p>` : ""}
  </div>`;
}

export async function loadLoras(force = false) {
  if (state.loras.loading) return state.loras;
  if (state.loras.loaded && !force) return state.loras;
  state.loras.loading = true;
  try {
    const data = await api("/api/loras");
    state.loras.items = data.items || [];
    state.loras.stats = data.stats || {};
    state.loras.dir = data.dir || "";
    state.loras.comfyDir = data.comfyDir || "";
    state.loras.loaded = true;
  } finally {
    state.loras.loading = false;
  }
  return state.loras;
}

export function syncLoraToCards(characterId, lora) {
  const item = state.cast.items.find((entry) => entry.id === characterId);
  if (item) item.lora = lora;
  if (state.cast.detail && state.cast.detail.id === characterId) state.cast.detail.lora = lora;
  const board = state.loras.workbench;
  const row = board?.cast?.find((entry) => entry.id === characterId);
  if (row) row.lora = lora;
}

export async function bindLora(characterId, loraId, strength) {
  const data = await api(`/api/characters/${encodeURIComponent(characterId)}/lora`, {
    method: "POST",
    body: { loraId, strength },
  });
  syncLoraToCards(characterId, data.lora);
  return data.lora;
}

export async function unmountLora() {
  const card = state.cast.detail;
  if (!card) return;
  const ok = await confirmDialog({
    kicker: "LORA",
    title: `把「${card.name}」换回参考图？`,
    message: "解绑只是不再用这个权重；文件仍然留在数据目录里。",
    confirmLabel: "解绑",
  });
  if (!ok) return;
  try {
    await api(`/api/characters/${encodeURIComponent(card.id)}/lora`, { method: "DELETE" });
    syncLoraToCards(card.id, null);
    renderCastDetail();
    refreshCastGridPreservingScroll();
    toast("已解绑，出图回到参考图。", "success", 3500);
  } catch (error) {
    toast(error.message, "error", 5000);
  }
}

export async function openLoraPicker() {
  const card = state.cast.detail;
  if (!card) return;
  try {
    await loadLoras(true);
  } catch (error) {
    toast(error.message, "error", 5000);
    return;
  }
  const current = card.lora?.id || "";
  const items = state.loras.items || [];
  const list = items.length
    ? items.map((item) => `<button type="button" class="lora-pick${item.id === current ? " is-selected" : ""}" data-lora-pick="${escapeAttr(item.id)}">
        <span class="lora-pick-mark">${item.exists === false ? "!" : "▣"}</span>
        <span class="lora-pick-copy"><b>${escapeHtml(item.name)}</b><small>${escapeHtml(item.trigger || "无触发词")} · ${escapeHtml(item.baseModel || "未知底模")} · ${escapeHtml(item.sizeLabel || "")}</small></span>
        <span class="lora-pick-tag">${item.id === current ? "当前" : item.characterId ? "已有主" : ""}</span>
      </button>`).join("")
    : `<div class="char-links-empty">还没有登记过 LoRA。把 .safetensors 路径贴到下面导入。</div>`;

  openModal({
    kicker: "LORA",
    title: `给「${card.name}」换身份来源`,
    lede: "选一个已登记的文件，或贴路径导入。卡面仍然显示这张角色图。",
    footer: `<span class="foot-note">${items.length} 个已登记</span><div class="modal-foot-actions"><button type="button" class="button button-ghost" data-modal-close="1">关闭</button></div>`,
    onMount: (layer) => {
      layer.addEventListener("click", (event) => {
        const pick = event.target.closest("[data-lora-pick]");
        if (!pick) return;
        bindLora(card.id, pick.dataset.loraPick)
          .then((lora) => {
            closeModal();
            renderCastDetail();
            refreshCastGridPreservingScroll();
            toast(`身份已换成 ${lora?.name || ""}`, "success", 3500);
          })
          .catch((error) => toast(error.message, "error", 6000));
      });
      $("#lora-import-run", layer)?.addEventListener("click", async () => {
        const path = ($("#lora-import-path", layer)?.value || "").trim();
        if (!path) {
          toast("先把 .safetensors 的完整路径贴进来。", "info");
          return;
        }
        try {
          const data = await api("/api/loras/import", { method: "POST", body: { path, characterId: card.id } });
          const lora = await bindLora(card.id, data.lora.id);
          closeModal();
          renderCastDetail();
          refreshCastGridPreservingScroll();
          toast(`已导入并挂上 ${lora?.name || data.lora.name}`, "success", 4500);
        } catch (error) {
          toast(error.message, "error", 6000);
        }
      });
      $("#lora-rescan", layer)?.addEventListener("click", async () => {
        try {
          const data = await api("/api/loras/scan", { method: "POST" });
          toast(`扫描完成，新增 ${data.added} 个。`, "success", 3500);
          closeModal();
          openLoraPicker();
        } catch (error) {
          toast(error.message, "error", 5000);
        }
      });
    },
    body: `<div class="lora-picker">
      <div class="lora-pick-list">${list}</div>
      <div class="lora-import">
        <label class="char-field"><span>导入路径</span><input id="lora-import-path" placeholder="D:\\models\\lora\\xingxia_v1.safetensors" autocomplete="off"></label>
        <div class="lora-import-row">
          <button type="button" class="button button-accent" id="lora-import-run">导入并挂上</button>
          <button type="button" class="button button-ghost" id="lora-rescan">重新扫描数据目录</button>
        </div>
        <p class="char-hint">数据目录：<code>${escapeHtml(state.loras.dir || "")}</code></p>
      </div>
    </div>`,
  });
}

export function ensureWorkbench(force = false) {
  if (state.loras.loading) return;
  if (!force && state.loras.workbench) return;
  if (!force && state.loras.workbenchError) return;
  state.loras.loading = true;
  state.loras.workbenchError = "";
  api("/api/workbench")
    .then((data) => {
      state.loras.workbench = data;
      state.loras.trainer = data.trainer?.trainer || null;
      state.loras.settings = data.trainer?.settings || {};
      state.loras.comfyDir = data.trainer?.comfyDir || "";
    })
    .catch((error) => {
      state.loras.workbenchError = error.message || "工作台加载失败";
      toast(state.loras.workbenchError, "error", 5000);
    })
    .finally(() => {
      state.loras.loading = false;
      if (state.assets.mode === "work") renderAssetDetail();
    });
}

export function wbChip(on, text) {
  return `<span class="wb-chip${on ? " is-on" : ""}">${escapeHtml(text)}</span>`;
}

export function renderWorkbenchCast(board) {
  const cast = board.cast || [];
  if (!cast.length) {
    return `<div class="wb-empty">还没有人物卡。先去「人物卡」建一张。</div>`;
  }
  return cast.map((item) => {
    const cover = item.coverImage?.thumbUrl;
    const initial = Array.from(item.name || "?").slice(0, 1).join("");
    const lora = item.lora;
    const ds = item.dataset || {};
    return `<div class="wb-char" data-wb-char="${escapeAttr(item.id)}">
      <div class="wb-char-cover">${cover ? `<img src="${escapeAttr(cover)}" alt="${escapeAttr(item.name)}" loading="lazy">` : `<span>${escapeHtml(initial)}</span>`}</div>
      <div class="wb-char-body">
        <b>${escapeHtml(item.name)}</b>
        <small>CH.${pad(item.seq, 3)} · ${escapeHtml(item.people?.[0] || "未分类")}</small>
        <div class="wb-chips">
          ${wbChip(item.imageCount > 0, `参考图 ${item.imageCount}`)}
          ${wbChip(ds.exists, ds.exists ? `数据集 ${ds.count}` : "数据集 —")}
          ${wbChip(Boolean(lora), lora ? "LoRA" : "无 LoRA")}
        </div>
        <div class="wb-actions">
          <button type="button" data-wb="dataset" data-id="${escapeAttr(item.id)}">备数据集</button>
          <button type="button" data-wb="lora" data-id="${escapeAttr(item.id)}">${lora ? "换 LoRA" : "挂 LoRA"}</button>
        </div>
      </div>
    </div>`;
  }).join("");
}

export function renderWorkbenchAssets(items, label, emptyText, action) {
  if (!items.length) return `<div class="wb-empty">${escapeHtml(emptyText)}</div>`;
  return items.map((item) => `<div class="wb-asset" data-wb-asset="${escapeAttr(item.id)}">
    <div class="wb-asset-thumb">${item.thumbUrl ? `<img src="${escapeAttr(item.thumbUrl)}" alt="${escapeAttr(item.name)}" loading="lazy">` : `<span>${escapeHtml(label)}</span>`}</div>
    <div class="wb-asset-copy">
      <b>${escapeHtml(item.name || item.id)}</b>
      <small>${escapeHtml(item.id)}${item.imageCount ? ` · ${item.imageCount} 张` : ""}</small>
    </div>
    ${action ? `<button type="button" class="wb-mini" data-wb="${escapeAttr(action.id)}" data-id="${escapeAttr(item.id)}">${escapeHtml(action.label(item))}</button>` : ""}
  </div>`).join("");
}

export function renderAssetWorkbench() {
  const board = state.loras.workbench;
  if (!board) {
    if (state.loras.workbenchError) {
      return `<div class="asset-workbench"><div class="wb-empty">${escapeHtml(state.loras.workbenchError)} <button type="button" class="wb-mini" data-wb="refresh">重试</button></div></div>`;
    }
    ensureWorkbench();
    return `<div class="asset-workbench"><div class="loading-panel"><span class="spinner"></span><p>正在铺工作台…</p></div></div>`;
  }
  const stats = board.stats || {};
  const trainer = board.trainer?.trainer || {};
  const loras = board.loras || [];
  return `<div class="asset-workbench">
    <div class="wb-bar">
      <div class="wb-bar-stats">
        <span><b>${stats.castWithLora || 0}</b>/${stats.cast || 0} 角色有 LoRA</span>
        <span><b>${stats.castWithDataset || 0}</b> 有数据集</span>
        <span><b>${stats.scenesWithImage || 0}</b>/${stats.scenes || 0} 场景有图</span>
        <span><b>${stats.propsWithImage || 0}</b>/${stats.props || 0} 道具有图</span>
      </div>
      <div class="wb-bar-actions">
        <span class="wb-trainer${trainer.available ? " is-on" : ""}">${escapeHtml(trainer.available ? trainer.label : "无训练器")}</span>
        <button type="button" class="button button-ghost" data-wb="lora-import">导入 LoRA</button>
        <button type="button" class="button button-ghost" data-wb="lora-settings">训练器</button>
        <button type="button" class="button button-ghost" data-wb="refresh">刷新</button>
      </div>
    </div>

    <section class="wb-col">
      <header class="wb-col-head"><span class="mini-label">CAST / 人物</span><span class="wb-col-count">${board.cast?.length || 0}</span></header>
      <div class="wb-list">${renderWorkbenchCast(board)}</div>
    </section>

    <section class="wb-col">
      <header class="wb-col-head"><span class="mini-label">SCENE / 场景</span><span class="wb-col-count">${board.scenes?.length || 0}</span></header>
      <div class="wb-list">${renderWorkbenchAssets(board.scenes || [], "场景", "还没有场景卡。分镜里建地点时会自动生成。", {
        id: "scene-image",
        label: (item) => (item.imageCount ? "重出空镜 ↻" : "出空镜 ↗"),
      })}</div>
    </section>

    <section class="wb-col">
      <header class="wb-col-head"><span class="mini-label">PROP / 道具</span><span class="wb-col-count">${board.props?.length || 0}</span></header>
      <div class="wb-list">${renderWorkbenchAssets(board.props || [], "道具", "还没有道具卡。")}</div>
      <header class="wb-col-head wb-col-head-sub"><span class="mini-label">LORA / 权重</span><span class="wb-col-count">${loras.length}</span></header>
      <div class="wb-list">
        ${loras.length ? loras.map((item) => `<div class="wb-asset" data-lora-id="${escapeAttr(item.id)}">
          <div class="wb-asset-thumb is-lora">▣</div>
          <div class="wb-asset-copy"><b>${escapeHtml(item.name)}</b><small>${escapeHtml(item.trigger || "无触发词")} · ${escapeHtml(item.baseModel || "?")} · ${escapeHtml(item.sizeLabel || "")}</small></div>
          <span class="wb-asset-count">${item.characterId ? "已挂" : ""}</span>
        </div>`).join("") : `<div class="wb-empty">还没有 LoRA 文件。</div>`}
      </div>
    </section>

    ${(board.jobs || []).length ? `<div class="wb-jobs">${board.jobs.map((job) => `<div class="wb-job is-${escapeAttr(job.status || "")}"><b>${escapeHtml(job.characterName || job.id)}</b><span>${escapeHtml(job.status || "")}</span><small>${escapeHtml(job.started || "")}</small></div>`).join("")}</div>` : ""}
  </div>`;
}

export async function openDatasetPicker(characterId) {
  let card;
  try {
    const data = await api(`/api/characters/${encodeURIComponent(characterId)}`);
    card = data.character;
  } catch (error) {
    toast(error.message, "error", 5000);
    return;
  }
  const images = card.images || [];
  if (!images.length) {
    toast("这张卡还没有参考图，先出几张定妆图。", "info", 5000);
    return;
  }
  const selected = new Set(images.map((image) => image.id));
  const defaultTrigger = `char${String(card.seq || 0).padStart(4, "0")}`;

  openModal({
    kicker: "DATASET",
    title: `挑「${card.name}」的训练图`,
    lede: "只选同一个人、角度或表情有变化的。重复度高的删掉，宁少勿滥。",
    wide: true,
    footer: `<span class="foot-note" id="ds-count"></span><div class="modal-foot-actions"><button type="button" class="button button-ghost" data-modal-close="1">取消</button><button type="button" class="button button-accent" id="ds-build">开始备数据集</button></div>`,
    onMount: (layer) => {
      const countEl = $("#ds-count", layer);
      const syncCount = () => {
        const n = selected.size;
        if (countEl) {
          countEl.textContent = `已选 ${n} / ${images.length}${n < 6 ? " · 少于 6 张不推荐" : n < 15 ? " · 建议 15 张以上" : " · 够训"}`;
          countEl.style.color = n < 6 ? "var(--danger)" : n < 15 ? "var(--gold)" : "var(--jade)";
        }
        for (const cell of layer.querySelectorAll("[data-ds-pick]")) {
          cell.classList.toggle("is-on", selected.has(cell.dataset.dsPick));
        }
      };
      layer.addEventListener("click", (event) => {
        const cell = event.target.closest("[data-ds-pick]");
        if (cell) {
          const id = cell.dataset.dsPick;
          if (selected.has(id)) selected.delete(id);
          else selected.add(id);
          syncCount();
          return;
        }
        if (event.target.closest("[data-ds-all]")) {
          for (const image of images) selected.add(image.id);
          syncCount();
        }
        if (event.target.closest("[data-ds-none]")) {
          selected.clear();
          syncCount();
        }
      });
      syncCount();
      $("#ds-build", layer)?.addEventListener("click", async (event) => {
        if (!selected.size) {
          toast("至少选一张。", "info");
          return;
        }
        const button = event.currentTarget;
        const trigger = ($("#ds-trigger", layer)?.value || "").trim();
        setBusy(button, true, "正在备…");
        try {
          const data = await api(`/api/characters/${encodeURIComponent(characterId)}/lora/dataset`, {
            method: "POST",
            body: { imageIds: [...selected], trigger },
          });
          closeModal();
          toast(`数据集好了：${data.dataset.count} 张 · 触发词 ${data.dataset.trigger}`, "success", 5000);
          (data.dataset.warnings || []).forEach((text) => toast(text, "info", 8000));
          ensureWorkbench(true);
        } catch (error) {
          toast(error.message, "error", 6000);
          setBusy(button, false);
        }
      });
    },
    body: `<div class="ds-picker">
      <div class="ds-pick-bar">
        <button type="button" class="wb-mini" data-ds-all="1">全选</button>
        <button type="button" class="wb-mini" data-ds-none="1">全不选</button>
        <label class="ds-trigger"><span>触发词</span><input id="ds-trigger" value="${escapeAttr(defaultTrigger)}" maxlength="40" autocomplete="off"></label>
      </div>
      <div class="ds-pick-grid">
        ${images.map((image) => `<button type="button" class="ds-pick is-on" data-ds-pick="${escapeAttr(image.id)}" title="${escapeAttr(image.title || image.id)}">
          <img src="${escapeAttr(image.thumbUrl)}" alt="${escapeAttr(image.title || "")}" loading="lazy">
          <span class="ds-pick-code">${escapeHtml(image.id)}</span>
        </button>`).join("")}
      </div>
    </div>`,
  });
}

export async function runWorkbenchAction(action, id, button) {
  if (action === "refresh") {
    state.loras.workbench = null;
    ensureWorkbench(true);
    return;
  }
  if (action === "lora-import") {
    openLoraImportModal();
    return;
  }
  if (action === "lora-settings") {
    openLoraSettingsModal();
    return;
  }
  if (action === "dataset") {
    if (!id) return;
    openDatasetPicker(id);
    return;
  }
  if (action === "train") {
    if (!id) return;
    setBusy(button, true, "正在开训…");
    try {
      const data = await api(`/api/characters/${encodeURIComponent(id)}/lora/train`, { method: "POST", body: {} });
      toast(`已起训练任务 ${data.job.id}`, "success", 5000);
    } catch (error) {
      toast(error.message, "error", 7000);
    } finally {
      setBusy(button, false);
      ensureWorkbench(true);
    }
    return;
  }
  if (action === "scene-image") {
    if (!id) return;
    const ok = await confirmDialog({
      kicker: "SCENE",
      title: "出这张场景空镜？",
      message: "会调用一次 Seedream，按这张场景卡的描述出一张不带人物的空镜。",
      confirmLabel: "出图",
    });
    if (!ok) return;
    setBusy(button, true, "出图中…");
    try {
      const data = await api(`/api/assets/${encodeURIComponent(id)}/generate`, { method: "POST", body: {} });
      toast(`场景图已入库（${(data.images || []).length} 张）。`, "success", 5000);
    } catch (error) {
      toast(error.message, "error", 7000);
    } finally {
      setBusy(button, false);
      ensureWorkbench(true);
    }
    return;
  }
  if (action === "lora") {
    const row = (state.loras.workbench?.cast || []).find((item) => item.id === id);
    if (!row) return;
    await setView("cast").then(() => selectCharacter(id, { force: true }));
    openLoraPicker();
  }
}

export function openLoraImportModal() {
  openModal({
    kicker: "LORA",
    title: "导入一个 LoRA",
    lede: "贴 .safetensors 的完整路径。文件会复制进数据目录，原文件不动。",
    footer: `<span class="foot-note">数据目录：<code>${escapeHtml(state.loras.dir || "")}</code></span><div class="modal-foot-actions"><button type="button" class="button button-ghost" data-modal-close="1">取消</button><button type="button" class="button button-accent" id="wb-import-run">导入</button></div>`,
    onMount: (layer) => {
      $("#wb-import-run", layer)?.addEventListener("click", async () => {
        const path = ($("#wb-import-path", layer)?.value || "").trim();
        if (!path) {
          toast("先贴路径。", "info");
          return;
        }
        try {
          const data = await api("/api/loras/import", { method: "POST", body: { path } });
          closeModal();
          toast(`已登记 ${data.lora.name}`, "success", 4000);
          state.loras.workbench = null;
          ensureWorkbench(true);
        } catch (error) {
          toast(error.message, "error", 6000);
        }
      });
    },
    body: `<label class="char-field"><span>文件路径</span><input id="wb-import-path" placeholder="D:\\models\\lora\\xingxia_v1.safetensors" autocomplete="off"></label>`,
  });
}

export function openLoraSettingsModal() {
  const settings = state.loras.settings || {};
  const trainer = state.loras.trainer || {};
  openModal({
    kicker: "LORA",
    title: "训练器",
    lede: "填一条本机命令，工作台就能一键开训。留空则只备数据集。",
    footer: `<span class="foot-note">${escapeHtml(trainer.available ? `当前：${trainer.label}` : "当前：没装训练器")}</span><div class="modal-foot-actions"><button type="button" class="button button-ghost" data-modal-close="1">取消</button><button type="button" class="button button-accent" id="wb-settings-save">保存</button></div>`,
    onMount: (layer) => {
      $("#wb-settings-save", layer)?.addEventListener("click", async () => {
        try {
          const data = await api("/api/loras/settings", {
            method: "PUT",
            body: {
              lora_trainer: ($("#wb-trainer")?.value || "").trim(),
              lora_base_model: ($("#wb-base")?.value || "").trim(),
              lora_comfy_dir: ($("#wb-comfy")?.value || "").trim(),
            },
          });
          state.loras.trainer = data.trainer;
          state.loras.settings = data.settings || {};
          state.loras.comfyDir = data.comfyDir || "";
          closeModal();
          toast(data.trainer.available ? `训练器：${data.trainer.label}` : "已保存，当前没有训练器。", "success", 4500);
          state.loras.workbench = null;
          ensureWorkbench(true);
        } catch (error) {
          toast(error.message, "error", 6000);
        }
      });
    },
    body: `<div class="wb-settings">
      <label class="char-field"><span>训练命令（{dataset} {output} {config} 会被替换）</span><input id="wb-trainer" value="${escapeAttr(settings.lora_trainer || "")}" placeholder="accelerate launch sdxl_train_network.py --config_file {config}" autocomplete="off"></label>
      <label class="char-field"><span>底模路径（写进 train.toml）</span><input id="wb-base" value="${escapeAttr(settings.lora_base_model || "")}" placeholder="留空则用本机 ComfyUI 的 SDXL" autocomplete="off"></label>
      <label class="char-field"><span>ComfyUI 的 loras 目录</span><input id="wb-comfy" value="${escapeAttr(settings.lora_comfy_dir || state.loras.comfyDir || "")}" placeholder="留空自动探测" autocomplete="off"></label>
    </div>`,
  });
}

export async function openFilmCastPicker() {
  const episode = state.film.episode;
  if (!episode) return;
  let data;
  try {
    data = await api("/api/characters?limit=300");
  } catch (error) {
    toast(error.message, "error", 5000);
    return;
  }
  const all = data.items || [];
  const inCast = new Set(
    (episode.cast || [])
      .map((member) => (typeof member === "string" ? member : member.name))
      .map((name) => String(name || "").trim())
  );

  const render = (keyword, people) => {
    const needle = keyword.trim().toLowerCase();
    const rows = all.filter((item) => {
      if (people && !(item.people || []).includes(people)) return false;
      if (!needle) return true;
      return [item.name, (item.tags || []).join(" "), (item.people || []).join(" "), item.oneLiner, item.face, item.hair]
        .join(" ")
        .toLowerCase()
        .includes(needle);
    });
    if (!rows.length) return `<div class="char-links-empty">没有匹配的角色。</div>`;
    return rows
      .map((item) => {
        const cover = item.coverImage?.thumbUrl;
        const added = inCast.has(item.name);
        return `<button type="button" class="cast-picker-card${added ? " is-added" : ""}" data-cast-pick="${escapeAttr(item.id)}"${added ? " disabled" : ""}>
          ${cover ? `<img src="${escapeAttr(cover)}" alt="${escapeAttr(item.name)}" loading="lazy">` : `<span class="cast-picker-initial">${escapeHtml(Array.from(item.name || "?").slice(0, 1).join(""))}</span>`}
          <span class="cast-picker-name">${escapeHtml(item.name)}</span>
          <span class="cast-picker-meta">${escapeHtml((item.people || []).join(" · ") || "未分类")}${item.lora ? " · LoRA" : ""}</span>
          <span class="cast-picker-tag">${added ? "已在表里" : "＋ 加入"}</span>
        </button>`;
      })
      .join("");
  };

  const peopleValues = [...new Set(all.flatMap((item) => item.people || []))];
  openModal({
    kicker: "CAST",
    title: "按特征选人",
    lede: "按人群和关键词挑人物卡，直接进本集角色表。",
    wide: true,
    footer: `<span class="foot-note">共 ${all.length} 张人物卡</span><div class="modal-foot-actions"><button type="button" class="button button-ghost" data-modal-close="1">关闭</button></div>`,
    onMount: (layer) => {
      const grid = $("#cast-picker-grid", layer);
      const input = $("#cast-picker-search", layer);
      let people = "";
      const paint = () => {
        grid.innerHTML = render(input?.value || "", people);
        for (const chip of layer.querySelectorAll("[data-cast-people]")) {
          chip.classList.toggle("is-active", (chip.dataset.castPeople || "") === people);
        }
      };
      input?.addEventListener("input", debounce(paint, 160));
      layer.addEventListener("click", async (event) => {
        const chip = event.target.closest("[data-cast-people]");
        if (chip) {
          people = chip.dataset.castPeople || "";
          paint();
          return;
        }
        const pick = event.target.closest("[data-cast-pick]");
        if (!pick || pick.disabled) return;
        pick.disabled = true;
        try {
          await addCharacterToFilmCast(pick.dataset.castPick);
          inCast.add(pick.querySelector(".cast-picker-name")?.textContent || "");
          toast("已加入角色表。", "success", 3000);
          paint();
        } catch (error) {
          pick.disabled = false;
          toast(error.message, "error", 6000);
        }
      });
    },
    body: `<div class="cast-picker">
      <div class="cast-picker-toolbar">
        <input id="cast-picker-search" placeholder="搜名字、标签、外貌…" autocomplete="off">
      </div>
      <div class="cast-picker-people">
        <button type="button" class="cast-person-chip is-active" data-cast-people="">全部</button>
        ${peopleValues.map((value) => `<button type="button" class="cast-person-chip" data-cast-people="${escapeAttr(value)}">${escapeHtml(value)}</button>`).join("")}
      </div>
      <div class="cast-picker-grid" id="cast-picker-grid">${render("", "")}</div>
    </div>`,
  });
}

export async function addCharacterToFilmCast(characterId) {
  const episode = state.film.episode;
  if (!episode) throw new Error("还没有打开剧集");
  const data = await api(`/api/characters/${encodeURIComponent(characterId)}`);
  const card = data.character;
  const body = {
    name: card.name,
    people: card.people || [],
    face: card.face || "",
    hair: card.hair || "",
    body: card.body || "",
    outfit: card.outfit || "",
    background: card.background || "",
  };
  const saved = await api(`/api/episodes/${encodeURIComponent(episode.id)}/cast`, { method: "POST", body });
  state.film.episode = saved.episode;
  renderFilm();
  return saved;
}

export async function loadPoses(force = false) {
  if (state.poses.loading) return;
  if (state.poses.loaded && !force) return;
  state.poses.loading = true;
  try {
    const params = new URLSearchParams();
    if (state.poses.q.trim()) params.set("q", state.poses.q.trim());
    const data = await api(`/api/poses?${params.toString()}`);
    state.poses.items = data.items || [];
    state.poses.total = data.total || 0;
    state.poses.stats = data.stats || null;
    state.poses.comfy = data.comfy || null;
    state.poses.loaded = true;
  } catch (error) {
    toast(error.message, "error", 5000);
  } finally {
    state.poses.loading = false;
  }
  renderPoses();
}

export function renderPoses() {
  const grid = $("#pose-grid");
  const count = $("#pose-count");
  const comfy = $("#pose-comfy");
  if (!grid) return;
  if (count) count.textContent = `${state.poses.total} 个`;
  if (comfy) {
    const info = state.poses.comfy || {};
    comfy.textContent = info.available ? `ComfyUI 在线 · ${info.vramFreeGb}G 空闲` : "ComfyUI 离线";
    comfy.classList.toggle("is-on", Boolean(info.available));
  }
  if (!state.poses.items.length) {
    grid.innerHTML = `<div class="film-empty"><span class="empty-glyph">⌘</span><h3>还没有姿势</h3><p>跑一次采集脚本，或者手动存一个。</p></div>`;
    return;
  }
  grid.innerHTML = state.poses.items.map((item) => {
    const source = item.source || {};
    const from = source.bvid ? source.bvid : (source.platform || "手动");
    return `<button type="button" class="pose-card" data-pose-id="${escapeAttr(item.id)}" title="${escapeAttr(item.id)} · 来自 ${escapeAttr(from)}">
      <img src="${escapeAttr(item.thumbUrl)}" alt="${escapeAttr(item.id)}" loading="lazy">
      <span class="pose-id">${escapeHtml(item.id)}</span>
      <span class="pose-src">${escapeHtml(from)}</span>
    </button>`;
  }).join("");
}

export async function openScenePosePicker(sceneId) {
  const episode = state.film.episode;
  if (!episode) return;
  if (!state.poses.loaded) await loadPoses();
  const items = state.poses.items || [];
  let chosen = (episode.scenes || []).find((scene) => scene.id === sceneId)?.poseId || "";
  openModal({
    kicker: "POSE",
    title: "给这一镜挂姿势",
    lede: "选了之后，出首帧会按这个骨架走 ControlNet。",
    wide: true,
    footer: '<span class="foot-note" id="scene-pose-note"></span><div class="modal-foot-actions"><button type="button" class="button button-ghost" data-modal-close="1">取消</button><button type="button" class="button button-ghost" id="scene-pose-set">只挂上</button><button type="button" class="button button-accent" id="scene-pose-gen">挂上并出首帧</button></div>',
    onMount: (layer) => {
      const grid = $("#scene-pose-grid", layer);
      const note = $("#scene-pose-note", layer);
      const paint = () => {
        grid.innerHTML = items.length
          ? items.map((item) => '<button type="button" class="pose-card' + (item.id === chosen ? " is-chosen" : "") + '" data-scene-pose-pick="' + escapeAttr(item.id) + '"><img src="' + escapeAttr(item.thumbUrl) + '" alt="' + escapeAttr(item.id) + '" loading="lazy"><span class="pose-id">' + escapeHtml(item.id) + '</span></button>').join("")
          : '<div class="char-links-empty">姿势库是空的。</div>';
        if (note) note.textContent = chosen ? "已选 " + chosen : "还没选";
      };
      grid.addEventListener("click", (event) => {
        const card = event.target.closest("[data-scene-pose-pick]");
        if (!card) return;
        chosen = card.dataset.scenePosePick;
        paint();
      });
      paint();
      const submit = async (generate, button) => {
        if (!chosen) { toast("先选一个姿势。", "info"); return; }
        setBusy(button, true, generate ? "挂上并出图中…" : "挂上…");
        try {
          const data = await api("/api/episodes/" + encodeURIComponent(episode.id) + "/scenes/" + encodeURIComponent(sceneId) + "/pose", { method: "POST", body: { poseId: chosen, generate } });
          if (data.episode) state.film.episode = data.episode;
          closeModal();
          renderFilm();
          toast(generate ? "已挂 " + chosen + " 并出首帧" : "已挂 " + chosen, "success", 4000);
        } catch (error) {
          toast(error.message, "error", 8000);
          setBusy(button, false);
        }
      };
      $("#scene-pose-set", layer)?.addEventListener("click", (event) => submit(false, event.currentTarget));
      $("#scene-pose-gen", layer)?.addEventListener("click", (event) => submit(true, event.currentTarget));
    },
    body: '<div class="scene-pose-modal"><div class="pose-grid" id="scene-pose-grid"></div></div>',
  });
}

export function openPoseGenerate(poseId) {
  const item = state.poses.items.find((entry) => entry.id === poseId);
  if (!item) return;
  openModal({
    kicker: "POSE",
    title: `用 ${poseId} 出图`,
    lede: "骨架锁定姿态，提示词决定内容。走本地 ComfyUI，不花云端额度。",
    wide: true,
    footer: `<span class="foot-note" id="pose-status"></span><div class="modal-foot-actions"><button type="button" class="button button-ghost" data-modal-close="1">关闭</button><button type="button" class="button button-ghost" id="pose-run2">两段式（本地→云端）</button><button type="button" class="button button-accent" id="pose-run">本地出图</button></div>`,
    onMount: (layer) => {
      const runPose = async (endpoint, button, hint) => {
        const status = $("#pose-status", layer);
        setBusy(button, true, "出图中…");
        if (status) status.textContent = hint;
        try {
          const data = await api(endpoint, {
            method: "POST",
            body: {
              poseId,
              prompt: ($("#pose-prompt", layer)?.value || "").trim(),
              negative: ($("#pose-negative", layer)?.value || "").trim(),
              seed: Number($("#pose-seed", layer)?.value) || 0,
              steps: Number($("#pose-steps", layer)?.value) || 28,
              strength: Number($("#pose-strength", layer)?.value) || 1,
              ckpt: $("#pose-ckpt", layer)?.value || "",
              localCount: Number($("#pose-local-count", layer)?.value) || 1,
            },
          });
          const holder = $("#pose-result", layer);
          if (endpoint.includes("2stage")) {
            const local = (data.local?.images || [])[0];
            const cloud = (data.cloud?.images || [])[0];
            if (holder) {
              holder.innerHTML = `<div class="pose-pair">
                ${local ? `<figure><img src="${escapeAttr(local.thumbUrl || local.imageUrl)}" alt="本地"><figcaption>本地 ${escapeHtml(local.id)} · ${(data.local.score?.score ?? 0).toFixed(2)}</figcaption></figure>` : ""}
                ${cloud ? `<figure><img src="${escapeAttr(cloud.thumbUrl || cloud.imageUrl)}" alt="云端"><figcaption>云端 ${escapeHtml(cloud.id)} · ${(data.cloud.score?.score ?? 0).toFixed(2)}</figcaption></figure>` : ""}
              </div>`;
            }
            if (status) status.textContent = `完成：本地 ${local?.id || "-"} → 云端 ${cloud?.id || "-"}`;
            toast("两段式完成，两张都已入库", "success", 4500);
          } else {
            const image = (data.images || [])[0];
            if (holder && image) {
              holder.innerHTML = `<img src="${escapeAttr(image.thumbUrl || image.imageUrl)}" alt="出图"><span>${escapeHtml(image.id)} 已入库</span>`;
            }
            if (status) status.textContent = `完成，${image ? image.id : "已入库"}`;
            toast(`出图完成${image ? "：" + image.id : ""}`, "success", 4000);
          }
        } catch (error) {
          if (status) status.textContent = error.message;
          toast(error.message, "error", 8000);
        } finally {
          setBusy(button, false);
        }
      };
      api("/api/poses/models")
        .then((data) => {
          const select = $("#pose-ckpt", layer);
          if (!select) return;
          const models = data.models || [];
          select.innerHTML = models.length
            ? models
                .map(
                  (entry) =>
                    `<option value="${escapeAttr(entry.name)}"${entry.current ? " selected" : ""}>${escapeHtml(entry.name)}${entry.compatible ? "" : "（非SDXL，不可用）"}</option>`
                )
                .join("")
            : `<option value="">没有可用底模</option>`;
        })
        .catch(() => {});
      $("#pose-run", layer)?.addEventListener("click", (event) =>
        runPose("/api/poses/generate", event.currentTarget, "本地 SDXL + ControlNet，约 45 秒")
      );
      $("#pose-run2", layer)?.addEventListener("click", (event) =>
        runPose("/api/poses/generate2stage", event.currentTarget, "本地约 45 秒 → 云端约 20 秒")
      );
      void (async () => {})();
    },
    body: `<div class="pose-run">
      <div class="pose-run-left">
        <img src="${escapeAttr(item.thumbUrl)}" alt="${escapeAttr(poseId)}">
        <p class="char-hint">${escapeHtml(item.id)} · 来自 ${escapeHtml((item.source || {}).bvid || "手动")}</p>
        <div class="pose-result" id="pose-result"><span>出图会出现在这里</span></div>
      </div>
      <div class="pose-run-right">
        <label class="char-field"><span>底模</span><select id="pose-ckpt"><option value="">读取中…</option></select></label>
        <label class="char-field"><span>提示词</span><textarea id="pose-prompt" rows="5" placeholder="一个穿着破旧麻衣的少年，站在青苔石阶上，烈日，古式山门">一个穿着破旧麻衣的少年，站在长满青苔的石阶上，烈日当空，古式山门，仙侠，电影感，全身</textarea></label>
        <label class="char-field"><span>反向</span><textarea id="pose-negative" rows="2">lowres, blurry, bad anatomy, bad hands, extra limbs, watermark, text, cropped</textarea></label>
        <div class="char-two-col">
          <label class="char-field"><span>种子</span><input id="pose-seed" type="number" value="0" min="0"></label>
          <label class="char-field"><span>步数</span><input id="pose-steps" type="number" value="28" min="8" max="60"></label>
        </div>
        <div class="char-two-col">
          <label class="char-field"><span>骨架强度</span><input id="pose-strength" type="number" value="1" min="0" max="2" step="0.05"></label>
          <label class="char-field"><span>两段式：本地先出几张</span><input id="pose-local-count" type="number" value="1" min="1" max="4"></label>
        </div>
        <p class="char-hint">本地多出几张是免费的，挑姿态分最高的那张再去云端；每加一张多约一分钟。</p>
      </div>
    </div>`,
  });
}
