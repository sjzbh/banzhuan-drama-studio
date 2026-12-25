/* film module — split from the former app.js. Maintain this file directly. */
import { $, $$, copyText, escapeAttr, escapeHtml, pad, relativeTime } from "./utils.js";
import { api, state } from "./store.js";
import { closeModal, confirmDialog, lookText, openModal, refreshStats, styleLabel, toast } from "./ui.js";
import { openSettings, setView } from "./library.js";
import { saveFilmStoryboard, scheduleFilmPoll, stopFilmPolling, viewFilmChapter } from "./voice.js";
import { renderAssetWorkbench } from "./workbench.js";

export const FILM_SCENE_LABELS = {
  draft: "未生成",
  queued: "排队中",
  running: "生成中",
  succeeded: "已完成",
  failed: "失败",
  expired: "已过期",
};

export const FILM_EPISODE_LABELS = {
  plan: "节拍规划",
  storyboard: "分镜草稿",
  cast_ready: "角色就绪",
  generating: "生成中",
  scenes_ready: "分镜就绪",
  scene_error: "有分镜失败",
  composed: "已合成",
};

export function filmPendingScenes(episode = state.film.episode) {
  return (episode?.scenes || []).filter((scene) => ["queued", "running"].includes(scene.status));
}

export function updateFilmChapterCount() {
  const length = ($("#film-chapter")?.value || "").length;
  const target = $("#film-chapter-count");
  if (target) target.textContent = `${length.toLocaleString("zh-CN")} 字符`;
}

export function readFileAsDataUrl(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result || ""));
    reader.onerror = () => reject(new Error(`读取 ${file.name} 失败`));
    reader.readAsDataURL(file);
  });
}

export function applyFilmDocuments(documents) {
  const chapter = $("#film-chapter");
  const status = $("#film-drop-status");
  if (!chapter) return;
  const docs = (documents || []).filter((item) => String(item?.text || "").trim());
  if (!docs.length) throw new Error("没有从文件里提取到可用正文。");
  const text = docs.map((item) => String(item.text || "")).join("\n\n\n").trim();
  const warnings = docs.flatMap((item) => (Array.isArray(item.warnings) ? item.warnings : []));
  chapter.value = text;
  chapter.dispatchEvent(new Event("input", { bubbles: true }));
  state.film.chapters = docs.map((item) => ({
    title: String(item.title || item.filename || "").replace(/\.[^.]+$/, "").trim(),
    text: String(item.text || ""),
  }));
  state.film.chapterText = text;
  if (!$("#film-title").value.trim() && docs[0]?.title) $("#film-title").value = docs[0].title;
  if (status) {
    status.textContent = `✓ ${docs.length} 个文件`;
    status.title = warnings.join("\n");
  }
  if (warnings.length) toast(warnings.join(" "), "info", 6500);
  if (text.length > 30000) {
    toast("导入正文超过 30,000 字符；请先截取单章再分析。", "info", 6500);
  }
  toast(`已解析 ${docs.length} 个文件，共 ${text.length.toLocaleString("zh-CN")} 字符。`, "success", 4500);
  chapter.focus();
}

export async function importFilmFiles(fileList) {
  const files = Array.from(fileList || []).filter((file) => file && file.size >= 0);
  if (!files.length || state.film.importing) return;
  const zone = $("#film-dropzone");
  const status = $("#film-drop-status");
  const input = $("#film-file-input");
  const chapter = $("#film-chapter");
  if (!zone || !chapter) return;
  if (state.film.busy) {
    toast("流水线正在执行当前步骤，稍后再导入文件。", "info");
    return;
  }
  const oversized = files.find((file) => file.size > 20 * 1024 * 1024);
  if (oversized) {
    toast(`${oversized.name} 超过 20 MB，无法解析。`, "error", 6000);
    return;
  }
  if (chapter.value.trim()) {
    const replace = await confirmDialog({
      kicker: "IMPORT / REPLACE",
      title: "替换当前正文？",
      message: `正文里已有 ${chapter.value.length.toLocaleString("zh-CN")} 个字符。导入 ${files.length} 个文件会替换当前正文；章节名不会被覆盖。`,
      confirmLabel: "替换正文",
    });
    if (!replace) return;
  }
  state.film.importing = true;
  zone.classList.add("is-busy");
  zone.classList.remove("is-error");
  status?.classList.remove("is-error");
  const documents = [];
  try {
    for (const file of files) {
      if (status) status.textContent = `解析 ${file.name.slice(0, 18)}…`;
      const data = await readFileAsDataUrl(file);
      const result = await api("/api/documents/extract", {
        method: "POST",
        body: { filename: file.name, data },
      });
      documents.push(result);
    }
    applyFilmDocuments(documents);
  } catch (error) {
    if (status) {
      status.textContent = "解析失败";
      status.title = error.message;
    }
    zone.classList.add("is-error");
    toast(error.message, "error", 7000);
  } finally {
    state.film.importing = false;
    zone.classList.remove("is-busy", "is-dragging");
    if (input) input.value = "";
  }
}

export async function importFilmSourcePaths(paths) {
  if (!paths.length || state.film.importing) return false;
  const zone = $("#film-dropzone");
  const status = $("#film-drop-status");
  const chapter = $("#film-chapter");
  if (!zone || !chapter) return false;
  if (state.film.busy) {
    toast("流水线正在执行当前步骤，稍后再导入文件。", "info");
    return false;
  }
  if (chapter.value.trim()) {
    const replace = await confirmDialog({
      kicker: "IMPORT / REPLACE",
      title: "替换当前正文？",
      message: `正文里已有 ${chapter.value.length.toLocaleString("zh-CN")} 个字符。从原文仓库导入 ${paths.length} 个文件会替换当前正文；章节名不会被覆盖。`,
      confirmLabel: "替换正文",
    });
    if (!replace) return false;
  }
  state.film.importing = true;
  zone.classList.add("is-busy");
  zone.classList.remove("is-error");
  status?.classList.remove("is-error");
  if (status) status.textContent = "正在读取原文仓库…";
  try {
    const data = await api("/api/sources/import", {
      method: "POST",
      body: { paths },
    });
    applyFilmDocuments(data.documents || []);
    return true;
  } catch (error) {
    if (status) {
      status.textContent = "读取失败";
      status.title = error.message;
    }
    zone.classList.add("is-error");
    toast(error.message, "error", 7000);
    return false;
  } finally {
    state.film.importing = false;
    zone.classList.remove("is-busy", "is-dragging");
  }
}

export function sourceSizeLabel(size) {
  const value = Number(size) || 0;
  if (value >= 1024 * 1024) return `${(value / 1024 / 1024).toFixed(1)} MB`;
  if (value >= 1024) return `${Math.round(value / 1024)} KB`;
  return `${value} B`;
}

export async function openFilmSourceBrowser() {
  if (state.film.importing) return;
  let data;
  try {
    data = await api("/api/sources");
  } catch (error) {
    toast(error.message, "error", 8000);
    openSettings({ hint: "在「原文仓库 / CHAPTER SOURCE FOLDER」里填好原文文件夹；留空则使用数据目录里的 vault/chapters。" });
    return;
  }
  const selected = new Set();
  let currentPath = data.current || "";
  const body = `
    <div class="source-browser">
      <div class="source-browser-head">
        <span class="mini-label">SOURCE ROOT</span>
        <code id="source-browser-root">${escapeHtml(data.root || "")}</code>
        <span class="source-browser-current" id="source-browser-current">/</span>
      </div>
      <div class="source-browser-list" id="source-browser-list"></div>
      <p class="field-hint">只读取「原文仓库」里的文件，不会复制到安装目录。点文件夹进入；点文件多选；导入后正文仍会保存到数据目录的 vault/chapters。</p>
    </div>`;
  openModal({
    kicker: "SOURCE / CHAPTER REPOSITORY",
    title: "从原文仓库导入章节",
    lede: "这里显示的是设置里的原文仓库文件夹，不会随软件安装位置变化。",
    body,
    wide: true,
    footer: `<span class="foot-note" id="source-browser-note">已选 0 个文件</span><div class="modal-foot-actions"><button type="button" class="button button-ghost" data-modal-close="1">取消</button><button type="button" class="button button-accent" id="source-browser-import" disabled>从仓库导入</button></div>`,
    onMount: (layer) => {
      const list = $("#source-browser-list", layer);
      const note = $("#source-browser-note", layer);
      const importButton = $("#source-browser-import", layer);
      const sync = () => {
        if (note) note.textContent = `已选 ${selected.size} 个文件`;
        if (importButton) {
          importButton.disabled = selected.size === 0;
          importButton.textContent = selected.size ? `从仓库导入（${selected.size}）` : "从仓库导入";
        }
        for (const button of $$("[data-source-file]", layer)) {
          button.classList.toggle("is-selected", selected.has(button.dataset.sourceFile));
        }
      };
      const render = async (path) => {
        if (!list) return;
        list.innerHTML = `<p class="field-hint">正在读取…</p>`;
        try {
          const listing = await api(`/api/sources?path=${encodeURIComponent(path || "")}`);
          currentPath = listing.current || "";
          const rootLabel = $("#source-browser-root", layer);
          const currentLabel = $("#source-browser-current", layer);
          if (rootLabel) rootLabel.textContent = listing.root || "";
          if (currentLabel) currentLabel.textContent = `/${currentPath}`;
          const entries = listing.entries || [];
          const rows = [];
          if (currentPath) {
            rows.push(`<button type="button" class="source-browser-row is-dir" data-source-dir="${escapeAttr(listing.parent || "")}"><span class="source-browser-kind">↑</span><b>上一级</b><small></small></button>`);
          }
          for (const entry of entries) {
            if (entry.type === "dir") {
              rows.push(`<button type="button" class="source-browser-row is-dir" data-source-dir="${escapeAttr(entry.path)}"><span class="source-browser-kind">DIR</span><b>${escapeHtml(entry.name)}</b><small></small></button>`);
            } else {
              const active = selected.has(entry.path) ? " is-selected" : "";
              rows.push(`<button type="button" class="source-browser-row${active}" data-source-file="${escapeAttr(entry.path)}"><span class="source-browser-kind">TXT</span><b>${escapeHtml(entry.name)}</b><small>${escapeHtml(sourceSizeLabel(entry.size))}${entry.modified ? ` · ${escapeHtml(entry.modified)}` : ""}</small></button>`);
            }
          }
          list.innerHTML = rows.length ? rows.join("") : `<div class="film-empty"><span class="empty-glyph">▤</span><h3>这个文件夹没有可导入的章节</h3><p>支持 TXT / MD / DOCX / ODT / RTF / HTML / PDF。目录为空或只有不支持的文件。</p></div>`;
          sync();
        } catch (error) {
          list.innerHTML = `<div class="film-empty"><span class="empty-glyph">!</span><h3>读不到这个文件夹</h3><p>${escapeHtml(error.message)}</p></div>`;
        }
      };
      list?.addEventListener("click", (event) => {
        const dir = event.target.closest("[data-source-dir]");
        if (dir) {
          render(dir.dataset.sourceDir || "");
          return;
        }
        const file = event.target.closest("[data-source-file]");
        if (!file) return;
        const path = file.dataset.sourceFile;
        if (selected.has(path)) selected.delete(path);
        else selected.add(path);
        sync();
      });
      importButton?.addEventListener("click", async () => {
        const paths = [...selected];
        if (!paths.length) return;
        importButton.disabled = true;
        const ok = await importFilmSourcePaths(paths);
        if (ok) closeModal();
        else importButton.disabled = false;
      });
      render(currentPath);
    },
  });
}

export function bindFilmFileDrop() {
  const zone = $("#film-dropzone");
  const input = $("#film-file-input");
  const chapter = $("#film-chapter");
  if (!zone || !input || !chapter) return;
  const hasFiles = (event) => Array.from(event.dataTransfer?.types || []).includes("Files");
  const showDrag = (event) => {
    if (!hasFiles(event)) return;
    event.preventDefault();
    zone.classList.add("is-dragging");
  };
  const hideDrag = () => zone.classList.remove("is-dragging");
  zone.addEventListener("click", (event) => {
    if (state.film.importing) return;
    if (event.target.closest("#film-file-pick")) {
      event.stopPropagation();
      input.click();
      return;
    }
    openFilmSourceBrowser();
  });
  $("#film-file-pick")?.addEventListener("click", (event) => {
    event.stopPropagation();
    if (!state.film.importing) input.click();
  });
  $("#film-file-pick")?.addEventListener("keydown", (event) => {
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      event.stopPropagation();
      if (!state.film.importing) input.click();
    }
  });
  zone.addEventListener("keydown", (event) => {
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      if (!state.film.importing) openFilmSourceBrowser();
    }
  });
  zone.addEventListener("dragenter", showDrag);
  zone.addEventListener("dragover", showDrag);
  zone.addEventListener("dragleave", (event) => {
    if (!zone.contains(event.relatedTarget)) hideDrag();
  });
  zone.addEventListener("drop", (event) => {
    event.preventDefault();
    hideDrag();
    importFilmFiles(event.dataTransfer?.files);
  });
  input.addEventListener("change", () => {
    importFilmFiles(input.files);
    input.value = "";
  });
  chapter.addEventListener("dragover", (event) => {
    if (hasFiles(event)) showDrag(event);
  });
  chapter.addEventListener("dragleave", hideDrag);
  chapter.addEventListener("drop", (event) => {
    if (!hasFiles(event)) return;
    event.preventDefault();
    hideDrag();
    importFilmFiles(event.dataTransfer?.files);
  });
}

export async function loadVideos() {
  if (state.videos.loading) return;
  state.videos.loading = true;
  try {
    const data = await api("/api/videos");
    state.videos.items = data.videos || [];
    state.videos.loaded = true;
    renderVideos();
  } catch (error) {
    toast(error.message, "error", 5000);
  } finally {
    state.videos.loading = false;
  }
}

export function renderVideos() {
  const grid = $("#video-grid");
  const count = $("#video-count");
  if (!grid) return;
  const items = state.videos.items || [];
  if (count) count.textContent = `${items.length} 段`;
  if (!items.length) {
    grid.innerHTML = `<div class="film-empty"><span class="empty-glyph">▷</span><p class="eyebrow">NO VIDEO YET</p><h3>还没有影像</h3><p>在人物卡生成场景视频，或在漫剧流水线合成成片后，会出现在这里。</p></div>`;
    return;
  }
  grid.innerHTML = items.map((video) => `<article class="video-library-card">
    <video controls preload="metadata" src="${escapeAttr(video.videoUrl)}"></video>
    <div class="video-library-meta">
      <b>${escapeHtml(video.title || video.id)}</b>
      <small>${escapeHtml(video.mode || "video")} · ${Number(video.duration) || 0}s · ${escapeHtml(video.resolution || "")} · ${relativeTime(video.created)}</small>
    </div>
  </article>`).join("");
}

export const ASSET_CATEGORY_LABELS = {
  face: "脸型",
  hair: "发型",
  body: "体型",
  costume: "服装",
  palette: "色板",
  prop: "道具",
};

export async function loadAssets() {
  if (state.assets.loading) return;
  state.assets.loading = true;
  try {
    const data = await api("/api/assets");
    state.assets.items = data.assets || [];
    state.assets.summary = data.summary || null;
    state.assets.loaded = true;
    await loadAssetCharacters();
    if (!state.assets.current && state.assets.items.length) {
      state.assets.current = state.assets.items[0];
    }
    renderAssets();
  } catch (error) {
    toast(error.message, "error", 5000);
  } finally {
    state.assets.loading = false;
  }
}

export function assetFilteredItems() {
  const q = state.assets.q.trim().toLowerCase();
  return (state.assets.items || []).filter((item) => {
    if (state.assets.category && item.category !== state.assets.category) return false;
    if (!q) return true;
    const haystack = [
      item.id,
      item.name,
      item.summary,
      item.prompt,
      Object.values(item.params || {}).join(" "),
      (item.tags || []).join(" "),
    ].join(" ").toLowerCase();
    return haystack.includes(q);
  });
}

export function renderAssets() {
  renderAssetCats();
  renderAssetList();
  renderAssetDetail();
}

export function renderAssetCats() {
  const container = $("#asset-cats");
  if (!container) return;
  const summary = state.assets.summary || { categories: [], total: 0 };
  const categories = summary.categories || [];
  container.innerHTML = `<button type="button" class="asset-cat${state.assets.category === "" ? " is-active" : ""}" data-asset-cat="">全部 <span>${summary.total || 0}</span></button>`
    + categories.map((item) => `<button type="button" class="asset-cat${state.assets.category === item.key ? " is-active" : ""}" data-asset-cat="${escapeAttr(item.key)}">${escapeHtml(item.label)} <span>${item.count || 0}</span></button>`).join("");
}

export function renderAssetList() {
  const container = $("#asset-list");
  const count = $("#asset-count");
  if (!container) return;
  const items = assetFilteredItems();
  if (count) count.textContent = `${items.length} 张`;
  if (!items.length) {
    container.innerHTML = `<p class="film-history-empty">没有匹配的资产。点“新建资产卡”开始。</p>`;
    return;
  }
  container.innerHTML = items.map((item) => {
    const active = state.assets.current?.id === item.id;
    return `<div class="asset-item${active ? " is-active" : ""}" role="button" tabindex="0" draggable="true" data-asset-id="${escapeAttr(item.id)}">
      <span class="asset-thumb">${item.coverUrl ? `<img src="${escapeAttr(item.coverUrl)}" alt="${escapeAttr(item.name || "")}" loading="lazy">` : `<span>${escapeHtml(String(item.id).split("-")[0])}</span>`}</span>
      <span class="asset-code">${escapeHtml(item.id)}</span>
      <span class="asset-item-copy"><b>${escapeHtml(item.name || "未命名")}</b><small>${escapeHtml((ASSET_CATEGORY_LABELS[item.category] || item.category) + " · " + String(item.summary || item.prompt || "").slice(0, 34))}</small></span>
    </div>`;
  }).join("");
}

export function renderAssetDetail() {
  const container = $("#asset-detail");
  const item = state.assets.current;
  const title = $("#asset-board-title");
  const summary = $("#asset-board-summary");
  const badge = $("#asset-code-badge");
  const copy = $("#asset-copy");
  const remove = $("#asset-delete");
  if (!container) return;
  if (state.assets.mode === "work") {
    if (title) title.textContent = "工作台";
    if (summary) summary.textContent = "人物 / 场景 / 道具的就绪度。缺什么就地补。";
    if (badge) badge.textContent = "WORK";
    if (copy) copy.disabled = true;
    if (remove) remove.disabled = true;
    container.innerHTML = renderAssetWorkbench();
    return;
  }
  const isNew = !item || !item.id;
  if (copy) copy.disabled = isNew;
  if (remove) remove.disabled = isNew;
  if (!item) {
    if (title) title.textContent = "选一个资产";
    if (summary) summary.textContent = "资产按类别顺序编号；人物卡挂上编号后，参考图和分镜会引用同一段描述。";
    if (badge) badge.textContent = "EMPTY";
    container.innerHTML = `<div class="film-empty"><span class="empty-glyph">⌗</span><p class="eyebrow">FACE · HAIR · BODY · COST · PAL · PROP</p><h3>先建一张资产卡</h3><p>脸型定骨相，发型定识别度，服装和色板定季风，道具定跨集记忆点。</p></div>`;
    return;
  }
  if (title) title.textContent = isNew ? "新建资产卡" : item.name || "未命名资产";
  if (summary) {
    summary.textContent = isNew
      ? "编号会在保存后自动生成。"
      : `${item.id} · ${ASSET_CATEGORY_LABELS[item.category] || item.category} · 更新 ${relativeTime(item.updated)}`;
  }
  if (badge) badge.textContent = isNew ? "NEW" : item.id;
  const categories = (state.assets.summary?.categories || []).map((entry) => entry.key);
  if (!categories.length) categories.push("face", "hair", "body", "costume", "palette", "prop");
  const paramsText = Object.entries(item.params || {}).map(([key, value]) => `${key}: ${value}`).join("\n");
  container.innerHTML = `<div class="asset-editor">
    <div class="asset-editor-grid">
      <label class="film-field"><span>CATEGORY / 类别</span><select id="asset-category">${categories.map((key) => `<option value="${escapeAttr(key)}"${key === item.category ? " selected" : ""}>${escapeHtml(ASSET_CATEGORY_LABELS[key] || key)}</option>`).join("")}</select></label>
      <label class="film-field"><span>NAME / 名称</span><input id="asset-name" maxlength="60" value="${escapeAttr(item.name || "")}" placeholder="如：清俊瓜子脸"></label>
    </div>
    <label class="film-field"><span>SUMMARY / 一句话</span><input id="asset-summary" maxlength="160" value="${escapeAttr(item.summary || "")}" placeholder="窄下颌、直鼻、薄唇"></label>
    <label class="film-field"><span>PARAMS / 参数（每行“键: 值”）</span><textarea id="asset-params" rows="6" placeholder="脸型: 瓜子脸&#10;眼型: 杏眼&#10;肤色: 冷白">${escapeHtml(paramsText)}</textarea></label>
    <label class="film-field"><span>PROMPT / 展开提示词（留空则用参数拼接）</span><textarea id="asset-prompt" rows="4" placeholder="瓜子脸，杏眼，直鼻，薄唇，冷白肤色">${escapeHtml(item.prompt || "")}</textarea></label>
    <label class="film-field"><span>TAGS / 标签（逗号分隔）</span><input id="asset-tags" maxlength="160" value="${escapeAttr((item.tags || []).join("，"))}" placeholder="男主，清冷，少年感"></label>
    <label class="film-field"><span>NOTES / 备注</span><textarea id="asset-notes" rows="2" placeholder="使用范围、禁用场景、和谁搭配">${escapeHtml(item.notes || "")}</textarea></label>
    <div class="asset-cover-row">
      <div class="asset-cover">${item.coverUrl ? `<img src="${escapeAttr(item.coverUrl)}" alt="${escapeAttr(item.name || "")}">` : `<span>NO IMAGE</span>`}</div>
      <div class="asset-cover-actions">
        <button type="button" class="button button-outline" data-asset-pick-image="1">从影像档案选封面</button>
        ${(item.imageIds || []).length ? `<button type="button" class="button button-ghost" data-asset-clear-image="1">清除封面</button>` : ""}
      </div>
    </div>
    <div class="asset-editor-actions"><button type="button" class="button button-accent" data-asset-save="1">保存资产</button></div>
  </div>`;
}

export async function loadAssetCharacters() {
  try {
    const data = await api("/api/characters?limit=200");
    state.assets.characters = data.items || [];
  } catch (error) {
    state.assets.characters = [];
  }
}

export async function applyAssetToCharacter(characterId, assetId) {
  const asset = (state.assets.items || []).find((item) => item.id === assetId);
  const character = (state.assets.characters || []).find((item) => item.id === characterId);
  if (!asset || !character) return;
  if (asset.category === "costume") {
    const confirmed = await confirmDialog({
      kicker: "ASSET / WARDROBE",
      title: `给「${character.name}」换上「${asset.name}」？`,
      message: `会调用一次 Seedream，用人物卡的参考图生成穿着 ${asset.id} 的新造型，并把这个编号挂到人物卡。图片额度会消耗一次。`,
      confirmLabel: "生成新造型",
    });
    if (!confirmed) return;
    toast(`正在为「${character.name}」生成新造型…`, "info", 60000);
    try {
      const data = await api(`/api/characters/${encodeURIComponent(characterId)}/looks`, {
        method: "POST",
        body: {
          name: asset.name,
          outfit: asset.prompt,
          assetIds: [asset.id],
          attachAssets: true,
        },
      });
      await loadAssetCharacters();
      renderAssetDetail();
      toast(`已生成 ${asset.id} 新造型；人物卡已挂载编号。`, "success", 6500);
    } catch (error) {
      toast(error.message, "error", 7000);
    }
    return;
  }
  try {
    const detail = await api(`/api/characters/${encodeURIComponent(characterId)}`);
    const assets = detail.character?.assets || {};
    if (asset.category === "face" || asset.category === "hair" || asset.category === "body") {
      assets[asset.category] = asset.id;
    } else if (asset.category === "prop") {
      const props = new Set(assets.props || []);
      props.add(asset.id);
      assets.props = [...props];
    } else if (asset.category === "costume") {
      const costumes = new Set(assets.costumes || []);
      costumes.add(asset.id);
      assets.costumes = [...costumes];
    }
    await api(`/api/characters/${encodeURIComponent(characterId)}`, {
      method: "PUT",
      body: { assets },
    });
    await loadAssetCharacters();
    renderAssetDetail();
    toast(`已把 ${asset.id} 挂到「${character.name}」；去人物卡生成角色图即可用上。`, "success", 6000);
  } catch (error) {
    toast(error.message, "error", 6000);
  }
}

export async function openAssetImagePicker() {
  const item = state.assets.current;
  if (!item) return;
  let data;
  try {
    data = await api("/api/images?limit=300&sort=newest");
  } catch (error) {
    toast(error.message, "error");
    return;
  }
  const images = data.items || [];
  let chosen = (item.imageIds || [])[0] || "";
  openModal({
    kicker: "ASSET / COVER",
    title: "从影像档案选封面",
    lede: "资产卡可以带一张参考图；拖动到人物卡时，这张图会显示在卡片上。",
    body: `<div class="cast-picker-grid">${images.length ? images.map((image) => `<button type="button" class="cast-picker-card${chosen === image.id ? " is-selected" : ""}" data-asset-pick="${escapeAttr(image.id)}"><img src="${escapeAttr(image.thumbUrl)}" alt="${escapeAttr(image.title)}" loading="lazy"><span>${escapeHtml(image.title)}</span></button>`).join("") : `<div class="char-links-empty" style="grid-column:1/-1">影像档案还是空的。</div>`}</div>`,
    footer: `<span class="foot-note">点击选中 · 保存后写入资产卡</span><div class="modal-foot-actions"><button type="button" class="button button-ghost" data-modal-close="1">取消</button><button type="button" class="button button-accent" id="asset-pick-confirm">使用这张</button></div>`,
    onMount: (layer) => {
      layer.addEventListener("click", (event) => {
        const option = event.target.closest("[data-asset-pick]");
        if (!option) return;
        chosen = option.dataset.assetPick;
        for (const card of layer.querySelectorAll(".cast-picker-card")) {
          card.classList.toggle("is-selected", card.dataset.assetPick === chosen);
        }
      });
      $("#asset-pick-confirm", layer)?.addEventListener("click", () => {
        if (!chosen) return;
        item.imageIds = [chosen];
        const picked = images.find((image) => image.id === chosen);
        item.coverUrl = picked?.thumbUrl || null;
        closeModal();
        renderAssetDetail();
        toast("封面已选；点“保存资产”写入。", "success", 4000);
      });
    },
  });
}

export function parseAssetParams(text) {
  const params = {};
  for (const line of String(text || "").split("\n")) {
    const trimmed = line.trim();
    if (!trimmed) continue;
    const index = trimmed.search(/[:：]/);
    if (index <= 0) continue;
    const key = trimmed.slice(0, index).trim();
    const value = trimmed.slice(index + 1).trim();
    if (key && value) params[key] = value;
  }
  return params;
}

export function collectAssetPayload() {
  const item = state.assets.current;
  if (!item) return null;
  return {
    category: $("#asset-category")?.value || item.category || "face",
    name: ($("#asset-name")?.value || "").trim(),
    summary: ($("#asset-summary")?.value || "").trim(),
    params: parseAssetParams($("#asset-params")?.value || ""),
    prompt: ($("#asset-prompt")?.value || "").trim(),
    tags: ($("#asset-tags")?.value || "").split(/[,，]/).map((value) => value.trim()).filter(Boolean),
    notes: ($("#asset-notes")?.value || "").trim(),
    imageIds: item.imageIds || [],
  };
}

export async function saveAsset() {
  const item = state.assets.current;
  const payload = collectAssetPayload();
  if (!item || !payload) return;
  if (!payload.name) {
    toast("给资产起个名字。", "info");
    $("#asset-name")?.focus();
    return;
  }
  try {
    const data = item.id
      ? await api(`/api/assets/${encodeURIComponent(item.id)}`, { method: "PUT", body: payload })
      : await api("/api/assets", { method: "POST", body: payload });
    await loadAssets();
    state.assets.current = state.assets.items.find((entry) => entry.id === data.asset.id) || data.asset;
    renderAssets();
    toast(`资产 ${data.asset.id} 已保存。`, "success", 4500);
  } catch (error) {
    toast(error.message, "error", 5000);
  }
}

export async function deleteAsset() {
  const item = state.assets.current;
  if (!item || !item.id) return;
  const confirmed = await confirmDialog({
    kicker: "ASSET / DELETE",
    title: `删除 ${item.id}？`,
    message: `「${item.name}」会从资产库移除；已经引用这个编号的人物卡会保留编号，但展开时找不到描述。`,
    confirmLabel: "删除资产",
    danger: true,
  });
  if (!confirmed) return;
  try {
    await api(`/api/assets/${encodeURIComponent(item.id)}`, { method: "DELETE" });
    state.assets.current = null;
    await loadAssets();
    toast("资产已删除。", "success");
  } catch (error) {
    toast(error.message, "error", 5000);
  }
}

export function newAsset() {
  state.assets.current = {
    id: "",
    category: state.assets.category || "face",
    name: "",
    summary: "",
    params: {},
    prompt: "",
    tags: [],
    notes: "",
  };
  renderAssetDetail();
  $("#asset-name")?.focus();
}

export function openAsset(assetId) {
  const item = (state.assets.items || []).find((entry) => entry.id === assetId);
  if (!item) return;
  state.assets.current = item;
  renderAssetList();
  renderAssetDetail();
}

export function startAssetSearch() {
  const input = $("#asset-search");
  if (!input) return;
  let timer = null;
  input.addEventListener("input", () => {
    state.assets.q = input.value;
    if (timer) window.clearTimeout(timer);
    timer = window.setTimeout(renderAssetList, 120);
  });
}

export const SOURCE_STATUS = {
  queued: "排队中",
  running: "扫描中",
  done: "季书完成",
  failed: "扫描失败",
  cancelled: "已取消",
};

export function sourceStatusLabel(status) {
  return SOURCE_STATUS[status] || status || "未开始";
}

export async function loadSourceSeasons() {
  if (state.source.loading) return;
  state.source.loading = true;
  try {
    const [seasonData, episodeData] = await Promise.all([
      api("/api/seasons"),
      api("/api/episodes"),
    ]);
    state.source.seasons = seasonData.seasons || [];
    state.source.episodes = episodeData.episodes || [];
    state.source.loaded = true;
    if (!state.source.current && state.source.seasons.length) {
      await openSourceSeason(state.source.seasons[0].id);
      return;
    }
    renderSource();
  } catch (error) {
    toast(error.message, "error", 5000);
  } finally {
    state.source.loading = false;
  }
}

export async function openSourceSeason(seasonId) {
  if (!seasonId || state.source.busy) return;
  try {
    const data = await api(`/api/seasons/${encodeURIComponent(seasonId)}`);
    state.source.current = data.season;
    state.source.chapter = null;
    state.source.episodeChapter = null;
    renderSource();
    scheduleSourcePoll(800);
  } catch (error) {
    toast(error.message, "error", 5000);
  }
}

export function renderSourceEpisodes() {
  const container = $("#source-episodes");
  if (!container) return;
  const items = state.source.episodes || [];
  if (!items.length) {
    container.innerHTML = `<p class="film-history-empty">还没有剧集项目。漫剧流水线分析过的章节会出现在这里。</p>`;
    return;
  }
  container.innerHTML = items.map((episode) => {
    const active = state.source.episodeChapter?.id === episode.id;
    return `<div class="film-history-item${active ? " is-active" : ""}" role="button" tabindex="0" data-source-episode="${escapeAttr(episode.id)}">
      <span class="history-seq">${escapeHtml(String(episode.id || "").toUpperCase())}</span>
      <span class="history-copy">
        <strong>${escapeHtml(episode.title || "未命名章节")}</strong>
        <small>${Number(episode.chapterChars || 0).toLocaleString("zh-CN")} 字 · ${episode.beatCount || 0} 拍 · ${escapeHtml(episode.status || "")}</small>
      </span>
    </div>`;
  }).join("");
}

export async function openEpisodeChapter(episodeId) {
  if (!episodeId) return;
  try {
    const data = await api(`/api/episodes/${encodeURIComponent(episodeId)}/chapter`);
    const meta = (state.source.episodes || []).find((item) => item.id === episodeId);
    const text = String(data.chapter || "");
    state.source.episodeChapter = {
      id: episodeId,
      title: meta?.title || episodeId,
      chars: text.length,
      text,
    };
    state.source.mode = "text";
    renderSource();
  } catch (error) {
    toast(error.message, "error", 5000);
  }
}

export function renderSource() {
  renderSourceSeasons();
  renderSourceEpisodes();
  renderSourceFiles();
  const season = state.source.current;
  const episodeChapter = state.source.episodeChapter;
  const title = $("#source-board-title");
  const summary = $("#source-board-summary");
  const badge = $("#source-status-badge");
  const detail = $("#source-detail");
  const build = $("#source-build");
  const cancel = $("#source-cancel");
  if (!detail || !title || !summary || !badge) return;
  if (episodeChapter) {
    title.textContent = episodeChapter.title || episodeChapter.id;
    summary.textContent = `剧集原文 · ${episodeChapter.chars.toLocaleString("zh-CN")} 字 · ${episodeChapter.id.toUpperCase()}`;
    badge.textContent = "EPISODE TEXT";
    if (build) build.disabled = true;
    if (cancel) cancel.hidden = true;
    detail.innerHTML = `<div class="source-reader">
      <div class="source-reader-head">
        <button type="button" class="text-link" data-source-episode-list="1">← 剧集原文</button>
        <b>${escapeHtml(episodeChapter.title || episodeChapter.id)}</b>
        <button type="button" class="text-link" data-source-copy-text="episode-chapter">复制全文 ⧉</button>
        <span>${episodeChapter.chars.toLocaleString("zh-CN")} 字 · ${escapeHtml(episodeChapter.id)}</span>
      </div>
      <textarea class="source-reader-text" readonly spellcheck="false" wrap="soft">${escapeHtml(episodeChapter.text)}</textarea>
    </div>`;
    return;
  }
  if (!season) {
    title.textContent = "等待一批章节";
    summary.textContent = "扫描完成后，人物表、道具、揭示时间表和分集表会出现在这里；确认后按集建剧集。";
    badge.textContent = "EMPTY";
    build.disabled = true;
    build.textContent = "按分集建剧集";
    if (cancel) cancel.hidden = true;
    detail.innerHTML = `<div class="film-empty"><span class="empty-glyph">▤</span><p class="eyebrow">CHAPTERS → CARDS → ARCS → SEASON</p><h3>先扫描一季的量</h3><p>一章一次调用，先出章卡，再按 8 章合成弧卡，最后汇总成季书。也可以从左侧「剧集原文」直接打开已分析章节的原文。</p></div>`;
    return;
  }
  const chapters = season.chapters || [];
  const chars = chapters.reduce((total, item) => total + (Number(item.chars) || 0), 0);
  const progress = season.progress || {};
  const scanning = ["queued", "running"].includes(season.status);
  title.textContent = season.title || "未命名季";
  summary.textContent = `${sourceStatusLabel(season.status)} · ${chapters.length} 章 · ${chars.toLocaleString("zh-CN")} 字 · ${styleLabel(season.styleKey || "semi")} · ${season.model || ""}${progress.message ? ` · ${progress.message}` : ""}`;
  badge.textContent = sourceStatusLabel(season.status).toUpperCase();
  if (cancel) cancel.hidden = !scanning;
  const plan = (season.bible && season.bible.episodePlan) || [];
  const built = (season.build && season.build.episodes) || [];
  const builtNos = new Set(built.map((item) => Number(item.episodeNo)));
  const missing = plan
    .map((item) => Number(item.no) || 0)
    .filter((no) => no && !builtNos.has(no));
  const building = (season.build || {}).status === "running";
  if (build) {
    build.disabled = season.status !== "done" || !plan.length || building || missing.length === 0;
    build.textContent = building
      ? `建剧中（${(season.build || {}).done || 0}/${(season.build || {}).total || 0}）`
      : missing.length
        ? `按分集建剧集（${missing.length} 集）`
        : "分集已全部建剧";
  }
  detail.innerHTML = renderSourceContent(season);
}

export function renderSourceContent(season) {
  const mode = state.source.mode === "text" ? "text" : "bible";
  const chapters = season.chapters || [];
  const chars = chapters.reduce((sum, item) => sum + (Number(item.chars) || 0), 0);
  const tabs = `<div class="source-view-tabs">
    <button type="button" class="source-view-tab${mode === "bible" ? " is-active" : ""}" data-source-mode="bible">季书</button>
    <button type="button" class="source-view-tab${mode === "text" ? " is-active" : ""}" data-source-mode="text">原文</button>
    <span class="source-view-meta">${chapters.length} 章 · ${chars.toLocaleString("zh-CN")} 字</span>
  </div>`;
  return tabs + (mode === "text" ? renderSourceChapters(season) : renderSourceBible(season));
}

export function renderSourceChapters(season) {
  const chapters = season.chapters || [];
  const chapter = state.source.chapter;
  if (chapter && chapter.text) {
    return `<div class="source-reader">
      <div class="source-reader-head">
        <button type="button" class="text-link" data-source-chapter-list="1">← 章节目录</button>
        <b>${escapeHtml(chapter.title || chapter.id)}</b>
        <button type="button" class="text-link" data-source-copy-text="chapter">复制全文 ⧉</button>
        <span>${Number(chapter.chars || 0).toLocaleString("zh-CN")} 字 · ${escapeHtml(chapter.id || "")}</span>
      </div>
      <textarea class="source-reader-text" readonly spellcheck="false" wrap="soft">${escapeHtml(chapter.text)}</textarea>
    </div>`;
  }
  if (!chapters.length) {
    return `<div class="film-empty"><span class="empty-glyph">▤</span><p class="eyebrow">NO CHAPTERS</p><h3>这一季还没有原文</h3><p>扫描时上传的章节会原样保存在这里，不会因为季书或剧集改动而丢失。</p></div>`;
  }
  return `<div class="source-chapter-list">
    ${chapters.map((item) => `<button type="button" class="source-chapter-item" data-source-chapter="${escapeAttr(item.id)}">
      <span class="source-chapter-id">${escapeHtml(item.id)}</span>
      <span class="source-chapter-copy"><b>${escapeHtml(item.title || item.id)}</b><small>${Number(item.chars || 0).toLocaleString("zh-CN")} 字</small></span>
      <span class="source-chapter-open">阅读 ↗</span>
    </button>`).join("")}
  </div>`;
}

export async function openSourceChapter(chapterId) {
  const season = state.source.current;
  if (!season || !chapterId) return;
  try {
    const data = await api(`/api/seasons/${encodeURIComponent(season.id)}/chapters/${encodeURIComponent(chapterId)}`);
    state.source.chapter = data.chapter;
    state.source.mode = "text";
    renderSource();
  } catch (error) {
    toast(error.message, "error", 5000);
  }
}

export async function copySourceText(kind) {
  const holder = kind === "episode-chapter" ? state.source.episodeChapter : state.source.chapter;
  const text = String(holder?.text || "");
  if (!text) {
    toast("这里没有可复制的原文。", "info", 4000);
    return;
  }
  try {
    await copyText(text);
    toast(`已复制 ${text.length.toLocaleString("zh-CN")} 字。`, "success", 4000);
  } catch {
    toast("复制失败，请在正文里手动全选复制。", "error", 5000);
  }
}

export function renderSourceSeasons() {
  const container = $("#source-seasons");
  if (!container) return;
  const seasons = state.source.seasons || [];
  if (!seasons.length) {
    container.innerHTML = `<p class="film-history-empty">还没有季项目。拖入整季章节开始。</p>`;
    return;
  }
  container.innerHTML = seasons.map((season) => {
    const active = state.source.current?.id === season.id;
    const progress = season.progress || {};
    return `<div class="film-history-item${active ? " is-active" : ""}" role="button" tabindex="0" data-source-season="${escapeAttr(season.id)}">
      <span class="history-seq">${escapeHtml(season.id || "").toUpperCase()}</span>
      <span class="history-copy">
        <strong>${escapeHtml(season.title || "未命名季")}</strong>
        <small>${season.chapterCount || 0} 章 · ${Number(season.chars || 0).toLocaleString("zh-CN")} 字 · ${sourceStatusLabel(season.status)}${progress.message ? ` · ${escapeHtml(progress.message)}` : ""}</small>
      </span>
    </div>`;
  }).join("");
}

export function renderSourceFiles() {
  const container = $("#source-files");
  if (!container) return;
  const files = state.source.files || [];
  if (!files.length) {
    container.innerHTML = "";
    return;
  }
  const total = files.reduce((sum, file) => sum + (file.text || "").length, 0);
  container.innerHTML = `<div class="source-file-head"><span>${files.length} 个文件 · ${total.toLocaleString("zh-CN")} 字</span><button type="button" class="text-link" data-source-clear="1">清空</button></div>`
    + files.map((file, index) => `<div class="source-file-row">
        <span>${String(index + 1).padStart(2, "0")}</span>
        <b>${escapeHtml(file.title || file.name)}</b>
        <small>${(file.text || "").length.toLocaleString("zh-CN")} 字</small>
        <button type="button" data-source-remove="${index}" aria-label="移除">×</button>
      </div>`).join("");
}

export function renderSourceBible(season) {
  const bible = season.bible;
  const progress = season.progress || {};
  const scanning = ["queued", "running"].includes(season.status);
  const pieces = [];
  if (scanning) {
    const total = Number(progress.total) || 0;
    const done = Number(progress.done) || 0;
    const pct = total ? Math.min(100, Math.round((done * 100) / total)) : 4;
    pieces.push(`<div class="source-progress">
      <div class="source-progress-head"><span>${escapeHtml(progress.message || "扫描中")}</span><b>${done}/${total || "…"}</b></div>
      <div class="source-progress-bar"><i style="width:${pct}%"></i></div>
      <p>可以离开这一页，后台会继续；一次一章，先章卡再弧卡，最后汇总季书。</p>
    </div>`);
  }
  if (season.error) {
    pieces.push(`<p class="film-form-hint is-error">${escapeHtml(season.error)}</p>`);
  }
  if (!bible) {
    pieces.push(`<p class="source-hint">${season.status === "failed" ? "扫描失败，改模型或减小批次后重新建一季。" : "季书还在生成。章卡完成后会自动汇总成弧卡和季书。"}</p>`);
    return pieces.join("");
  }
  const tone = bible.tone || {};
  pieces.push(`<section class="source-section">
    <h3>${escapeHtml(bible.title || season.title || "季书")}</h3>
    <p class="source-logline">${escapeHtml(bible.logline || "")}</p>
    <div class="source-tags">${(tone.keywords || []).map((item) => `<span class="mini-tag">${escapeHtml(item)}</span>`).join("")}${(bible.themes || []).map((item) => `<span class="mini-tag">${escapeHtml(item)}</span>`).join("")}</div>
    ${tone.visual ? `<p class="source-note"><b>视觉</b> ${escapeHtml(tone.visual)}</p>` : ""}
    ${tone.pace ? `<p class="source-note"><b>节奏</b> ${escapeHtml(tone.pace)}</p>` : ""}
  </section>`);

  const cast = bible.castRoster || [];
  if (cast.length) {
    pieces.push(`<section class="source-section">
      <h4>人物表 <span>${cast.length}</span></h4>
      <table class="source-table"><thead><tr><th>人物</th><th>层级</th><th>造型</th><th>外形依据</th><th>揭示</th></tr></thead><tbody>
      ${cast.map((item) => `<tr>
        <td><b>${escapeHtml(item.name || "")}</b><br><small>${escapeHtml(item.notes || "")}</small></td>
        <td>${escapeHtml(item.tier || "")}</td>
        <td><span class="source-tag is-${escapeAttr(item.designStatus || "")}">${escapeHtml(item.designStatus || "")}</span></td>
        <td>${escapeHtml(item.appearance || "")}</td>
        <td>${escapeHtml(item.revealAt || "")}</td>
      </tr>`).join("")}
      </tbody></table>
    </section>`);
  }

  const props = bible.props || [];
  if (props.length) {
    pieces.push(`<section class="source-section">
      <h4>贯穿道具 <span>${props.length}</span></h4>
      <table class="source-table"><thead><tr><th>道具</th><th>首现</th><th>揭示</th><th>状态</th><th>说明</th></tr></thead><tbody>
      ${props.map((item) => `<tr>
        <td><b>${escapeHtml(item.name || "")}</b></td>
        <td>${escapeHtml(item.firstSeen || "")}</td>
        <td>${escapeHtml(item.revealAt || "")}</td>
        <td><span class="source-tag is-${escapeAttr(item.designStatus || "")}">${escapeHtml(item.designStatus || "")}</span></td>
        <td>${escapeHtml(item.description || "")}</td>
      </tr>`).join("")}
      </tbody></table>
    </section>`);
  }

  const reveals = bible.revealSchedule || [];
  if (reveals.length) {
    pieces.push(`<section class="source-section">
      <h4>揭示时间表 <span>${reveals.length}</span></h4>
      <ul class="source-reveals">${reveals.map((item) => `<li><b>${escapeHtml(item.at || "")}</b> ${escapeHtml(item.subject || "")}：${escapeHtml(item.what || "")}</li>`).join("")}</ul>
    </section>`);
  }

  const plan = bible.episodePlan || [];
  const built = (season.build && season.build.episodes) || [];
  const builtNos = new Set(built.map((item) => Number(item.episodeNo)));
  if (plan.length) {
    pieces.push(`<section class="source-section">
      <h4>分集表 <span>${plan.length} 集</span></h4>
      <table class="source-table"><thead><tr><th>集</th><th>章范围</th><th>核心事件</th><th>钩子</th><th>时长</th><th>建剧</th></tr></thead><tbody>
      ${plan.map((item) => {
        const no = Number(item.no) || 0;
        const done = builtNos.has(no);
        return `<tr>
          <td>${no}</td>
          <td><small>${escapeHtml(item.chapterRange || (item.chapterIds || []).join("、"))}</small></td>
          <td>${escapeHtml(item.coreEvent || "")}</td>
          <td>${escapeHtml(item.hook || "")}</td>
          <td>${Number(item.targetSeconds) || 120}s</td>
          <td>${done ? `<span class="source-tag is-confirmed">已建</span>` : `<button type="button" class="text-link" data-source-build-episode="${no}">建这一集</button>`}</td>
        </tr>`;
      }).join("")}
      </tbody></table>
    </section>`);
  }

  const cut = bible.seasonCut || {};
  if (cut.at) {
    pieces.push(`<section class="source-section">
      <h4>季末切点</h4>
      <p class="source-note"><b>切在</b> ${escapeHtml(cut.at)}</p>
      <p class="source-note"><b>理由</b> ${escapeHtml(cut.reason || "")}</p>
      <p class="source-note"><b>下一季接</b> ${escapeHtml(cut.nextSeasonSetup || "")}</p>
    </section>`);
  }

  const risks = bible.risks || [];
  if (risks.length) {
    pieces.push(`<section class="source-section">
      <h4>改编风险 <span>${risks.length}</span></h4>
      <ul class="source-risks">${risks.map((item) => `<li>${escapeHtml(item)}</li>`).join("")}</ul>
    </section>`);
  }

  const build = season.build || {};
  if (build.status && build.status !== "idle") {
    pieces.push(`<section class="source-section">
      <h4>建剧进度</h4>
      <p class="source-note">${build.status === "running"
        ? `正在建第 ${build.current || 0} 集（${build.done || 0}/${build.total || 0}）`
        : build.status === "done"
          ? `已建 ${build.episodes?.length || 0} 集`
          : `建剧失败：${escapeHtml(build.error || "")}`}</p>
      ${(build.episodes || []).length ? `<div class="source-built">${build.episodes.map((item) => `<button type="button" class="button button-outline" data-source-open-episode="${escapeAttr(item.id)}">打开 ${escapeHtml(item.id.toUpperCase())}「${escapeHtml(item.title || "")}」↗</button>`).join("")}</div>` : ""}
    </section>`);
  }
  return pieces.join("");
}

export async function importSourceFiles(fileList) {
  const files = Array.from(fileList || []).filter((file) => file && file.size >= 0);
  if (!files.length || state.source.importing || state.source.busy) return;
  const zone = $("#source-dropzone");
  const status = $("#source-drop-status");
  const input = $("#source-file-input");
  if (!zone || !status) return;
  state.source.importing = true;
  zone.classList.add("is-busy");
  const added = [];
  try {
    for (const file of files) {
      status.textContent = `解析 ${file.name.slice(0, 18)}…`;
      const data = await readFileAsDataUrl(file);
      const result = await api("/api/documents/extract", {
        method: "POST",
        body: { filename: file.name, data },
      });
      added.push({
        name: file.name,
        title: String(result.title || file.name.replace(/\.[^.]+$/, "") || "").trim(),
        text: String(result.text || ""),
      });
    }
    state.source.files.push(...added.filter((item) => item.text.trim()));
    renderSourceFiles();
    const total = state.source.files.reduce((sum, item) => sum + item.text.length, 0);
    status.textContent = `✓ ${state.source.files.length} 个文件 / ${total.toLocaleString("zh-CN")} 字`;
    toast(`已解析 ${added.length} 个文件；当前待扫描 ${state.source.files.length} 章。`, "success", 4500);
  } catch (error) {
    status.textContent = "解析失败";
    toast(error.message, "error", 7000);
  } finally {
    state.source.importing = false;
    zone.classList.remove("is-busy", "is-dragging");
    if (input) input.value = "";
  }
}

export async function startSeasonScan() {
  if (state.source.busy || state.source.importing) return;
  if (!(state.settings && state.settings.hasDeepseekKey)) {
    openSettings({ hint: "原著扫描需要 DeepSeek API Key（文本模型）。" });
    return;
  }
  const files = state.source.files || [];
  if (!files.length) {
    toast("先把整季章节文件拖进来。", "info");
    return;
  }
  const title = ($("#source-title")?.value || "").trim() || files[0].title || "未命名季";
  const model = $("#source-model")?.value || "deepseek-chat";
  const styleKey = $("#source-style-key")?.value || "";
  const gagEnabled = Boolean($("#source-gag-option")?.checked);
  const total = files.reduce((sum, item) => sum + item.text.length, 0);
  if (total > 1500000) {
    toast("一次扫描超过 150 万字符，请分季。", "error", 6000);
    return;
  }
  const status = $("#source-status");
  state.source.busy = true;
  if (status) status.textContent = `正在创建季项目（${files.length} 章 / ${total.toLocaleString("zh-CN")} 字）…`;
  try {
    const data = await api("/api/seasons", {
      method: "POST",
      body: {
        title,
        model,
        styleKey,
        gagEnabled,
        chapters: files.map((item) => ({ title: item.title, text: item.text })),
      },
    });
    state.source.current = data.season;
    state.source.seasons = [data.season, ...(state.source.seasons || [])];
    if (status) status.textContent = "已入队；一次一章扫描，完成会自动汇总弧卡和季书。";
    toast(`季 ${data.season.id.toUpperCase()} 已开始扫描。`, "success", 5000);
    renderSource();
    scheduleSourcePoll(1200);
  } catch (error) {
    if (status) status.textContent = error.message;
    toast(error.message, "error", 7000);
  } finally {
    state.source.busy = false;
    renderSource();
  }
}

export async function cancelSeason() {
  const season = state.source.current;
  if (!season) return;
  try {
    const data = await api(`/api/seasons/${encodeURIComponent(season.id)}/cancel`, {
      method: "POST",
      body: {},
    });
    state.source.current = data.season;
    renderSource();
    toast("已请求取消；当前这一章的调用结束后会停。", "info", 5000);
  } catch (error) {
    toast(error.message, "error", 5000);
  }
}

export async function buildSeason(numbers) {
  const season = state.source.current;
  if (!season || season.status !== "done") return;
  try {
    const data = await api(`/api/seasons/${encodeURIComponent(season.id)}/build`, {
      method: "POST",
      body: numbers && numbers.length ? { episodes: numbers } : {},
    });
    state.source.current = data.season;
    renderSource();
    scheduleSourcePoll(1500);
    toast("开始按分集表建剧集；每集是一次章节分析。", "success", 5000);
  } catch (error) {
    toast(error.message, "error", 6000);
  }
}

export function scheduleSourcePoll(delay = 1800) {
  stopSourcePolling();
  if (state.view !== "source") return;
  const season = state.source.current;
  if (!season) return;
  const scanning = ["queued", "running"].includes(season.status);
  const building = (season.build || {}).status === "running";
  if (!scanning && !building) return;
  state.source.pollTimer = window.setTimeout(pollSourceSeason, delay);
}

export function stopSourcePolling() {
  if (state.source.pollTimer) {
    window.clearTimeout(state.source.pollTimer);
    state.source.pollTimer = null;
  }
}

export async function pollSourceSeason() {
  state.source.pollTimer = null;
  const season = state.source.current;
  if (!season) return;
  try {
    const data = await api(`/api/seasons/${encodeURIComponent(season.id)}`);
    state.source.current = data.season;
    renderSource();
    const scanning = ["queued", "running"].includes(data.season.status);
    const building = (data.season.build || {}).status === "running";
    if (scanning || building) {
      scheduleSourcePoll(1800);
    } else {
      const dataList = await api("/api/seasons");
      state.source.seasons = dataList.seasons || [];
      renderSourceSeasons();
      // New episode projects may have just been created; refresh the film list.
      if (!state.film.loaded || (data.season.build || {}).status === "done") {
        await loadFilmEpisodes();
      }
      if (data.season.status === "done") {
        toast(`季 ${data.season.id.toUpperCase()} 扫描完成。`, "success", 5000);
      }
    }
  } catch (error) {
    toast(error.message, "error", 6000);
  }
}

export async function openSeasonEpisode(episodeId) {
  if (!episodeId) return;
  await setView("film");
  await openFilmEpisode(episodeId);
}

export function renderFilmHistory() {
  const container = $("#film-history");
  if (!container) return;
  const episodes = state.film.episodes || [];
  if (!episodes.length) {
    container.innerHTML = `<p class="film-history-empty">还没有漫剧项目。把一章小说放进左侧，分析后会出现在这里。</p>`;
    return;
  }
  container.innerHTML = episodes.map((episode) => {
    const active = state.film.episode?.id === episode.id;
    const status = FILM_EPISODE_LABELS[episode.status] || episode.status || "草稿";
    const series = episode.seriesId
      ? ` · ${episode.seriesMaster ? "系列母版" : `第 ${Number(episode.episodeNo) || 0} 集`}`
      : "";
    const tone = episode.toneLabel ? ` · ${episode.toneLabel}` : "";
    const novel = episode.novelTitle
      ? `<span class="history-novel">《${escapeHtml(episode.novelTitle)}》${Number(episode.projectNo) ? ` · P${String(Number(episode.projectNo)).padStart(2, "0")}` : ""}${episode.variant ? ` · ${escapeHtml(episode.variant)}` : ""}</span>`
      : "";
    return `<div class="film-history-item${active ? " is-active" : ""}" role="button" tabindex="0" data-film-episode="${escapeAttr(episode.id)}">
      <span class="history-seq">${escapeHtml(episode.id || "").toUpperCase()}</span>
      <span class="history-copy">
        ${novel}
        <strong>${escapeHtml(episode.title || "未命名漫剧")}</strong>
        <small>${episode.sceneCount ?? episode.scenes?.length ?? 0} 镜 · ${episode.beatCount ?? episode.beats?.length ?? 0} 节拍 · ${status}${tone}${series} · ${relativeTime(episode.updated)}</small>
        <span class="history-actions">
          <button type="button" class="history-action" data-film-chapter-view="${escapeAttr(episode.id)}" title="查看已保存的章节原文">原文</button>
          <button type="button" class="history-action" data-film-chapter-new="${escapeAttr(episode.id)}" title="用这一章的原文新开一个项目（旧项目不受影响）">以此章新开</button>
        </span>
      </span>
    </div>`;
  }).join("");
}

export function filmStatusPill(status) {
  const label = FILM_SCENE_LABELS[status] || status || "未生成";
  const running = ["queued", "running"].includes(status);
  const succeeded = status === "succeeded";
  const failed = ["failed", "expired"].includes(status);
  return `<span class="film-scene-status${running ? " is-running" : succeeded ? " is-succeeded" : failed ? " is-failed" : ""}">${escapeHtml(label)}</span>`;
}

export function renderFilmPlan(episode) {
  const container = $("#film-beats");
  const summary = $("#film-plan-summary");
  const button = $("#film-breakdown");
  const directButton = $("#film-direct");
  const scanButton = $("#film-scan-sources");
  const splitButton = $("#film-split");
  if (!container || !summary || !button) return;
  const beats = episode.beats || [];
  if (!beats.length) {
    container.innerHTML = `<p class="flow-card-empty">还没有节拍。把章节放进左侧点「分析章节 · 生成分镜」，或者用「自动叙事 + 拆镜」跑一遍；文本模型只出节拍表，不产生图片或视频费用。</p>`;
    summary.textContent = "0 节拍";
    if (directButton) {
      directButton.disabled = true;
      directButton.textContent = "生成导演计划";
    }
    const triageEmpty = $("#film-triage");
    if (triageEmpty) {
      triageEmpty.disabled = true;
      triageEmpty.textContent = "叙述分诊";
    }
    button.disabled = true;
    button.textContent = "按导演计划拆镜头";
    if (scanButton) scanButton.hidden = true;
    if (splitButton) splitButton.hidden = true;
    const rebreakEmpty = $("#film-rebreak-all");
    if (rebreakEmpty) {
      rebreakEmpty.hidden = true;
      rebreakEmpty.disabled = true;
    }
    const emptyNote = $("#film-plan-note");
    if (emptyNote) emptyNote.textContent = "这一步只调用文本模型；确认节拍后再拆镜头。";
    return;
  }
  const unavailable = state.film.busy || state.film.polling;
  const estimatedShots = beats.reduce((total, beat) => total + (Number(beat.estimatedShots) || 1), 0);
  const estimatedSeconds = beats.reduce((total, beat) => total + (Number(beat.targetDuration) || 5), 0);
  const directed = beats.filter((beat) => beat.director).length;
  const expanded = beats.filter((beat) => beat.status === "expanded" || (beat.sceneIds || []).length).length;
  const scenesByBeat = new Map();
  for (const scene of episode.scenes || []) {
    if (scene.trashed || !scene.beatId) continue;
    scenesByBeat.set(scene.beatId, (scenesByBeat.get(scene.beatId) || 0) + (Number(scene.duration) || 5));
  }
  const actualSeconds = [...scenesByBeat.values()].reduce((total, value) => total + value, 0);
  const chapterTag = (episode.chapters || []).length > 1
    ? ` · ${episode.chapters.length} 章合并`
    : "";
  const seriesTag = episode.seriesId
    ? ` · ${episode.seriesMaster ? "系列母版" : `第 ${Number(episode.episodeNo) || 0} 集`}`
    : "";
  summary.textContent = `${beats.length} 节拍 · ${directed} 导演计划 · 预计 ${estimatedShots} 镜 / ${estimatedSeconds}s${actualSeconds ? ` · 实拆 ${actualSeconds}s` : ""} · 目标 ${episode.targetSeconds || "—"}s${chapterTag}${seriesTag}`;
  if (splitButton) {
    splitButton.hidden = beats.length < 2;
    splitButton.disabled = unavailable || beats.length < 2;
    splitButton.textContent = `按节拍切集（${beats.length} 拍）↗`;
  }
  const missingSources = beats.filter((beat) => !beat.sourceText).length;
  if (scanButton) {
    scanButton.hidden = missingSources === 0;
    scanButton.disabled = unavailable;
    scanButton.textContent = `补原文段落（${missingSources}）↗`;
  }
  if (directButton) {
    directButton.disabled = unavailable || directed === beats.length;
    directButton.textContent = directed === beats.length ? "导演计划已就绪" : `生成导演计划（${beats.length - directed}）↗`;
  }
  const triageButton = $("#film-triage");
  if (triageButton) {
    const triaged = beats.filter((beat) => beat.narration && (beat.narration.lines || []).length).length;
    triageButton.disabled = unavailable || triaged === beats.length;
    triageButton.textContent = triaged === beats.length
      ? "叙述分诊已就绪"
      : `叙述分诊（${beats.length - triaged}）↗`;
  }
  const missingDirectors = beats.filter((beat) => !beat.director).length;
  button.disabled = unavailable || expanded === beats.length || missingDirectors > 0;
  button.textContent = expanded === beats.length
    ? "节拍已全部拆完"
    : missingDirectors > 0
      ? "先生成导演计划"
      : `按导演计划拆镜头（${beats.length - expanded}）↗`;
  const rebreakAll = $("#film-rebreak-all");
  if (rebreakAll) {
    const withScenes = beats.filter((beat) => (beat.sceneIds || []).length || beat.status === "expanded").length;
    rebreakAll.hidden = withScenes === 0;
    rebreakAll.disabled = unavailable || withScenes === 0 || missingDirectors > 0;
    rebreakAll.textContent = `全部重拆（${withScenes}）↻`;
  }
  container.innerHTML = beats.map((beat) => {
    const sceneCount = (beat.sceneIds || []).length;
    const actualForBeat = scenesByBeat.get(beat.id) || 0;
    const targetForBeat = Number(beat.targetDuration) || 5;
    const drift = actualForBeat ? actualForBeat - targetForBeat : 0;
    const driftTag = actualForBeat
      ? `<span class="mini-tag${Math.abs(drift) >= 5 ? " is-drift" : ""}">实拆 ${actualForBeat}s${drift ? `（${drift > 0 ? "+" : ""}${drift}）` : ""}</span>`
      : "";
    const status = beat.status === "expanded" || sceneCount
      ? `<span class="film-beat-status is-done">${sceneCount} 镜</span>`
      : beat.director
        ? `<span class="film-beat-status is-director">已导演</span>`
        : beat.status === "failed"
          ? `<span class="film-beat-status is-failed">失败</span>`
          : `<span class="film-beat-status">待导演</span>`;
    const director = beat.director;
    const actionPlan = beat.actionPlan;
    const narration = beat.narration && (beat.narration.lines || []).length
      ? `<div class="film-beat-narration"><b>叙述分诊</b>${narrationSummary(beat.narration.counts)}</div>`
      : "";
    const actionPlanBlock = actionPlan ? `<details class="film-beat-action-plan"><summary>动作拆解模板 · ${escapeHtml(actionPlan.label || actionPlan.id || "")} · ${Number(actionPlan.minCoverage) || 0} 镜</summary><div><p>${escapeHtml(actionPlan.reason || "")}</p>${(actionPlan.coverage || []).map((item) => `<span><b>${escapeHtml(item.function || "")}</b>${escapeHtml(item.content || "")}</span>`).join("")}</div></details>` : "";
    const directorBlock = director ? `<details class="film-beat-director-details"><summary>导演计划 <span>${escapeHtml(director.purpose || "coverage")} · ${(director.coverage || []).length} 镜</span></summary><div class="film-beat-director">
      <div class="film-beat-director-head"><span>${escapeHtml(director.purpose || "coverage")}</span><em>${escapeHtml(director.audienceTakeaway || "")}</em></div>
      ${director.subtext ? `<p>潜台词：${escapeHtml(director.subtext)}</p>` : ""}
      ${director.performanceNotes ? `<p>表演：${escapeHtml(director.performanceNotes)}</p>` : ""}
      ${(director.revealOrder || []).length ? `<p>信息顺序：${director.revealOrder.map((item) => escapeHtml(item)).join(" → ")}</p>` : ""}
      ${(director.mustNotDo || []).length ? `<p class="is-ban">禁止提前：${director.mustNotDo.map((item) => escapeHtml(item)).join(" / ")}</p>` : ""}
      <div class="film-beat-coverage">${(director.coverage || []).map((item) => `<span><b>${escapeHtml(item.function || "shot")}</b> ${escapeHtml(item.content || "")}${item.actionKey ? ` <i>${escapeHtml(item.actionKey)}</i>` : ""}</span>`).join("")}</div>
    </div></details>` : "";
    return `<article class="film-beat-card${beat.status === "failed" ? " is-failed" : ""}">
      <span class="film-beat-seq">B.${pad(beat.index, 2)}</span>
      <div class="film-beat-copy">
        <strong>${escapeHtml(beat.title || "未命名节拍")}</strong>
        ${beat.sourceText ? `<div class="film-beat-source-block"><span>原文段落${beat.sentenceStart && beat.sentenceEnd ? ` · S${beat.sentenceStart}–S${beat.sentenceEnd}` : ""}${beat.sourceEstimated ? " · 自动分段" : ""}</span><p>${escapeHtml(beat.sourceText)}</p></div>` : ""}
        <p class="film-beat-summary">${escapeHtml(beat.summary || "")}</p>
        ${beat.intent ? `<p class="film-beat-intent"><b>戏眼</b>${escapeHtml(beat.intent)}</p>` : ""}
        ${(beat.dialogue || []).length ? `<p class="film-beat-dialogue"><b>台词</b>${beat.dialogue.map((line) => `${escapeHtml(line.speaker || "")}${line.speaker ? "：" : ""}「${escapeHtml(line.line || "")}」`).join(" ")}</p>` : ""}
        <div class="film-beat-mode"><span class="mini-tag">${escapeHtml(beat.productionMode || "standard")}</span>${(beat.modeTags || []).map((tag) => `<span class="mini-tag">${escapeHtml(tag)}</span>`).join("")}${Number(beat.dialogueTurns) ? `<span class="mini-tag">${Number(beat.dialogueTurns)} 轮对白</span>` : ""}${actionPlan ? `<span class="mini-tag is-action-pattern">动作模板 ${escapeHtml(actionPlan.label || "")} · ${Number(actionPlan.minCoverage) || 0} 镜</span>` : ""}${driftTag}</div>
        <small>${(beat.characters || []).map((name) => `@${escapeHtml(name)}`).join(" ")} · 预计 ${Number(beat.estimatedShots) || 1} 镜 · ${Number(beat.targetDuration) || 5}s${beat.location ? ` · 场景 ${escapeHtml(beat.location)}` : ""}${(beat.props || []).length ? ` · 道具 ${beat.props.map((name) => escapeHtml(name)).join("、")}` : ""}${beat.setting ? ` · ${escapeHtml(beat.setting)}` : ""}</small>
        <button type="button" class="film-beat-edit" data-film-beat-edit="${beat.index}">展开原文 / 编辑节拍 ↗</button>
        ${narration}
        ${directorBlock}
        ${actionPlanBlock}
        ${beat.error ? `<em>${escapeHtml(beat.error)}</em>` : ""}
      </div>
      <div class="film-beat-side">${status}<button type="button" class="film-beat-triage" data-film-beat-triage="${beat.index}" title="只重做这一拍的叙述分诊">${beat.narration && (beat.narration.lines || []).length ? "重做分诊" : "分诊"}</button><button type="button" class="film-beat-jump" data-film-beat-jump="${beat.index}" title="跳到该节拍第一镜的镜头语言"${sceneCount ? "" : " disabled"}>镜头 →</button>${beat.chainId ? `<button type="button" class="film-beat-chain" data-film-chain="${escapeAttr(beat.chainId)}" title="逐段生成，上一段末帧作为下一段首帧">长镜头链 ↗</button>` : ""}${sceneCount ? `<button type="button" class="film-beat-rebreak" data-film-beat-rebreak="${beat.index}">重拆</button>` : ""}</div>
    </article>`;
  }).join("");
  const warning = (episode.warnings || []).join(" ");
  $("#film-plan-note").textContent = warning || "流程：节拍规划 → 导演 coverage（先空间/信息顺序）→ 按 coverage 拆镜头 → Critic 自动校验。所有阶段只调用文本模型。";
}

export function renderFilmCast(episode) {
  const container = $("#film-cast");
  if (!container) return;
  const cast = episode.cast || [];
  const ready = cast.filter((member) => member.status === "ready").length;
  $("#film-cast-count").textContent = `${ready}/${cast.length} READY`;
  if (!cast.length) {
    container.innerHTML = `<div class="film-history-empty">模型没有提取到人物。</div>`;
    return;
  }
  container.innerHTML = cast.map((member, index) => {
    const portrait = member.referenceThumbUrl
      ? `<img src="${escapeAttr(member.referenceThumbUrl)}" alt="${escapeAttr(member.name)}" loading="lazy">`
      : `<span class="cast-initial">${escapeHtml(Array.from(member.name || "?").slice(0, 1).join(""))}</span>`;
    const existing = member.existingCharacterId ? `<span class="mini-tag is-existing">现有卡</span>` : `<span class="mini-tag">新建</span>`;
    const stale = Boolean(member.styleStale);
    const readyTag = stale
      ? `<span class="mini-tag is-stale">旧画风参考</span>`
      : member.status === "ready"
        ? `<span class="mini-tag is-ready">${member.referenceImageId ? `复用 ${escapeHtml(member.referenceImageId)}` : "REF READY"}</span>`
        : `<span class="mini-tag">待准备</span>`;
    const styleTag = member.styleKey ? `<span class="mini-tag">画风 ${escapeHtml(styleLabel(member.styleKey) || member.styleKey)}</span>` : "";
    const staleTag = stale
      ? `<span class="mini-tag is-stale">画风待重做</span><button type="button" class="film-cast-redo" data-film-cast-redo="${index}" title="按当前画风生成这张人物卡的定妆参考">按当前画风重做</button>`
      : "";
    const codeTag = member.identityCode ? `<span class="mini-tag">${escapeHtml(member.identityCode)}</span>` : "";
    const formTag = member.formLabel ? `<span class="mini-tag is-form">形态 ${escapeHtml(member.formLabel)}</span>` : "";
    const pendingFormTag = /原文尚未描写|待补/.test(String(member.face || member.appearance || "")) ? `<span class="mini-tag is-pending">待补外形</span>` : "";
    const manualTag = member.manual ? `<span class="mini-tag">手动</span>` : "";
    const remove = `<button type="button" class="film-cast-remove" data-film-cast-remove="${index}" title="从角色表移除（不会删人物卡）" aria-label="从角色表移除${escapeAttr(member.name || "")}">×</button>`;
    const open = member.characterId
      ? `<button type="button" class="film-cast-open" data-film-character="${escapeAttr(member.characterId)}">打开人物卡 ↗</button>`
      : "";
    return `<article class="film-cast-card${member.status === "ready" ? " is-ready" : ""}"${member.formOf ? ` data-form-of="${escapeAttr(member.formOf)}"` : ""}>
      <button type="button" class="film-cast-portrait" data-film-cast-look="${index}" title="点开大图 / 换参考图">${portrait}<span class="film-cast-look-hint">换参考图</span></button>
      <div class="film-cast-copy">
        <strong>${escapeHtml(member.name || "未命名")}</strong>
        <p>${escapeHtml([(member.people || []).join(" · "), lookText(member) || "待补充外观"].filter(Boolean).join(" / "))}</p>
        <div class="film-cast-meta">${formTag}${pendingFormTag}${manualTag}${existing}${styleTag}${codeTag}${readyTag}${staleTag}${remove}</div>
        ${open}
      </div>
    </article>`;
  }).join("");
}

export function renderFilmWorld(episode) {
  const locations = episode.locations || [];
  const props = episode.props || [];
  const count = $("#film-world-count");
  if (count) count.textContent = `${locations.length} 场景 · ${props.length} 道具`;
  const batchButton = $("#film-world-batch");
  if (batchButton) {
    const missing = locations.filter((item) => !(item.imageId || item.thumbUrl)).length;
    batchButton.disabled = Boolean(state.film.busy) || missing === 0;
    batchButton.textContent = missing ? `一键生成场景图（${missing}）` : "场景图都齐了";
  }
  if (!(locations.length || props.length)) {
    $("#film-locations").innerHTML = `<p class="flow-card-empty">还没有场景卡。原文里出现地点后，重新分析或用「补原文段落」会一起扫出来。</p>`;
    $("#film-props").innerHTML = "";
    return;
  }
  const evidenceText = (item) => (item.evidence || []).length ? `原文 S${item.evidence.join(" / S")}` : "";
  const busyIndex = state.film.locSceneBusy;
  $("#film-locations").innerHTML = locations.map((item, index) => {
    const thumb = item.thumbUrl || item.imageUrl || "";
    const isBusy = state.film.busy && Number(busyIndex) === index;
    const sceneImage = thumb
      ? `<div class="film-world-shot"><img src="${escapeAttr(thumb)}" alt="${escapeAttr(item.name || "场景")}" loading="lazy"></div>`
      : `<div class="film-world-shot is-empty"><span>${isBusy ? "正在生成…" : "还没有场景图"}</span></div>`;
    const actionLabel = isBusy
      ? "生成中… ◌"
      : thumb
        ? "重新生成场景图 ↻"
        : item.imageError
          ? "重试生成 ↗"
          : "生成场景图 ↗";
    const shotActions = `<div class="film-world-shot-actions">
      <button type="button" class="text-link" data-film-location-shot="${index}"${state.film.busy ? " disabled" : ""}>${actionLabel}</button>
      ${item.assetId ? `<span class="mini-tag">${escapeHtml(item.assetId)}</span>` : ""}
    </div>`;
    const errorBlock = item.imageError
      ? `<p class="film-world-error" title="${escapeAttr(item.imageError)}">上次生成失败：${escapeHtml(String(item.imageError).slice(0, 220))}</p>`
      : "";
    return `<article class="film-world-card${item.imageError ? " is-failed" : ""}">
      <div class="film-world-head"><b>${escapeHtml(item.name || "未命名场景")}</b><span>${escapeHtml([item.time, item.interiorExterior].filter(Boolean).join(" · "))}</span></div>
      ${sceneImage}
      ${item.description ? `<p>${escapeHtml(item.description)}</p>` : ""}
      ${item.light ? `<small>光线：${escapeHtml(item.light)}</small>` : ""}
      ${item.setDressing ? `<small>陈设：${escapeHtml(item.setDressing)}</small>` : ""}
      ${errorBlock}
      ${shotActions}
      <div class="film-world-foot">${evidenceText(item) ? `<em>${escapeHtml(evidenceText(item))}</em>` : "<span></span>"}<button type="button" class="text-link" data-film-world-edit="location:${index}">编辑 ↗</button></div>
    </article>`;
  }).join("");
  $("#film-props").innerHTML = props.map((item, index) => `
    <article class="film-world-card">
      <div class="film-world-head"><b>${escapeHtml(item.name || "未命名道具")}</b><span>${escapeHtml([item.material, item.color].filter(Boolean).join(" · "))}</span></div>
      ${item.description ? `<p>${escapeHtml(item.description)}</p>` : ""}
      ${item.state ? `<small>状态：${escapeHtml(item.state)}</small>` : ""}
      <div class="film-world-foot">${evidenceText(item) ? `<em>${escapeHtml(evidenceText(item))}</em>` : "<span></span>"}<button type="button" class="text-link" data-film-world-edit="prop:${index}">编辑 ↗</button></div>
    </article>`).join("");
}

export async function generateLocationScene(index) {
  const episode = state.film.episode;
  if (!episode || state.film.busy) return;
  const location = (episode.locations || [])[index];
  if (!location) return;
  const name = location.name || "这个场景";
  const hasImage = Boolean(location.imageId);
  const confirmed = await confirmDialog({
    kicker: "SCENE / IMAGE",
    title: hasImage ? `重新生成「${name}」场景图` : `生成「${name}」场景图`,
    message: hasImage
      ? "会按场景卡的当前描述重出一张空镜，旧图仍留在资产里。消耗 1 次 Seedream 图片额度。继续？"
      : "会按场景卡的描述生成一张空镜（不含人物），并存成可复用的 SCENE 资产。消耗 1 次 Seedream 图片额度。继续？",
    confirmLabel: hasImage ? "重新生成" : "生成场景图",
  });
  if (!confirmed) return;
  state.film.busy = true;
  state.film.locSceneBusy = index;
  state.film.busyLabel = `正在生成场景图「${name}」· 可能需要 30–90 秒`;
  renderFilm();
  try {
    const data = await api(`/api/episodes/${encodeURIComponent(episode.id)}/locations/${index}/scene-image`, {
      method: "POST",
      body: { force: true },
    });
    state.film.episode = data.episode;
    const saved = state.film.episode?.locations?.[index];
    if (saved) delete saved.imageError;
    await Promise.all([loadFilmEpisodes(), refreshStats()]);
    if (data.skipped && !(data.images || []).length) {
      toast(`「${name}」没有生成场景图：${data.skipped}`, "info", 9000);
    } else if (!(data.images || []).length) {
      toast(`「${name}」没有返回图片；场景卡保持原样。`, "error", 9000);
    } else {
      toast(`「${name}」的场景图已生成，可在资产库按「场景卡」筛到。`, "success", 6000);
    }
  } catch (error) {
    // 失败也要留痕：把原因写在场景卡上，按钮变「重试」，不要只闪一下 toast。
    const live = state.film.episode?.locations?.[index];
    if (live) live.imageError = String(error.message || "生成失败");
    toast(`「${name}」场景图生成失败：${error.message}`, "error", 12000);
  } finally {
    state.film.busy = false;
    state.film.locSceneBusy = null;
    state.film.busyLabel = "";
    renderFilm();
  }
}

export async function generateMissingWorldAssets() {
  const episode = state.film.episode;
  if (!episode || state.film.busy) return;
  const locations = episode.locations || [];
  const missing = locations
    .map((item, index) => ({ item, index }))
    .filter(({ item }) => !(item.imageId || item.thumbUrl));
  if (!missing.length) {
    toast("所有场景都已有图了。", "info", 4000);
    return;
  }
  const names = missing.slice(0, 8).map(({ item }) => item.name || "未命名场景");
  const ok = await confirmDialog({
    kicker: "WORLD / BATCH",
    title: `一次性生成 ${missing.length} 张场景图`,
    message: `依次生成：${names.join("、")}${missing.length > 8 ? ` 等 ${missing.length} 个` : ""}。每张约 30–90 秒，共消耗 ${missing.length} 次 Seedream 图片额度；失败的会跳过并记在对应场景卡上。跑的时候请留在这页。`,
    confirmLabel: "开始生成",
  });
  if (!ok) return;
  state.film.busy = true;
  const failed = [];
  let done = 0;
  for (const { item, index } of missing) {
    state.film.locSceneBusy = index;
    state.film.busyLabel = `场景图 ${done + 1}/${missing.length}「${item.name || "未命名"}」· 约 30–90 秒`;
    renderFilm();
    try {
      const data = await api(`/api/episodes/${encodeURIComponent(episode.id)}/locations/${index}/scene-image`, {
        method: "POST",
        body: { force: true },
      });
      if (data.episode) state.film.episode = data.episode;
      if (!(data.images || []).length) {
        failed.push(`${item.name || "未命名"}：${data.skipped || "没有返回图片"}`);
      }
    } catch (error) {
      failed.push(`${item.name || "未命名"}：${error.message}`);
      const live = state.film.episode?.locations?.[index];
      if (live) live.imageError = String(error.message || "生成失败");
    }
    done += 1;
    renderFilm();
  }
  state.film.busy = false;
  state.film.locSceneBusy = null;
  state.film.busyLabel = "";
  try {
    await Promise.all([loadFilmEpisodes(), refreshStats()]);
  } catch {
    // 列表刷新失败不影响已生成的图
  }
  renderFilm();
  if (failed.length) {
    toast(
      `场景图完成 ${done - failed.length}/${missing.length}；失败 ${failed.length} 个：${failed.slice(0, 3).join("；")}`,
      "error",
      14000,
    );
  } else {
    toast(`已完成 ${done} 张场景图，可在资产库「场景卡」里筛到。`, "success", 7000);
  }
}

export function openFilmWorldEditor(kind, index) {
  const episode = state.film.episode;
  if (!episode) return;
  const list = kind === "location" ? (episode.locations || []) : (episode.props || []);
  const item = list[index];
  if (!item) return;
  const isLocation = kind === "location";
  const fields = isLocation
    ? [
        ["name", "名称 / NAME", "牢房"],
        ["time", "时间 / TIME", "雨夜"],
        ["interiorExterior", "内外景 / INT-EXT", "内景"],
        ["light", "光线 / LIGHT", "冷蓝雨光"],
        ["description", "空间与陈设 / DESCRIPTION", "石墙、铁栅、潮湿地面"],
        ["setDressing", "细节道具 / SET DRESSING", "稻草、铁链、破碗"],
      ]
    : [
        ["name", "名称 / NAME", "图鉴"],
        ["material", "材质 / MATERIAL", "半透明纸/光"],
        ["color", "颜色 / COLOR", "青蓝"],
        ["state", "状态 / STATE", "从胸口展开"],
        ["description", "外形 / DESCRIPTION", "青蓝色半透明书册，展开时有墨线工程图"],
      ];
  const body = `<div class="beat-editor">${fields.map(([key, label, placeholder]) => `
    <label><span>${label}</span><input data-world-field="${key}" maxlength="600" value="${escapeAttr(item[key] || "")}" placeholder="${escapeAttr(placeholder)}"></label>`).join("")}</div>`;
  openModal({
    kicker: isLocation ? "WORLD / LOCATION" : "WORLD / PROP",
    title: `编辑${isLocation ? "场景卡" : "道具卡"}「${item.name || "未命名"}」`,
    lede: isLocation ? "场景卡会拼进分镜视频提示词；同一场景的光线、陈设和空间必须保持一致。" : "道具卡会拼进分镜视频提示词；同一道具的外形、材质和颜色不能漂移。",
    body,
    footer: `<span class="foot-note">只改本地项目卡，不调用模型</span><div class="modal-foot-actions"><button type="button" class="button button-ghost" data-modal-close="1">取消</button><button type="button" class="button button-accent" id="world-edit-save">保存</button></div>`,
    onMount: (layer) => {
      $("#world-edit-save", layer)?.addEventListener("click", async () => {
        const patch = { ...item };
        for (const input of $$("[data-world-field]", layer)) {
          patch[input.dataset.worldField] = input.value.trim();
        }
        const nextList = list.map((entry, position) => position === index ? patch : entry);
        try {
          const data = await api(`/api/episodes/${encodeURIComponent(episode.id)}`, {
            method: "PUT",
            body: isLocation ? { locations: nextList } : { props: nextList },
          });
          state.film.episode = data.episode;
          closeModal();
          renderFilm();
          toast(isLocation ? "场景卡已保存。" : "道具卡已保存。", "success", 4000);
        } catch (error) {
          toast(error.message, "error", 5000);
        }
      });
    },
  });
}

export function fillFilmCastPeople() {
  const select = $("#film-cast-add-people");
  if (!select) return;
  const values = [];
  const dimension = (state.taxonomy || []).find((item) => item.name === "人群");
  for (const value of dimension?.values || []) {
    values.push(typeof value === "string" ? value : value.name);
  }
  select.innerHTML = `<option value="">（不分类）</option>` + values
    .map((value) => `<option value="${escapeAttr(value)}">${escapeHtml(value)}</option>`)
    .join("");
}

export function openFilmCastAdd() {
  const panel = $("#film-cast-add");
  if (!panel) return;
  fillFilmCastPeople();
  panel.hidden = false;
  $("#film-cast-add-name")?.focus();
}

export function closeFilmCastAdd() {
  const panel = $("#film-cast-add");
  if (!panel) return;
  panel.hidden = true;
  for (const id of [
    "film-cast-add-name",
    "film-cast-add-form",
    "film-cast-add-formof",
    "film-cast-add-face",
    "film-cast-add-hair",
    "film-cast-add-body",
    "film-cast-add-outfit",
    "film-cast-add-background",
  ]) {
    const input = $(`#${id}`);
    if (input) input.value = "";
  }
  const people = $("#film-cast-add-people");
  if (people) people.value = "";
}

export async function submitFilmCastAdd() {
  const episode = state.film.episode;
  if (!episode || state.film.busy) return;
  const name = ($("#film-cast-add-name")?.value || "").trim();
  if (!name) {
    toast("先填角色名。", "error", 4000);
    $("#film-cast-add-name")?.focus();
    return;
  }
  const body = {
    name,
    people: [$("#film-cast-add-people")?.value || ""].filter(Boolean),
    formLabel: ($("#film-cast-add-form")?.value || "").trim(),
    formOf: ($("#film-cast-add-formof")?.value || "").trim(),
    face: ($("#film-cast-add-face")?.value || "").trim(),
    hair: ($("#film-cast-add-hair")?.value || "").trim(),
    body: ($("#film-cast-add-body")?.value || "").trim(),
    outfit: ($("#film-cast-add-outfit")?.value || "").trim(),
    background: ($("#film-cast-add-background")?.value || "").trim(),
  };
  state.film.busy = true;
  state.film.busyLabel = "正在添加角色…";
  renderFilm();
  try {
    const data = await api(`/api/episodes/${encodeURIComponent(episode.id)}/cast`, { method: "POST", body });
    state.film.episode = data.episode;
    const label = body.formOf && body.formLabel ? `${body.formOf}·${body.formLabel}` : name;
    closeFilmCastAdd();
    toast(`已添加「${label}」到角色表。`, "success", 5000);
  } catch (error) {
    toast(error.message, "error", 6000);
  } finally {
    state.film.busy = false;
    state.film.busyLabel = "";
    renderFilm();
  }
}

export async function removeFilmCastMember(index) {
  const episode = state.film.episode;
  if (!episode || state.film.busy) return;
  const member = (episode.cast || [])[index];
  if (!member) return;
  const ok = await confirmDialog({
    kicker: "CAST / 移除角色",
    title: `从角色表移除「${member.name}」？`,
    message: "只影响这个漫剧项目的选角，不会删除人物卡库里的卡；该角色在节拍和分镜里的引用会一起清掉，已经生成的视频不受影响。",
    confirmLabel: "移除",
    danger: true,
  });
  if (!ok) return;
  state.film.busy = true;
  state.film.busyLabel = "正在移除角色…";
  renderFilm();
  try {
    const data = await api(`/api/episodes/${encodeURIComponent(episode.id)}/cast/${index}`, { method: "DELETE" });
    state.film.episode = data.episode;
    toast(`已移除「${member.name}」。`, "info", 4000);
  } catch (error) {
    toast(error.message, "error", 6000);
  } finally {
    state.film.busy = false;
    state.film.busyLabel = "";
    renderFilm();
  }
}

export function renderFilmScenes(episode) {
  const container = $("#film-scenes");
  if (!container) return;
  const allScenes = (episode.scenes || []).filter((scene) => !scene.trashed);
  const pageCount = Math.max(1, Math.ceil(allScenes.length / state.film.pageSize));
  state.film.page = Math.max(0, Math.min(state.film.page, pageCount - 1));
  const start = state.film.page * state.film.pageSize;
  const scenes = allScenes.slice(start, start + state.film.pageSize);
  const selected = allScenes.filter((scene) => scene.selected).length;
  $("#film-scene-count-label").textContent = `${selected}/${allScenes.length} SELECTED`;
  const pageLabel = $("#film-page-label");
  if (pageLabel) pageLabel.textContent = `${state.film.page + 1} / ${pageCount}`;
  const prev = $("#film-page-prev");
  const next = $("#film-page-next");
  if (prev) prev.disabled = state.film.page <= 0 || state.film.busy || state.film.polling;
  if (next) next.disabled = state.film.page >= pageCount - 1 || state.film.busy || state.film.polling;
  if (!scenes.length) {
    container.innerHTML = `<p class="film-history-empty">${allScenes.length ? "这一页没有镜头。" : "还没有分镜。先确认节拍并拆镜头。"}</p>`;
    return;
  }
  const locked = state.film.busy || state.film.polling || filmPendingScenes(episode).length > 0;
  container.innerHTML = scenes.map((scene) => {
    const status = scene.status || "draft";
    const classes = [
      "film-scene-card",
      status === "succeeded" ? "is-succeeded" : "",
      status === "failed" ? "is-failed" : "",
      scene.selected ? "" : "is-unselected",
    ].filter(Boolean).join(" ");
    const video = scene.videoUrl
      ? `<div class="film-scene-video"><video controls preload="metadata" src="${escapeAttr(scene.videoUrl)}"></video></div>`
      : "";
    const copyrightBlocked = status === "failed" && /copyright|版权|IP/i.test(scene.error || "");
    const error = scene.error ? `<span class="scene-error">${escapeHtml(scene.error)}</span>` : `<span>${scene.referenceImageIds?.length || 0} 个身份参考</span>`;
    const retry = status === "failed"
      ? `<button type="button" class="film-scene-retry" data-film-retry-scene="${escapeAttr(scene.id)}">重试本场 ↗</button>`
      : status === "succeeded"
        ? `<button type="button" class="film-scene-retry" data-film-retry-scene="${escapeAttr(scene.id)}" data-film-force="1">重生成本场 ↗</button>`
        : `<span>${scene.videoUrl ? "CLIP SAVED" : "NO CLIP"}</span>`;
    const help = copyrightBlocked
      ? `<div class="film-scene-help">内容审核拦截通常来自可识别的作品/标志性设定。先改写这一场的动作和特效，删掉作品名、台词与过具体的设定，再重试；单纯重复提交通常仍会被拦。</div>`
      : "";
    const inspect = `<button type="button" class="film-scene-inspect" data-film-shot-inspect="${escapeAttr(scene.id)}">镜头语言 ↗</button>`;
    const stagingIssues = Array.isArray(scene.stagingIssues) ? scene.stagingIssues : [];
    const stagingBadge = stagingIssues.length
      ? `<button type="button" class="film-scene-staging${stagingIssues.some((issue) => issue.level === "error") ? " is-error" : ""}" data-film-shot-inspect="${escapeAttr(scene.id)}" title="${escapeAttr(stagingIssues.map((issue) => issue.message).join("\n"))}">构图 ${stagingIssues.length}</button>`
      : "";
    const graphicLayer = scene.graphicLayer && typeof scene.graphicLayer === "object" ? scene.graphicLayer : null;
    const graphicBadge = graphicLayer
      ? `<button type="button" class="film-scene-staging is-graphic" data-film-graphic-off="${escapeAttr(scene.id)}" title="${escapeAttr(`图形层 · ${graphicLayer.type || "layer"} · ${graphicLayer.imageId || ""} · 合成时自动叠加；点击摘下`)}">图形 ${escapeHtml(String(graphicLayer.type || "layer"))}</button>`
      : "";
    const keyframe = `<button type="button" class="film-scene-inspect" data-film-keyframes="${escapeAttr(scene.id)}">关键帧 ${scene.keyframeImageIds?.length || 0} ↗</button>`;
    const styleChip = scene.styleStale
      ? `<span class="mini-tag is-stale" title="这组关键帧是按旧画风出的；重出关键帧就会换成新画风">旧画风</span>`
      : "";
    const refPack = scene.referencePack && typeof scene.referencePack === "object" ? scene.referencePack : null;
    const candidateReview = scene.candidateReview && typeof scene.candidateReview === "object" ? scene.candidateReview : null;
    const refPackStale = Boolean(
      refPack && candidateReview?.packFingerprint && candidateReview.packFingerprint !== refPack.fingerprint
    );
    const refPackChip = refPack || candidateReview
      ? `<span class="mini-tag${refPackStale ? " is-stale" : ""}" title="${escapeAttr(
          `参考包 ${refPack?.id || "未保存"}${refPackStale ? " · 候选评审基于旧绑定" : ""}${
            candidateReview ? ` · 评审 ${candidateReview.counts?.total || 0} 张 · 建议 ${candidateReview.recommendation?.action || "?"}` : ""
          }`
        )}">参考包${refPack?.id ? ` ${escapeHtml(String(refPack.id).slice(3))}` : ""}${candidateReview?.best ? ` · ${escapeHtml(String(candidateReview.best.grade || "?"))}` : ""}</span>`
      : "";
    const sceneKeyframes = Array.isArray(scene.keyframes)
      ? scene.keyframes.slice().sort((a, b) => Number(a.order || 0) - Number(b.order || 0))
      : [];
    const keyframeStrip = sceneKeyframes.length
      ? `<div class="film-scene-keyframes">${sceneKeyframes
          .map((kf) => {
            const role = String(kf.role || "event");
            const roleLabel =
              role === "first" ? "首帧" : role === "last" ? "尾帧" : `E${Number(kf.order || 0)}`;
            const thumb = kf.thumbUrl || kf.imageUrl || "";
            const eventText = String(kf.event || "").trim() || "（未写事件）";
            return `<button type="button" class="film-kf-chip${
              role === "first" ? " is-first" : ""
            }" data-film-keyframes="${escapeAttr(scene.id)}" title="${escapeAttr(
              `${roleLabel} · ${eventText}`
            )}">
              ${thumb ? `<img src="${escapeAttr(thumb)}" alt="">` : `<span class="film-kf-empty">空</span>`}
              <span class="film-kf-label">${escapeHtml(roleLabel)}</span>
              <span class="film-kf-event">${escapeHtml(eventText)}</span>
            </button>`;
          })
          .join("")}</div>`
      : "";
    const hasScript = Boolean(scene.script);
    const hasVideoPrompt = Boolean(scene.videoPrompt);
    const takes = (episode.takes || []).filter(
      (take) => take.status === "active" && take.sceneId === scene.id
    );
    const takeBlock = takes.length
      ? `<div class="film-scene-takes"><span class="film-takes-label">TAKES / 成片</span>${takes.map((take) => `<div class="film-take-chip${String(take.id) === String(scene.primaryTakeId) ? " is-primary" : ""}" draggable="true" data-film-take="${escapeAttr(take.id)}" title="成片 ID ${escapeAttr(take.id)} · 点击设为主成片 · 拖动到其他镜头改映射"><span class="film-take-id">${escapeHtml(String(take.id))}</span>${String(take.id) === String(scene.primaryTakeId) ? `<b>主</b>` : ""}</div>`).join("")}</div>`
      : "";
    const scriptBlock = hasScript
      ? `<details class="film-scene-script"><summary>剧本 / SCRIPT <span>点击展开编辑</span></summary><textarea data-film-scene-script="${escapeAttr(scene.id)}" rows="7"${locked ? " disabled" : ""} aria-label="剧本提示词">${escapeHtml(scene.script || "")}</textarea></details>`
      : "";
    const dialogue = (scene.dialogue || []).filter((item) => item?.speaker && item?.line);
    const dialogueBlock = dialogue.length
      ? `<div class="film-scene-dialogue"><span class="film-scene-dialogue-label">DIALOGUE / 对白 <em>需开启声音</em></span>${dialogue.map((item) => `<p><b>${escapeHtml(item.speaker)}</b>${item.delivery ? `（${escapeHtml(item.delivery)}）` : ""}：${escapeHtml(item.line)}</p>`).join("")}</div>`
      : "";
    const narrationBlock = scene.narration
      ? `<div class="film-scene-narration"><span class="film-scene-narration-label">NARRATION / 旁白 <em>后期配音 · 已进字幕</em></span><p>${escapeHtml(scene.narration)}</p></div>`
      : "";
    return `<article class="${classes}" data-film-scene-card="${escapeAttr(scene.id)}" data-film-scene-drop="${escapeAttr(scene.id)}">
      <div class="film-scene-head">
        <button type="button" class="film-scene-drag" draggable="true" data-film-scene-drag="${escapeAttr(scene.id)}" title="拖动镜头到下方回收站">⋮⋮</button>
        <label class="film-scene-check"><input type="checkbox" data-film-scene-selected="${escapeAttr(scene.id)}"${scene.selected ? " checked" : ""}${locked ? " disabled" : ""} aria-label="选择该分镜"></label>
        <span class="film-scene-seq">S.${pad(scene.index, 2)}</span>
        <span class="film-scene-serial">${escapeHtml(String(scene.serial || "—"))}</span>
        <input class="film-scene-title" data-film-scene-title="${escapeAttr(scene.id)}" maxlength="40" value="${escapeAttr(scene.title || "")}"${locked ? " disabled" : ""} aria-label="分镜标题">
        <span class="film-scene-time" title="${escapeAttr(scene.durationReason || "")}">${Number(scene.duration) || 5}s</span>
        ${filmStatusPill(status)}
        ${stagingBadge}
        ${graphicBadge}
        ${styleChip}
        ${refPackChip}
      </div>
      <div class="film-scene-characters">${(scene.characters || []).map((name) => `<span>@${escapeHtml(name)}</span>`).join("")}${hasScript ? `<span class="film-script-badge">SCRIPT</span>` : ""}</div>
      ${(() => {
        const tags = [];
        if (scene.sceneAssetId) tags.push(`SCN ${scene.sceneAssetId}`);
        for (const propId of scene.propAssetIds || []) tags.push(`PRP ${propId}`);
        for (const ref of scene.castRefs || []) {
          if (ref.characterId) tags.push(`${ref.characterId}${ref.lookId ? ` / ${ref.lookId}` : ""}`);
        }
        if (scene.styleId) tags.push(`STYLE ${scene.styleId}`);
        if (scene.lutId) tags.push(scene.lutId);
        if (scene.keyframeImageId) tags.push("KF LOCKED");
        if (scene.poseId) tags.push(`POSE ${scene.poseId}`);
        return tags.length ? `<div class="film-scene-assets">${tags.map((tag) => `<span>${escapeHtml(tag)}</span>`).join("")}</div>` : "";
      })()}
      ${keyframeStrip}
      ${takeBlock}
      ${dialogueBlock}
      <div class="film-scene-prompt-label">${hasScript || hasVideoPrompt ? "VIDEO PROMPT / 视频提示词" : "SCENE PROMPT / 分镜提示词"}</div>
      <textarea class="film-scene-prompt" data-film-scene-prompt="${escapeAttr(scene.id)}" rows="3"${locked ? " disabled" : ""} aria-label="${hasScript || hasVideoPrompt ? "视频提示词" : "分镜提示词"}">${escapeHtml(scene.videoPrompt || scene.prompt || "")}</textarea>
      ${scriptBlock}
      ${narrationBlock}
      <div class="film-scene-foot">${error}<div class="film-scene-foot-actions"><button type="button" class="film-scene-mini" data-film-scene-pose="${escapeAttr(scene.id)}">姿势</button><button type="button" class="film-scene-mini" data-film-scene-graphic="${escapeAttr(scene.id)}" title="按这一拍原文里的字段/公文/头条，画一块程序图层（不出生图费用）">${graphicLayer ? "重画图形" : "图形层"}</button>${inspect}${keyframe}${retry}</div></div>
      ${help}
      ${video}
    </article>`;
  }).join("");
}

export function renderFilmTrash(episode) {
  const list = $("#film-trash-list");
  const count = $("#film-trash-count");
  if (!list || !count) return;
  const takes = (episode.takes || []).filter((take) => take.status === "trash");
  const scenes = (episode.scenes || []).filter((scene) => scene.trashed);
  count.textContent = String(takes.length + scenes.length);
  if (!takes.length && !scenes.length) {
    list.innerHTML = `<p class="film-trash-empty">把成片或镜头拖到这里；文件会保留，可还原。</p>`;
    return;
  }
  const sceneTitle = (id) => (episode.scenes || []).find((scene) => scene.id === id)?.title || "未知镜头";
  list.innerHTML = [
    ...takes.map((take) => `<div class="film-trash-item"><span class="film-trash-kind">TAKE</span><span class="film-trash-copy"><b>${escapeHtml(String(take.id))}</b><small>${escapeHtml(sceneTitle(take.trashedFromSceneId))}</small></span><button type="button" class="text-link" data-film-restore-take="${escapeAttr(take.id)}">还原</button></div>`),
    ...scenes.map((scene) => `<div class="film-trash-item"><span class="film-trash-kind">SHOT</span><span class="film-trash-copy"><b>S.${pad(scene.index, 2)}</b><small>${escapeHtml(scene.title || "未命名")}</small></span><button type="button" class="text-link" data-film-restore-scene="${escapeAttr(scene.id)}">还原</button></div>`),
  ].join("");
}

export async function reloadFilmMutation(promise, message) {
  try {
    const data = await promise;
    state.film.episode = data.episode;
    state.film.dirty = false;
    renderFilm();
    toast(message, "success", 4500);
  } catch (error) {
    toast(error.message, "error", 6000);
  }
}

export async function attachFilmGraphicLayer(sceneId) {
  const episode = state.film.episode;
  if (!episode || !sceneId) return;
  let data;
  try {
    data = await api(`/api/episodes/${encodeURIComponent(episode.id)}/scenes/${encodeURIComponent(sceneId)}/graphic`);
  } catch (error) {
    toast(error.message, "error", 6000);
    return;
  }
  const blocks = data.blocks || [];
  if (!blocks.length) {
    toast("这一拍的原文里没有可程序制图的内容（字段块 / 公文 / 头条）。", "info", 6500);
    return;
  }
  if (blocks.length === 1) return submitFilmGraphic(sceneId, 0);
  return openFilmGraphicPicker(sceneId, blocks, data.current);
}

export function submitFilmGraphic(sceneId, blockIndex) {
  const episode = state.film.episode;
  if (!episode) return;
  return reloadFilmMutation(
    api(`/api/episodes/${encodeURIComponent(episode.id)}/scenes/${encodeURIComponent(sceneId)}/graphic`, {
      method: "POST",
      body: { blockIndex },
    }),
    "图形层已挂上，合成这一集时会自动叠进画面。"
  );
}

export function openFilmGraphicPicker(sceneId, blocks, current) {
  const initial = Number.isInteger(current) && current >= 0 && current < blocks.length ? current : 0;
  const rows = blocks.map((block, index) => `
    <label class="graphic-pick${index === initial ? " is-on" : ""}">
      <input type="radio" name="graphic-block" value="${index}"${index === initial ? " checked" : ""}>
      <span class="graphic-pick-type">${escapeHtml(String(block.type || ""))}</span>
      <span class="graphic-pick-range">S${block.range?.[0] ?? "?"}–S${block.range?.[1] ?? "?"} · ${Math.round(Number(block.confidence || 0) * 100)}%</span>
      <span class="graphic-pick-preview">${escapeHtml(String(block.preview || ""))}</span>
    </label>`).join("");
  openModal({
    kicker: "GRAPHIC LAYER / 程序图层",
    title: `选一块来画`,
    lede: `这一拍的原文里有 ${blocks.length} 块可以程序制图的内容。选中的那一块会画成图层，挂到这一镜上；合成时自动叠加。`,
    body: `<div class="graphic-pick-list">${rows}</div>`,
    footer: `<span class="foot-note">本地渲染，不出生图费用；改数值重画即可</span>
      <div class="modal-foot-actions">
        <button type="button" class="button button-ghost" data-modal-close="1">取消</button>
        <button type="button" class="button button-accent" id="graphic-pick-ok">画这一块</button>
      </div>`,
    onMount: (layer) => {
      layer.querySelectorAll(".graphic-pick input").forEach((input) => {
        input.addEventListener("change", () => {
          layer.querySelectorAll(".graphic-pick").forEach((node) => node.classList.remove("is-on"));
          input.closest(".graphic-pick")?.classList.add("is-on");
        });
      });
      layer.querySelector("#graphic-pick-ok")?.addEventListener("click", async (event) => {
        event.preventDefault();
        const picked = layer.querySelector(".graphic-pick input:checked");
        const blockIndex = picked ? Number(picked.value) : initial;
        closeModal();
        await submitFilmGraphic(sceneId, blockIndex);
      });
    },
  });
}

export async function detachFilmGraphicLayer(sceneId) {
  const episode = state.film.episode;
  if (!episode || !sceneId) return;
  const confirmed = await confirmDialog({
    kicker: "GRAPHIC LAYER",
    title: "摘下这一镜的图形层",
    message: "只移除镜头上的图层记录，图片还在库里。合成会回到原片。继续？",
    confirmLabel: "摘下",
  });
  if (!confirmed) return;
  return reloadFilmMutation(
    api(`/api/episodes/${encodeURIComponent(episode.id)}/scenes/${encodeURIComponent(sceneId)}/graphic`, {
      method: "DELETE",
    }),
    "图形层已摘下。"
  );
}

export function mapTake(takeId, sceneId) {
  const episode = state.film.episode;
  if (!episode) return;
  return reloadFilmMutation(
    api(`/api/episodes/${encodeURIComponent(episode.id)}/takes/${encodeURIComponent(takeId)}/map`, {
      method: "POST",
      body: { sceneId },
    }),
    "成片映射已更新。"
  );
}

export function trashTake(takeId) {
  const episode = state.film.episode;
  if (!episode) return;
  return reloadFilmMutation(
    api(`/api/episodes/${encodeURIComponent(episode.id)}/takes/${encodeURIComponent(takeId)}/trash`, {
      method: "POST", body: {},
    }),
    "成片已移入废片回收站。"
  );
}

export function restoreTrash(kind, id) {
  const episode = state.film.episode;
  if (!episode) return;
  return reloadFilmMutation(
    api(`/api/episodes/${encodeURIComponent(episode.id)}/${kind === "take" ? "takes" : "scenes"}/${encodeURIComponent(id)}/restore`, {
      method: "POST", body: {},
    }),
    "已从回收站还原。"
  );
}

export function trashScene(sceneId) {
  const episode = state.film.episode;
  if (!episode) return;
  return reloadFilmMutation(
    api(`/api/episodes/${encodeURIComponent(episode.id)}/scenes/${encodeURIComponent(sceneId)}/trash`, {
      method: "POST", body: {},
    }),
    "镜头及其成片已移入废片回收站。"
  );
}

export function primaryTake(takeId) {
  const episode = state.film.episode;
  if (!episode) return;
  return reloadFilmMutation(
    api(`/api/episodes/${encodeURIComponent(episode.id)}/takes/${encodeURIComponent(takeId)}/primary`, {
      method: "POST", body: {},
    }),
    "已切换主成片。"
  );
}

export function reorderScenes(draggedId, targetId) {
  const episode = state.film.episode;
  if (!episode || draggedId === targetId) return;
  const active = (episode.scenes || []).filter((scene) => !scene.trashed);
  const ids = active.map((scene) => scene.id);
  const from = ids.indexOf(draggedId);
  const to = ids.indexOf(targetId);
  if (from < 0 || to < 0) return;
  ids.splice(from, 1);
  ids.splice(to, 0, draggedId);
  return reloadFilmMutation(
    api(`/api/episodes/${encodeURIComponent(episode.id)}/scenes/reorder`, {
      method: "POST",
      body: { sceneIds: ids },
    }),
    "镜头顺序已更新。"
  );
}

export function renderFilmFinal(episode) {
  const player = $("#film-final-player");
  if (!player) return;
  if (!episode.finalVideoUrl) {
    player.innerHTML = `<div class="film-final-empty"><span>FINAL CUT</span><h4>还没有合成成片</h4><p>先在「06 视频」卡里把选中镜头生成完，回到这张卡点「合成漫剧」；本机 ffmpeg 拼接，不调用云端。</p></div>`;
    return;
  }
  $("#film-final-duration").textContent = `约 ${episode.finalDuration || "—"} 秒 · ${episode.scenes?.filter((scene) => scene.selected).length || 0} 场`;
  player.innerHTML = `<video controls preload="metadata" src="${escapeAttr(episode.finalVideoUrl)}"></video>
    <div class="film-final-note"><span>LOCAL FFMPEG CUT · ${escapeHtml(episode.ratio || "16:9")} · 24 FPS · ${episode.finalHasAudio ? "AUDIO" : "SILENT"}</span><a href="${escapeAttr(episode.finalVideoUrl)}" download>下载 MP4 ↗</a></div>`;
}

export function renderFilmStagebar(episode) {
  const stagebar = $("#film-stagebar");
  if (!stagebar) return;
  const cast = episode.cast || [];
  const ready = cast.filter((member) => member.status === "ready").length;
  const stale = cast.filter((member) => member.styleStale).length;
  const selectedScenes = (episode.scenes || []).filter((scene) => scene.selected && !scene.trashed);
  const succeeded = selectedScenes.filter((scene) => scene.status === "succeeded").length;
  const pending = filmPendingScenes(episode).length;
  const notReady = cast.filter((member) => member.status !== "ready" || member.styleStale).length;
  const remaining = selectedScenes.filter((scene) => !["succeeded", "queued", "running"].includes(scene.status)).length;
  const missingRefs = selectedScenes.some((scene) =>
    (scene.characters || []).some((name) => {
      const member = cast.find((item) => item.name === name);
      return !member || !member.referenceImageId || member.styleStale;
    })
  );
  const canCompose = selectedScenes.length > 0 && selectedScenes.every((scene) => scene.status === "succeeded");
  const busy = state.film.busy || state.film.polling;
  const busyLabel = String(state.film.busyLabel || "");
  markFilmBusy(busyLabel);
  const progress = busyLabel
    ? busyLabel
    : state.film.polling
      ? "正在查询分镜任务状态…"
      : `角色 ${ready}/${cast.length} 就绪${stale ? ` · ${stale} 个画风待重做` : ""} · 分镜 ${succeeded}/${selectedScenes.length} 已完成 · ${episode.finalVideoUrl ? "成片已合成" : "成片未合成"}`;
  const progressEl = $("#film-progress");
  if (busyLabel) {
    // 计时交给 1s 的 interval 刷，别为了走秒重渲染整块
    progressEl.innerHTML = `${escapeHtml(busyLabel)}<span class="film-busy-timer" id="film-busy-timer"></span>`;
  } else {
    progressEl.textContent = progress;
  }
  progressEl.classList.toggle("is-active", Boolean(state.film.busy || state.film.polling || pending));
  const prepare = $("#film-prepare");
  if (prepare) {
    prepare.textContent = notReady ? `准备/重做角色参考（${notReady}）` : "角色参考已就绪";
    prepare.disabled = busy || notReady === 0;
  }
  const generate = $("#film-generate");
  if (generate) {
    generate.innerHTML = pending
      ? `生成中…（${pending}） <span>◌</span>`
      : `生成待生成（${remaining}） <span>↗</span>`;
    generate.disabled = busy || pending > 0 || remaining === 0 || missingRefs;
    generate.title = !selectedScenes.length
      ? "先在「05 分镜」卡里勾选镜头"
      : missingRefs
        ? "先按当前画风准备所有出场角色的参考图"
        : "生成所有「已勾选且未完成」的镜头；每一条都会产生 Seedance 调用费用";
  }
  const compose = $("#film-compose");
  if (compose) {
    compose.disabled = busy || !canCompose;
    compose.title = canCompose
      ? "用本机 ffmpeg 把已生成分镜合成一段视频"
      : selectedScenes.length
        ? "所有选中分镜都生成完成后才能合成"
        : "先在「05 分镜」卡里勾选镜头";
  }
  $("#film-save").disabled = state.film.busy || state.film.polling;
  const scriptify = $("#film-scriptify");
  if (scriptify) scriptify.disabled = state.film.busy || state.film.polling;
  const audioToggle = $("#film-audio-toggle");
  if (audioToggle) {
    audioToggle.checked = Boolean(episode.audio);
    audioToggle.disabled = state.film.busy || state.film.polling;
  }
  const resolutionSelect = $("#film-resolution");
  if (resolutionSelect) {
    resolutionSelect.value = episode.videoResolution === "1080p" ? "1080p" : "720p";
    resolutionSelect.disabled = state.film.busy || state.film.polling;
  }
}

export async function setFilmAudio(enabled) {
  const episode = state.film.episode;
  if (!episode || state.film.busy || state.film.polling) return;
  try {
    const data = await api(`/api/episodes/${encodeURIComponent(episode.id)}`, {
      method: "PUT",
      body: { audio: Boolean(enabled) },
    });
    state.film.episode = data.episode;
    renderFilm();
    toast(enabled ? "已开启声音：只影响之后生成的分镜。" : "已关闭声音：只影响之后生成的分镜。", "info", 5000);
  } catch (error) {
    toast(error.message, "error", 5000);
    renderFilm();
  }
}

export async function setFilmResolution(resolution) {
  const episode = state.film.episode;
  if (!episode || state.film.busy || state.film.polling) return;
  try {
    const data = await api(`/api/episodes/${encodeURIComponent(episode.id)}`, {
      method: "PUT",
      body: { videoResolution: resolution === "1080p" ? "1080p" : "720p" },
    });
    state.film.episode = data.episode;
    renderFilm();
    toast(
      resolution === "1080p"
        ? "已切到 1080p：之后生成的分镜和合成成片按 1080p 目标；已有片段不会自动重生成。"
        : "已切到 720p：之后生成的分镜按 720p。",
      "info",
      5500,
    );
  } catch (error) {
    toast(error.message, "error", 5000);
    renderFilm();
  }
}

export function filmAnimaticInfo(episode) {
  const current = state.film.animatic;
  if (!current || !episode) return null;
  if (String(current.episodeId || "") !== String(episode.id || "")) return null;
  return current;
}

export function filmPrevisInfo(episode) {
  const current = state.film.previs;
  if (!current || !episode) return null;
  if (String(current.episodeId || "") !== String(episode.id || "")) return null;
  return current;
}

export function chooseFilmStage(episode) {
  if (!episode) return "chapter";
  if (episode.finalVideoUrl) return "final";
  const beats = episode.beats || [];
  const scenes = episode.scenes || [];
  const missingDirector = beats.some((beat) => !beat.director);
  const missingShots = beats.some((beat) => !(beat.sceneIds || []).length);
  if (!beats.length) return "plan";
  if (missingDirector) return "director";
  if (!scenes.length || missingShots) return "shots";
  const animatic = filmAnimaticInfo(episode);
  const animaticRequired = animatic ? Boolean(animatic.required) : Boolean(episode.requireAnimaticConfirm);
  if (!animatic) return animaticRequired ? "animatic" : "video";
  if (!animatic.confirmed && (animaticRequired || ["ready", "stale"].includes(animatic.status))) {
    return "animatic";
  }
  return "video";
}

export const FLOW_CARDS = [
  { id: "chapter", stage: "chapter", name: "原文", sub: "CHAPTER · 章节正文与分段", seq: "00" },
  { id: "beats", stage: "plan", name: "拆节拍", sub: "BEATS · 原文 → 可确认的叙事节拍表", seq: "01" },
  { id: "director", stage: "director", name: "导演计划", sub: "DIRECTOR · 每拍 coverage / mustNotDo", seq: "02" },
  { id: "cast", stage: "cast", name: "角色资产", sub: "CAST · 身份码与定妆参考图", seq: "03" },
  { id: "world", stage: "world", name: "世界资产", sub: "WORLD · 场景卡 / 道具卡 / 空镜底图", seq: "04" },
  { id: "shots", stage: "shots", name: "分镜", sub: "SHOTS · 镜头语言、提示词与关键帧", seq: "05" },
  { id: "animatic", stage: "animatic", name: "预演", sub: "ANIMATIC + 3D 白模片场 · 零成本预演与付费前确认", seq: "06" },
  { id: "voice", stage: "voice", name: "声音", sub: "VOICE · 台词时长 / TTS 预演", seq: "07" },
  { id: "video", stage: "video", name: "视频", sub: "VIDEO · Seedance 生成与成片条", seq: "08" },
  { id: "final", stage: "final", name: "成片", sub: "FINAL · 本地合成与质量门禁", seq: "09" },
];

export const FLOW_CARD_BY_STAGE = FLOW_CARDS.reduce((map, card) => {
  map[card.stage] = card.id;
  return map;
}, {});

export const FLOW_STAGES = ["chapter", "plan", "director", "cast", "world", "shots", "animatic", "voice", "video", "final"];

export const FLOW_SNAP_LAYOUTS = {
  left: { x: 0, y: 0, w: 0.5, h: 1, label: "左半屏" },
  right: { x: 0.5, y: 0, w: 0.5, h: 1, label: "右半屏" },
  tl: { x: 0, y: 0, w: 0.5, h: 0.5, label: "左上" },
  tr: { x: 0.5, y: 0, w: 0.5, h: 0.5, label: "右上" },
  bl: { x: 0, y: 0.5, w: 0.5, h: 0.5, label: "左下" },
  br: { x: 0.5, y: 0.5, w: 0.5, h: 0.5, label: "右下" },
  max: { x: 0, y: 0, w: 1, h: 1, label: "全屏" },
};

export const FLOW_SNAP_GAP = 8;

export let flowWindowZ = 500;

export let flowDrag = null;

export let flowLayoutTimer = null;

export function flowDesktop() { return $("#film-workspace"); }

export function flowLayer() { return $("#film-window-layer"); }

export function flowWindowNode(cardId) { return document.querySelector(`[data-flow-window="${cardId}"]`); }

export function flowBodyNode(cardId) { return document.querySelector(`[data-flow-body="${cardId}"]`); }

export function flowCardDef(cardId) { return FLOW_CARDS.find((card) => card.id === cardId); }

export function flowCardOpen(cardId) { return Boolean(flowWindowNode(cardId)); }

export function flowDesktopRect() {
  const node = flowDesktop();
  return node ? node.getBoundingClientRect() : null;
}

export function flowLayoutRect(key) {
  const box = flowDesktopRect();
  const layout = FLOW_SNAP_LAYOUTS[key];
  if (!box || !layout) return null;
  const g = FLOW_SNAP_GAP;
  const x = Math.round(box.width * layout.x) + (layout.x > 0 ? g / 2 : g);
  const y = Math.round(box.height * layout.y) + (layout.y > 0 ? g / 2 : g);
  const w = Math.round(box.width * layout.w) - (layout.x > 0 ? g / 2 : g) - (layout.x + layout.w >= 1 ? g : g / 2);
  const h = Math.round(box.height * layout.h) - (layout.y > 0 ? g / 2 : g) - (layout.y + layout.h >= 1 ? g : g / 2);
  return { x, y, w: Math.max(240, w), h: Math.max(180, h) };
}

export function clampFlowRect(rect) {
  const box = flowDesktopRect();
  if (!box) return rect;
  const w = Math.max(260, Math.min(rect.w, box.width - 12));
  const h = Math.max(200, Math.min(rect.h, box.height - 12));
  return {
    w,
    h,
    x: Math.max(6, Math.min(rect.x, box.width - w - 6)),
    y: Math.max(6, Math.min(rect.y, box.height - h - 6)),
  };
}

export function placeFlowWindow(cardId, rect) {
  const win = flowWindowNode(cardId);
  if (!win) return;
  const next = clampFlowRect(rect);
  win.style.left = `${Math.round(next.x)}px`;
  win.style.top = `${Math.round(next.y)}px`;
  win.style.width = `${Math.round(next.w)}px`;
  win.style.height = `${Math.round(next.h)}px`;
}

export function flowDefaultWindowRect() {
  const box = flowDesktopRect();
  if (!box) return { x: 40, y: 40, w: 720, h: 460 };
  const w = Math.min(Math.max(box.width * 0.74, 520), 1080);
  const h = Math.min(Math.max(w * 0.5625, 360), box.height * 0.86);
  const count = flowLayer()?.children.length || 0;
  const shift = (count % 6) * 26;
  return {
    x: Math.max(10, (box.width - w) / 2 - 50 + shift),
    y: Math.max(10, Math.min((box.height - h) / 2 + shift, box.height - h - 10)),
    w,
    h,
  };
}

export function bringFlowWindowToFront(cardId) {
  const win = flowWindowNode(cardId);
  if (!win) return;
  flowWindowZ += 1;
  win.style.zIndex = String(flowWindowZ);
  for (const node of document.querySelectorAll(".flow-window")) {
    node.classList.toggle("is-front", node === win);
  }
}

export function updateFlowWindowMeta(cardId) {
  const win = flowWindowNode(cardId);
  const tile = flowTileNode(cardId);
  if (!win || !tile) return;
  const tileCount = tile.querySelector(".flow-tile-count");
  const tilePill = tile.querySelector(".flow-pill");
  const countNode = win.querySelector(`[data-flow-window-count="${cardId}"]`);
  const pillNode = win.querySelector(`[data-flow-window-pill="${cardId}"]`);
  if (countNode && tileCount) countNode.textContent = tileCount.textContent;
  if (pillNode && tilePill) {
    pillNode.textContent = tilePill.textContent;
    if (tilePill.dataset.tone) pillNode.dataset.tone = tilePill.dataset.tone;
    else delete pillNode.dataset.tone;
  }
  win.dataset.next = tile.dataset.next || "false";
}

export function updateFlowWindowPositions() {
  for (const card of FLOW_CARDS) {
    const win = flowWindowNode(card.id);
    if (!win) continue;
    if (win.dataset.snap) {
      applyFlowSnap(card.id, win.dataset.snap, { keepPrev: true });
    } else {
      placeFlowWindow(card.id, {
        x: win.offsetLeft,
        y: win.offsetTop,
        w: win.offsetWidth,
        h: win.offsetHeight,
      });
    }
  }
  drawFlowLinks();
}

export function scheduleFlowLayoutSync() {
  window.clearTimeout(flowLayoutTimer);
  flowLayoutTimer = window.setTimeout(updateFlowWindowPositions, 140);
}

export function openFlowWindow(cardId) {
  const desktop = flowDesktop();
  const layer = flowLayer();
  const def = flowCardDef(cardId);
  const body = flowBodyNode(cardId);
  if (!desktop || !layer || !def || !body) return;
  if (cardId === "animatic") {
    refreshFilmAnimatic();
    refreshFilmPrevis();
  }
  const existing = flowWindowNode(cardId);
  if (existing) {
    bringFlowWindowToFront(cardId);
    return;
  }
  const win = document.createElement("article");
  win.className = "flow-window";
  win.dataset.flowWindow = cardId;
  win.dataset.snap = "";
  win.innerHTML = `
    <header class="flow-window-bar" data-flow-window-drag="${cardId}">
      <span class="flow-tile-seq">${def.seq}</span>
      <span class="flow-window-title"><b>${escapeHtml(def.name)}</b><small>${escapeHtml(def.sub)}</small></span>
      <span class="flow-window-meta">
        <span class="flow-window-count" data-flow-window-count="${cardId}">—</span>
        <span class="flow-pill" data-flow-window-pill="${cardId}">—</span>
      </span>
      <span class="flow-window-actions">
        <button type="button" class="flow-win-btn" data-flow-snap-win="right" data-win="${cardId}" title="贴到右半屏">右半</button>
        <button type="button" class="flow-win-btn" data-flow-snap-win="tr" data-win="${cardId}" title="贴到右上四分之一">右上</button>
        <button type="button" class="flow-win-btn" data-flow-snap-win="br" data-win="${cardId}" title="贴到右下四分之一">右下</button>
        <button type="button" class="flow-win-btn" data-flow-window-max="${cardId}" title="全屏 / 还原">⛶</button>
        <button type="button" class="flow-win-btn is-close" data-flow-window-close="${cardId}" title="收起（产物还在，不会丢）">×</button>
      </span>
    </header>
    <div class="flow-window-body" data-flow-window-body="${cardId}"></div>`;
  layer.appendChild(win);
  win.querySelector(`[data-flow-window-body="${cardId}"]`).appendChild(body);
  body.classList.add("is-in-window");
  placeFlowWindow(cardId, flowDefaultWindowRect());
  bringFlowWindowToFront(cardId);
  flowTileNode(cardId)?.classList.add("is-open");
  updateFlowWindowMeta(cardId);
  requestAnimationFrame(drawFlowLinks);
}

export function closeFlowWindow(cardId) {
  const win = flowWindowNode(cardId);
  if (!win) return;
  const body = flowBodyNode(cardId);
  const tile = flowTileNode(cardId);
  if (body && tile) {
    body.classList.remove("is-in-window");
    tile.appendChild(body);
  }
  win.remove();
  tile?.classList.remove("is-open");
  requestAnimationFrame(drawFlowLinks);
}

export function closeAllFlowWindows() {
  for (const card of FLOW_CARDS) closeFlowWindow(card.id);
}

export function setFlowCardOpen(cardId, open) {
  if (!cardId) return;
  if (open) openFlowWindow(cardId);
  else closeFlowWindow(cardId);
}

export function toggleFlowCard(cardId) {
  if (flowCardOpen(cardId)) closeFlowWindow(cardId);
  else openFlowWindow(cardId);
}

export function noteFilmStage(stage) {
  state.film.stage = stage;
  const cardId = FLOW_CARD_BY_STAGE[stage];
  if (cardId) openFlowWindow(cardId);
}

export function setFilmStage(stage) {
  if (!FLOW_STAGES.includes(stage)) return;
  state.film.stage = stage;
  const cardId = FLOW_CARD_BY_STAGE[stage] || "chapter";
  openFlowWindow(cardId);
  renderFilm();
}

export function applyFlowSnap(cardId, key, { keepPrev = false } = {}) {
  const win = flowWindowNode(cardId);
  const rect = flowLayoutRect(key);
  if (!win || !rect) return;
  if (!keepPrev && win.dataset.snap !== key) {
    win.dataset.prevRect = `${win.offsetLeft},${win.offsetTop},${win.offsetWidth},${win.offsetHeight}`;
  }
  placeFlowWindow(cardId, rect);
  win.dataset.snap = key;
  win.classList.toggle("is-max", key === "max");
  win.classList.toggle("is-snapped", key !== "max");
}

export function snapFlowWindowTo(cardId, key) {
  if (!FLOW_SNAP_LAYOUTS[key]) return;
  applyFlowSnap(cardId, key);
  bringFlowWindowToFront(cardId);
}

export function toggleFlowWindowMax(cardId) {
  const win = flowWindowNode(cardId);
  if (!win) return;
  if (win.dataset.snap === "max") {
    win.dataset.snap = "";
    win.classList.remove("is-max", "is-snapped");
    const prev = String(win.dataset.prevRect || "")
      .split(",")
      .map((value) => Number(value));
    if (prev.length === 4 && prev.every((value) => Number.isFinite(value) && value > 0)) {
      placeFlowWindow(cardId, { x: prev[0], y: prev[1], w: prev[2], h: prev[3] });
    } else {
      placeFlowWindow(cardId, flowDefaultWindowRect());
    }
  } else {
    win.dataset.prevRect = `${win.offsetLeft},${win.offsetTop},${win.offsetWidth},${win.offsetHeight}`;
    applyFlowSnap(cardId, "max", { keepPrev: true });
  }
  bringFlowWindowToFront(cardId);
}

export function flowSnapZone(clientX, clientY) {
  const box = flowDesktop();
  const rect = box?.getBoundingClientRect();
  if (!rect) return "";
  const x = clientX - rect.left;
  const y = clientY - rect.top;
  if (x >= rect.width * 0.66) {
    if (y <= rect.height / 3) return "tr";
    if (y >= (rect.height * 2) / 3) return "br";
    return "right";
  }
  if (x <= rect.width * 0.34) {
    if (y <= rect.height / 3) return "tl";
    if (y >= (rect.height * 2) / 3) return "bl";
    return "left";
  }
  if (y <= 22) return "max";
  return "";
}

export function showFlowSnapPreview(key) {
  const preview = $("#film-snap-preview");
  const chip = $("#film-snap-chip");
  if (!preview || !chip) return;
  if (!key) {
    preview.hidden = true;
    chip.hidden = true;
    return;
  }
  const rect = flowLayoutRect(key);
  if (!rect) return;
  preview.style.left = `${rect.x}px`;
  preview.style.top = `${rect.y}px`;
  preview.style.width = `${rect.w}px`;
  preview.style.height = `${rect.h}px`;
  preview.hidden = false;
  chip.textContent = FLOW_SNAP_LAYOUTS[key]?.label || "";
  chip.hidden = false;
}

export function startFlowWindowDrag(event, cardId) {
  if (event.button !== 0) return;
  if (event.target.closest("button")) return;
  const win = flowWindowNode(cardId);
  const box = flowDesktopRect();
  if (!win || !box) return;
  if (win.dataset.snap) {
    // 拖一个吸附中的窗口：先还原成浮窗尺寸，并让窗口跟住指针
    const prev = String(win.dataset.prevRect || "")
      .split(",")
      .map((value) => Number(value));
    const w = prev.length === 4 && prev[2] > 200 ? prev[2] : Math.round(box.width * 0.62);
    const h = prev.length === 4 && prev[3] > 180 ? prev[3] : Math.round(box.height * 0.66);
    const x = Math.max(6, Math.min(event.clientX - box.left - w * 0.5, box.width - w - 6));
    const y = Math.max(6, Math.min(event.clientY - box.top - 16, box.height - h - 6));
    win.style.width = `${Math.round(w)}px`;
    win.style.height = `${Math.round(h)}px`;
    win.style.left = `${Math.round(x)}px`;
    win.style.top = `${Math.round(y)}px`;
    win.dataset.snap = "";
    win.classList.remove("is-max", "is-snapped");
  }
  flowDrag = {
    cardId,
    startX: event.clientX,
    startY: event.clientY,
    originX: win.offsetLeft,
    originY: win.offsetTop,
    zone: "",
  };
  win.classList.add("is-dragging");
  bringFlowWindowToFront(cardId);
  event.preventDefault();
  window.addEventListener("pointermove", onFlowWindowDragMove);
  window.addEventListener("pointerup", onFlowWindowDragEnd);
  window.addEventListener("pointercancel", onFlowWindowDragEnd);
}

export function onFlowWindowDragMove(event) {
  if (!flowDrag) return;
  const win = flowWindowNode(flowDrag.cardId);
  const box = flowDesktopRect();
  if (!win || !box) return;
  const x = Math.max(4, Math.min(flowDrag.originX + (event.clientX - flowDrag.startX), box.width - win.offsetWidth - 4));
  const y = Math.max(4, Math.min(flowDrag.originY + (event.clientY - flowDrag.startY), box.height - win.offsetHeight - 4));
  win.style.left = `${Math.round(x)}px`;
  win.style.top = `${Math.round(y)}px`;
  const zone = flowSnapZone(event.clientX, event.clientY);
  if (zone !== flowDrag.zone) {
    flowDrag.zone = zone;
    showFlowSnapPreview(zone);
  }
}

export function onFlowWindowDragEnd(event) {
  window.removeEventListener("pointermove", onFlowWindowDragMove);
  window.removeEventListener("pointerup", onFlowWindowDragEnd);
  window.removeEventListener("pointercancel", onFlowWindowDragEnd);
  const drag = flowDrag;
  flowDrag = null;
  if (!drag) return;
  const win = flowWindowNode(drag.cardId);
  win?.classList.remove("is-dragging");
  showFlowSnapPreview("");
  const zone = flowSnapZone(event.clientX, event.clientY);
  if (zone && win) {
    win.dataset.prevRect = `${win.offsetLeft},${win.offsetTop},${win.offsetWidth},${win.offsetHeight}`;
    applyFlowSnap(drag.cardId, zone, { keepPrev: true });
    bringFlowWindowToFront(drag.cardId);
  }
}

export function flowEdgePath(a, b, offsetX = 0) {
  const acx = a.x + a.w * (0.5 + offsetX);
  const bcx = b.x + b.w / 2;
  const sameRow = Math.abs(a.y - b.y) < a.h * 0.5;
  if (sameRow) {
    const leftToRight = b.x > a.x;
    const x1 = leftToRight ? a.x + a.w + 6 : a.x - 6;
    const x2 = leftToRight ? b.x - 9 : b.x + b.w + 9;
    const y = a.y + a.h / 2;
    return `M ${x1} ${y} L ${x2} ${y}`;
  }
  const sameCol = Math.abs(acx - bcx) < Math.max(a.w, b.w) * 0.4;
  if (sameCol) {
    const up = b.y < a.y;
    const y1 = up ? a.y - 4 : a.y + a.h + 4;
    const y2 = up ? b.y + b.h + 7 : b.y - 7;
    return `M ${acx} ${y1} L ${acx} ${y2}`;
  }
  const up = b.y < a.y;
  const midY = up ? (b.y + b.h + a.y) / 2 : (a.y + a.h + b.y) / 2;
  const y1 = up ? a.y - 4 : a.y + a.h + 4;
  const y2 = up ? b.y + b.h + 7 : b.y - 7;
  return `M ${acx} ${y1} L ${acx} ${midY} L ${bcx} ${midY} L ${bcx} ${y2}`;
}

export function drawFlowLinks() {
  const inner = $("#film-tiles-inner");
  const svg = $("#film-links");
  if (!inner || !svg) return;
  const tiles = [...inner.querySelectorAll(".flow-tile")];
  const base = inner.getBoundingClientRect();
  const width = Math.max(inner.clientWidth, Math.round(base.width));
  const height = Math.max(inner.clientHeight, Math.round(base.height));
  if (width < 2 || height < 2) return;
  svg.setAttribute("viewBox", `0 0 ${width} ${height}`);
  svg.setAttribute("width", String(width));
  svg.setAttribute("height", String(height));
  if (tiles.length < 2) {
    svg.innerHTML = "";
    return;
  }
  const rects = {};
  tiles.forEach((tile) => {
    const box = tile.getBoundingClientRect();
    rects[String(tile.dataset.flowCard || "")] = {
      x: box.left - base.left,
      y: box.top - base.top,
      w: box.width,
      h: box.height,
    };
  });
  const paths = [];
  const flags = flowBranchFlags(state.film.episode);
  const branchOff = (id) => flags[id] === false;
  for (const edge of FLOW_EDGES) {
    const a = rects[edge.from];
    const b = rects[edge.to];
    if (!a || !b) continue;
    let kind = edge.kind;
    if (kind !== "main" && (branchOff(edge.from) || branchOff(edge.to))) kind = "off";
    paths.push({ d: flowEdgePath(a, b, edge.aDx || 0), kind });
  }
  const solid = paths.filter((path) => path.kind === "main");
  const dashed = paths.filter((path) => path.kind === "branch" || path.kind === "branch-arrow");
  const off = paths.filter((path) => path.kind === "off");
  svg.innerHTML = `<defs>
    <marker id="flow-arrow-main" viewBox="0 0 10 10" refX="7" refY="5" markerWidth="6" markerHeight="6" orient="auto"><path d="M 0 0 L 10 5 L 0 10 Z" fill="rgba(226,83,47,0.9)" /></marker>
    <marker id="flow-arrow-branch" viewBox="0 0 10 10" refX="7" refY="5" markerWidth="6" markerHeight="6" orient="auto"><path d="M 0 0 L 10 5 L 0 10 Z" fill="rgba(181,141,91,0.85)" /></marker>
  </defs>${solid
    .map((path) => `<path d="${path.d}" marker-end="url(#flow-arrow-main)" style="stroke:rgba(226,83,47,0.5);stroke-width:1.8;" />`)
    .join("")}${dashed
    .map(
      (path) =>
        `<path d="${path.d}" style="stroke:rgba(181,141,91,0.42);stroke-width:1.2;stroke-dasharray:4 6;"${
          path.kind === "branch-arrow" ? ` marker-end="url(#flow-arrow-branch)"` : ""
        } />`,
    )
    .join("")}${off
    .map(
      (path) =>
        `<path d="${path.d}" style="stroke:rgba(120,110,95,0.16);stroke-width:1;stroke-dasharray:3 8;" />`,
    )
    .join("")}`;
}

export const FLOW_SLOT_KEY = "flowTileSlots.v3";

export const FLOW_MAIN_IDS = ["chapter", "beats", "shots", "animatic", "video", "final"];

export const FLOW_BRANCH_IDS = ["director", "cast", "world", "voice"];

export const FLOW_DEFAULT_SLOTS = {
  director: { row: 1, col: 2 },
  cast: { row: 1, col: 3 },
  world: { row: 1, col: 4 },
  chapter: { row: 2, col: 1 },
  beats: { row: 2, col: 2 },
  shots: { row: 2, col: 3 },
  animatic: { row: 2, col: 4 },
  video: { row: 2, col: 5 },
  final: { row: 2, col: 6 },
  voice: { row: 3, col: 3 },
};

export const FLOW_EDGES = [
  { from: "chapter", to: "beats", kind: "main" },
  { from: "beats", to: "shots", kind: "main" },
  { from: "shots", to: "animatic", kind: "main" },
  { from: "animatic", to: "video", kind: "main" },
  { from: "video", to: "final", kind: "main" },
  { from: "beats", to: "director", kind: "branch" },
  { from: "shots", to: "cast", kind: "branch" },
  { from: "shots", to: "world", kind: "branch", aDx: 0.3 },
  { from: "shots", to: "voice", kind: "branch" },
  { from: "voice", to: "video", kind: "branch-arrow" },
];

export let flowTileDrag = null;

export let suppressFlowTileClickUntil = 0;

export function flowTileNode(cardId) {
  return document.querySelector(`#film-tiles-inner .flow-tile[data-flow-card="${cardId}"]`);
}

export function flowSlotMap() {
  const map = {};
  for (const [id, slot] of Object.entries(FLOW_DEFAULT_SLOTS)) map[id] = { ...slot };
  try {
    const raw = localStorage.getItem(FLOW_SLOT_KEY);
    const saved = raw ? JSON.parse(raw) : null;
    if (saved && typeof saved === "object") {
      for (const [id, slot] of Object.entries(saved)) {
        if (map[id] && slot && Number(slot.row) && Number(slot.col)) {
          map[id] = { row: Number(slot.row), col: Number(slot.col) };
        }
      }
    }
  } catch {
    // 坏数据回默认
  }
  return map;
}

export function applyFlowSlots(map) {
  for (const [id, slot] of Object.entries(map || {})) {
    const tile = flowTileNode(id);
    if (!tile) continue;
    tile.style.gridRow = String(slot.row);
    tile.style.gridColumn = String(slot.col);
  }
  requestAnimationFrame(drawFlowLinks);
}

export function saveFlowSlots(map) {
  try {
    localStorage.setItem(FLOW_SLOT_KEY, JSON.stringify(map));
  } catch {
    // localStorage 不可用只是记不住
  }
}

export function restoreFlowSlots() {
  applyFlowSlots(flowSlotMap());
}

export function currentSlots() {
  const map = {};
  for (const id of Object.keys(FLOW_DEFAULT_SLOTS)) {
    const tile = flowTileNode(id);
    if (!tile) continue;
    map[id] = {
      row: Number(tile.style.gridRow) || FLOW_DEFAULT_SLOTS[id].row,
      col: Number(tile.style.gridColumn) || FLOW_DEFAULT_SLOTS[id].col,
    };
  }
  return map;
}

export function swapFlowSlots(aId, bId) {
  const map = currentSlots();
  if (!map[aId] || !map[bId]) return;
  const a = map[aId];
  map[aId] = map[bId];
  map[bId] = a;
  applyFlowSlots(map);
  saveFlowSlots(map);
}

export function resetFlowSlots() {
  try {
    localStorage.removeItem(FLOW_SLOT_KEY);
  } catch {
    // ignore
  }
  applyFlowSlots(FLOW_DEFAULT_SLOTS);
  toast("流程卡已恢复默认布局（上支线 / 中主线 / 下声音）。", "success", 4500);
}

export function installFlowTileClickSuppressor() {
  const inner = $("#film-tiles-inner");
  if (!inner || inner.dataset.dragGuard === "1") return;
  inner.dataset.dragGuard = "1";
  inner.addEventListener(
    "click",
    (event) => {
      if (Date.now() < suppressFlowTileClickUntil) {
        event.preventDefault();
        event.stopPropagation();
      }
    },
    true,
  );
}

export function startFlowTileDrag(event, tile) {
  if (event.pointerType === "mouse" && event.button !== 0) return;
  if (flowTileDrag) return;
  flowTileDrag = { tile, startX: event.clientX, startY: event.clientY, active: false };
  window.addEventListener("pointermove", onFlowTileDragMove);
  window.addEventListener("pointerup", endFlowTileDrag);
  window.addEventListener("pointercancel", endFlowTileDrag);
}

export function onFlowTileDragMove(event) {
  const drag = flowTileDrag;
  if (!drag) return;
  if (!drag.active) {
    if (Math.hypot(event.clientX - drag.startX, event.clientY - drag.startY) < 5) return;
    drag.active = true;
    suppressFlowTileClickUntil = Date.now() + 400;
    drag.tile.classList.add("is-dragging");
    document.body.classList.add("is-dragging-flow-tile");
  }
  const hit = document.elementFromPoint(event.clientX, event.clientY);
  const target = hit ? hit.closest(".flow-tile") : null;
  const nextHover = target && target !== drag.tile ? target : null;
  if (drag.hoverTile === nextHover) return;
  drag.hoverTile?.classList.remove("is-drop-target");
  drag.hoverTile = nextHover;
  drag.hoverTile?.classList.add("is-drop-target");
}

export function endFlowTileDrag() {
  window.removeEventListener("pointermove", onFlowTileDragMove);
  window.removeEventListener("pointerup", endFlowTileDrag);
  window.removeEventListener("pointercancel", endFlowTileDrag);
  const drag = flowTileDrag;
  flowTileDrag = null;
  if (!drag) return;
  drag.tile.classList.remove("is-dragging");
  drag.hoverTile?.classList.remove("is-drop-target");
  document.body.classList.remove("is-dragging-flow-tile");
  if (drag.active) {
    suppressFlowTileClickUntil = Date.now() + 400;
    if (drag.hoverTile) {
      // 只在松手那一刻换位，拖过路过的卡不会连着换
      swapFlowSlots(
        String(drag.tile.dataset.flowCard || ""),
        String(drag.hoverTile.dataset.flowCard || ""),
      );
    }
    saveFlowSlots(currentSlots());
    requestAnimationFrame(drawFlowLinks);
  }
}

export const FLOW_BRANCH_LABELS = { director: "导演计划", cast: "角色资产", world: "世界资产", voice: "声音" };

export function flowBranchFlags(episode) {
  const saved = (episode && episode.branchFlags) || {};
  const flags = { director: true, cast: true, world: true, voice: true };
  for (const key of Object.keys(flags)) {
    if (typeof saved[key] === "boolean") flags[key] = saved[key];
  }
  return flags;
}

export async function toggleFlowBranch(cardId) {
  const episode = state.film.episode;
  if (!episode || state.film.busy) return;
  const flags = flowBranchFlags(episode);
  flags[cardId] = !flags[cardId];
  try {
    const data = await api(`/api/episodes/${encodeURIComponent(episode.id)}`, {
      method: "PUT",
      body: { branchFlags: flags },
    });
    state.film.episode = data.episode;
    renderFilm();
    toast(
      flags[cardId]
        ? `「${FLOW_BRANCH_LABELS[cardId]}」已启用。`
        : `「${FLOW_BRANCH_LABELS[cardId]}」已忽略：主线不再等它，已经生成的东西保留。`,
      "info",
      5500,
    );
  } catch (error) {
    toast(error.message, "error", 5000);
  }
}

export function ensureFlowTileGrips() {
  document.querySelectorAll("#film-tiles-inner .flow-tile").forEach((tile) => {
    const cardId = String(tile.dataset.flowCard || "");
    tile.classList.toggle("is-main", FLOW_MAIN_IDS.includes(cardId));
    tile.classList.toggle("is-branch", FLOW_BRANCH_IDS.includes(cardId));

    // 整张卡都能拖：按住卡面移动超过 5px 才开始，轻点仍然是"展开卡片"。
    if (tile.dataset.dragBound !== "1") {
      tile.dataset.dragBound = "1";
      tile.addEventListener("pointerdown", (event) => {
        const target = event.target;
        if (!(target instanceof Element)) return;
        if (target.closest(".flow-tile-grip")) return;
        if (target.closest("a, input, textarea, select")) return;
        if (target.closest(".flow-tile-body")) return;
        startFlowTileDrag(event, tile);
      });
    }
    if (tile.querySelector(".flow-tile-grip")) return;
    const grip = document.createElement("span");
    grip.className = "flow-tile-grip";
    grip.setAttribute("role", "button");
    grip.setAttribute("tabindex", "0");
    grip.title = "拖动换位置";
    grip.setAttribute("aria-label", "拖动换位置");
    grip.textContent = "⠿";
    grip.addEventListener("pointerdown", (event) => startFlowTileDrag(event, tile));
    grip.addEventListener("click", (event) => {
      event.preventDefault();
      event.stopPropagation();
    });
    tile.appendChild(grip);
    if (FLOW_BRANCH_IDS.includes(cardId) && !tile.querySelector(".flow-branch-toggle")) {
      const toggle = document.createElement("span");
      toggle.className = "flow-branch-toggle";
      toggle.setAttribute("role", "switch");
      toggle.setAttribute("tabindex", "0");
      toggle.dataset.branchToggle = cardId;
      toggle.title = "关掉这条支线：已生成的东西保留，但主线不再等它";
      toggle.addEventListener("pointerdown", (event) => event.stopPropagation());
      toggle.addEventListener("click", (event) => {
        event.preventDefault();
        event.stopPropagation();
        toggleFlowBranch(cardId);
      });
      toggle.addEventListener("keydown", (event) => {
        if (event.key !== "Enter" && event.key !== " ") return;
        event.preventDefault();
        toggleFlowBranch(cardId);
      });
      const top = tile.querySelector(".flow-tile-top");
      if (top) top.prepend(toggle);
      else tile.appendChild(toggle);
    }
  });
}

export function setFlowCount(cardId, text) {
  const node = document.querySelector(`#flow-count-${cardId}`);
  if (node) node.textContent = text;
}

export function setFlowPill(cardId, text, tone) {
  const node = document.querySelector(`#flow-pill-${cardId}`);
  if (!node) return;
  node.textContent = text;
  if (tone) node.dataset.tone = tone;
  else delete node.dataset.tone;
}

export function filmFlowStats(episode) {
  const beats = episode.beats || [];
  const cast = episode.cast || [];
  const scenes = (episode.scenes || []).filter((scene) => !scene.trashed);
  return {
    beats,
    cast,
    locations: episode.locations || [],
    props: episode.props || [],
    scenes,
    expandedBeats: beats.filter((beat) => (beat.sceneIds || []).length).length,
    directedBeats: beats.filter((beat) => beat.director).length,
    castReady: cast.filter((member) => member.status === "ready").length,
    castStale: cast.filter((member) => member.styleStale).length,
    succeeded: scenes.filter((scene) => scene.status === "succeeded").length,
    pending: scenes.filter((scene) => ["queued", "running"].includes(scene.status)).length,
    failed: scenes.filter((scene) => ["failed", "expired"].includes(scene.status)).length,
    selected: scenes.filter((scene) => scene.selected).length,
  };
}

export function filmFlowFrontier(episode, stats) {
  if (!String(episode.chapter || "").trim()) return "chapter";
  if (!stats.beats.length) return "beats";
  if (stats.directedBeats < stats.beats.length) return "director";
  if (!stats.cast.length || stats.castReady < stats.cast.length || stats.castStale) return "cast";
  if (!stats.scenes.length) return "shots";
  const animatic = filmAnimaticInfo(episode);
  const animaticRequired = animatic ? Boolean(animatic.required) : Boolean(episode.requireAnimaticConfirm);
  if (!animatic?.confirmed) {
    if (animaticRequired) return "animatic";
    if (animatic && ["ready", "stale"].includes(animatic.status) && stats.succeeded === 0 && !stats.pending) {
      return "animatic";
    }
  }
  if (stats.succeeded < stats.scenes.length) return "video";
  if (!episode.finalVideoUrl) return "final";
  return "";
}

export function renderFlowCards(episode) {
  const stats = filmFlowStats(episode);
  const chapterText = String(episode.chapter || "");
  const chapters = episode.chapters || [];

  setFlowCount("chapter", chapterText.length ? `${chapterText.length.toLocaleString("zh-CN")} 字` : "—");
  setFlowPill("chapter", chapterText.length ? (chapters.length > 1 ? `${chapters.length} 章原稿` : "已存档") : "缺原文", chapterText.length ? "ok" : "bad");

  setFlowCount("beats", `${stats.beats.length} 拍`);
  if (!stats.beats.length) setFlowPill("beats", "待拆", "");
  else if (stats.expandedBeats === stats.beats.length) setFlowPill("beats", `${stats.beats.length} 拍已拆`, "ok");
  else setFlowPill("beats", stats.expandedBeats ? `${stats.expandedBeats}/${stats.beats.length} 已拆` : "待拆镜头", "warn");

  setFlowCount("director", `${stats.directedBeats}/${stats.beats.length}`);
  if (!stats.beats.length) setFlowPill("director", "等节拍", "");
  else if (stats.directedBeats === stats.beats.length) setFlowPill("director", `${stats.beats.length} 拍就绪`, "ok");
  else setFlowPill("director", stats.directedBeats ? `${stats.beats.length - stats.directedBeats} 拍待导演` : "待生成", "warn");

  setFlowCount("cast", `${stats.castReady}/${stats.cast.length}`);
  if (!stats.cast.length) setFlowPill("cast", "待选角", "");
  else if (stats.castReady === stats.cast.length && !stats.castStale) setFlowPill("cast", "全部就绪", "ok");
  else if (stats.castStale) setFlowPill("cast", `${stats.castStale} 个画风待重做`, "warn");
  else setFlowPill("cast", `${stats.cast.length - stats.castReady} 个待出图`, "warn");

  setFlowCount("world", `${stats.locations.length} 景 · ${stats.props.length} 道`);
  setFlowPill("world", stats.locations.length ? "已建档" : stats.props.length ? "仅道具" : "待建档", stats.locations.length ? "ok" : "");

  setFlowCount("shots", `${stats.scenes.length} 镜`);
  setFlowPill("shots", stats.scenes.length ? `${stats.selected} 镜已勾选` : "待拆", stats.scenes.length ? "ok" : "");

  // 预演卡：分镜之后、付费生成之前的零成本确认闸门
  const animatic = filmAnimaticInfo(episode);
  if (!stats.scenes.length) {
    setFlowCount("animatic", "—");
    setFlowPill("animatic", "等分镜", "");
  } else if (!animatic || animatic.status === "none") {
    setFlowCount("animatic", `${animatic?.plannedCardCount ?? stats.selected} 镜`);
    setFlowPill("animatic", animatic?.required ? "待预演（阻断）" : "可预演", animatic?.required ? "warn" : "");
  } else if (animatic.status === "stale") {
    setFlowCount("animatic", `${animatic.cardCount} 镜 · ${Number(animatic.totalSeconds || 0).toFixed(2)}s`);
    setFlowPill("animatic", "分镜已变", "warn");
  } else if (animatic.status === "confirmed") {
    setFlowCount("animatic", `${animatic.cardCount} 镜 · ${Number(animatic.totalSeconds || 0).toFixed(2)}s`);
    setFlowPill("animatic", "已确认", "ok");
  } else {
    setFlowCount("animatic", `${animatic.cardCount} 镜 · ${Number(animatic.totalSeconds || 0).toFixed(2)}s`);
    setFlowPill("animatic", animatic.required ? "待确认（阻断）" : "待确认", "warn");
  }
  renderFilmAnimatic(episode);
  renderFilmPrevis(episode);

  // 声音卡：有声音计划就报计划，没有就报台词量和预估时长（只读，不逼你走这条支线）
  const voiceSummary = episode.voiceSummary || null;
  const dialogueLines = (episode.beats || []).reduce(
    (total, beat) => total + (beat.dialogue || []).filter((line) => line && line.speaker).length,
    0,
  );
  const speechSeconds = Math.round(Number(episode.measuredSpeechSeconds) || 0);
  if (voiceSummary && voiceSummary.count) {
    setFlowCount("voice", `${voiceSummary.count} 句 · ${voiceSummary.ready}/${voiceSummary.count} 已配`);
    if (voiceSummary.ready >= voiceSummary.count) setFlowPill("voice", `已配音 ${Math.round(voiceSummary.duration)}s`, "ok");
    else if (voiceSummary.ready) setFlowPill("voice", `${voiceSummary.pending ?? voiceSummary.count - voiceSummary.ready} 句待配`, "warn");
    else setFlowPill("voice", `${voiceSummary.pending ?? voiceSummary.count} 句待配`, "warn");
  } else if (dialogueLines) {
    setFlowCount("voice", `${dialogueLines} 句台词${speechSeconds ? ` · 约 ${speechSeconds}s` : ""}`);
    setFlowPill("voice", "待量台词", "warn");
  } else {
    setFlowCount("voice", stats.scenes.length ? "无台词" : "—");
    setFlowPill("voice", "可选", "");
  }
  const voiceSummaryEl = $("#flow-voice-summary");
  if (voiceSummaryEl) {
    const flags = [
      voiceSummary?.placeholder ? `${voiceSummary.placeholder} 句是占位正弦波` : "",
      voiceSummary?.stale ? `${voiceSummary.stale} 句需重配` : "",
      voiceSummary?.missing ? `${voiceSummary.missing} 句缺声音` : "",
      (episode.settings?.audioMode || "native") === "native" && voiceSummary?.ready
        ? "合成模式是「保留视频原声」，这套配音不会进片"
        : "",
    ].filter(Boolean);
    voiceSummaryEl.textContent = voiceSummary
      ? `声音计划：${voiceSummary.count} 句 · ${voiceSummary.ready} 句已配 · ${voiceSummary.pending ?? voiceSummary.count - voiceSummary.ready} 句待配`
        + `${flags.length ? `｜⚠ ${flags.join(" · ")}` : ""}。合成后镜头时长按实测音频回填。`
      : dialogueLines
        ? `检测到 ${dialogueLines} 句台词${speechSeconds ? `（约 ${speechSeconds} 秒）` : ""}。先「量台词」把时长定下来，再出视频；也可以跳过本卡直接进视频。`
        : "这个项目没有台词，可以跳过声音卡，让分镜直接进视频。";
  }

  setFlowCount("video", `${stats.succeeded}/${stats.scenes.length}`);
  if (stats.pending) setFlowPill("video", `${stats.pending} 条在生成`, "run");
  else if (stats.failed) setFlowPill("video", `${stats.failed} 条失败`, "bad");
  else if (stats.scenes.length && stats.succeeded === stats.scenes.length) setFlowPill("video", "全部完成", "ok");
  else if (stats.scenes.length) setFlowPill("video", `${stats.scenes.length - stats.succeeded} 条待生成`, "");
  else setFlowPill("video", "等分镜", "");

  setFlowCount("final", episode.finalVideoUrl ? `约 ${episode.finalDuration || "—"} 秒` : "—");
  setFlowPill("final", episode.finalVideoUrl ? "已合成" : "未合成", episode.finalVideoUrl ? "ok" : "");

  const branchFlags = flowBranchFlags(episode);
  for (const id of FLOW_BRANCH_IDS) {
    const tile = flowTileNode(id);
    if (!tile) continue;
    const enabled = branchFlags[id] !== false;
    tile.classList.toggle("is-branch-off", !enabled);
    const toggle = tile.querySelector(".flow-branch-toggle");
    if (toggle) {
      toggle.textContent = enabled ? "支线开" : "已忽略";
      toggle.setAttribute("aria-checked", enabled ? "true" : "false");
    }
  }

  const frontier = filmFlowFrontier(episode, stats);
  for (const card of FLOW_CARDS) {
    const tile = flowTileNode(card.id);
    if (tile) tile.dataset.next = frontier === card.id ? "true" : "false";
    updateFlowWindowMeta(card.id);
  }
  requestAnimationFrame(drawFlowLinks);
}

export function renderFilmPrevis(episode) {
  const summary = $("#film-previs-summary");
  if (!summary) return;
  const current = filmPrevisInfo(episode);
  const scenes = (episode?.scenes || []).filter((scene) => !scene.trashed);
  const selected = scenes.filter((scene) => scene.selected).length;
  const openBtn = $("#film-previs-open");
  const rebuildBtn = $("#film-previs-rebuild");
  const stopBtn = $("#film-previs-stop");
  const newWindow = $("#film-previs-new-window");
  const stageBox = $("#film-previs-stage");
  const busy = Boolean(state.film.previsBusy);
  const status = current?.status || "none";
  const engine = current?.engine || null;
  const stage = current?.stage || { running: false, url: null };
  const plannedCount = Number(current?.plannedSceneCount ?? selected);
  const plannedSeconds = Number(current?.plannedTotalSeconds || 0);
  const sceneCount = Number(current?.sceneCount || 0);
  const totalSeconds = Number(current?.totalSeconds || 0);
  const outputDir = current?.outputDir || "";
  const warnings = Array.isArray(current?.warnings) ? current.warnings : [];
  const engineOk = engine ? Boolean(engine.available) : false;
  const hasScenes = Boolean(episode && scenes.length);

  let text = "";
  if (!episode) {
    text = "还没有打开项目。";
  } else if (!hasScenes) {
    text = current?.world?.available
      ? "还没有分镜；可直接用下方「原文世界白模」按章节原文生成场景、机位与路人运动。"
      : "还没有分镜。先到「05 分镜」拆出镜头，再生成 3D 白模片场。";
  } else if (!current) {
    text = `当前 ${plannedCount} 镜。正在读取 3D 舞台状态；展开本卡会重新刷新。`;
  } else {
    const parts = [];
    if (status === "empty") {
      parts.push("当前没有参与 3D 预演的镜头（请至少保留一个分镜）。");
    } else if (status === "none") {
      parts.push(`还没有生成 3D 白模工程：计划 ${plannedCount} 镜 · ${plannedSeconds.toFixed(2)}s`);
    } else if (status === "stale") {
      parts.push(`分镜或镜头契约已改动，3D 工程已过期（已存 ${sceneCount} 镜 · ${totalSeconds.toFixed(2)}s；当前计划 ${plannedCount} 镜 · ${plannedSeconds.toFixed(2)}s）`);
    } else {
      parts.push(`3D 白模工程就绪（${sceneCount} 镜 · ${totalSeconds.toFixed(2)}s）`);
    }
    if (engine) {
      if (engineOk) {
        const nodeVersion = engine.node?.version || "";
        parts.push(`引擎 Kunpeng Director ${engine.version || ""}${nodeVersion ? ` · Node ${nodeVersion}` : ""} · ${engine.license || "MIT"}`);
      } else {
        parts.push(`⚠ ${engine.reason || "3D 引擎不可用"}`);
      }
    }
    if (stage.running && stage.url) parts.push(`舞台运行中：${stage.url}`);
    else if (status !== "empty") parts.push("舞台未启动（点「生成 / 打开 3D 舞台」启动本机 sidecar）");
    if (outputDir) parts.push(`工程目录：${outputDir}`);
    if (Number(current.backups || 0) > 0 && current.latestBackup) {
      parts.push(`备份 ${current.backups} 份（最近 ${current.latestBackup}）`);
    }
    if (warnings.length) parts.push(`⚠ ${warnings.slice(0, 3).join("；")}`);
    text = parts.join("｜");
  }
  if (summary.textContent !== text) summary.textContent = text;
  renderFilmWorldPrevis(episode, current, { busy, engine, engineOk });

  if (openBtn) {
    openBtn.hidden = !hasScenes;
    openBtn.disabled = busy || !hasScenes || Boolean(engine && !engineOk);
    openBtn.textContent = busy
      ? "正在准备 3D 舞台…"
      : status === "stale"
        ? "按新分镜更新并打开 3D 舞台 ↗"
        : current && ["ready"].includes(status)
          ? "打开 3D 舞台 ↗"
          : "生成 / 打开 3D 舞台 ↗";
  }
  if (rebuildBtn) {
    rebuildBtn.hidden = !hasScenes;
    rebuildBtn.disabled = busy || !hasScenes || Boolean(engine && !engineOk);
    rebuildBtn.textContent = busy ? "重建中…" : "重建并同步 ↻";
  }
  if (stopBtn) {
    stopBtn.hidden = !stage.running;
    stopBtn.disabled = busy;
  }
  if (newWindow) {
    newWindow.hidden = !(stage.running && stage.url);
    if (stage.running && stage.url) newWindow.href = stage.url;
    else newWindow.removeAttribute("href");
  }
  if (!stageBox) return;
  const cacheKey = `${current?.digest || current?.currentDigest || "0"}-${current?.generatedAt || "0"}`;
  const signature = `${status}|${cacheKey}|${stage.running ? stage.url : ""}|${engineOk}|${engine?.reason || ""}|${hasScenes}`;
  if (stageBox.dataset.signature === signature) return;
  stageBox.dataset.signature = signature;
  if (!hasScenes) {
    stageBox.innerHTML = `<p class="flow-card-note">拆出分镜后可以在这里进入 3D 白模舞台。</p>`;
  } else if (engine && !engineOk) {
    stageBox.innerHTML = `<p class="flow-card-note">⚠ ${escapeHtml(engine.reason || "3D 引擎不可用")}。安装 Node.js 20+ 或检查内置引擎后可重试。</p>`;
  } else if (stage.running && stage.url) {
    const frameUrl = `${stage.url}?v=${encodeURIComponent(cacheKey)}`;
    const staleNote = status === "stale" ? " · ⚠ 分镜已改动，当前舞台显示旧工程；请点「按新分镜更新并打开」或「重建并同步」" : "";
    stageBox.innerHTML = `<iframe class="film-previs-frame" src="${escapeAttr(frameUrl)}" title="3D 白模片场" loading="lazy" allow="fullscreen"></iframe>`
      + `<p class="film-previs-meta">${sceneCount} 镜 · ${totalSeconds.toFixed(2)}s · 白模机位与走位 · 可直接在舞台里调整并保存${staleNote}</p>`;
  } else {
    stageBox.innerHTML = `<p class="flow-card-note">${status === "stale" ? "分镜已改动，旧舞台已停止；点「按新分镜更新并打开」会先备份旧工程再重建。" : "工程已就绪，点「打开 3D 舞台」启动本机白模片场；不调用付费 API。"}</p>`;
  }
}

const FILM_PREVIS_ACTIONS = [
  "stand", "wait", "walk", "fast-walk", "run", "stop", "sit", "stand-up",
  "turn", "look-back", "crouch", "kneel", "lie-down", "raise-hand", "wave",
  "point", "pick-up", "put-down", "push", "pull", "open-door", "close-door",
  "hug", "face-to-face", "pass-by", "follow", "dodge", "fall", "get-up",
  "enter-car", "exit-car", "sew", "read", "write", "speak", "nod",
  "shake-head", "look-up", "look-down", "look-at", "reach", "hold",
  "idle-breathe", "listen", "hesitate", "bow", "cross-arms", "hands-on-hips",
  "clap", "drink", "phone", "hand-over", "receive", "step-back",
  "step-forward", "glance", "inspect", "knock",
];
const FILM_PREVIS_CAMERA_MOVES = [
  ["fixed", "固定 · fixed"],
  ["push_in", "推近 · push_in"],
  ["pull_out", "拉远 · pull_out"],
  ["pan_left", "左摇 · pan_left"],
  ["pan_right", "右摇 · pan_right"],
  ["tilt_up", "上仰 · tilt_up"],
  ["tilt_down", "下俯 · tilt_down"],
  ["track", "跟拍 · track"],
  ["handheld", "手持 · handheld"],
];
const FILM_PREVIS_SHOT_SIZES = ["大远景", "远景", "全景", "中全景", "中景", "中近景", "近景", "特写"];
const FILM_PREVIS_CAMERA_ANGLES = [
  ["eye_level", "平视 · eye_level"],
  ["high_angle", "俯拍 · high_angle"],
  ["low_angle", "仰拍 · low_angle"],
  ["over_shoulder", "过肩 · over_shoulder"],
  ["pov", "主观 · pov"],
  ["side", "侧面 · side"],
  ["back", "背面 · back"],
  ["top_down", "顶拍 · top_down"],
];

function filmPrevisNumText(value) {
  if (typeof value !== "number" || !Number.isFinite(value)) return "";
  return String(Math.round(value * 1000) / 1000);
}

function filmPrevisOptions(pairs, value) {
  return pairs.map(([optionValue, label]) => (
    `<option value="${escapeAttr(optionValue)}"${String(optionValue) === String(value) ? " selected" : ""}>${escapeHtml(label)}</option>`
  )).join("");
}

function filmPrevisVisibleOptions(value) {
  const current = value === true ? "true" : value === false ? "false" : "";
  return filmPrevisOptions([["", "沿用默认"], ["true", "显示"], ["false", "隐藏"]], current);
}

function filmPrevisPointValue(point, axis, axes) {
  if (Array.isArray(point)) {
    const index = axes.indexOf(axis);
    return index >= 0 ? point[index] : null;
  }
  if (point && typeof point === "object") return point[axis] ?? null;
  return null;
}

function filmPrevisPointInputs(kind, name, axes, point) {
  return axes.map((axis) => {
    const value = filmPrevisPointValue(point, axis, axes);
    return `<input type="number" step="0.1" data-${kind}="${escapeAttr(name)}" data-axis="${axis}" value="${escapeAttr(filmPrevisNumText(value))}" aria-label="${escapeAttr(`${name} ${axis.toUpperCase()}`)}">`;
  }).join(" ");
}

function filmPrevisBlockingRowHtml(actor = "", rule = {}) {
  const safeRule = rule && typeof rule === "object" ? rule : {};
  return `<div class="film-previs-row" data-previs-row="blocking">
    <input class="film-previs-name" data-field="actor" placeholder="角色名" value="${escapeAttr(actor)}">
    <label title="世界坐标 [x, z]，单位米">起点 X/Z ${filmPrevisPointInputs("point", "start", ["x", "z"], safeRule.start)}</label>
    <label title="终点不同时，镜头内自动走向终点">终点 X/Z ${filmPrevisPointInputs("point", "end", ["x", "z"], safeRule.end)}</label>
    <label title="朝向目标点 [x, z]">朝向 X/Z ${filmPrevisPointInputs("point", "facing", ["x", "z"], safeRule.facing)}</label>
    <button type="button" class="button button-ghost film-previs-row-remove" data-previs-remove>移除</button>
  </div>`;
}

function filmPrevisActionRowHtml(action = {}) {
  const safeAction = action && typeof action === "object" ? action : {};
  const options = filmPrevisOptions([["", "选择动作"], ...FILM_PREVIS_ACTIONS.map((id) => [id, id])], String(safeAction.action || ""));
  return `<div class="film-previs-row" data-previs-row="action">
    <input class="film-previs-name" data-field="actor" placeholder="角色名" value="${escapeAttr(safeAction.actor || "")}">
    <select data-field="action">${options}</select>
    <label>开始秒 <input type="number" step="0.05" min="0" max="600" data-field="startSec" value="${escapeAttr(filmPrevisNumText(safeAction.startSec))}"></label>
    <label>时长秒 <input type="number" step="0.05" min="0.05" max="600" data-field="durationSec" value="${escapeAttr(filmPrevisNumText(safeAction.durationSec))}"></label>
    <label>起点 X/Z ${filmPrevisPointInputs("point", "from", ["x", "z"], safeAction.from)}</label>
    <label>终点 X/Z ${filmPrevisPointInputs("point", "to", ["x", "z"], safeAction.to)}</label>
    <button type="button" class="button button-ghost film-previs-row-remove" data-previs-remove>移除</button>
  </div>`;
}

function filmPrevisPropRowHtml(name = "", rule = {}) {
  const safeRule = rule && typeof rule === "object" ? rule : {};
  return `<div class="film-previs-row" data-previs-row="prop">
    <input class="film-previs-name" data-field="name" placeholder="道具名" value="${escapeAttr(name)}">
    <label>显示 <select data-field="visible">${filmPrevisVisibleOptions(safeRule.visible)}</select></label>
    <label>位置 X/Y/Z ${filmPrevisPointInputs("point", "position", ["x", "y", "z"], safeRule.position)}</label>
    <label>朝向 Y° <input type="number" step="1" min="-720" max="720" data-field="rotationY" value="${escapeAttr(filmPrevisNumText(safeRule.rotationY))}"></label>
    <button type="button" class="button button-ghost film-previs-row-remove" data-previs-remove>移除</button>
  </div>`;
}

function filmPrevisControlFieldsHtml(scene) {
  const previs = scene?.previs && typeof scene.previs === "object" ? scene.previs : {};
  const blocking = previs.blocking && typeof previs.blocking === "object" ? previs.blocking : {};
  const camera = previs.camera && typeof previs.camera === "object" ? previs.camera : {};
  const actions = Array.isArray(previs.actions) ? previs.actions : [];
  const props = previs.props && typeof previs.props === "object" ? previs.props : {};
  const passers = previs.passers && typeof previs.passers === "object" ? previs.passers : {};
  const blockingRows = Object.entries(blocking).map(([actor, rule]) => filmPrevisBlockingRowHtml(actor, rule)).join("");
  const actionRows = actions.map((action) => filmPrevisActionRowHtml(action)).join("");
  const propRows = Object.entries(props).map(([name, rule]) => filmPrevisPropRowHtml(name, rule)).join("");
  const moveOptions = filmPrevisOptions([["", "沿用默认"], ...FILM_PREVIS_CAMERA_MOVES], String(camera.cameraMove || ""));
  const shotSizeOptions = filmPrevisOptions([["", "沿用默认"], ...FILM_PREVIS_SHOT_SIZES.map((size) => [size, size])], String(camera.shotSize || ""));
  const angleOptions = filmPrevisOptions([["", "沿用默认"], ...FILM_PREVIS_CAMERA_ANGLES], String(camera.cameraAngle || ""));
  const passersVisible = filmPrevisVisibleOptions(passers.visible);
  return `<section class="film-previs-control-section" data-previs-section="blocking">
      <div class="film-previs-control-head">
        <b>走位</b>
        <span class="flow-card-note">x / z 为世界坐标（米）；填终点会在镜头内自动走向终点。</span>
        <button type="button" class="button button-ghost" data-previs-add="blocking">+ 添加走位</button>
      </div>
      <div class="film-previs-rows" data-previs-rows="blocking">${blockingRows}</div>
    </section>
    <section class="film-previs-control-section" data-previs-section="camera">
      <div class="film-previs-control-head">
        <b>机位</b>
        <span class="flow-card-note">p / t 为目标点；只填一组即固定机位，填终点即镜头运动。焦距优先于 FOV。</span>
      </div>
      <div class="film-previs-grid">
        <label>起始机位 X/Y/Z ${filmPrevisPointInputs("camera-point", "position", ["x", "y", "z"], camera.position)}</label>
        <label>起始目标 X/Y/Z ${filmPrevisPointInputs("camera-point", "target", ["x", "y", "z"], camera.target)}</label>
        <label>结束机位 X/Y/Z ${filmPrevisPointInputs("camera-point", "endPosition", ["x", "y", "z"], camera.endPosition)}</label>
        <label>结束目标 X/Y/Z ${filmPrevisPointInputs("camera-point", "endTarget", ["x", "y", "z"], camera.endTarget)}</label>
        <label>FOV° <input type="number" step="1" min="10" max="120" data-camera-field="fov" value="${escapeAttr(filmPrevisNumText(camera.fov))}"></label>
        <label>焦距 mm <input type="number" step="1" min="8" max="300" data-camera-field="focalLengthMm" value="${escapeAttr(filmPrevisNumText(camera.focalLengthMm))}"></label>
        <label>运动方式 <select data-camera-field="cameraMove">${moveOptions}</select></label>
        <label>景别 <select data-camera-field="shotSize">${shotSizeOptions}</select></label>
        <label>机位角度 <select data-camera-field="cameraAngle">${angleOptions}</select></label>
      </div>
    </section>
    <section class="film-previs-control-section" data-previs-section="actions">
      <div class="film-previs-control-head">
        <b>动作</b>
        <span class="flow-card-note">设置后覆盖该角色的模板 / 镜头契约动作；可只给部分角色。</span>
        <button type="button" class="button button-ghost" data-previs-add="action">+ 添加动作</button>
      </div>
      <div class="film-previs-rows" data-previs-rows="action">${actionRows}</div>
    </section>
    <section class="film-previs-control-section" data-previs-section="props">
      <div class="film-previs-control-head">
        <b>道具</b>
        <span class="flow-card-note">按道具名覆盖显隐、位置与朝向；未填写的字段沿用默认。</span>
        <button type="button" class="button button-ghost" data-previs-add="prop">+ 添加道具</button>
      </div>
      <div class="film-previs-rows" data-previs-rows="prop">${propRows}</div>
    </section>
    <section class="film-previs-control-section" data-previs-section="passers">
      <div class="film-previs-control-head">
        <b>路人</b>
        <span class="flow-card-note">控制本镜路人数量、显隐与速度倍率（0.1–3.0）。</span>
      </div>
      <div class="film-previs-grid">
        <label>显示 <select id="film-previs-passers-visible">${passersVisible}</select></label>
        <label>数量（0–24） <input type="number" step="1" min="0" max="24" id="film-previs-passers-count" value="${escapeAttr(typeof passers.count === "number" ? String(passers.count) : "")}"></label>
        <label>速度倍率 <input type="number" step="0.1" min="0.1" max="3" id="film-previs-passers-speed" value="${escapeAttr(filmPrevisNumText(passers.speedScale))}"></label>
      </div>
    </section>`;
}

function filmPrevisControlState() {
  if (!state.film.previsControl || typeof state.film.previsControl !== "object") {
    state.film.previsControl = { sceneId: "", busy: false, signature: "" };
  }
  if (typeof state.film.previsControl.sceneId !== "string") state.film.previsControl.sceneId = "";
  return state.film.previsControl;
}

function filmPrevisSceneLabel(scene, index) {
  const id = scene?.shotId || scene?.id || `镜 ${index + 1}`;
  const title = String(scene?.title || scene?.summary || scene?.description || "").trim();
  const controlled = scene?.previs && typeof scene.previs === "object" && Object.keys(scene.previs).length;
  return `${id}${title ? ` · ${title.slice(0, 24)}` : ""}${controlled ? " · 已控制" : ""}`;
}

function filmPrevisSummaryText(previs) {
  const parts = [];
  const blockingCount = previs?.blocking && typeof previs.blocking === "object" ? Object.keys(previs.blocking).length : 0;
  const cameraCount = previs?.camera && typeof previs.camera === "object" ? Object.keys(previs.camera).length : 0;
  const actionCount = Array.isArray(previs?.actions) ? previs.actions.length : 0;
  const propCount = previs?.props && typeof previs.props === "object" ? Object.keys(previs.props).length : 0;
  const passerCount = previs?.passers && typeof previs.passers === "object" ? Object.keys(previs.passers).length : 0;
  if (blockingCount) parts.push(`走位 ${blockingCount}`);
  if (cameraCount) parts.push(`机位 ${cameraCount} 项`);
  if (actionCount) parts.push(`动作 ${actionCount} 条`);
  if (propCount) parts.push(`道具 ${propCount}`);
  if (passerCount) parts.push(`路人 ${passerCount} 项`);
  return parts.join(" / ");
}

function renderFilmPrevisControl(episode) {
  const controlBox = $("#film-previs-control");
  if (!controlBox) return;
  const select = $("#film-previs-control-scene");
  const fields = $("#film-previs-control-fields");
  const stateEl = $("#film-previs-control-state");
  const saveBtn = $("#film-previs-control-save");
  const clearBtn = $("#film-previs-control-clear");
  const scenes = (episode?.scenes || []).filter((scene) => !scene.trashed);
  const control = filmPrevisControlState();
  if (!scenes.some((scene) => String(scene.id || "") === control.sceneId)) {
    control.sceneId = scenes.length ? String(scenes[0].id || "") : "";
    control.signature = "";
  }
  const scene = scenes.find((item) => String(item.id || "") === control.sceneId) || null;
  const hasOverride = Boolean(scene?.previs && typeof scene.previs === "object" && Object.keys(scene.previs).length);
  if (select) {
    const options = scenes.map((item, index) => (
      `<option value="${escapeAttr(String(item.id || ""))}">${escapeHtml(filmPrevisSceneLabel(item, index))}</option>`
    )).join("");
    if (select.dataset.optionsSignature !== options) {
      select.innerHTML = options;
      select.dataset.optionsSignature = options;
    }
    select.value = control.sceneId;
    select.disabled = Boolean(control.busy) || !scenes.length;
  }
  if (saveBtn) saveBtn.disabled = Boolean(control.busy) || !scene;
  if (clearBtn) clearBtn.disabled = Boolean(control.busy) || !scene || !hasOverride;
  if (stateEl) {
    stateEl.textContent = !episode
      ? "打开项目后可逐镜设置白模控制。"
      : !scenes.length
        ? "当前集还没有分镜；先到 05 分镜拆出镜头，或直接使用上方原文世界白模。"
        : control.busy
          ? "正在保存白模控制…"
          : hasOverride
            ? `本镜已设置白模控制：${filmPrevisSummaryText(scene.previs) || "已覆盖"}。`
            : "本镜未设置覆盖；留空字段沿用镜头契约 / 原文推断。";
  }
  if (!fields) return;
  if (!scene) {
    fields.innerHTML = `<p class="flow-card-note">暂无可控制的分镜。</p>`;
    fields.dataset.signature = "";
    return;
  }
  const signature = `${episode?.id || ""}|${scene.id || ""}|${episode?.updated || ""}|${scene.updated || ""}|${JSON.stringify(scene.previs || {})}`;
  if (fields.dataset.signature === signature) return;
  fields.dataset.signature = signature;
  fields.innerHTML = filmPrevisControlFieldsHtml(scene);
}

export function addFilmPrevisControlRow(kind) {
  const builders = {
    blocking: () => filmPrevisBlockingRowHtml(),
    action: () => filmPrevisActionRowHtml(),
    prop: () => filmPrevisPropRowHtml(),
  };
  const builder = builders[kind];
  if (!builder) return;
  const rows = $(`[data-previs-rows="${kind}"]`);
  if (!rows) return;
  rows.insertAdjacentHTML("beforeend", builder());
}

function filmPrevisReadNumber(root, selector, label) {
  const input = root?.querySelector(selector);
  if (!input) return null;
  const raw = String(input.value ?? "").trim();
  if (!raw) return null;
  const value = Number(raw);
  if (!Number.isFinite(value)) throw new Error(`${label} 必须是数字`);
  return value;
}

function filmPrevisReadPoint(root, dataName, pointName, axes, label) {
  const raws = axes.map((axis) => {
    const input = root?.querySelector(`[${dataName}="${pointName}"][data-axis="${axis}"]`);
    return String(input?.value ?? "").trim();
  });
  if (raws.every((raw) => !raw)) return null;
  if (raws.some((raw) => !raw)) {
    throw new Error(`${label} 需同时填写 ${axes.map((axis) => axis.toUpperCase()).join(" / ")}`);
  }
  const values = raws.map((raw) => Number(raw));
  if (values.some((value) => !Number.isFinite(value))) throw new Error(`${label} 必须是数字`);
  return values;
}

function filmPrevisCollectPayload() {
  const root = $("#film-previs-control-fields");
  if (!root) return {};
  const payload = {};

  const blocking = {};
  root.querySelectorAll('[data-previs-row="blocking"]').forEach((row) => {
    const actor = String(row.querySelector('[data-field="actor"]')?.value || "").trim();
    const start = filmPrevisReadPoint(row, "data-point", "start", ["x", "z"], "走位起点");
    const end = filmPrevisReadPoint(row, "data-point", "end", ["x", "z"], "走位终点");
    const facing = filmPrevisReadPoint(row, "data-point", "facing", ["x", "z"], "走位朝向");
    if (!actor) {
      if (start || end || facing) throw new Error("走位行缺少角色名");
      return;
    }
    const rule = {};
    if (start) rule.start = start;
    if (end) rule.end = end;
    if (facing) rule.facing = facing;
    if (!Object.keys(rule).length) throw new Error(`角色「${actor}」的走位至少填写起点 / 终点 / 朝向之一`);
    blocking[actor] = rule;
  });
  if (Object.keys(blocking).length) payload.blocking = blocking;

  const camera = {};
  for (const [pointName, label] of [
    ["position", "起始机位"],
    ["target", "起始目标"],
    ["endPosition", "结束机位"],
    ["endTarget", "结束目标"],
  ]) {
    const point = filmPrevisReadPoint(root, "data-camera-point", pointName, ["x", "y", "z"], label);
    if (point) camera[pointName] = point;
  }
  const fov = filmPrevisReadNumber(root, '[data-camera-field="fov"]', "FOV");
  if (fov !== null) camera.fov = fov;
  const focal = filmPrevisReadNumber(root, '[data-camera-field="focalLengthMm"]', "焦距");
  if (focal !== null) camera.focalLengthMm = focal;
  for (const [key, label] of [
    ["cameraMove", "运动方式"],
    ["shotSize", "景别"],
    ["cameraAngle", "机位角度"],
  ]) {
    const value = String(root.querySelector(`[data-camera-field="${key}"]`)?.value || "").trim();
    if (value) camera[key] = value;
  }
  if (Object.keys(camera).length) payload.camera = camera;

  const actions = [];
  root.querySelectorAll('[data-previs-row="action"]').forEach((row) => {
    const actor = String(row.querySelector('[data-field="actor"]')?.value || "").trim();
    const action = String(row.querySelector('[data-field="action"]')?.value || "").trim();
    const anyInput = Array.from(row.querySelectorAll("input")).some((input) => String(input.value || "").trim());
    if (!actor && !action && !anyInput) return;
    if (!actor) throw new Error("动作行缺少角色名");
    if (!action) throw new Error(`角色「${actor}」的动作行缺少动作`);
    const item = { actor, action };
    const startSec = filmPrevisReadNumber(row, '[data-field="startSec"]', "动作开始秒");
    if (startSec !== null) item.startSec = startSec;
    const durationSec = filmPrevisReadNumber(row, '[data-field="durationSec"]', "动作时长秒");
    if (durationSec !== null) item.durationSec = durationSec;
    const from = filmPrevisReadPoint(row, "data-point", "from", ["x", "z"], "动作起点");
    if (from) item.from = from;
    const to = filmPrevisReadPoint(row, "data-point", "to", ["x", "z"], "动作终点");
    if (to) item.to = to;
    actions.push(item);
  });
  if (actions.length) payload.actions = actions;

  const props = {};
  root.querySelectorAll('[data-previs-row="prop"]').forEach((row) => {
    const name = String(row.querySelector('[data-field="name"]')?.value || "").trim();
    const visibleRaw = String(row.querySelector('[data-field="visible"]')?.value || "");
    const position = filmPrevisReadPoint(row, "data-point", "position", ["x", "y", "z"], "道具位置");
    const rotationY = filmPrevisReadNumber(row, '[data-field="rotationY"]', "道具朝向");
    if (!name && !visibleRaw && !position && rotationY === null) return;
    if (!name) throw new Error("道具行缺少道具名");
    const rule = {};
    if (visibleRaw === "true") rule.visible = true;
    else if (visibleRaw === "false") rule.visible = false;
    if (position) rule.position = position;
    if (rotationY !== null) rule.rotationY = rotationY;
    if (!Object.keys(rule).length) throw new Error(`道具「${name}」至少填写显示状态 / 位置 / 朝向之一`);
    props[name] = rule;
  });
  if (Object.keys(props).length) payload.props = props;

  const passersVisible = String($("#film-previs-passers-visible")?.value || "");
  const passersCount = filmPrevisReadNumber(root, "#film-previs-passers-count", "路人数量");
  if (passersCount !== null && (!Number.isInteger(passersCount) || passersCount < 0 || passersCount > 24)) {
    throw new Error("路人数量需为 0 到 24 的整数");
  }
  const passersSpeed = filmPrevisReadNumber(root, "#film-previs-passers-speed", "路人速度倍率");
  if (passersSpeed !== null && (passersSpeed < 0.1 || passersSpeed > 3)) {
    throw new Error("路人速度倍率需在 0.1 到 3.0 之间");
  }
  const passers = {};
  if (passersVisible === "true") passers.visible = true;
  else if (passersVisible === "false") passers.visible = false;
  if (passersCount !== null) passers.count = passersCount;
  if (passersSpeed !== null) passers.speedScale = passersSpeed;
  if (Object.keys(passers).length) payload.passers = passers;

  return payload;
}

function filmPrevisApplyResult(data, episodeId) {
  if (!data || String(state.film.episode?.id || "") !== String(episodeId)) return false;
  if (data.episode) state.film.episode = data.episode;
  const control = filmPrevisControlState();
  if (data.sceneId) control.sceneId = String(data.sceneId);
  control.signature = "";
  return true;
}

export async function saveFilmScenePrevis() {
  const episode = state.film.episode;
  if (!episode?.id) return;
  const control = filmPrevisControlState();
  const sceneId = control.sceneId || String($("#film-previs-control-scene")?.value || "");
  if (!sceneId) {
    toast("请先选择要控制的分镜。", "info", 5000);
    return;
  }
  let payload;
  try {
    payload = filmPrevisCollectPayload();
  } catch (error) {
    toast(error.message || "白模控制格式不正确", "error", 6500);
    return;
  }
  if (!Object.keys(payload).length) {
    toast("没有填写任何白模控制；如需取消覆盖请点「清除本镜覆盖」。", "info", 5500);
    return;
  }
  if (state.film.dirty) {
    const saved = await saveFilmStoryboard(true);
    if (!saved) return;
  }
  const episodeId = episode.id;
  control.busy = true;
  renderFilmPrevisControl(state.film.episode);
  try {
    const data = await api(
      `/api/episodes/${encodeURIComponent(episodeId)}/scenes/${encodeURIComponent(sceneId)}/previs`,
      { method: "PUT", body: { previs: payload } },
    );
    if (!filmPrevisApplyResult(data, episodeId)) return;
    const summary = filmPrevisSummaryText(data.previs || {});
    toast(
      `已保存 ${sceneId} 白模控制${summary ? `：${summary}` : ""}。请回上方按最新原文更新并重建世界工程。`,
      "success",
      7000,
    );
    await refreshFilmPrevis(episodeId);
  } catch (error) {
    toast(error.message || "保存白模控制失败", "error", 7500);
  } finally {
    control.busy = false;
    if (state.film.episode && String(state.film.episode.id) === String(episodeId)) {
      renderFlowCards(state.film.episode);
    }
  }
}

export async function clearFilmScenePrevis() {
  const episode = state.film.episode;
  if (!episode?.id) return;
  const control = filmPrevisControlState();
  const sceneId = control.sceneId || String($("#film-previs-control-scene")?.value || "");
  if (!sceneId) return;
  if (state.film.dirty) {
    const saved = await saveFilmStoryboard(true);
    if (!saved) return;
  }
  const episodeId = episode.id;
  control.busy = true;
  renderFilmPrevisControl(state.film.episode);
  try {
    const data = await api(
      `/api/episodes/${encodeURIComponent(episodeId)}/scenes/${encodeURIComponent(sceneId)}/previs`,
      { method: "DELETE" },
    );
    if (!filmPrevisApplyResult(data, episodeId)) return;
    toast(`已清除 ${sceneId} 的白模控制覆盖；该镜恢复按镜头契约 / 原文推断生成。`, "success", 6500);
    await refreshFilmPrevis(episodeId);
  } catch (error) {
    toast(error.message || "清除白模控制失败", "error", 7500);
  } finally {
    control.busy = false;
    if (state.film.episode && String(state.film.episode.id) === String(episodeId)) {
      renderFlowCards(state.film.episode);
    }
  }
}

function renderFilmWorldPrevis(episode, current, { busy, engine, engineOk }) {
  const summary = $("#film-previs-world-summary");
  if (!summary) return;
  const world = current?.world || null;
  const openBtn = $("#film-previs-world-open");
  const rebuildBtn = $("#film-previs-world-rebuild");
  const stopBtn = $("#film-previs-world-stop");
  const newWindow = $("#film-previs-world-new-window");
  const stageBox = $("#film-previs-world-stage");
  const available = Boolean(world?.available);
  const status = world?.status || "none";
  const stage = world?.stage || { running: false, url: null };
  const worldSummary = world?.world || {};
  const zones = (worldSummary.zones || []).map((zone) => zone.name).filter(Boolean);
  const cast = Array.isArray(worldSummary.cast) ? worldSummary.cast : [];
  const props = Array.isArray(worldSummary.props) ? worldSummary.props : [];
  const passers = Array.isArray(worldSummary.passersby) ? worldSummary.passersby : [];
  const beats = Array.isArray(worldSummary.beats) ? worldSummary.beats : [];
  const passerCount = Number(worldSummary.passerCount ?? passers.length);
  const plannedCount = Number(world?.plannedSceneCount ?? worldSummary.sceneCount ?? 0);
  const plannedSeconds = Number(world?.plannedTotalSeconds ?? worldSummary.totalSeconds ?? 0);
  const sceneCount = Number(world?.sceneCount || 0);
  const totalSeconds = Number(world?.totalSeconds || 0);
  const outputDir = world?.outputDir || "";
  const warnings = Array.isArray(world?.warnings) ? world.warnings : [];

  let text = "";
  if (!episode) {
    text = "还没有打开项目。";
  } else if (!current) {
    text = "正在读取原文世界白模状态；展开本卡会重新刷新。";
  } else if (!available) {
    text = "当前集还没有章节原文或节拍，无法生成原文世界白模。";
  } else {
    const parts = [];
    if (status === "none") {
      parts.push(`还没有生成原文世界白模：计划 ${plannedCount} 镜 · ${plannedSeconds.toFixed(2)}s（${beats.length} 个节拍 · ${passerCount} 名路人）`);
    } else if (status === "stale") {
      parts.push(`原文或节拍已改动，原文世界工程已过期（已存 ${sceneCount} 镜 · ${totalSeconds.toFixed(2)}s；当前计划 ${plannedCount} 镜 · ${plannedSeconds.toFixed(2)}s）`);
    } else {
      parts.push(`原文世界白模工程就绪（${sceneCount} 镜 · ${totalSeconds.toFixed(2)}s · 路人 ${passerCount} 名）`);
    }
    if (zones.length) parts.push(`场景区：${zones.join(" / ")}`);
    if (cast.length) parts.push(`角色：${cast.join("、")}`);
    if (passers.length) {
      const lanes = [...new Set(passers.map((passer) => passer.lane).filter(Boolean))];
      parts.push(`路人：${passers.slice(0, 4).map((passer) => `${passer.name}${passer.lane ? `（${passer.lane}）` : ""}`).join("、")}${passers.length > 4 ? ` 等 ${passers.length} 名` : ""}${lanes.length ? ` · 步道 ${lanes.length} 条` : ""}`);
    }
    if (props.length) parts.push(`道具：${props.join("、")}`);
    if (engine) {
      if (engineOk) {
        const nodeVersion = engine.node?.version || "";
        parts.push(`引擎 Kunpeng Director ${engine.version || ""}${nodeVersion ? ` · Node ${nodeVersion}` : ""} · ${engine.license || "MIT"}`);
      } else {
        parts.push(`⚠ ${engine.reason || "3D 引擎不可用"}`);
      }
    }
    if (stage.running && stage.url) parts.push(`舞台运行中：${stage.url}`);
    else if (status !== "unavailable") parts.push("舞台未启动（点「生成 / 打开 原文世界舞台」启动本机 sidecar）");
    if (outputDir) parts.push(`工程目录：${outputDir}`);
    if (Number(world?.backups || 0) > 0 && world?.latestBackup) {
      parts.push(`备份 ${world.backups} 份（最近 ${world.latestBackup}）`);
    }
    if (warnings.length) parts.push(`⚠ ${warnings.slice(0, 3).join("；")}`);
    text = parts.join("｜");
  }
  if (summary.textContent !== text) summary.textContent = text;
  renderFilmPrevisControl(episode);

  if (openBtn) {
    openBtn.hidden = !available;
    openBtn.disabled = busy || !available || Boolean(engine && !engineOk);
    openBtn.textContent = busy
      ? "正在准备原文世界舞台…"
      : status === "stale"
        ? "按最新原文更新并打开舞台 ↗"
        : status === "ready"
          ? "打开原文世界舞台 ↗"
          : "生成 / 打开 原文世界舞台 ↗";
  }
  if (rebuildBtn) {
    rebuildBtn.hidden = !available;
    rebuildBtn.disabled = busy || !available || Boolean(engine && !engineOk);
    rebuildBtn.textContent = busy ? "重建中…" : "按最新原文更新并打开 ↻";
  }
  if (stopBtn) {
    stopBtn.hidden = !stage.running;
    stopBtn.disabled = busy;
  }
  if (newWindow) {
    newWindow.hidden = !(stage.running && stage.url);
    if (stage.running && stage.url) newWindow.href = stage.url;
    else newWindow.removeAttribute("href");
  }
  if (!stageBox) return;
  const cacheKey = `${world?.digest || world?.currentDigest || "0"}-${world?.generatedAt || "0"}`;
  const signature = `${available}|${status}|${cacheKey}|${stage.running ? stage.url : ""}|${engineOk}|${engine?.reason || ""}|${passerCount}|${zones.length}`;
  if (stageBox.dataset.signature === signature) return;
  stageBox.dataset.signature = signature;
  if (!episode || !available) {
    stageBox.innerHTML = `<p class="flow-card-note">当前集有章节原文或节拍后，可以在这里进入原文世界白模舞台。</p>`;
  } else if (engine && !engineOk) {
    stageBox.innerHTML = `<p class="flow-card-note">⚠ ${escapeHtml(engine.reason || "3D 引擎不可用")}。安装 Node.js 20+ 或检查内置引擎后可重试。</p>`;
  } else if (stage.running && stage.url) {
    const frameUrl = `${stage.url}?v=${encodeURIComponent(cacheKey)}`;
    const staleNote = status === "stale" ? " · ⚠ 原文已改动，当前舞台显示旧工程；请点「按最新原文更新并打开舞台」" : "";
    stageBox.innerHTML = `<iframe class="film-previs-frame" src="${escapeAttr(frameUrl)}" title="原文世界白模片场" loading="lazy" allow="fullscreen"></iframe>`
      + `<p class="film-previs-meta">${sceneCount} 镜 · ${totalSeconds.toFixed(2)}s · 原文推断 ${zones.length} 个场景区 · 路人 ${passerCount} 名 · 机位关键帧 · 可直接在舞台里调整并保存${staleNote}</p>`;
  } else {
    stageBox.innerHTML = `<p class="flow-card-note">${status === "stale" ? "原文或节拍已改动，旧舞台已停止；点「按最新原文更新并打开舞台」会先备份旧工程再重建。" : "工程已就绪，点「打开原文世界舞台」启动本机白模片场；不调用付费 API。"}</p>`;
  }
}

export function renderFilmAnimatic(episode) {
  const summary = $("#flow-animatic-summary");
  if (!summary) return;
  const current = filmAnimaticInfo(episode);
  const scenes = (episode?.scenes || []).filter((scene) => !scene.trashed);
  const selected = scenes.filter((scene) => scene.selected).length;
  const generateBtn = $("#film-animatic-generate");
  const confirmBtn = $("#film-animatic-confirm");
  const unconfirmBtn = $("#film-animatic-unconfirm");
  const htmlLink = $("#film-animatic-open-html");
  const videoLink = $("#film-animatic-open-video");
  const requireBox = $("#film-animatic-require");
  const preview = $("#film-animatic-preview");
  const busy = Boolean(state.film.animaticBusy);
  const status = current?.status || "none";
  const fresh = ["ready", "confirmed"].includes(status);
  const cardCount = Number(current?.cardCount || 0);
  const totalSeconds = Number(current?.totalSeconds || 0);
  const plannedCount = Number(current?.plannedCardCount ?? selected);
  const plannedSeconds = Number(current?.plannedTotalSeconds || 0);
  const secondsLabel = `${totalSeconds.toFixed(2)}s`;
  const digest = current?.digest || current?.currentDigest || "";
  const htmlUrl = current?.urls?.html ? `${current.urls.html}?v=${encodeURIComponent(digest || "0")}` : "";
  const videoUrl = current?.urls?.video ? `${current.urls.video}?v=${encodeURIComponent(digest || "0")}` : "";
  const outputDir = current?.outputDir || "";

  if (requireBox) requireBox.checked = Boolean(current ? current.required : episode?.requireAnimaticConfirm);

  let text = "";
  if (!episode) {
    text = "还没有打开项目。";
  } else if (!scenes.length) {
    text = "还没有分镜。先到「05 分镜」拆出镜头，再来预演节奏。";
  } else if (!current) {
    text = `当前 ${plannedCount} 镜（已勾选 ${selected} 镜）。正在读取预演状态；展开本卡会重新刷新。`;
  } else if (status === "none") {
    text = `还没有生成预演：当前计划 ${plannedCount} 镜 · ${plannedSeconds.toFixed(2)}s`
      + `${current.required ? "（本集要求付费前确认，先生成并确认才能出关键帧/视频）" : ""}。`
      + `产出路径：${outputDir || "—"}`;
  } else if (status === "stale") {
    text = `分镜已改动，上次预演（${cardCount} 镜 · ${secondsLabel}）已过期；请重新生成后再确认。`
      + `${current.confirmedDigest ? "旧确认已失效。" : ""}产出路径：${outputDir || "—"}`;
  } else {
    const mode = current.preview?.mode === "video" ? "MP4 + HTML" : "HTML 回退";
    const confirmedAt = current.confirmedAt ? String(current.confirmedAt).slice(0, 16).replace("T", " ") : "";
    const warnings = (current.warnings || []).slice(0, 3);
    const parts = [];
    if (status === "confirmed") {
      parts.push(`已确认（${cardCount} 镜 · ${secondsLabel}${confirmedAt ? ` · ${confirmedAt}` : ""}）`);
    } else {
      parts.push(`预演待确认（${cardCount} 镜 · ${secondsLabel}，${mode}）${current.required ? " · 本集强制付费前确认" : ""}`);
    }
    const audio = current.audio || {};
    parts.push(audio.mode === "voice"
      ? `音轨 ${Number(audio.lines || 0)} 句`
      : "静音预演");
    parts.push(`产出路径：${outputDir || "—"}`);
    if (current.preview?.fallbackReason) parts.push(`回退原因：${current.preview.fallbackReason}`);
    if (warnings.length) parts.push(`⚠ ${warnings.join("；")}`);
    text = parts.join("｜");
  }
  if (summary.textContent !== text) summary.textContent = text;
  renderFilmAnimaticTimeline(current);
  renderFilmAnimaticReview(current);

  if (generateBtn) {
    generateBtn.disabled = busy || !episode || !scenes.length;
    generateBtn.textContent = busy ? "生成中…" : (status === "none" || !current ? "生成预演（零成本）↗" : "重新生成预演（零成本）↗");
  }
  if (confirmBtn) {
    confirmBtn.hidden = status !== "ready";
    confirmBtn.disabled = busy || status !== "ready";
    confirmBtn.textContent = busy ? "确认中…" : "确认预演";
  }
  if (unconfirmBtn) {
    unconfirmBtn.hidden = status !== "confirmed";
    unconfirmBtn.disabled = busy;
  }
  if (htmlLink) {
    htmlLink.hidden = !(fresh && htmlUrl);
    if (fresh && htmlUrl) htmlLink.href = htmlUrl;
    else htmlLink.removeAttribute("href");
  }
  if (videoLink) {
    videoLink.hidden = !(fresh && videoUrl);
    if (fresh && videoUrl) videoLink.href = videoUrl;
    else videoLink.removeAttribute("href");
  }
  if (!preview) return;
  const signature = `${status}|${digest}|${current?.preview?.mode || ""}|${current?.preview?.video || ""}|${current?.preview?.html || ""}`;
  if (preview.dataset.signature === signature) return;
  preview.dataset.signature = signature;
  if (!episode || !scenes.length) {
    preview.innerHTML = `<p class="flow-card-note">拆出分镜后可以在这里预览整集节奏。</p>`;
  } else if (!fresh) {
    preview.innerHTML = `<p class="flow-card-note">${status === "stale" ? "分镜已改动，旧预览已隐藏；重新生成后会显示新预览。" : "生成后在这里直接预览整集节奏；没有 ffmpeg 时会回退为离线 HTML 幻灯片。"}</p>`;
  } else if (current.preview?.mode === "video" && videoUrl) {
    preview.innerHTML = `<video class="film-animatic-player" controls preload="metadata" src="${escapeAttr(videoUrl)}"></video>`
      + `<p class="film-animatic-meta">${cardCount} 镜 · ${secondsLabel} · ${Number(current.preview?.fps || 24)}fps · 点播放看整集节奏</p>`;
  } else if (htmlUrl) {
    preview.innerHTML = `<iframe class="film-animatic-frame" src="${escapeAttr(htmlUrl)}" title="Animatic 预演" loading="lazy"></iframe>`
      + `<p class="film-animatic-meta">${cardCount} 镜 · ${secondsLabel} · 离线 HTML 幻灯片 · 空格播放/暂停，←/→ 切镜</p>`;
  } else {
    preview.innerHTML = `<p class="flow-card-note">没有可用的预览文件，请重新生成预演。</p>`;
  }
}

const ANIMATIC_MOTION_OPTIONS = [
  ["none", "固定"],
  ["push_in", "推近"],
  ["pull_out", "拉远"],
  ["pan_left", "左摇"],
  ["pan_right", "右摇"],
  ["tilt_up", "上摇"],
  ["tilt_down", "下摇"],
];

const ANIMATIC_TRANSITION_OPTIONS = [
  ["cut", "硬切"],
  ["fade", "淡入"],
  ["dissolve", "叠化"],
];

export function renderFilmAnimaticTimeline(current) {
  const host = $("#film-animatic-timeline");
  if (!host) return;
  const rows = Array.isArray(current?.timeline) ? current.timeline : [];
  const signature = JSON.stringify(rows.map((row) => [
    row.id, row.duration, row.durationOverride, row.motionOverride, row.transitionOverride,
  ]));
  if (host.dataset.signature === signature) return;
  host.dataset.signature = signature;
  if (!rows.length) {
    host.innerHTML = `<p class="flow-card-note">拆出分镜后可以在这里按镜头调整预演时长、运镜和转场。</p>`;
    return;
  }
  host.innerHTML = rows.map((row) => {
    const motionValue = row.motionOverride ?? "";
    const transitionValue = row.transitionOverride ?? "";
    const motionOptions = [`<option value="">跟随（${escapeHtml(row.motionLabel || "固定")}）</option>`]
      .concat(ANIMATIC_MOTION_OPTIONS.map(([value, label]) =>
        `<option value="${value}" ${motionValue === value ? "selected" : ""}>${label}</option>`));
    const transitionOptions = [`<option value="">跟随（${escapeHtml(row.transitionLabel || "硬切")}）</option>`]
      .concat(ANIMATIC_TRANSITION_OPTIONS.map(([value, label]) =>
        `<option value="${value}" ${transitionValue === value ? "selected" : ""}>${label}</option>`));
    return `<div class="film-animatic-row" data-animatic-row="${escapeAttr(row.id)}">`
      + `<span class="film-animatic-order">${String(row.order).padStart(2, "0")}</span>`
      + `<span class="film-animatic-title">${escapeHtml(row.title || row.id)}</span>`
      + `<label>时长 <input class="film-animatic-duration" type="number" min="0.1" max="600" step="0.1" value="${Number(row.duration || 0).toFixed(2)}" data-scene-id="${escapeAttr(row.id)}" title="原计划 ${Number(row.plannedSeconds || 0).toFixed(2)}s；清空恢复"></label>`
      + `<label>运镜 <select class="film-animatic-motion" data-scene-id="${escapeAttr(row.id)}">${motionOptions.join("")}</select></label>`
      + `<label>转场 <select class="film-animatic-transition" data-scene-id="${escapeAttr(row.id)}">${transitionOptions.join("")}</select></label>`
      + `<span class="film-animatic-row-meta">${escapeHtml(row.shotSize || "")}${row.camera ? ` · ${escapeHtml(row.camera)}` : ""}</span>`
      + `</div>`;
  }).join("");
}

export function renderFilmAnimaticReview(current) {
  const host = $("#film-animatic-comments");
  if (!host) return;
  const rows = Array.isArray(current?.timeline) ? current.timeline : [];
  const comments = Array.isArray(current?.comments) ? current.comments : [];
  const review = current?.review || null;
  const reviewEl = $("#film-animatic-review-state");
  if (reviewEl) {
    if (!review) reviewEl.textContent = "还没有审看结论。";
    else {
      const label = review.decision === "approved" ? "审看通过" : "要求修改";
      const fresh = review.current ? "有效" : "已过期";
      reviewEl.textContent = `${label}（${fresh}${review.reviewer ? ` · ${review.reviewer}` : ""}${review.note ? ` · ${review.note}` : ""}）`;
    }
  }
  const select = $("#film-animatic-comment-scene");
  if (select) {
    const previous = select.value;
    select.innerHTML = `<option value="">整集</option>` + rows.map((row) =>
      `<option value="${escapeAttr(row.id)}">${String(row.order).padStart(2, "0")} ${escapeHtml(row.title || row.id)}</option>`).join("");
    if (rows.some((row) => row.id === previous)) select.value = previous;
  }
  const signature = JSON.stringify([
    comments,
    review,
    current?.urls || {},
    rows.map((row) => [row.id, row.order, row.title]),
  ]);
  if (host.dataset.signature === signature) return;
  host.dataset.signature = signature;
  if (!comments.length) {
    host.innerHTML = `<p class="flow-card-note">还没有批注。生成预演后可以按镜头/时间点记录修改意见。</p>`;
  } else {
    host.innerHTML = comments.map((comment) => {
      const scene = rows.find((row) => row.id === comment.sceneId);
      const where = scene ? `${String(scene.order).padStart(2, "0")} ${scene.title || scene.id}` : (comment.sceneId || "整集");
      return `<div class="film-animatic-comment">`
        + `<span class="film-animatic-comment-meta">${escapeHtml(where)} · ${Number(comment.time || 0).toFixed(2)}s${comment.author ? ` · ${escapeHtml(comment.author)}` : ""}</span>`
        + `<span class="film-animatic-comment-text">${escapeHtml(comment.text)}</span>`
        + `<button type="button" class="text-link" data-animatic-comment-delete="${escapeAttr(comment.id)}">删除</button>`
        + `</div>`;
    }).join("");
  }
  const links = $("#film-animatic-export-links");
  if (links) {
    const urls = current?.urls || {};
    const entries = [
      ["MP4", urls.video], ["HTML", urls.html], ["音轨", urls.audio],
      ["OTIO", urls.otio], ["FCPXML", urls.fcpxml], ["EDL", urls.edl], ["镜头表 CSV", urls.shotlist],
    ].filter(([, url]) => url);
    links.innerHTML = entries.length
      ? entries.map(([label, url]) =>
        `<a class="button button-ghost" href="${escapeAttr(url)}" target="_blank" rel="noopener">${label} ↗</a>`).join("")
      : `<span class="flow-card-note">生成预演后会导出 MP4 / HTML / 音轨 / OTIO / FCPXML / EDL / 镜头表 CSV。</span>`;
  }
}

function applyFilmAnimaticData(data, episodeId) {
  if (String(state.film.episode?.id || "") !== String(episodeId)) return;
  if (data?.animatic) state.film.animatic = data.animatic;
  else if (data?.status) state.film.animatic = data;
  renderFilmAnimatic(state.film.episode);
  renderFlowCards(state.film.episode);
}

export async function saveFilmAnimaticTimeline(patch) {
  if (!state.film.episode) return;
  if (state.film.dirty) {
    const saved = await saveFilmStoryboard(true);
    if (!saved) return;
  }
  const episodeId = state.film.episode.id;
  try {
    const data = await api(`/api/episodes/${encodeURIComponent(episodeId)}/animatic/timeline`, {
      method: "PUT",
      body: patch,
    });
    applyFilmAnimaticData(data, episodeId);
    toast("预演时间线已保存；请重新生成预演，旧确认会自动失效。", "info", 4500);
  } catch (error) {
    toast(error.message, "error", 6000);
    const host = $("#film-animatic-timeline");
    if (host) host.dataset.signature = "";
    await refreshFilmAnimatic(episodeId);
  }
}

export async function addFilmAnimaticComment() {
  if (!state.film.episode) return;
  const textEl = $("#film-animatic-comment-text");
  const timeEl = $("#film-animatic-comment-time");
  const sceneEl = $("#film-animatic-comment-scene");
  const text = String(textEl?.value || "").trim();
  if (!text) {
    toast("先写一句批注/修改意见。", "info", 3500);
    textEl?.focus();
    return;
  }
  const episodeId = state.film.episode.id;
  try {
    const data = await api(`/api/episodes/${encodeURIComponent(episodeId)}/animatic/comments`, {
      method: "POST",
      body: {
        sceneId: sceneEl?.value || "",
        time: Number(timeEl?.value || 0),
        text,
        author: "导演",
      },
    });
    if (textEl) textEl.value = "";
    if (timeEl) timeEl.value = "";
    applyFilmAnimaticData(data, episodeId);
    toast("批注已保存。", "success", 3500);
  } catch (error) {
    toast(error.message, "error", 6000);
  }
}

export async function deleteFilmAnimaticComment(commentId) {
  if (!state.film.episode || !commentId) return;
  const episodeId = state.film.episode.id;
  try {
    const data = await api(
      `/api/episodes/${encodeURIComponent(episodeId)}/animatic/comments/${encodeURIComponent(commentId)}`,
      { method: "DELETE", body: {} },
    );
    applyFilmAnimaticData(data, episodeId);
    toast("批注已删除。", "info", 3000);
  } catch (error) {
    toast(error.message, "error", 6000);
  }
}

export async function reviewFilmAnimatic(decision) {
  if (!state.film.episode) return;
  const noteEl = $("#film-animatic-review-note");
  const episodeId = state.film.episode.id;
  try {
    const data = await api(`/api/episodes/${encodeURIComponent(episodeId)}/animatic/review`, {
      method: "POST",
      body: { decision, note: String(noteEl?.value || "").trim(), reviewer: "导演" },
    });
    if (noteEl) noteEl.value = "";
    applyFilmAnimaticData(data, episodeId);
    toast(decision === "approved" ? "已记录审看通过。" : "已记录修改意见。", "success", 4000);
  } catch (error) {
    toast(error.message, "error", 6000);
  }
}

export async function exportFilmAnimatic() {
  if (!state.film.episode) return;
  const current = state.film.animatic;
  if (!current || !["ready", "confirmed"].includes(current.status)) {
    toast(current?.status === "stale" ? "预演已过期，请重新生成后再导出。" : "请先生成预演再导出。", "info", 4500);
    return;
  }
  const episodeId = state.film.episode.id;
  try {
    const data = await api(`/api/episodes/${encodeURIComponent(episodeId)}/animatic/export`, {
      method: "POST",
      body: {},
    });
    applyFilmAnimaticData(data, episodeId);
    toast("已重新导出 OTIO / FCPXML / EDL / 镜头表 CSV。", "success", 4000);
  } catch (error) {
    toast(error.message, "error", 6000);
  }
}

export async function syncFilmAnimaticState(episodeId) {
  if (!episodeId) return null;
  try {
    const data = await api(`/api/episodes/${encodeURIComponent(episodeId)}/animatic`);
    const currentId = String(state.film.episode?.id || "");
    if (!currentId || currentId === String(episodeId)) {
      state.film.animatic = data.animatic || null;
    }
    return data.animatic || null;
  } catch {
    return null;
  }
}

export async function refreshFilmAnimatic(episodeId) {
  const targetId = episodeId || state.film.episode?.id;
  if (!targetId) return null;
  const info = await syncFilmAnimaticState(targetId);
  if (state.film.episode && String(state.film.episode.id) === String(targetId)) {
    renderFlowCards(state.film.episode);
  }
  return info;
}

export async function syncFilmPrevisState(episodeId) {
  if (!episodeId) return null;
  try {
    const data = await api(`/api/episodes/${encodeURIComponent(episodeId)}/previs`);
    const currentId = String(state.film.episode?.id || "");
    if (!currentId || currentId === String(episodeId)) {
      state.film.previs = data.previs || null;
    }
    return data.previs || null;
  } catch {
    return null;
  }
}

export async function refreshFilmPrevis(episodeId) {
  const targetId = episodeId || state.film.episode?.id;
  if (!targetId) return null;
  const info = await syncFilmPrevisState(targetId);
  if (state.film.episode && String(state.film.episode.id) === String(targetId)) {
    renderFilmPrevis(state.film.episode);
  }
  return info;
}

export async function openFilmPrevis(force = false) {
  if (!state.film.episode || state.film.previsBusy) return;
  if (state.film.dirty) {
    const saved = await saveFilmStoryboard(true);
    if (!saved) return;
  }
  const episodeId = state.film.episode.id;
  state.film.previsBusy = true;
  renderFilmPrevis(state.film.episode);
  try {
    const path = `/api/episodes/${encodeURIComponent(episodeId)}/previs${force ? "/rebuild" : ""}`;
    const data = await api(path, { method: "POST", body: force ? {} : { force: false } });
    if (String(state.film.episode?.id || "") === String(episodeId)) {
      state.film.previs = data.previs || null;
    }
    const build = data.build || data.previs?.build || {};
    const fresh = data.previs || {};
    const action = build.written
      ? (build.backup ? "已重建 3D 白模工程（旧工程已备份）" : "已生成 3D 白模工程")
      : (build.skipped ? "3D 白模工程已是最新，直接打开现有舞台" : "3D 白模工程已就绪");
    const warnings = (fresh.warnings || []).slice(0, 2);
    toast(
      `${action}：${Number(fresh.sceneCount || 0)} 镜 · ${Number(fresh.totalSeconds || 0).toFixed(2)}s（本机白模，未调用付费 API）`
        + `${warnings.length ? `｜⚠ ${warnings.join("；")}` : ""}`,
      "success",
      6500,
    );
  } catch (error) {
    toast(error.message || "3D 舞台启动失败", "error", 7000);
    await syncFilmPrevisState(episodeId);
  } finally {
    state.film.previsBusy = false;
    if (state.film.episode && String(state.film.episode.id) === String(episodeId)) {
      renderFilmPrevis(state.film.episode);
    }
  }
}

export async function openFilmWorldPrevis(force = false) {
  if (!state.film.episode || state.film.previsBusy) return;
  const episodeId = state.film.episode.id;
  state.film.previsBusy = true;
  renderFilmPrevis(state.film.episode);
  try {
    const path = `/api/episodes/${encodeURIComponent(episodeId)}/previs/world${force ? "/rebuild" : ""}`;
    const data = await api(path, { method: "POST", body: force ? {} : { force: false } });
    if (String(state.film.episode?.id || "") === String(episodeId)) {
      state.film.previs = data.previs || null;
    }
    const build = data.build || data.previs?.build || {};
    const fresh = data.previs?.world || {};
    const worldSummary = fresh.world || {};
    const action = build.written
      ? (build.backup ? "已按原文重建世界白模工程（旧工程已备份）" : "已按原文生成世界白模工程")
      : (build.skipped ? "世界白模工程已是最新，直接打开现有舞台" : "世界白模工程已就绪");
    const warnings = (fresh.warnings || []).slice(0, 2);
    toast(
      `${action}：${Number(fresh.sceneCount || 0)} 镜 · ${Number(fresh.totalSeconds || 0).toFixed(2)}s · 路人 ${Number(worldSummary.passerCount || 0)} 名（本机白模，未调用付费 API）`
        + `${warnings.length ? `｜⚠ ${warnings.join("；")}` : ""}`,
      "success",
      6500,
    );
  } catch (error) {
    toast(error.message || "原文世界舞台启动失败", "error", 7000);
    await syncFilmPrevisState(episodeId);
  } finally {
    state.film.previsBusy = false;
    if (state.film.episode && String(state.film.episode.id) === String(episodeId)) {
      renderFilmPrevis(state.film.episode);
    }
  }
}

export async function stopFilmWorldPrevis() {
  if (!state.film.episode || state.film.previsBusy) return;
  const episodeId = state.film.episode.id;
  state.film.previsBusy = true;
  renderFilmPrevis(state.film.episode);
  try {
    const data = await api(`/api/episodes/${encodeURIComponent(episodeId)}/previs/world/stop`, {
      method: "POST",
      body: {},
    });
    if (String(state.film.episode?.id || "") === String(episodeId)) {
      state.film.previs = data.previs || null;
    }
    toast("原文世界舞台已停止；工程文件保留在 vault/previs/<集>/world，下次可直接再打开。", "info", 4500);
  } catch (error) {
    toast(error.message, "error", 6000);
    await syncFilmPrevisState(episodeId);
  } finally {
    state.film.previsBusy = false;
    if (state.film.episode && String(state.film.episode.id) === String(episodeId)) {
      renderFilmPrevis(state.film.episode);
    }
  }
}

export async function stopFilmPrevis() {
  if (!state.film.episode || state.film.previsBusy) return;
  const episodeId = state.film.episode.id;
  state.film.previsBusy = true;
  renderFilmPrevis(state.film.episode);
  try {
    const data = await api(`/api/episodes/${encodeURIComponent(episodeId)}/previs/stop`, {
      method: "POST",
      body: {},
    });
    if (String(state.film.episode?.id || "") === String(episodeId)) {
      state.film.previs = data.previs || null;
    }
    toast("3D 舞台已停止；工程文件保留在 vault/previs，下次可直接再打开。", "info", 4500);
  } catch (error) {
    toast(error.message, "error", 6000);
    await syncFilmPrevisState(episodeId);
  } finally {
    state.film.previsBusy = false;
    if (state.film.episode && String(state.film.episode.id) === String(episodeId)) {
      renderFilmPrevis(state.film.episode);
    }
  }
}

function filmAnimaticBusyRender(episodeId) {
  state.film.animaticBusy = false;
  if (state.film.episode && String(state.film.episode.id) === String(episodeId)) {
    renderFilmAnimatic(state.film.episode);
    renderFlowCards(state.film.episode);
  }
}

export async function generateFilmAnimatic() {
  if (!state.film.episode || state.film.animaticBusy) return;
  if (state.film.dirty) {
    const saved = await saveFilmStoryboard(true);
    if (!saved) return;
  }
  const episodeId = state.film.episode.id;
  state.film.animaticBusy = true;
  renderFilmAnimatic(state.film.episode);
  renderFlowCards(state.film.episode);
  try {
    const data = await api(`/api/episodes/${encodeURIComponent(episodeId)}/animatic`, {
      method: "POST",
      body: { noVideo: false },
    });
    if (String(state.film.episode?.id || "") === String(episodeId)) {
      state.film.animatic = data.animatic || null;
    }
    const result = data.result || {};
    toast(
      `Animatic 预演已生成：${Number(result.cardCount || 0)} 镜 · ${Number(result.totalSeconds || 0).toFixed(2)}s（零成本，未调用付费 API）`,
      "success",
      6000,
    );
  } catch (error) {
    toast(error.message, "error", 7000);
  } finally {
    filmAnimaticBusyRender(episodeId);
  }
}

export async function confirmFilmAnimatic() {
  if (!state.film.episode || state.film.animaticBusy) return;
  if (state.film.dirty) {
    const saved = await saveFilmStoryboard(true);
    if (!saved) return;
    await syncFilmAnimaticState(state.film.episode.id);
  }
  const current = filmAnimaticInfo(state.film.episode);
  if (!current || current.status !== "ready") {
    toast(
      current?.status === "stale"
        ? "分镜已改动，请重新生成预演后再确认。"
        : "请先生成最新的预演，再确认。",
      "info",
      5000,
    );
    renderFilmAnimatic(state.film.episode);
    return;
  }
  const episodeId = state.film.episode.id;
  state.film.animaticBusy = true;
  renderFilmAnimatic(state.film.episode);
  renderFlowCards(state.film.episode);
  try {
    const data = await api(`/api/episodes/${encodeURIComponent(episodeId)}/animatic/confirm`, {
      method: "POST",
      body: { digest: current.digest || "" },
    });
    if (String(state.film.episode?.id || "") === String(episodeId)) {
      state.film.animatic = data.animatic || null;
    }
    toast("已确认预演：节奏/景别/时长已锁定；之后再改分镜，确认会自动失效。", "success", 6000);
  } catch (error) {
    toast(error.message, "error", 7000);
  } finally {
    filmAnimaticBusyRender(episodeId);
  }
}

export async function clearFilmAnimaticConfirm() {
  if (!state.film.episode || state.film.animaticBusy) return;
  const episodeId = state.film.episode.id;
  state.film.animaticBusy = true;
  renderFilmAnimatic(state.film.episode);
  renderFlowCards(state.film.episode);
  try {
    const data = await api(`/api/episodes/${encodeURIComponent(episodeId)}/animatic/confirm`, {
      method: "DELETE",
      body: {},
    });
    if (String(state.film.episode?.id || "") === String(episodeId)) {
      state.film.animatic = data.animatic || null;
    }
    toast("已撤销预演确认；生成前的阻断解除。", "info", 4500);
  } catch (error) {
    toast(error.message, "error", 6000);
  } finally {
    filmAnimaticBusyRender(episodeId);
  }
}

export async function setFilmAnimaticRequire(enabled) {
  if (!state.film.episode || state.film.animaticBusy) return;
  if (state.film.dirty) {
    const saved = await saveFilmStoryboard(true);
    if (!saved) {
      renderFilmAnimatic(state.film.episode);
      return;
    }
  }
  const episodeId = state.film.episode.id;
  try {
    const data = await api(`/api/episodes/${encodeURIComponent(episodeId)}`, {
      method: "PUT",
      body: { requireAnimaticConfirm: Boolean(enabled) },
    });
    if (String(state.film.episode?.id || "") === String(episodeId)) {
      state.film.episode = data.episode;
      if (state.film.animatic) {
        state.film.animatic = {
          ...state.film.animatic,
          required: Boolean(enabled),
          blocked: Boolean(enabled) && !state.film.animatic.confirmed,
        };
      }
      renderFilm();
    }
    toast(
      enabled
        ? "已开启本集闸门：生成关键帧/视频前必须先确认预演。"
        : "已关闭本集闸门：生成不再要求先确认预演（已生成的预演与确认保留）。",
      "info",
      5000,
    );
  } catch (error) {
    toast(error.message, "error", 5000);
    renderFilm();
  }
}

export function renderFilmChapter(episode) {
  const reader = $("#flow-chapter-preview");
  const note = $("#flow-chapter-note");
  if (!reader) return;
  const text = String(episode.chapter || "");
  const chapters = episode.chapters || [];
  if (note) {
    const range = chapters.length
      ? ` · ${chapters.length} ${chapters.length > 1 ? "章" : "段"}（${chapters
          .slice(0, 4)
          .map((item) => `S${item.startSentence ?? item.index ?? "?"}–S${item.endSentence ?? "?"}`)
          .join("、")}${chapters.length > 4 ? "…" : ""}）`
      : "";
    note.textContent = text.length
      ? `${text.length.toLocaleString("zh-CN")} 字${range} · 原文存在 vault/chapters，重做节拍不用再拖一次文件。`
      : "这个项目还没有保存章节原文；重做节拍前先补原文。";
  }
  const clipped = text.length > 2600
    ? `${text.slice(0, 2600)}\n\n… 还有 ${(text.length - 2600).toLocaleString("zh-CN")} 字，点「查看全文」看完整章节。`
    : text;
  // 轮询会反复调到这里。内容没变就别重写 DOM —— 重写会把用户正在选中的文字连同选区一起清掉，
  // 于是「原文不能复制」看起来像样式问题，其实是每刷新一次就把选中打断一次。
  const next = clipped || "还没有章节原文。";
  if (reader.tagName === "TEXTAREA") {
    if (reader.value !== next) reader.value = next;
  } else if (reader.textContent !== next) {
    reader.textContent = next;
  }
}

export async function copyFilmChapter(episodeId) {
  const targetId = typeof episodeId === "string" && episodeId ? episodeId : state.film.episode?.id;
  let text = String(state.film.episode?.chapter || "");
  if ((!text || targetId !== state.film.episode?.id) && targetId) {
    try {
      const data = await api(`/api/episodes/${encodeURIComponent(targetId)}/chapter`);
      text = String(data.chapter || "");
    } catch (error) {
      toast(error.message, "error", 5000);
      return;
    }
  }
  if (!text) {
    toast("这个项目还没有保存章节原文。", "info", 4000);
    return;
  }
  try {
    await copyText(text);
    toast(`已复制整章 ${text.length.toLocaleString("zh-CN")} 字。`, "success", 4000);
  } catch {
    // 剪贴板被拦时不要只留一句报错：直接打开全文并全选，用户按 Ctrl+C 就行。
    toast("浏览器拦了剪贴板：已打开全文并全选，按 Ctrl+C 即可。", "info", 6000);
    viewFilmChapter(targetId);
  }
}

export function renderDirectorStylePreview(episode) {
  const box = $("#film-director-style-preview");
  if (!box) return;
  const key = episode?.settings?.directorStyle || "";
  const item = (state.directorStyles || []).find((style) => style.key === key);
  if (!item) {
    box.hidden = true;
    box.innerHTML = "";
    return;
  }
  box.hidden = false;
  box.innerHTML = `
    <div><span>导演计划只注入 / PLAN ONLY</span><p>${escapeHtml(`导演风格：${item.stages?.director || item.core || ""}`)}</p></div>
    <div><span>关键帧 / 视频才注入 / IMAGE STAGE</span><pre>${escapeHtml(item.stages?.image || "")}</pre></div>`;
}

export function renderFilmDirector(episode) {
  const list = $("#film-directors");
  if (!list) return;
  renderDirectorStylePreview(episode);
  const beats = episode.beats || [];
  if (!beats.length) {
    list.innerHTML = `<p class="flow-card-empty">还没有节拍。先在「01 拆节拍」卡里把原文拆成节拍，再来定每拍的导演计划。</p>`;
    return;
  }
  const locked = state.film.busy || state.film.polling;
  list.innerHTML = beats.map((beat) => {
    const director = beat.director;
    const coverage = (director && director.coverage) || [];
    const mustNotDo = (director && director.mustNotDo) || [];
    const sceneCount = (beat.sceneIds || []).length;
    const head = `<header class="flow-director-head">
      <span class="flow-director-seq">B.${pad(beat.index, 2)}</span>
      <b>${escapeHtml(beat.title || "未命名节拍")}</b>
      <span class="flow-director-pill${director ? " is-done" : ""}">${director ? `已导演 · ${coverage.length} 镜` : "待导演"}</span>
      <span class="flow-director-spacer"></span>
      ${sceneCount ? `<button type="button" class="text-link" data-film-beat-jump="${beat.index}">${sceneCount} 镜 →</button>` : ""}
      ${director ? `<button type="button" class="text-link" data-film-direct-edit="${beat.index}">编辑 ↗</button>` : ""}
      <button type="button" class="button button-ghost" data-film-direct-retry="${beat.index}"${locked ? " disabled" : ""}>${director ? "重做这一拍 ↻" : "生成这一拍 ↗"}</button>
    </header>`;
    if (!director) {
      return `<article class="flow-director-row is-empty" data-status="pending">
        ${head}
        <p class="flow-director-hint">${beat.error ? escapeHtml(beat.error) : "这一步只调用文本模型：先定空间与信息顺序，再分配镜头功能。"}</p>
      </article>`;
    }
    const meta = [
      director.purpose ? `<span><b>目的</b>${escapeHtml(director.purpose)}</span>` : "",
      director.audienceTakeaway ? `<span><b>观众读到</b>${escapeHtml(director.audienceTakeaway)}</span>` : "",
      director.subtext ? `<span><b>潜台词</b>${escapeHtml(director.subtext)}</span>` : "",
      director.performanceNotes ? `<span><b>表演</b>${escapeHtml(director.performanceNotes)}</span>` : "",
      (director.revealOrder || []).length ? `<span><b>信息顺序</b>${director.revealOrder.map((item) => escapeHtml(item)).join(" → ")}</span>` : "",
    ].filter(Boolean).join("");
    const coverageBlock = coverage.length
      ? `<div class="flow-director-coverage">${coverage.map((item) => `<span class="flow-director-cover"><b>${escapeHtml(item.function || "shot")}</b>${escapeHtml(item.content || "")}${item.actionKey ? `<i>${escapeHtml(item.actionKey)}</i>` : ""}</span>`).join("")}</div>`
      : "";
    const banBlock = mustNotDo.length
      ? `<p class="flow-director-ban"><b>禁止提前</b>${mustNotDo.map((item) => escapeHtml(item)).join(" / ")}</p>`
      : "";
    return `<article class="flow-director-row" data-status="done">
      ${head}
      ${meta ? `<div class="flow-director-meta">${meta}</div>` : ""}
      ${coverageBlock}
      ${banBlock}
    </article>`;
  }).join("");
}

const FILM_WORLD_VIDEO_PHASES = {
  starting: "准备中",
  capture: "截取舞台帧",
  overlay: "叠加标题字幕",
  encode: "编码 MP4",
  done: "完成",
};

function filmWorldVideoSizeLabel(bytes) {
  const value = Number(bytes) || 0;
  if (!value) return "";
  if (value >= 1024 * 1024) return `${(value / (1024 * 1024)).toFixed(1)} MB`;
  return `${Math.max(1, Math.round(value / 1024))} KB`;
}

function stopFilmWorldVideoPolling() {
  if (state.film.worldVideoTimer) {
    window.clearTimeout(state.film.worldVideoTimer);
    state.film.worldVideoTimer = null;
  }
}

function scheduleFilmWorldVideoPoll(delay = 1500) {
  stopFilmWorldVideoPolling();
  const episodeId = state.film.episode?.id;
  if (!episodeId) return;
  state.film.worldVideoTimer = window.setTimeout(() => {
    state.film.worldVideoTimer = null;
    const currentId = state.film.episode?.id;
    if (!currentId || String(currentId) !== String(episodeId)) return;
    syncFilmWorldVideoState(episodeId);
  }, delay);
}

export async function syncFilmWorldVideoState(episodeId, { render = true, schedule = true } = {}) {
  if (!episodeId) return null;
  try {
    const data = await api(`/api/episodes/${encodeURIComponent(episodeId)}/previs/world/video`);
    const currentId = String(state.film.episode?.id || "");
    if (!currentId || currentId === String(episodeId)) {
      state.film.worldVideo = data.video || null;
      if (render && state.film.episode && String(state.film.episode.id) === String(episodeId)) {
        renderFilmWorldVideo(state.film.episode);
      }
      if (schedule) {
        if (data.video?.status === "running") scheduleFilmWorldVideoPoll(1400);
        else stopFilmWorldVideoPolling();
      }
    }
    return data.video || null;
  } catch {
    return null;
  }
}

export function renderFilmWorldVideo(episode) {
  const summary = $("#film-world-video-summary");
  const generateBtn = $("#film-world-video-generate");
  const stopBtn = $("#film-world-video-stop");
  const download = $("#film-world-video-download");
  const progress = $("#film-world-video-progress");
  const bar = $("#film-world-video-bar");
  const progressLabel = $("#film-world-video-progress-label");
  const player = $("#film-world-video-player");
  if (!summary || !generateBtn || !player) return;
  const video = state.film.worldVideo || null;
  const status = String(video?.status || "none");
  const running = status === "running";
  const cancelling = Boolean(video?.cancelling);
  const busy = Boolean(state.film.worldVideoBusy) || running;
  const progressInfo = video?.progress || {};
  const percent = Math.max(0, Math.min(100, Number(progressInfo.percent) || 0));
  const phase = String(progressInfo.phase || "");
  const phaseLabel = FILM_WORLD_VIDEO_PHASES[phase] || (phase || "处理中");
  const warnings = Array.isArray(video?.warnings) ? video.warnings : [];

  let text = "";
  if (!episode) {
    text = "还没有打开项目。";
  } else if (!video) {
    text = "正在读取白模视频状态；点「生成白模视频」可在本机按原文/分镜导出 MP4，不调用 Seedance。";
  } else if (status === "running") {
    const step = progressInfo.total ? `（${Number(progressInfo.done || 0)}/${Number(progressInfo.total)}）` : "";
    text = cancelling
      ? `正在停止白模视频生成… ${percent}% · ${phaseLabel}${step}`
      : `正在本机生成白模视频… ${percent}% · ${phaseLabel}${step}。只在本机截帧与编码，不调用 Seedance、不产生费用。`;
  } else if (status === "succeeded") {
    const size = filmWorldVideoSizeLabel(video.sizeBytes);
    const details = [
      video.width && video.height ? `${Number(video.width)}×${Number(video.height)}` : "",
      video.fps ? `${Number(video.fps)}fps` : "",
      Number(video.durationSec) ? `${Number(video.durationSec).toFixed(2)}s` : "",
      Number(video.sceneCount) ? `${Number(video.sceneCount)} 镜` : "",
      size,
      video.encoder ? `编码 ${video.encoder}` : "",
    ].filter(Boolean).join(" · ");
    text = `白模视频已生成${video.title ? `：${video.title}` : ""}（${details || "MP4"}）。本机生成，未调用 Seedance。`
      + `${warnings.length ? `｜⚠ ${warnings.slice(0, 2).join("；")}` : ""}`;
  } else if (status === "failed") {
    const rawError = String(video.error || "未知错误");
    const errorText = rawError.startsWith("白模视频生成失败") ? rawError : `白模视频生成失败：${rawError}`;
    text = `${errorText}${video.url ? "（仍可播放上一版成片）" : ""}`;
  } else if (status === "cancelled") {
    text = `已取消白模视频生成${video.url ? "；上一版成片仍可播放" : ""}。`;
  } else {
    text = "还没有生成白模视频。只需章节原文（或已勾选分镜）即可在本机导出，不调用 Seedance、零费用。";
  }
  if (summary.textContent !== text) summary.textContent = text;

  if (generateBtn) {
    generateBtn.disabled = !episode || busy;
    generateBtn.textContent = running
      ? (cancelling ? "正在停止…" : "生成中…")
      : status === "succeeded"
        ? "重新生成白模视频 ↻"
        : status === "failed"
          ? "重试白模视频 ↗"
          : "生成白模视频 ↗";
  }
  if (stopBtn) {
    stopBtn.hidden = !running;
    stopBtn.disabled = Boolean(state.film.worldVideoBusy) || cancelling;
    stopBtn.textContent = cancelling ? "正在停止…" : "停止生成";
  }
  if (download) {
    const url = String(video?.url || "");
    download.hidden = !url;
    if (url) {
      download.href = url;
      download.setAttribute("download", `${String(episode?.id || "episode")}-原文世界白模.mp4`);
    } else {
      download.removeAttribute("href");
    }
  }
  if (progress) {
    progress.hidden = !running;
    if (running) {
      if (bar) bar.style.width = `${percent}%`;
      if (progressLabel) {
        const step = progressInfo.total ? ` ${Number(progressInfo.done || 0)}/${Number(progressInfo.total)}` : "";
        progressLabel.textContent = `${percent}% · ${phaseLabel}${step}`;
      }
    }
  }
  if (!player) return;
  const url = String(video?.url || "");
  const signature = `${status}|${url}|${video?.jobId || ""}|${video?.sizeBytes || 0}|${video?.error || ""}`;
  if (player.dataset.signature === signature) return;
  player.dataset.signature = signature;
  if (url) {
    const meta = [
      video?.width && video?.height ? `${Number(video.width)}×${Number(video.height)}` : "",
      video?.fps ? `${Number(video.fps)}fps` : "",
      Number(video?.durationSec) ? `${Number(video.durationSec).toFixed(2)}s` : "",
      video?.encoder ? `编码 ${video.encoder}` : "",
    ].filter(Boolean).join(" · ");
    player.innerHTML = `<video class="film-world-video-player" controls preload="metadata" playsinline src="${escapeAttr(url)}"></video>`
      + `<p class="film-world-video-meta">${escapeHtml(meta || "白模预演 MP4")}</p>`;
  } else if (running) {
    player.innerHTML = `<p class="flow-card-note">正在本机生成白模视频…完成后会自动出现在这里。</p>`;
  } else if (status === "failed") {
    player.innerHTML = `<p class="flow-card-note">⚠ ${escapeHtml(video?.error || "生成失败")}。可检查原文/分镜后重试。</p>`;
  } else {
    player.innerHTML = `<p class="flow-card-note">生成后会在这里直接预览白模视频（场景、机位运动、路人、字幕）；不调用付费 API。</p>`;
  }
}

export async function generateFilmWorldVideo() {
  if (!state.film.episode || state.film.worldVideoBusy) return;
  if (state.film.worldVideo?.status === "running") return;
  const episodeId = state.film.episode.id;
  state.film.worldVideoBusy = true;
  renderFilmWorldVideo(state.film.episode);
  try {
    const data = await api(`/api/episodes/${encodeURIComponent(episodeId)}/previs/world/video`, {
      method: "POST",
      body: { captions: true },
    });
    if (String(state.film.episode?.id || "") === String(episodeId)) {
      state.film.worldVideo = data.video || null;
    }
    toast(
      data.started === false
        ? "白模视频已在本机生成中，继续轮询进度…"
        : "已开始在本机生成原文世界白模视频（零费用，不调用 Seedance）。",
      "success",
      4500,
    );
    if (data.video?.status === "running") scheduleFilmWorldVideoPoll(1000);
    else stopFilmWorldVideoPolling();
  } catch (error) {
    toast(error.message || "白模视频生成启动失败", "error", 7000);
    await syncFilmWorldVideoState(episodeId, { schedule: false });
  } finally {
    state.film.worldVideoBusy = false;
    if (state.film.episode && String(state.film.episode.id) === String(episodeId)) {
      renderFilmWorldVideo(state.film.episode);
    }
  }
}

export async function stopFilmWorldVideo() {
  if (!state.film.episode || state.film.worldVideoBusy) return;
  const episodeId = state.film.episode.id;
  state.film.worldVideoBusy = true;
  renderFilmWorldVideo(state.film.episode);
  try {
    const data = await api(`/api/episodes/${encodeURIComponent(episodeId)}/previs/world/video/stop`, {
      method: "POST",
      body: {},
    });
    if (String(state.film.episode?.id || "") === String(episodeId)) {
      state.film.worldVideo = data.video || null;
    }
    toast("已请求停止白模视频生成。", "info", 4000);
  } catch (error) {
    toast(error.message, "error", 6000);
  } finally {
    state.film.worldVideoBusy = false;
    if (state.film.episode && String(state.film.episode.id) === String(episodeId)) {
      renderFilmWorldVideo(state.film.episode);
      if (state.film.worldVideo?.status === "running") scheduleFilmWorldVideoPoll(900);
      else stopFilmWorldVideoPolling();
    }
  }
}

export function renderFilmVideoBoard(episode) {
  const board = $("#film-video-board");
  if (!board) return;
  const scenes = (episode.scenes || []).filter((scene) => !scene.trashed);
  if (!scenes.length) {
    board.innerHTML = `<p class="flow-card-empty">还没有镜头。先在「05 分镜」卡里按导演计划拆镜头，再来生成视频。</p>`;
    return;
  }
  const takes = episode.takes || [];
  board.innerHTML = scenes.map((scene) => {
    const status = scene.status || "draft";
    const sceneTakes = takes.filter((take) => take.status === "active" && take.sceneId === scene.id);
    const poster = scene.keyframes?.find((item) => item.role === "first")?.thumbUrl
      || scene.keyframes?.[0]?.thumbUrl
      || "";
    const thumb = scene.videoUrl
      ? `<button type="button" class="flow-video-thumb" data-film-video-play data-film-video-url="${escapeAttr(scene.videoUrl)}" title="点开预览这一条">
           ${poster ? `<img src="${escapeAttr(poster)}" alt="">` : `<span class="flow-video-thumb-fallback">▶</span>`}
           <span class="flow-video-play">▶</span>
         </button>`
      : `<div class="flow-video-thumb is-empty">${poster ? `<img src="${escapeAttr(poster)}" alt="">` : `<span>无首帧</span>`}<span class="flow-video-play is-off">▷</span></div>`;
    const retry = status === "succeeded"
      ? `<button type="button" class="film-scene-retry" data-film-retry-scene="${escapeAttr(scene.id)}" data-film-force="1">重生成本场 ↗</button>`
      : `<button type="button" class="film-scene-retry" data-film-retry-scene="${escapeAttr(scene.id)}">${status === "failed" ? "重试本场 ↗" : "生成这一场 ↗"}</button>`;
    const copyrightBlocked = status === "failed" && /copyright|版权|IP/i.test(scene.error || "");
    const takeChip = (take) => `<button type="button" class="film-take-chip${String(take.id) === String(scene.primaryTakeId) ? " is-primary" : ""}" data-film-take="${escapeAttr(take.id)}" title="点击设为主成片">${escapeHtml(String(take.id))}${String(take.id) === String(scene.primaryTakeId) ? "<b>主</b>" : ""}</button>`;
    const takeLine = sceneTakes.length
      ? `<div class="flow-video-takeline"><span class="flow-video-takes">TAKES ${sceneTakes.length}</span>${sceneTakes.slice(0, 8).map(takeChip).join("")}${sceneTakes.length > 8 ? `<span class="flow-video-takes">+${sceneTakes.length - 8}</span>` : ""}</div>`
      : "";
    return `<article class="flow-video-row" data-status="${escapeAttr(status)}">
      ${thumb}
      <div class="flow-video-copy">
        <span class="flow-video-seq">S.${pad(scene.index, 2)}</span>
        <strong>${escapeHtml(scene.title || "未命名镜头")}</strong>
        <small title="${escapeAttr(scene.durationReason || "")}">${Number(scene.duration) || 5}s · ${escapeHtml(episode.ratio || "16:9")} · ${(scene.characters || []).map((name) => `@${escapeHtml(name)}`).join(" ") || "无人出镜"}${scene.selected ? "" : " · 未勾选"}</small>
        ${scene.error ? `<em class="flow-video-error">${escapeHtml(scene.error)}</em>` : ""}
        ${copyrightBlocked ? `<em class="flow-video-error">内容审核拦截：先改写这一场的动作与特效，再去重试。</em>` : ""}
        ${takeLine}
      </div>
      <div class="flow-video-side">
        ${filmStatusPill(status)}
        <span class="flow-video-actions">${retry}<button type="button" class="text-link" data-film-keyframes="${escapeAttr(scene.id)}">关键帧 ${scene.keyframeImageIds?.length || 0} ↗</button></span>
      </div>
    </article>`;
  }).join("");
}

export function renderFilmQuality(episode) {
  const node = $("#film-quality-summary");
  if (!node) return;
  const stats = filmFlowStats(episode);
  const selectedScenes = stats.scenes.filter((scene) => scene.selected);
  const selectedDone = selectedScenes.filter((scene) => scene.status === "succeeded").length;
  const estimated = selectedScenes.reduce((total, scene) => total + (Number(scene.duration) || 5), 0);
  const rows = [
    ["选中镜头", `${selectedDone}/${selectedScenes.length} 已完成`, selectedScenes.length && selectedDone === selectedScenes.length ? "ok" : "warn"],
    ["预计时长", estimated ? `${estimated} 秒 · ${episode.ratio || "16:9"}` : "—", ""],
    ["成片", episode.finalVideoUrl ? `已合成 · 约 ${episode.finalDuration || "—"} 秒` : "未合成", episode.finalVideoUrl ? "ok" : "warn"],
  ];
  node.innerHTML = rows.map(([label, value, tone]) => `<span class="flow-quality-cell"${tone ? ` data-tone="${tone}"` : ""}><small>${escapeHtml(label)}</small><b>${escapeHtml(value)}</b></span>`).join("");
}

export function narrationSummary(counts) {
  const labels = { visual: "画面", dialogue: "台词", graphic: "图形层", text: "画面文字", voiceover: "旁白", cut: "可删" };
  return Object.entries(labels)
    .map(([kind, label]) => `${label} ${Number((counts || {})[kind]) || 0}`)
    .join(" · ");
}

export function markFilmBusy(label) {
  if (!label) {
    state.film.busyKey = "";
    state.film.busySince = 0;
    return;
  }
  if (state.film.busyKey !== label || !state.film.busySince) {
    state.film.busyKey = label;
    state.film.busySince = Date.now();
  }
}

export function filmElapsedLabel(since) {
  const seconds = Math.max(0, Math.floor((Date.now() - since) / 1000));
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
}

setInterval(() => {
  const node = document.getElementById("film-busy-timer");
  if (!node) return;
  const since = Number(state.film.busySince) || 0;
  node.textContent = since ? ` · 已等 ${filmElapsedLabel(since)}` : "";
}, 1000);

export function renderFilm() {
  const episode = state.film.episode;
  const empty = $("#film-empty");
  const workspace = $("#film-workspace");
  const stagebar = $("#film-stagebar");
  if (!empty || !workspace || !stagebar) return;
  const badge = $("#film-status-badge");
  if (!episode) {
    $("#film-board-title").textContent = "等待一章小说";
    $("#film-board-summary").textContent = "每一步一张卡：点开卡片能看到这一步的产物，检查、改、重做都在这张卡里。";
    badge.textContent = "EMPTY";
    badge.className = "film-status-badge";
    empty.hidden = false;
    workspace.hidden = true;
    stagebar.hidden = true;
    $("#film-save").disabled = true;
    $("#film-save").textContent = "保存分镜";
    const boardChapterEmpty = $("#film-board-chapter");
    if (boardChapterEmpty) boardChapterEmpty.hidden = true;
    const toneButtonEmpty = $("#film-tone-btn");
    if (toneButtonEmpty) toneButtonEmpty.hidden = true;
    const styleNoticeEmpty = $("#film-style-notice");
    if (styleNoticeEmpty) styleNoticeEmpty.hidden = true;
    closeAllFlowWindows();
    document.querySelector(".film-board-scroll")?.classList.remove("is-desktop");
    return;
  }
  document.querySelector(".film-board-scroll")?.classList.add("is-desktop");
  const status = FILM_EPISODE_LABELS[episode.status] || episode.status || "分镜草稿";
  const projectTag = episode.novelTitle
    ? `《${episode.novelTitle}》${Number(episode.projectNo) ? ` · P${String(Number(episode.projectNo)).padStart(2, "0")}` : ""}${episode.variant ? ` · ${episode.variant}` : ""} · `
    : "";
  $("#film-board-title").textContent = `${projectTag}${episode.title || "未命名漫剧"}`;
  const toneInfo = episode.toneSummary || episode.tone || null;
  const toneSuffix = toneInfo?.label ? ` · 基调 ${toneInfo.label}` : "";
  $("#film-board-summary").textContent = episode.summary
    ? `${episode.summary} · ${episode.cast?.length || 0} 人物 / ${episode.beats?.length || 0} 节拍 / ${episode.scenes?.length || 0} 镜头 / ${episode.ratio || "16:9"}${toneSuffix}`
    : `${episode.cast?.length || 0} 人物 · ${episode.beats?.length || 0} 节拍 · ${episode.scenes?.length || 0} 镜头 · ${episode.ratio || "16:9"}${toneSuffix}`;
  const toneButton = $("#film-tone-btn");
  if (toneButton) {
    toneButton.hidden = false;
    toneButton.textContent = toneInfo?.label ? `基调 · ${toneInfo.label}` : "基调";
  }
  const voiceButton = $("#film-voice-btn");
  if (voiceButton) {
    // 07 视频卡上的配音入口（06 声音卡里还有一个）。带上配音进度，点哪都能开面板。
    const summary = episode.voiceSummary;
    voiceButton.hidden = false;
    voiceButton.textContent = summary
      ? `配音 / VOICE · ${summary.ready}/${summary.count} ↗`
      : "配音 / VOICE ↗";
    voiceButton.title = "逐句 TTS：声音卡、试听、时长适配、响度与 BGM ducking";
  }
  badge.textContent = status;
  badge.className = `film-status-badge${["generating"].includes(episode.status) ? " is-active" : ["cast_ready", "scenes_ready", "composed"].includes(episode.status) ? " is-done" : ""}`;
  const styleNotice = $("#film-style-notice");
  if (styleNotice) {
    const pending = Boolean(
      (state.film.styleDirty || episode.styleStaleSince)
        && ((episode.beats || []).length || (episode.cast || []).length),
    );
    styleNotice.hidden = !pending;
    if (pending) {
      const label = $("#film-style-notice-label");
      if (label) label.textContent = styleLabel($("#film-style-key")?.value || episode.settings?.styleKey || "");
    }
  }
  empty.hidden = true;
  workspace.hidden = false;
  stagebar.hidden = false;
  $("#film-save").disabled = state.film.busy || state.film.polling;
  $("#film-save").textContent = state.film.dirty ? "保存分镜 *" : "保存分镜";
  const boardChapter = $("#film-board-chapter");
  if (boardChapter) boardChapter.hidden = false;
  const subtitlesToggle = $("#film-subtitles-toggle");
  if (subtitlesToggle) subtitlesToggle.checked = episode.subtitles !== false;
  const directorSelect = $("#film-director-key");
  if (directorSelect) {
    const directorKey = episode.settings?.directorStyle || "";
    directorSelect.value = directorKey && (state.directorStyles || []).some((item) => item.key === directorKey)
      ? directorKey
      : "";
  }
  renderFilmChapter(episode);
  renderFilmPlan(episode);
  renderFilmDirector(episode);
  renderFilmCast(episode);
  renderFilmWorld(episode);
  renderFilmScenes(episode);
  renderFilmTrash(episode);
  renderFilmVideoBoard(episode);
  renderFilmWorldVideo(episode);
  renderFilmFinal(episode);
  renderFilmQuality(episode);
  renderFilmStagebar(episode);
  renderFlowCards(episode);
  renderFilmHistory();
}

export async function loadFilmEpisodes() {
  try {
    const data = await api("/api/episodes");
    state.film.episodes = data.episodes || [];
    state.film.loaded = true;
    renderFilmHistory();
  } catch (error) {
    toast(error.message, "error", 5000);
  }
}

export async function openFilmEpisode(episodeId) {
  if (state.film.busy) return;
  if (state.film.dirty) {
    const saved = await saveFilmStoryboard(true);
    if (!saved) return;
  }
  stopFilmPolling();
  stopFilmWorldVideoPolling();
  try {
    const data = await api(`/api/episodes/${encodeURIComponent(episodeId)}`);
    state.film.episode = data.episode;
    state.film.animatic = null;
    state.film.previs = null;
    state.film.previsBusy = false;
    state.film.previsControl = { sceneId: "", busy: false, signature: "" };
    state.film.worldVideo = null;
    state.film.worldVideoBusy = false;
    await syncFilmAnimaticState(data.episode.id);
    await syncFilmPrevisState(data.episode.id);
    await syncFilmWorldVideoState(data.episode.id, { render: false });
    state.film.dirty = false;
    state.film.styleDirty = false;
    state.film.busyLabel = "";
    state.film.page = 0;
    const styleSelect = $("#film-style-key");
    const storedStyle = data.episode.settings?.styleKey;
    if (styleSelect && storedStyle) styleSelect.value = storedStyle;
    const directorSelect = $("#film-director-key");
    if (directorSelect) directorSelect.value = data.episode.settings?.directorStyle || "";
    const toneSelect = $("#film-tone-key");
    if (toneSelect) toneSelect.value = data.episode.settings?.toneKey || "";
    const gagToggle = $("#film-gag-option");
    if (gagToggle) gagToggle.checked = Boolean(data.episode.settings?.gagEnabled);
    state.film.stage = chooseFilmStage(data.episode);
    const notesInput = $("#film-notes");
    if (notesInput) notesInput.value = data.episode.adaptationNotes || "";
    const novelInput = $("#film-novel");
    if (novelInput && data.episode.novelTitle) novelInput.value = data.episode.novelTitle;
    closeAllFlowWindows();
    renderFilm();
    openFlowWindow(FLOW_CARD_BY_STAGE[state.film.stage] || "chapter");
    document.querySelector(".film-board-scroll")?.scrollTo({ top: 0 });
    if (filmPendingScenes().length) scheduleFilmPoll(1200);
  } catch (error) {
    toast(error.message, "error", 5000);
  }
}

export let filmLookLayer = null;

export function closeFilmCastLook() {
  if (filmLookLayer) {
    filmLookLayer.remove();
    filmLookLayer = null;
  }
}

export async function openFilmCastLook(index) {
  const episode = state.film.episode;
  const member = (episode?.cast || [])[index];
  if (!episode || !member) return;
  closeFilmCastLook();
  await saveFilmStoryboard(true).catch(() => false);

  let card = null;
  if (member.characterId) {
    try {
      card = (await api(`/api/characters/${encodeURIComponent(member.characterId)}`)).character;
    } catch (error) {
      card = null;
    }
  }
  let others = [];
  try {
    const data = await api("/api/characters?limit=80");
    others = (data.items || []).filter((item) => String(item.id) !== String(member.characterId || ""));
  } catch (error) {
    others = [];
  }

  const images = (card?.images || []).slice();
  const layer = document.createElement("div");
  layer.className = "film-look-layer";
  layer.innerHTML = `
    <div class="film-look-panel" role="dialog" aria-label="换参考图">
      <header class="film-look-head">
        <div><span class="film-look-kicker">CAST / LOOK</span><h3>${escapeHtml(member.name || "未命名")}</h3></div>
        <button type="button" class="film-look-close" data-film-look-close="1" aria-label="关闭">×</button>
      </header>
      <div class="film-look-body">
        <figure class="film-look-main"><img id="film-look-big" alt=""><figcaption id="film-look-caption"></figcaption></figure>
        <div class="film-look-side">
          <section class="film-look-section">
            <span class="mini-label">这张卡的其他图（点一下就用）</span>
            <div class="film-look-strip" id="film-look-strip"></div>
          </section>
          <section class="film-look-section">
            <span class="mini-label">换成别的人物卡（点一下即换）</span>
            <div class="film-look-cards" id="film-look-cards"></div>
          </section>
        </div>
      </div>
    </div>`;
  document.body.appendChild(layer);
  filmLookLayer = layer;

  const bigNode = layer.querySelector("#film-look-big");
  const captionNode = layer.querySelector("#film-look-caption");
  const stripNode = layer.querySelector("#film-look-strip");
  const cardsNode = layer.querySelector("#film-look-cards");

  const currentMember = () => (state.film.episode?.cast || [])[index] || member;

  const paintBig = (image) => {
    bigNode.src = image?.imageUrl || image?.thumbUrl || "";
    bigNode.alt = image?.title || "";
    captionNode.textContent = image
      ? `${image.title || ""}${image.styleKey ? ` · 画风 ${styleLabel(image.styleKey) || image.styleKey}` : ""}`
      : "这张卡还没有参考图";
  };

  const paintStrip = () => {
    const activeId = currentMember().referenceImageId || "";
    stripNode.innerHTML = images.length
      ? images.map((image) => `
          <button type="button" class="film-look-thumb${image.id === activeId ? " is-active" : ""}" data-look-image="${escapeAttr(image.id)}" title="${escapeAttr(image.title || "")}">
            <img src="${escapeAttr(image.thumbUrl)}" alt="${escapeAttr(image.title || "")}" loading="lazy">
            ${image.id === activeId ? `<em>当前</em>` : ""}
          </button>`).join("")
      : `<p class="film-look-empty">这张卡还没有其他图。可以先在人物卡里生成，或下面换一张卡。</p>`;
  };

  const paintCards = () => {
    cardsNode.innerHTML = others.length
      ? others.map((item) => `
          <button type="button" class="film-look-card" data-look-character="${escapeAttr(item.id)}" title="${escapeAttr(item.excerpt || "")}">
            ${item.coverImage?.thumbUrl ? `<img src="${escapeAttr(item.coverImage.thumbUrl)}" alt="">` : `<span class="film-look-card-fallback">${escapeHtml(Array.from(item.name || "?").slice(0, 1).join(""))}</span>`}
            <span>${escapeHtml(item.name || "未命名")}</span>
            <em>${escapeHtml((item.people || []).join(" · ") || "无人群")}</em>
          </button>`).join("")
      : `<p class="film-look-empty">没有其他人物卡。</p>`;
  };

  const applyEpisode = (next) => {
    state.film.episode = next;
    renderFilm();
    const fresh = currentMember();
    const chosen = images.find((image) => image.id === fresh.referenceImageId) || null;
    paintBig(chosen || { imageUrl: fresh.referenceImageUrl, thumbUrl: fresh.referenceThumbUrl, title: fresh.name });
    paintStrip();
    paintCards();
  };

  const pickImage = async (imageId) => {
    try {
      const data = await api(`/api/episodes/${encodeURIComponent(episode.id)}/cast/${index}/reference`, {
        method: "POST",
        body: { imageId },
      });
      applyEpisode(data.episode);
      const image = images.find((item) => item.id === imageId);
      paintBig(image || null);
      toast(`已把 ${member.name || "这一档"} 的参考图换成 ${imageId}。`, "success", 4500);
    } catch (error) {
      toast(error.message, "error", 6000);
    }
  };

  const pickCard = async (characterId) => {
    try {
      const data = await api(`/api/episodes/${encodeURIComponent(episode.id)}/cast/${index}/character`, {
        method: "POST",
        body: { characterId },
      });
      applyEpisode(data.episode);
      toast(`已换成人物卡 ${characterId}。`, "success", 4500);
    } catch (error) {
      toast(error.message, "error", 6000);
    }
  };

  layer.addEventListener("click", (event) => {
    if (event.target === layer || event.target.closest("[data-film-look-close]")) {
      closeFilmCastLook();
      return;
    }
    const thumb = event.target.closest("[data-look-image]");
    if (thumb) {
      pickImage(thumb.dataset.lookImage);
      return;
    }
    const cardNode = event.target.closest("[data-look-character]");
    if (cardNode) pickCard(cardNode.dataset.lookCharacter);
  });

  const initial = images.find((image) => image.id === member.referenceImageId) || images[0] || null;
  paintBig(initial || { imageUrl: member.referenceImageUrl, thumbUrl: member.referenceThumbUrl, title: member.name });
  paintStrip();
  paintCards();
}
