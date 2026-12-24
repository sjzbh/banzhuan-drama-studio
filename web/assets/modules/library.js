/* library module — split from the former app.js. Maintain this file directly. */
import { $, $$, categoryChips, categoryLine, clamp, copyText, debounce, escapeAttr, escapeHtml, firstCategory, formatClock, formatDate, pad, relativeTime, setBusy, tokenEstimate } from "./utils.js";
import { ASPECT_TO_SIZE, IMG2IMG_STYLE, IMG2IMG_STYLE_NOTE, SEEDREAM_55_MODEL, SOURCE_LABEL, STATUS_LABEL, api, state } from "./store.js";
import { applySettingsToUI, characterStyleCounts, cleanLookPart, closeModal, composeLook, confirmDialog, hasMediaKey, imageStyleKey, legacyVisual, lookText, normalizeFaceBody, openModal, refreshBootstrap, refreshStats, stripCompositionText, styleLabel, stylePreset, toast } from "./ui.js";
import { filmPendingScenes, loadAssets, loadFilmEpisodes, loadSourceSeasons, loadVideos, openFilmEpisode, readFileAsDataUrl, renderAssets, renderFilm, renderSource, renderVideos, scheduleSourcePoll, stopSourcePolling, updateFilmChapterCount } from "./film.js";
import { saveFilmStoryboard, scheduleFilmPoll, stopFilmPolling, voiceClock, voiceSeconds } from "./voice.js";
import { castLoraBlock, loadPoses, renderPoses } from "./workbench.js";

export async function searchLibraryAssets(q) {
  const box = $("#library-results");
  const meta = $("#library-search-meta");
  if (!box) return;
  if (meta) meta.textContent = "检索中…";
  try {
    const data = await api(`/api/library-search?q=${encodeURIComponent(q)}`);
    const current = ($("#library-search")?.value || "").trim();
    if (current !== q) return;
    renderLibraryResults(data);
  } catch (error) {
    if (meta) meta.textContent = "检索失败";
    console.warn(error);
  }
}

export function clearLibrarySearch() {
  const box = $("#library-results");
  const meta = $("#library-search-meta");
  if (box) {
    box.hidden = true;
    box.innerHTML = "";
  }
  if (meta) meta.textContent = "";
}

export function renderLibraryResults(data) {
  const box = $("#library-results");
  const meta = $("#library-search-meta");
  if (!box) return;
  const groups = data.groups || [];
  box.hidden = false;
  if (!groups.length) {
    box.innerHTML = `<p class="library-results-empty">没有找到「${escapeHtml(data.q || "")}」相关的资产。</p>`;
    if (meta) meta.textContent = "0 条";
    return;
  }
  const total = groups.reduce((sum, group) => sum + group.items.length, 0);
  if (meta) meta.textContent = `${total} 条`;
  box.innerHTML = groups.map((group) => `<div class="library-result-group">
    <div class="library-result-head"><span>${escapeHtml(group.label)}</span><b>${group.items.length}</b></div>
    <div class="library-result-items">${group.items.map((item) => `<button type="button" class="library-result-item" data-library-target="${escapeAttr(group.key)}" data-library-id="${escapeAttr(item.id)}">
      ${item.thumb ? `<img src="${escapeAttr(item.thumb)}" alt="" loading="lazy">` : `<span class="library-result-glyph">${escapeHtml(String(group.label).slice(0, 1))}</span>`}
      <span><b>${escapeHtml(item.title || item.id)}</b><small>${escapeHtml(String(item.subtitle || ""))}</small></span>
    </button>`).join("")}</div>
  </div>`).join("");
}

export const LIBRARY_VIEWS = new Set(["desk", "archive", "videos", "cast", "packs", "assets", "source", "taxonomy", "poses"]);

export function isLibraryView(view) {
  return LIBRARY_VIEWS.has(view);
}

export async function setView(view, options = {}) {
  if (view === "library") {
    view = LIBRARY_VIEWS.has(state.libraryTab) ? state.libraryTab : "desk";
  }
  const library = isLibraryView(view);
  if (!library && view !== "film") return;
  if (library) state.libraryTab = view === "taxonomy" ? state.libraryTab || "desk" : view;
  if (state.view === view && state.booted) {
    if (view === "taxonomy") renderTaxonomy();
    if (view === "videos") renderVideos();
    if (view === "poses") {
      if (!state.poses.loaded) loadPoses();
      else renderPoses();
    }
    if (view === "source") {
      renderSource();
      scheduleSourcePoll(1200);
    }
    if (view === "film") {
      renderFilm();
      scheduleFilmPoll(1200);
    }
    return;
  }
  if (state.view === "film" && view !== "film") stopFilmPolling();
  if (state.view === "source" && view !== "source") stopSourcePolling();
  if (state.view === "desk" && state.prompts.dirty) {
    const saved = await saveCurrentPrompt(false);
    if (!saved) {
      toast("保存失败，先留在这一页。", "error");
      return;
    }
  }
  if (state.view === "archive" && state.archive.promptDirty) {
    const saved = await saveArchivePrompt(true);
    if (!saved) return;
  }
  if (state.view === "cast" && state.cast.dirty) {
    const saved = await saveCurrentCharacter(false);
    if (!saved) {
      toast("人物卡保存失败，先留在这一页。", "error");
      return;
    }
  }
  if (state.view === "film" && view !== "film" && state.film.dirty) {
    const saved = await saveFilmStoryboard(true);
    if (!saved) {
      toast("分镜保存失败，先留在这一页。", "error");
      return;
    }
  }
  closeFilterDrawer("desk", false);
  closeFilterDrawer("archive", false);
  closeCategoryPopover();
  state.view = view;
  if (!options.skipHash) {
    const nextHash = library ? `#library/${view}` : "#film";
    if (location.hash !== nextHash) {
      history.replaceState(null, "", `${location.pathname}${location.search}${nextHash}`);
    }
  }
  const topTarget = library ? "library" : "film";
  $$(".view-tab").forEach((tab) => tab.classList.toggle("is-active", tab.dataset.view === topTarget));
  const libraryNav = $("#library-nav");
  if (libraryNav) libraryNav.hidden = !library;
  $$(".library-tab").forEach((tab) => {
    const current = view === "taxonomy" ? "desk" : view;
    tab.classList.toggle("is-active", tab.dataset.libraryTab === current);
  });
  $$(".view").forEach((panel) => panel.classList.toggle("is-active", panel.dataset.viewPanel === view));
  if (view === "videos") {
    if (!state.videos.loaded) await loadVideos();
    else renderVideos();
  }
  if (view === "archive") {
    if (!state.archive.loaded) await loadImages({ initial: true });
    else await loadImages({ silent: true });
  }
  if (view === "cast") {
    if (!state.cast.loaded) await loadCharacters({ initial: true });
    else await loadCharacters({ silent: true });
  }
  if (view === "packs") {
    await loadPacks();
  }
  if (view === "taxonomy") {
    await Promise.all([refreshTaxonomy(true), refreshStats()]);
    renderTaxonomy();
  }
  if (view === "film") {
    if (!state.film.loaded) await loadFilmEpisodes();
    updateFilmChapterCount();
    if (!state.film.episode && state.film.episodes.length) {
      // Resume the most recent project after a refresh/restart instead of
      // showing a blank "new project" board while work is still on disk.
      await openFilmEpisode(state.film.episodes[0].id);
    } else {
      renderFilm();
      if (filmPendingScenes().length) scheduleFilmPoll(1200);
    }
  }
  if (view === "source") {
    if (!state.source.loaded) await loadSourceSeasons();
    else renderSource();
    scheduleSourcePoll(1200);
  }
  if (view === "assets") {
    if (!state.assets.loaded) await loadAssets();
    else renderAssets();
  }
  if (view === "poses") {
    if (!state.poses.loaded) await loadPoses();
    else renderPoses();
  }
  if (view === "desk" && state.booted && !options.skipReload) {
    await loadPrompts({ silent: true });
  }
}

export function normalizeScope(scope) {
  return scope === "archive" ? "archive" : "desk";
}

export function stateFor(scope) {
  return normalizeScope(scope) === "archive" ? state.archive : state.prompts;
}

export function filterKey(dimension, value) {
  return `${dimension}:${value}`;
}

export function splitFilterKey(key) {
  const index = key.indexOf(":");
  return index === -1 ? [key, ""] : [key.slice(0, index), key.slice(index + 1)];
}

export function facetsFor(scope) {
  const s = stateFor(scope);
  return s.facets || [];
}

export function facetCountMap(facet) {
  const map = new Map();
  for (const item of facet?.values || []) map.set(item.value, item.count ?? 0);
  return map;
}

export function renderFacetGroups(scope) {
  scope = normalizeScope(scope);
  const s = stateFor(scope);
  const container = scope === "archive" ? $("#archive-facet-groups") : $("#desk-facet-groups");
  if (!container) return;
  if (!state.taxonomy.length) {
    container.innerHTML = `<p class="facets-note">还没有分类维度。<button type="button" class="text-link" data-go-view="taxonomy">去创建 <span>↗</span></button></p>`;
    return;
  }
  const facetByName = new Map((s.facets || []).map((facet) => [facet.name, facet]));
  const html = state.taxonomy.map((dimension, dimensionIndex) => {
    const activeValues = (dimension.values || [])
      .map((value) => value.name || value)
      .filter((value) => s.filters.has(filterKey(dimension.name, value)));
    const full = state.taxonomy.find((item) => item.name === dimension.name) || dimension;
    const facet = facetByName.get(dimension.name);
    const counts = facetCountMap(facet);
    const allValues = (full.values || []).map((value) => (typeof value === "string" ? { name: value } : value));
    const expanded = s.expanded.has(dimension.name) || activeValues.length > 0 || allValues.length <= 6;
    const shown = expanded ? allValues : allValues.slice(0, 6);
    const chips = shown.map((value) => {
      const name = value.name;
      const active = s.filters.has(filterKey(dimension.name, name));
      const count = counts.get(name) ?? 0;
      return `<button type="button" class="facet-chip${active ? " is-active" : ""}${count === 0 && !active ? " is-zero" : ""}" data-facet-action="toggle" data-dimension="${escapeAttr(dimension.name)}" data-value="${escapeAttr(name)}" title="${escapeAttr(name)}"><span>${escapeHtml(name)}</span><span class="facet-count">${count}</span></button>`;
    }).join("");
    const more = allValues.length > 6
      ? `<button type="button" class="facet-more" data-facet-action="more" data-dimension="${escapeAttr(dimension.name)}">${expanded ? "收起 −" : `还有 ${allValues.length - 6} 项 ＋`}</button>`
      : "";
    return `
      <div class="facet-group">
        <div class="facet-group-head">
          <span class="facet-group-index">${pad(dimensionIndex + 1)}</span>
          <span class="facet-group-name">${escapeHtml(dimension.name)}</span>
          ${activeValues.length ? `<button type="button" class="facet-clear" data-facet-action="clear-dimension" data-dimension="${escapeAttr(dimension.name)}">清除</button>` : ""}
        </div>
        <div class="facet-values">${chips}</div>
        ${more}
      </div>`;
  }).join("");
  container.innerHTML = html;
  updateQuickFilters(scope);
  renderActiveFilters(scope);
}

export function updateQuickFilters(scope) {
  scope = normalizeScope(scope);
  const s = stateFor(scope);
  const container = $(`.quick-filters[data-filter-scope="${scope}"]`);
  if (!container) return;
  const all = s.filters.size === 0 && !s.favorite && !(scope === "archive" ? s.videoOnly : s.imageOnly);
  for (const button of $$(".quick-filter", container)) {
    const quick = button.dataset.quick;
    let active = false;
    if (quick === "all") active = all;
    if (quick === "favorite") active = s.favorite;
    if (quick === "image") active = s.imageOnly;
    if (quick === "video") active = s.videoOnly;
    button.classList.toggle("is-active", active);
  }
  const clearSearch = scope === "archive" ? $("#archive-search-clear") : $("#desk-search-clear");
  if (clearSearch) clearSearch.hidden = !s.q;
}

export function renderActiveFilters(scope) {
  scope = normalizeScope(scope);
  const s = stateFor(scope);
  const container = scope === "archive" ? $("#archive-active-filters") : $("#desk-active-filters");
  if (!container) return;
  const chips = [];
  for (const key of s.filters) {
    const [dimension, value] = splitFilterKey(key);
    chips.push(`<span class="active-filter">${escapeHtml(dimension)} · ${escapeHtml(value)}<button type="button" data-remove-filter="${escapeAttr(key)}" aria-label="移除筛选">×</button></span>`);
  }
  if (s.favorite) chips.push(`<span class="active-filter">收藏${scope === "desk" ? "提示词" : "影像"}<button type="button" data-remove-flag="favorite" aria-label="移除收藏筛选">×</button></span>`);
  if (scope === "archive" && s.videoOnly) chips.push(`<span class="active-filter">含视频<button type="button" data-remove-flag="video" aria-label="移除视频筛选">×</button></span>`);
  if (scope === "desk" && s.imageOnly) chips.push(`<span class="active-filter">已有影像<button type="button" data-remove-flag="image" aria-label="移除影像筛选">×</button></span>`);
  if (chips.length) {
    chips.push(`<button type="button" class="active-filter is-action" data-clear-all="1">清空全部 ×</button>`);
  }
  container.innerHTML = chips.join("");
}

export async function toggleFacet(scope, dimension, value) {
  const s = stateFor(scope);
  const key = filterKey(dimension, value);
  if (s.filters.has(key)) s.filters.delete(key);
  else s.filters.add(key);
  renderFacetGroups(scope);
  if (scope === "archive") await loadImages();
  else await loadPrompts();
}

export function toggleFacetExpanded(scope, dimension) {
  const s = stateFor(scope);
  if (s.expanded.has(dimension)) s.expanded.delete(dimension);
  else s.expanded.add(dimension);
  renderFacetGroups(scope);
}

export async function removeFilter(scope, key) {
  const s = stateFor(scope);
  s.filters.delete(key);
  renderFacetGroups(scope);
  if (scope === "archive") await loadImages();
  else await loadPrompts();
}

export async function removeFlag(scope, flag) {
  const s = stateFor(scope);
  if (flag === "favorite") s.favorite = false;
  if (flag === "image") s.imageOnly = false;
  if (flag === "video") s.videoOnly = false;
  renderFacetGroups(scope);
  if (scope === "archive") await loadImages();
  else await loadPrompts();
}

export async function clearAllFilters(scope) {
  const s = stateFor(scope);
  s.filters.clear();
  s.favorite = false;
  if (scope === "archive") s.videoOnly = false;
  else s.imageOnly = false;
  renderFacetGroups(scope);
  if (scope === "archive") await loadImages();
  else await loadPrompts();
}

export function openFilterDrawer(scope, open = true) {
  const panel = scope === "archive" ? $("#archive-facets") : $("#desk-facets");
  if (!panel) return;
  panel.classList.toggle("is-open", open);
  const backdrop = document.querySelector(`[data-close-facets="${scope}"]`);
  if (backdrop) backdrop.hidden = !open;
}

export function closeFilterDrawer(scope, notify = true) {
  const panel = scope === "archive" ? $("#archive-facets") : $("#desk-facets");
  if (panel) panel.classList.remove("is-open");
  const backdrop = document.querySelector(`[data-close-facets="${scope}"]`);
  if (backdrop) backdrop.hidden = true;
  if (notify) return true;
  return true;
}

export function promptQueryParams() {
  const s = state.prompts;
  const params = new URLSearchParams();
  params.set("limit", "120");
  params.set("sort", s.sort);
  if (s.q.trim()) params.set("q", s.q.trim());
  for (const filter of s.filters) params.append("f", filter);
  if (s.favorite) params.set("favorite", "1");
  if (s.imageOnly) params.set("hasImage", "1");
  return params;
}

export async function loadPrompts({ initial = false, silent = false } = {}) {
  const s = state.prompts;
  const requestId = ++s.requestSeq;
  s.loading = true;
  const list = $("#desk-results");
  if (!silent && !s.items.length) {
    list.innerHTML = `<div class="loading-panel"><span class="spinner"></span><p>正在为索引显影…</p></div>`;
  }
  try {
    const data = await api(`/api/prompts?${promptQueryParams().toString()}`);
    if (requestId !== s.requestSeq) return;
    s.items = data.items || [];
    s.facets = data.facets || [];
    s.total = data.total || 0;
    s.took = data.tookMs || 0;
    updateSearchMeta("prompts", data);
    renderResults();
    renderFacetGroups("prompts");
    if (initial && !s.current && s.items.length) {
      await selectPrompt(s.items[0].id, { skipSave: true, initial: true });
    } else if (
      !initial &&
      s.current &&
      !s.dirty &&
      s.items.length &&
      !s.items.some((item) => item.id === s.selectedId)
    ) {
      await selectPrompt(s.items[0].id, { skipSave: true });
    }
    if (s.current) markActiveResult();
  } catch (error) {
    if (requestId !== s.requestSeq) return;
    list.innerHTML = `<div class="empty-results"><span class="empty-glyph">!</span><h3>检索暂时断线</h3><p>${escapeHtml(error.message)}</p><button type="button" class="button button-ghost" data-empty-action="retry">重试</button></div>`;
    toast(error.message, "error");
  } finally {
    s.loading = false;
  }
}

export function updateSearchMeta(scope, data) {
  if (scope === "prompts") {
    $("#desk-result-count").textContent = data.total ?? 0;
    $("#desk-result-time").textContent = data.mode === "hybrid" ? `HIT · ${data.tookMs ?? 0} MS` : `按序号浏览 · ${data.tookMs ?? 0} MS`;
    $("#index-version").textContent = `INDEX ${data.index?.docs ?? 0} DOCS · ${data.index?.buildMs ?? 0} MS`;
    $("#desk-retrieval").textContent = data.mode === "hybrid" ? "BM25 + CHAR VECTOR" : "LOCAL BROWSE";
  } else {
    $("#archive-count").textContent = data.total ?? 0;
    $("#archive-time").textContent = `· ${data.tookMs ?? 0} MS`;
    $("#archive-total").textContent = `INDEX ${data.index?.docs ?? 0} FRAMES`;
  }
}

export function resultFoot(item) {
  const style = firstCategory(item, "画风");
  const people = firstCategory(item, "人群");
  const tags = [style, people].filter(Boolean).slice(0, 2)
    .map((tag) => `<span class="mini-tag">${escapeHtml(tag)}</span>`).join("");
  return `${tags}${item.favorite ? '<span class="result-star">★</span>' : ""}<span>#${pad(item.seq, 4)}</span>`;
}

export function renderResults() {
  const s = state.prompts;
  const container = $("#desk-results");
  if (!s.items.length) {
    const hasFilters = s.q.trim() || s.filters.size || s.favorite || s.imageOnly;
    container.innerHTML = `
      <div class="empty-results">
        <span class="empty-glyph">◌</span>
        <h3>${hasFilters ? "没有显影的底片" : "工坊里还没有档案"}</h3>
        <p>${hasFilters ? "换个词，或者把分类放宽一点。" : "新建第一条提示词，让索引开始生长。"}</p>
        <button type="button" class="button button-ghost" data-empty-action="${hasFilters ? "reset" : "create"}">${hasFilters ? "清空检索" : "＋ 新建提示词"}</button>
      </div>`;
    return;
  }
  container.innerHTML = s.items.map((item, index) => {
    const primary = item.primaryImage;
    const thumb = primary
      ? `<img src="${escapeAttr(primary.thumbUrl)}" alt="" loading="lazy">`
      : `<span>${escapeHtml((firstCategory(item, "画风") || "PR").slice(0, 2))}</span>`;
    const count = item.imageCount ? `<span class="thumb-count">${item.imageCount}</span>` : "";
    return `<button type="button" class="result-card${s.selectedId === item.id ? " is-active" : ""}" data-prompt-id="${escapeAttr(item.id)}" style="--i:${Math.min(index, 12)}" role="option" aria-selected="${s.selectedId === item.id}">
      <span class="result-number">${pad(item.seq)}</span>
      <span class="result-thumb">${thumb}${count}</span>
      <span class="result-copy">
        <span class="result-title">${escapeHtml(item.title)}</span>
        <span class="result-excerpt">${escapeHtml(item.excerpt || "尚未写下提示词正文。")}</span>
        <span class="result-foot">${resultFoot(item)}</span>
      </span>
    </button>`;
  }).join("");
  markActiveResult();
}

export function markActiveResult() {
  const activeId = state.prompts.selectedId;
  for (const card of $$("#desk-results .result-card")) {
    const active = card.dataset.promptId === activeId;
    card.classList.toggle("is-active", active);
    card.setAttribute("aria-selected", String(active));
  }
}

export function syncPromptCardFromCurrent() {
  const current = state.prompts.current;
  if (!current) return;
  const item = state.prompts.items.find((entry) => entry.id === current.id);
  if (item) {
    item.title = current.title;
    item.categories = current.categories;
    item.tags = current.tags;
    item.favorite = current.favorite;
    item.excerpt = (current.prompt || "").slice(0, 150);
    item.updated = current.updated;
  }
  const card = $(`#desk-results .result-card[data-prompt-id="${CSS.escape(current.id)}"]`);
  if (card) {
    const title = $(".result-title", card);
    const excerpt = $(".result-excerpt", card);
    const foot = $(".result-foot", card);
    if (title) title.textContent = current.title;
    if (excerpt) excerpt.textContent = current.prompt ? current.prompt.slice(0, 150) : "尚未写下提示词正文。";
    if (foot) foot.innerHTML = resultFoot(current);
  }
}

export async function selectPrompt(promptId, options = {}) {
  if (!promptId) return false;
  const s = state.prompts;
  if (s.selectedId === promptId && s.current && !options.force) {
    if (state.view !== "desk") await setView("desk");
    return true;
  }
  if (s.dirty && !options.skipSave) {
    const saved = await saveCurrentPrompt(false);
    if (!saved) {
      toast("当前修改没有保存成功，暂不切换。", "error");
      return false;
    }
  }
  try {
    const data = await api(`/api/prompts/${encodeURIComponent(promptId)}`);
    if (!data?.prompt) throw new Error("提示词不存在");
    s.current = data.prompt;
    s.selectedId = promptId;
    s.dirty = false;
    s.saving = false;
    s.related = [];
    s.autoSizePromptId = promptId;
    s.saveTimer && window.clearTimeout(s.saveTimer);
    const aspect = firstCategory(s.current, "画幅");
    if (aspect && ASPECT_TO_SIZE[aspect]) {
      $("#gen-size").value = ASPECT_TO_SIZE[aspect];
    }
    if (state.view !== "desk") await setView("desk", { skipReload: true });
    renderEditor();
    renderExposure();
    markActiveResult();
    requestAnimationFrame(() => {
      const active = $(`#desk-results .result-card[data-prompt-id="${CSS.escape(promptId)}"]`);
      active?.scrollIntoView({ block: "nearest" });
    });
    closeCategoryPopover();
    return true;
  } catch (error) {
    toast(error.message, "error");
    return false;
  }
}

export function renderEditor() {
  const current = state.prompts.current;
  const empty = $("#editor-empty");
  const content = $("#editor-content");
  if (!current) {
    empty.hidden = false;
    content.hidden = true;
    return;
  }
  empty.hidden = true;
  content.hidden = false;
  $("#ed-seq").textContent = `No. ${pad(current.seq, 4)}`;
  $("#ed-serial").textContent = pad(current.seq, 2);
  $("#ed-title").value = current.title || "";
  $("#ed-source").textContent = current.source || "手动录入";
  $("#ed-updated").textContent = relativeTime(current.updated);
  $("#ed-prompt").value = current.prompt || "";
  $("#ed-negative").value = current.negative || "";
  $("#ed-notes").value = current.notes || "";
  $("#ed-language").textContent = /[A-Za-z]{4,}/.test(current.prompt || "") ? "CN / EN MIXED" : "CN";
  $("#btn-fav").querySelector(".heart").textContent = current.favorite ? "♥" : "♡";
  $("#btn-fav").classList.toggle("is-favorite", Boolean(current.favorite));
  $("#btn-fav").setAttribute("aria-label", current.favorite ? "取消收藏" : "收藏提示词");
  const details = $("#ed-extra");
  if (current.negative || current.notes) details.open = true;
  renderCategoryChips();
  renderEditorCharacters();
  renderTags();
  updatePromptCounts();
  autoGrowPrompt();
  updateSaveState("saved", `已保存 · ${formatClock()}`);
  $("#rag-drawer").hidden = true;
  $("#rag-list").innerHTML = "";
}

export function renderCategoryChips() {
  const current = state.prompts.current;
  const container = $("#ed-categories");
  if (!current) {
    container.innerHTML = "";
    return;
  }
  const chips = [];
  for (const [dimension, values] of Object.entries(current.categories || {})) {
    for (const value of values) {
      chips.push(`<span class="cat-chip"><span class="cat-dim">${escapeHtml(dimension)}</span><span class="cat-value">${escapeHtml(value)}</span><button type="button" class="cat-remove" data-cat-remove="1" data-dimension="${escapeAttr(dimension)}" data-value="${escapeAttr(value)}" aria-label="移除 ${escapeAttr(dimension)} ${escapeAttr(value)}">×</button></span>`);
    }
  }
  container.innerHTML = chips.join("");
}

export function renderEditorCharacters() {
  const current = state.prompts.current;
  const container = $("#ed-characters");
  if (!container) return;
  const characters = current?.characters || [];
  container.hidden = !characters.length;
  if (!characters.length) {
    container.innerHTML = "";
    return;
  }
  container.innerHTML = `<span class="mini-label">CAST</span>` + characters.map((character) => {
    const cover = character.coverImage;
    return `<button type="button" class="editor-character-chip" data-editor-character="${escapeAttr(character.id)}" title="打开人物卡 ${escapeAttr(character.name)}">${cover ? `<img src="${escapeAttr(cover.thumbUrl)}" alt="">` : `<span>${escapeHtml(Array.from(character.name || "?").slice(0, 1).join(""))}</span>`}<span>${escapeHtml(character.name)}</span></button>`;
  }).join("");
}

export function openCharacterFromPrompt(characterId) {
  setView("cast").then(() => selectCharacter(characterId, { force: true }));
}

export function renderTags() {
  const current = state.prompts.current;
  const container = $("#ed-tags");
  if (!current) {
    container.innerHTML = "";
    return;
  }
  container.innerHTML = (current.tags || []).map((tag) => `<span class="tag-pill">${escapeHtml(tag)}<button type="button" data-tag-remove="${escapeAttr(tag)}" aria-label="移除标签 ${escapeAttr(tag)}">×</button></span>`).join("");
}

export function autoGrowPrompt() {
  const textarea = $("#ed-prompt");
  if (!textarea) return;
  textarea.style.height = "auto";
  textarea.style.height = `${Math.max(218, textarea.scrollHeight)}px`;
}

export function updatePromptCounts() {
  const current = state.prompts.current;
  const text = current?.prompt || "";
  $("#ed-charcount").textContent = `${Array.from(text).length} 字`;
  $("#ed-tokencount").textContent = `≈ ${tokenEstimate(text)} tokens`;
}

export function updateSaveState(kind, text) {
  const el = $("#save-state");
  if (!el) return;
  el.classList.toggle("is-dirty", kind === "dirty");
  el.classList.toggle("is-saved", kind === "saved");
  el.classList.toggle("is-error", kind === "error");
  const label = el.querySelector("span:last-child");
  if (label) label.textContent = text;
}

export function markDirty() {
  const s = state.prompts;
  if (!s.current) return;
  s.dirty = true;
  updateSaveState("dirty", "有未保存修改");
  if (s.saveTimer) window.clearTimeout(s.saveTimer);
  s.saveTimer = window.setTimeout(() => saveCurrentPrompt(true), 1600);
}

export function collectPromptPayload() {
  const current = state.prompts.current;
  return {
    title: $("#ed-title").value.trim(),
    prompt: $("#ed-prompt").value,
    negative: $("#ed-negative").value,
    notes: $("#ed-notes").value,
    categories: current.categories || {},
    tags: current.tags || [],
    favorite: Boolean(current.favorite),
  };
}

export async function saveCurrentPrompt(silent = false) {
  const s = state.prompts;
  if (!s.current) return true;
  if (!s.dirty && silent) return true;
  if (s.saving) {
    if (s.savePromise) return s.savePromise;
    return false;
  }
  s.saving = true;
  updateSaveState("dirty", "正在保存…");
  s.savePromise = (async () => {
    try {
      const payload = collectPromptPayload();
      const data = await api(`/api/prompts/${encodeURIComponent(s.current.id)}`, { method: "PUT", body: payload });
      s.current = data.prompt;
      s.dirty = false;
      if (s.saveTimer) window.clearTimeout(s.saveTimer);
      s.saveTimer = null;
      updateSaveState("saved", `已保存 · ${formatClock()}`);
      syncPromptCardFromCurrent();
      $("#ed-source").textContent = s.current.source || "手动录入";
      $("#ed-updated").textContent = relativeTime(s.current.updated);
      if (!silent) toast("提示词已保存。", "success");
      return true;
    } catch (error) {
      updateSaveState("error", "保存失败 · 点击重试");
      if (!silent) toast(error.message, "error");
      return false;
    } finally {
      s.saving = false;
      s.savePromise = null;
    }
  })();
  return s.savePromise;
}

export async function createPrompt() {
  if (state.prompts.dirty) {
    const saved = await saveCurrentPrompt(false);
    if (!saved) return;
  }
  try {
    const data = await api("/api/prompts", {
      method: "POST",
      body: { title: "未命名提示词", prompt: "", negative: "", notes: "", categories: {}, tags: [] },
    });
    const created = data.prompt;
    state.prompts.q = "";
    state.prompts.filters.clear();
    state.prompts.favorite = false;
    state.prompts.imageOnly = false;
    $("#desk-search").value = "";
    $("#desk-search").focus();
    state.prompts.current = null;
    state.prompts.selectedId = null;
    await loadPrompts();
    await selectPrompt(created.id, { skipSave: true });
    await refreshStats();
    window.setTimeout(() => {
      $("#ed-title").focus();
      $("#ed-title").select();
    }, 120);
    toast("新提示词已加入档案。", "success");
  } catch (error) {
    toast(error.message, "error");
  }
}

export async function deleteCurrentPrompt() {
  const current = state.prompts.current;
  if (!current) return;
  const confirmed = await confirmDialog({
    kicker: "DELETE PROMPT",
    title: "删除这条提示词？",
    message: `「<strong>${escapeHtml(current.title)}</strong>」的正文与分类会从磁盘移除。关联影像会保留，但不再有提示词链接。这个操作不可撤销。`,
    confirmLabel: "删除提示词",
    danger: true,
  });
  if (!confirmed) return;
  try {
    await api(`/api/prompts/${encodeURIComponent(current.id)}`, { method: "DELETE" });
    state.prompts.current = null;
    state.prompts.selectedId = null;
    state.prompts.dirty = false;
    state.refImageId = null;
    renderEditor();
    renderExposure();
    await Promise.all([loadPrompts(), refreshStats()]);
    toast("提示词已删除。");
  } catch (error) {
    toast(error.message, "error");
  }
}

export async function togglePromptFavorite() {
  const current = state.prompts.current;
  if (!current) return;
  current.favorite = !current.favorite;
  $("#btn-fav").querySelector(".heart").textContent = current.favorite ? "♥" : "♡";
  $("#btn-fav").classList.toggle("is-favorite", current.favorite);
  markDirty();
  await saveCurrentPrompt(true);
}

export function openCategoryPopover(anchor) {
  const current = state.prompts.current;
  if (!current) return;
  if (!state.taxonomy.length) {
    toast("还没有分类维度，先去分类词典建一个。", "error");
    setView("taxonomy");
    return;
  }
  renderCategoryPopover();
  const popover = $("#category-popover");
  popover.hidden = false;
  const width = Math.min(385, window.innerWidth - 24);
  const rect = anchor.getBoundingClientRect();
  let left = clamp(rect.left, 12, window.innerWidth - width - 12);
  popover.style.width = `${width}px`;
  const height = Math.min(popover.scrollHeight || 420, window.innerHeight - 24);
  let top = rect.bottom + 8;
  if (top + height > window.innerHeight - 10) top = Math.max(10, rect.top - height - 8);
  popover.style.left = `${left}px`;
  popover.style.top = `${top}px`;
  state.categoryPopoverOpen = true;
}

export function renderCategoryPopover() {
  const current = state.prompts.current;
  const popover = $("#category-popover");
  if (!current) return;
  const selected = new Set(categoryChips(current.categories).map(({ dimension, value }) => `${dimension}\u0000${value}`));
  const body = state.taxonomy.map((dimension) => {
    const values = (dimension.values || []).map((value) => (typeof value === "string" ? value : value.name));
    return `<div class="popover-dimension">
      <div class="popover-dimension-head"><span>${escapeHtml(dimension.id || "")}</span><strong>${escapeHtml(dimension.name)}</strong></div>
      <div class="popover-values">
        ${values.map((value) => `<button type="button" class="popover-value${selected.has(`${dimension.name}\u0000${value}`) ? " is-active" : ""}" data-cat-dimension="${escapeAttr(dimension.name)}" data-cat-value="${escapeAttr(value)}">${escapeHtml(value)}</button>`).join("")}
      </div>
    </div>`;
  }).join("");
  popover.innerHTML = `
    <div class="category-popover-head">
      <div><p class="eyebrow">CLASSIFICATION</p><strong>编辑分类</strong></div>
      <button type="button" data-cat-close="1" aria-label="关闭">×</button>
    </div>
    <div class="category-popover-body">${body}</div>
    <div class="category-popover-foot">
      <button type="button" class="text-link" data-cat-manage="1">管理词典 ↗</button>
      <button type="button" class="button button-paper" data-cat-done="1">完成</button>
    </div>`;
}

export function closeCategoryPopover() {
  const popover = $("#category-popover");
  if (popover && !popover.hidden) popover.hidden = true;
  state.categoryPopoverOpen = false;
}

export function toggleCategory(dimension, value) {
  const current = state.prompts.current;
  if (!current) return;
  current.categories = current.categories || {};
  const list = current.categories[dimension] || [];
  if (list.includes(value)) {
    const next = list.filter((item) => item !== value);
    if (next.length) current.categories[dimension] = next;
    else delete current.categories[dimension];
  } else {
    current.categories[dimension] = [...list, value];
  }
  renderCategoryChips();
  const active = (current.categories[dimension] || []).includes(value);
  const button = document.querySelector(`#category-popover [data-cat-dimension="${CSS.escape(dimension)}"][data-cat-value="${CSS.escape(value)}"]`);
  button?.classList.toggle("is-active", active);
  markDirty();
}

export function removeCategory(dimension, value) {
  const current = state.prompts.current;
  if (!current) return;
  const next = (current.categories[dimension] || []).filter((item) => item !== value);
  if (next.length) current.categories[dimension] = next;
  else delete current.categories[dimension];
  renderCategoryChips();
  markDirty();
}

export function addTags(raw) {
  const current = state.prompts.current;
  if (!current) return;
  const values = String(raw || "").split(/[,，、;；]/).map((item) => item.trim()).filter(Boolean);
  if (!values.length) return;
  current.tags = [...new Set([...(current.tags || []), ...values])];
  renderTags();
  markDirty();
}

export function removeTag(tag) {
  const current = state.prompts.current;
  if (!current) return;
  current.tags = (current.tags || []).filter((item) => item !== tag);
  renderTags();
  markDirty();
}

export async function toggleRag() {
  const current = state.prompts.current;
  if (!current) return;
  const drawer = $("#rag-drawer");
  if (!drawer.hidden) {
    drawer.hidden = true;
    return;
  }
  drawer.hidden = false;
  await loadRelated(current.id);
  drawer.scrollIntoView({ behavior: "smooth", block: "nearest" });
}

export async function loadRelated(promptId, force = false) {
  const s = state.prompts;
  if (!force && s.related.length) {
    renderRelated();
    return;
  }
  s.relatedLoading = true;
  $("#rag-list").innerHTML = `<div class="inline-loading">正在从本地索引取回参考…</div>`;
  try {
    const data = await api(`/api/prompts/${encodeURIComponent(promptId)}/related?limit=5`);
    s.related = data.items || [];
    renderRelated();
  } catch (error) {
    $("#rag-list").innerHTML = `<div class="inline-loading">取回失败：${escapeHtml(error.message)}</div>`;
  } finally {
    s.relatedLoading = false;
  }
}

export function renderRelated() {
  const s = state.prompts;
  if (!s.related.length) {
    $("#rag-list").innerHTML = `<div class="inline-loading">没有找到足够相近的参考。换一条提示词试试。</div>`;
    return;
  }
  $("#rag-list").innerHTML = s.related.map((item) => {
    const thumb = item.primaryImage?.thumbUrl;
    const reason = item.reason || (item.matches?.length ? `命中 · ${item.matches.join(" / ")}` : "语义邻近");
    return `<button type="button" class="rag-card" data-rag-id="${escapeAttr(item.id)}">
      ${thumb ? `<img class="rag-thumb" src="${escapeAttr(thumb)}" alt="" loading="lazy">` : `<span class="rag-thumb"></span>`}
      <span class="rag-copy"><strong>${escapeHtml(item.title)}</strong><span>${escapeHtml(reason)}</span></span>
      <span class="rag-score">${Number(item.score || 0).toFixed(1)}</span>
    </button>`;
  }).join("");
}

export function currentReferenceImage() {
  const images = state.prompts.current?.images || [];
  if (!images.length) return null;
  return images.find((image) => image.id === state.refImageId) || images[0];
}

export function renderExposure() {
  const current = state.prompts.current;
  const media = $("#exposure-media");
  const caption = $("#exposure-caption");
  const images = current?.images || [];
  const ref = currentReferenceImage();
  if (!current) {
    media.innerHTML = `<div class="exposure-empty"><span class="empty-lens" aria-hidden="true"></span><p>尚未曝光</p><small>选中一条提示词，影像会在这里显影</small></div>`;
    caption.innerHTML = "";
    $("#linked-count").textContent = "0";
    $("#linked-images").innerHTML = `<p class="mini-empty">还没有关联影像</p>`;
    $("#btn-seedance").disabled = true;
    $("#btn-generate").disabled = false;
    return;
  }
  if (ref) {
    state.refImageId = ref.id;
    media.innerHTML = `<img src="${escapeAttr(ref.imageUrl)}" alt="${escapeAttr(ref.title)}" loading="lazy">`;
    caption.innerHTML = `<span><strong>IMG.${pad(ref.seq, 3)}</strong> · ${escapeHtml(SOURCE_LABEL[ref.source] || ref.source)}</span><span class="caption-source">${escapeHtml(firstCategory(ref, "画风") || "—")}</span>`;
  } else {
    media.innerHTML = `<div class="exposure-empty"><span class="empty-lens" aria-hidden="true"></span><p>尚未曝光</p><small>生成之后，影像会归档在这里</small></div>`;
    caption.innerHTML = `<span>PROMPT · ${escapeHtml(current.title)}</span><span class="caption-source">NO IMAGE</span>`;
  }
  $("#linked-count").textContent = String(images.length);
  renderLinkedImages(images, ref);
  renderGenRefStrip(images);
  $("#btn-seedance").disabled = !ref;
  $("#btn-generate").disabled = false;
}

export function renderGenRefStrip(images) {
  const container = $("#gen-ref-strip");
  if (!container) return;
  const available = Array.isArray(images) ? images : [];
  const valid = new Set(available.map((item) => item.id));
  state.genRefImageIds = (state.genRefImageIds || []).filter((id) => valid.has(id));
  const count = $("#gen-ref-count");
  if (!available.length) {
    container.innerHTML = `<p class="mini-empty">先生成或上传影像，才能拿来当参考图</p>`;
    if (count) count.textContent = "0";
    return;
  }
  container.innerHTML = available
    .map((item) => {
      const on = state.genRefImageIds.includes(item.id);
      return `<button type="button" class="ref-thumb${on ? " is-on" : ""}" data-gen-ref="${escapeAttr(item.id)}" title="${escapeAttr(item.title || "")}">
        <img src="${escapeAttr(item.imageUrl)}" alt="" loading="lazy"><span>${on ? "✓" : ""}</span></button>`;
    })
    .join("");
  if (count) count.textContent = String(state.genRefImageIds.length);
}

document.addEventListener("click", (event) => {
  const target = event.target instanceof Element ? event.target.closest("[data-gen-ref]") : null;
  if (target) {
    const id = target.dataset.genRef;
    const list = state.genRefImageIds || (state.genRefImageIds = []);
    const index = list.indexOf(id);
    if (index >= 0) list.splice(index, 1);
    else if (list.length < 8) list.push(id);
    renderGenRefStrip(state.prompts.current?.images || []);
    return;
  }
  if (event.target instanceof Element && event.target.closest("#btn-gen-ref-clear")) {
    state.genRefImageIds = [];
    renderGenRefStrip(state.prompts.current?.images || []);
  }
});

export function renderLinkedImages(images, ref) {
  const container = $("#linked-images");
  if (!images.length) {
    container.innerHTML = `<p class="mini-empty">还没有关联影像。按下方按钮生成，或上传一张。</p>`;
    return;
  }
  container.innerHTML = images.map((image) => `
    <button type="button" class="mini-frame${ref?.id === image.id ? " is-active" : ""}" data-ref-image="${escapeAttr(image.id)}" title="${escapeAttr(image.title)}">
      <img src="${escapeAttr(image.thumbUrl)}" alt="${escapeAttr(image.title)}" loading="lazy">
      <span class="mini-seq">${pad(image.seq, 2)}</span>
    </button>`).join("");
}

export async function generateImage() {
  const current = state.prompts.current;
  if (!current || state.generationBusy) return;
  if (!hasMediaKey()) {
    openSettings({ hint: "生成影像需要先配置 Agent Plan Key 或普通方舟 Key。密钥只会保存在本机服务端。" });
    return;
  }
  const prompt = $("#ed-prompt").value.trim();
  if (!prompt) {
    toast("提示词是空的，先写一点画面。", "error");
    $("#ed-prompt").focus();
    return;
  }
  const saved = await saveCurrentPrompt(true);
  if (!saved) return;
  state.generationBusy = true;
  const button = $("#btn-generate");
  const status = $("#gen-status");
  button.classList.add("is-loading");
  button.disabled = true;
  button.querySelector(".expose-label b").textContent = "显影中…";
  button.querySelector(".expose-label small").textContent = "SEEDREAM / 请稍候";
  status.classList.remove("is-error", "is-success");
  status.innerHTML = `正在请求 Seedream · 可能需要 30–90 秒<div class="gen-progress"></div>`;
  try {
    const data = await api("/api/generate/image", {
      method: "POST",
      body: {
        promptId: current.id,
        prompt,
        model: $("#gen-model").value,
        size: $("#gen-size").value,
        watermark: $("#gen-watermark").checked,
        referenceImageIds: state.genRefImageIds || [],
      },
    });
    const detail = await api(`/api/prompts/${encodeURIComponent(current.id)}`);
    state.prompts.current = detail.prompt;
    state.refImageId = data.images?.[0]?.id || state.prompts.current.images?.[0]?.id || null;
    renderExposure();
    syncPromptCardFromCurrent();
    await refreshStats();
    status.classList.add("is-success");
    status.textContent = `${data.count || 1} 张影像已入库 · ${data.model || ""}`;
    toast("Seedream 影像已归档。", "success");
    const ref = currentReferenceImage();
    if (ref) {
      $("#gen-status").innerHTML = `已归档 IMG.${pad(ref.seq, 4)} · ${escapeHtml(data.model || "")}<div class="gen-progress" style="opacity:.3"></div>`;
    }
  } catch (error) {
    status.classList.add("is-error");
    status.textContent = error.message;
    toast(error.message, "error", 5000);
  } finally {
    state.generationBusy = false;
    button.classList.remove("is-loading");
    button.disabled = false;
    button.querySelector(".expose-label b").textContent = "生成影像";
    button.querySelector(".expose-label small").textContent = "SEEDREAM / ARK";
  }
}

export function openFilePicker(promptId = null) {
  state.uploadContext = { promptId };
  $("#file-input").value = "";
  $("#file-input").click();
}

export async function handleFileSelected(event) {
  const file = event.target.files?.[0];
  if (!file) return;
  if (!/^image\/(png|jpeg|webp)$/.test(file.type)) {
    toast("只支持 PNG、JPEG 或 WebP 图片。", "error");
    return;
  }
  if (file.size > 24 * 1024 * 1024) {
    toast("图片超过 24 MB。", "error");
    return;
  }
  const dataUrl = await new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result));
    reader.onerror = () => reject(new Error("无法读取图片"));
    reader.readAsDataURL(file);
  }).catch((error) => {
    toast(error.message, "error");
    return null;
  });
  if (!dataUrl) return;
  state.pendingUpload = { file, dataUrl, promptId: state.uploadContext?.promptId || null };
  openUploadModal();
}

export function openUploadModal() {
  const pending = state.pendingUpload;
  if (!pending) return;
  const current = state.prompts.current;
  const defaultPromptId = pending.promptId || "";
  const defaultTitle = pending.file.name.replace(/\.[^.]+$/, "") || "上传影像";
  const promptName = current && current.id === defaultPromptId ? current.title : "";
  const body = `
    <div class="upload-preview"><img src="${escapeAttr(pending.dataUrl)}" alt="待上传图片"></div>
    <div class="upload-meta"><span>${escapeHtml(pending.file.name)}</span><span>${(pending.file.size / 1024 / 1024).toFixed(1)} MB</span></div>
    <div class="form-grid">
      <label class="form-field full"><span class="field-label">TITLE / 影像标题</span><input id="upload-title" value="${escapeAttr(defaultTitle)}" maxlength="120"></label>
      <label class="form-field full"><span class="field-label">LINKED PROMPT / 关联提示词</span><select id="upload-prompt"><option value="">不关联</option>${promptName ? `<option value="${escapeAttr(defaultPromptId)}" selected>${escapeHtml(promptName)}</option>` : ""}</select><span class="field-hint">关联后会继承提示词的分类，并出现在它的关联影像里。</span></label>
      <label class="form-field full"><span class="field-label">TAGS / 标签</span><input id="upload-tags" placeholder="用逗号分隔，留空则继承关联提示词标签"></label>
    </div>`;
  openModal({
    kicker: "INGEST FRAME / 入库",
    title: "上传一张影像",
    lede: "原图与缩略图会一起写入本地影像档案。",
    body,
    footer: `<span class="foot-note">图片保留在 <code>vault/images/</code></span><div class="modal-foot-actions"><button type="button" class="button button-ghost" data-modal-close="1">取消</button><button type="button" class="button button-accent" id="upload-confirm">保存到档案</button></div>`,
    onMount: async (layer) => {
      const select = $("#upload-prompt", layer);
      try {
        const data = await api("/api/prompts?limit=300&sort=oldest");
        const items = data.items || [];
        const existing = new Set(Array.from(select.options).map((option) => option.value));
        for (const item of items) {
          if (!existing.has(item.id)) {
            const option = document.createElement("option");
            option.value = item.id;
            option.textContent = `#${pad(item.seq, 4)} · ${item.title}`;
            select.appendChild(option);
          }
        }
        if (defaultPromptId) select.value = defaultPromptId;
      } catch {
        /* the quick list is enough */
      }
      $("#upload-title", layer)?.focus();
      $("#upload-confirm", layer)?.addEventListener("click", async (event) => {
        const button = event.currentTarget;
        const promptId = $("#upload-prompt", layer).value || null;
        const title = $("#upload-title", layer).value.trim() || defaultTitle;
        const tagsRaw = $("#upload-tags", layer).value.trim();
        setBusy(button, true, "正在入库…");
        try {
          const data = await api("/api/images/upload", {
            method: "POST",
            body: {
              dataUrl: pending.dataUrl,
              filename: pending.file.name,
              title,
              promptId,
              ...(tagsRaw ? { tags: tagsRaw.split(/[,，、]/).map((item) => item.trim()).filter(Boolean) } : {}),
            },
          });
          closeModal();
          state.pendingUpload = null;
          await refreshStats();
          if (state.view === "archive") {
            await loadImages({ silent: true });
            state.archive.loaded = true;
            await selectImage(data.image.id, { force: true });
          }
          if (state.prompts.current && promptId === state.prompts.current.id) {
            const detail = await api(`/api/prompts/${encodeURIComponent(promptId)}`);
            state.prompts.current = detail.prompt;
            state.refImageId = data.image.id;
            renderExposure();
          }
          toast("影像已入库。", "success");
        } catch (error) {
          toast(error.message, "error");
          setBusy(button, false);
        }
      });
    },
    onClose: () => {
      state.pendingUpload = null;
    },
  });
}

export function imageQueryParams() {
  const s = state.archive;
  const params = new URLSearchParams();
  params.set("limit", "120");
  let sort = s.sort;
  if (!s.q.trim() && sort === "relevance") sort = "newest";
  params.set("sort", sort);
  if (s.q.trim()) params.set("q", s.q.trim());
  for (const filter of s.filters) params.append("f", filter);
  if (s.favorite) params.set("favorite", "1");
  if (s.videoOnly) params.set("hasVideo", "1");
  return params;
}

export async function loadImages({ initial = false, silent = false } = {}) {
  const s = state.archive;
  const requestId = ++s.requestSeq;
  s.loading = true;
  const grid = $("#archive-grid");
  if (!silent && !s.items.length) {
    grid.innerHTML = `<div class="loading-panel"><span class="spinner"></span><p>正在打开片盒…</p></div>`;
  }
  try {
    const data = await api(`/api/images?${imageQueryParams().toString()}`);
    if (requestId !== s.requestSeq) return;
    s.items = data.items || [];
    s.facets = data.facets || [];
    s.total = data.total || 0;
    s.took = data.tookMs || 0;
    s.loaded = true;
    updateSearchMeta("archive", data);
    renderArchiveGrid();
    renderFacetGroups("archive");
    if (initial && !s.detail && s.items.length) {
      await selectImage(s.items[0].id, { skipSave: true });
    } else if (
      !initial &&
      s.detail &&
      !s.promptDirty &&
      s.items.length &&
      !s.items.some((item) => item.id === s.selectedId)
    ) {
      await selectImage(s.items[0].id, { skipSave: true });
    }
    if (s.selectedId) markActiveImage();
  } catch (error) {
    if (requestId !== s.requestSeq) return;
    grid.innerHTML = `<div class="empty-results"><span class="empty-glyph">!</span><h3>片盒没有打开</h3><p>${escapeHtml(error.message)}</p><button type="button" class="button button-ghost" data-archive-retry="1">重试</button></div>`;
    toast(error.message, "error");
  } finally {
    s.loading = false;
  }
}

export function renderArchiveGrid() {
  const s = state.archive;
  const grid = $("#archive-grid");
  if (!s.items.length) {
    const hasFilters = s.q.trim() || s.filters.size || s.favorite || s.videoOnly;
    grid.innerHTML = `<div class="empty-results"><span class="empty-glyph">▣</span><h3>${hasFilters ? "没有匹配的取景框" : "片盒还是空的"}</h3><p>${hasFilters ? "放宽筛选，或者换一个词。" : "上传一张影像，或从提示词生成第一张。"}</p><button type="button" class="button button-ghost" data-archive-empty="${hasFilters ? "reset" : "upload"}">${hasFilters ? "清空筛选" : "＋ 上传影像"}</button></div>`;
    return;
  }
  grid.innerHTML = s.items.map((image, index) => {
    const style = firstCategory(image, "画风");
    const people = firstCategory(image, "人群");
    const stateLabel = image.videoCount ? "▷ MOTION" : image.source === "placeholder" ? "SAMPLE" : "FRAME";
    return `<button type="button" class="contact-card${s.selectedId === image.id ? " is-active" : ""}" data-image-id="${escapeAttr(image.id)}" style="--i:${Math.min(index, 12)}" aria-pressed="${s.selectedId === image.id}">
      <span class="contact-image">
        <img src="${escapeAttr(image.thumbUrl)}" alt="${escapeAttr(image.title)}" loading="lazy">
        <span class="frame-scan"></span>
        <span class="frame-state${image.videoCount ? " is-video" : ""}">${stateLabel}</span>
        <span class="frame-idx">I.${pad(image.seq, 3)}</span>
      </span>
      <span class="contact-caption"><strong>${escapeHtml(image.title)}</strong><span>${escapeHtml(style || people || "—")}</span></span>
    </button>`;
  }).join("");
  markActiveImage();
}

export function markActiveImage() {
  for (const card of $$("#archive-grid .contact-card")) {
    const active = card.dataset.imageId === state.archive.selectedId;
    card.classList.toggle("is-active", active);
    card.setAttribute("aria-pressed", String(active));
  }
}

export async function selectImage(imageId, options = {}) {
  if (!imageId) return;
  const s = state.archive;
  if (s.promptDirty) {
    const saved = await saveArchivePrompt(true);
    if (!saved) {
      toast("关联提示词的修改没有保存成功，暂不切换。", "error");
      return;
    }
  }
  if (s.selectedId === imageId && s.detail && !options.force) {
    markActiveImage();
    return;
  }
  try {
    const data = await api(`/api/images/${encodeURIComponent(imageId)}`);
    s.detail = data.image;
    s.selectedId = imageId;
    s.promptDirty = false;
    markActiveImage();
    renderArchiveDetail();
    updateArchivePromptDirtyUI();
    const card = $(`#archive-grid .contact-card[data-image-id="${CSS.escape(imageId)}"]`);
    card?.scrollIntoView({ block: "nearest", behavior: "smooth" });
  } catch (error) {
    toast(error.message, "error");
  }
}

export function renderArchiveDetail() {
  const image = state.archive.detail;
  const container = $("#archive-detail");
  if (!image) {
    container.innerHTML = `<div class="detail-empty"><span class="detail-mark">▣</span><p class="eyebrow">FRAME INSPECTOR</p><h2>选一帧影像</h2><p>查看关联提示词、画幅与来源。也可以直接以它为首帧生成视频。</p></div>`;
    return;
  }
  const prompt = image.prompt;
  const categories = categoryChips(image.categories, 12);
  const typeLabel = image.width && image.height ? `${image.width} × ${image.height}` : "—";
  const videos = image.videos || [];
  container.innerHTML = `
    <div class="detail-content">
      <div class="detail-toolbar">
        <p class="eyebrow">FRAME / I.${pad(image.seq, 4)}</p>
        <div class="detail-toolbar-actions">
          <button type="button" class="icon-button small" data-detail-action="favorite" title="${image.favorite ? "取消收藏" : "收藏影像"}" aria-label="${image.favorite ? "取消收藏" : "收藏影像"}"><span class="heart" style="color:${image.favorite ? "var(--accent)" : "inherit"}">${image.favorite ? "♥" : "♡"}</span></button>
          <button type="button" class="icon-button small danger-hover" data-detail-action="delete" title="删除影像" aria-label="删除影像"><svg viewBox="0 0 24 24"><path d="M4 7h16M9 7V4h6v3M6.5 7l.8 13h9.4l.8-13M10 11v5M14 11v5"/></svg></button>
        </div>
      </div>
      <div class="detail-photo">
        <button type="button" class="detail-photo-open" data-detail-action="lightbox" aria-label="查看大图" title="查看大图">
          <img src="${escapeAttr(image.imageUrl)}" alt="${escapeAttr(image.title)}">
          <span class="photo-zoom">查看大图 ↗</span>
        </button>
        <span class="photo-index">${escapeHtml(SOURCE_LABEL[image.source] || image.source)} · ${escapeHtml(image.model || "unknown")}</span>
      </div>
      <div class="detail-heading">
        <h2>${escapeHtml(image.title)}</h2>
        <div class="detail-sub">
          <span>${escapeHtml(SOURCE_LABEL[image.source] || image.source)}</span>
          <span>${typeLabel}</span>
          <span>${escapeHtml(formatDate(image.created))}</span>
          <span>${videos.length ? `${videos.length} 段动态` : "静态影像"}</span>
        </div>
      </div>
      <div class="detail-categories">${categories.map(({ dimension, value }) => `<span class="cat-chip"><span class="cat-dim">${escapeHtml(dimension)}</span><span class="cat-value">${escapeHtml(value)}</span></span>`).join("") || `<span class="cat-chip"><span class="cat-value">未分类</span></span>`}</div>
      <div class="detail-actions">
        <button type="button" class="button button-accent" data-detail-action="seedance">用这帧生成视频 <span>↗</span></button>
        ${prompt ? `<button type="button" class="button button-ghost" data-detail-action="open-prompt">打开关联提示词</button>` : `<button type="button" class="button button-ghost" data-detail-action="find-prompt">找相近提示词</button>`}
      </div>
      <div class="detail-section">
        <div class="detail-section-head"><span class="mini-label">LINKED PROMPT / 关联提示词</span>${prompt ? `<span class="eyebrow">${escapeHtml(prompt.title)}</span>` : ""}</div>
        ${prompt ? `
          <div class="detail-prompt-sheet">
            <textarea id="archive-prompt-text" aria-label="关联提示词正文">${escapeHtml(prompt.text)}</textarea>
            <div class="detail-prompt-actions">
              <span id="archive-save-state">修改会保存在关联提示词上</span>
              <button type="button" id="archive-prompt-save">保存提示词</button>
            </div>
          </div>` : `<div class="prompt-link-empty">这张影像没有关联提示词。可以在上传时关联，或到检索台寻找相近的提示词。</div>`}
      </div>
      <div class="detail-section">
        <div class="detail-section-head"><span class="mini-label">MOTION / 已生成片段</span><span class="eyebrow">${videos.length} CLIPS</span></div>
        <div class="video-list">
          ${videos.length ? videos.map((video) => `<div class="video-card"><video controls preload="metadata" src="${escapeAttr(video.videoUrl)}"></video><div class="video-meta"><span>${escapeHtml(video.title)} <em class="video-mode-tag">${video.mode === "character_reference" ? "REFERENCE" : "FIRST FRAME"}</em></span><span>${video.duration}s · ${escapeHtml(video.resolution)}</span></div></div>`).join("") : `<div class="prompt-link-empty">还没有动态片段。以首帧送入 Seedance 后会保存在这里。</div>`}
        </div>
      </div>
      <div class="detail-footer">
        <div>IMG.${pad(image.seq, 5)} · ${escapeHtml(image.source)}</div>
        <div>文件位于 vault/images/ · 元数据在 vault/images/*.json</div>
      </div>
    </div>`;
  updateArchivePromptDirtyUI();
}

export function updateArchivePromptDirtyUI() {
  const stateEl = $("#archive-save-state");
  const button = $("#archive-prompt-save");
  if (!stateEl || !button) return;
  stateEl.textContent = state.archive.promptDirty ? "有未保存修改" : "修改会保存在关联提示词上";
  button.style.borderColor = state.archive.promptDirty ? "rgba(226,83,47,.7)" : "";
  button.style.color = state.archive.promptDirty ? "#e2532f" : "";
}

export function markArchivePromptDirty() {
  if (!state.archive.detail?.prompt) return;
  state.archive.promptDirty = true;
  updateArchivePromptDirtyUI();
}

export async function saveArchivePrompt(silent = false) {
  const detail = state.archive.detail;
  const prompt = detail?.prompt;
  const textarea = $("#archive-prompt-text");
  if (!detail || !prompt || !textarea) return true;
  if (!state.archive.promptDirty) return true;
  if (state.archive.promptSaving) return false;
  state.archive.promptSaving = true;
  const button = $("#archive-prompt-save");
  if (button) {
    button.disabled = true;
    button.textContent = "保存中…";
  }
  try {
    const data = await api(`/api/prompts/${encodeURIComponent(prompt.id)}`, {
      method: "PUT",
      body: { prompt: textarea.value },
    });
    state.archive.promptDirty = false;
    detail.prompt.text = data.prompt.prompt;
    if (state.prompts.current?.id === prompt.id && !state.prompts.dirty) {
      state.prompts.current.prompt = data.prompt.prompt;
      $("#ed-prompt").value = data.prompt.prompt;
      updatePromptCounts();
      autoGrowPrompt();
    }
    if (button) {
      button.disabled = false;
      button.textContent = "保存提示词";
    }
    updateArchivePromptDirtyUI();
    if (!silent) toast("关联提示词已保存。", "success");
    return true;
  } catch (error) {
    if (button) {
      button.disabled = false;
      button.textContent = "重试保存";
    }
    toast(error.message, "error");
    return false;
  } finally {
    state.archive.promptSaving = false;
  }
}

export async function deleteArchiveImage() {
  const image = state.archive.detail;
  if (!image) return;
  const confirmed = await confirmDialog({
    kicker: "DELETE FRAME",
    title: "删除这张影像？",
    message: `「<strong>${escapeHtml(image.title)}</strong>」及其实体文件会被移除。若有关联视频，也会一起删除。这个操作不可撤销。`,
    confirmLabel: "删除影像",
    danger: true,
  });
  if (!confirmed) return;
  try {
    await api(`/api/images/${encodeURIComponent(image.id)}`, { method: "DELETE" });
    state.archive.detail = null;
    state.archive.selectedId = null;
    if (state.prompts.current) {
      const detail = await api(`/api/prompts/${encodeURIComponent(state.prompts.current.id)}`);
      state.prompts.current = detail.prompt;
      if (!state.prompts.current.images?.some((item) => item.id === state.refImageId)) {
        state.refImageId = null;
      }
      renderExposure();
    }
    await Promise.all([loadImages({ silent: true }), refreshStats()]);
    toast("影像已删除。");
  } catch (error) {
    toast(error.message, "error");
  }
}

export async function toggleArchiveFavorite() {
  const image = state.archive.detail;
  if (!image) return;
  try {
    const data = await api(`/api/images/${encodeURIComponent(image.id)}`, {
      method: "PATCH",
      body: { favorite: !image.favorite },
    });
    state.archive.detail.favorite = data.image.favorite;
    const item = state.archive.items.find((entry) => entry.id === image.id);
    if (item) item.favorite = data.image.favorite;
    renderArchiveDetail();
    toast(data.image.favorite ? "已加入收藏影像。" : "已取消收藏。", "success");
  } catch (error) {
    toast(error.message, "error");
  }
}

export const CAST_FIELD_MAP = {
  "cast-name": "name",
  "cast-one-liner": "oneLiner",
  "cast-face": "face",
  "cast-hair": "hair",
  "cast-body": "body",
  "cast-source-look": "appearance",
  "cast-outfit-top": "outfitTop",
  "cast-outfit-bottom": "outfitBottom",
  "cast-socks": "socks",
  "cast-shoes": "shoes",
  "cast-accessories": "accessories",
  "cast-outfit": "outfit",
  "cast-personality": "personality",
  "cast-background": "background",
  "cast-notes": "notes",
};

export const FEATURED_CAST_NAMES = ["莉娜", "织雪", "如花"];

export function featuredCastItems(items) {
  const chosen = [];
  for (const name of FEATURED_CAST_NAMES) {
    const exact = items.filter((item) => String(item.name || "").trim() === name);
    const pool = exact.length
      ? exact
      : items.filter((item) => String(item.name || "").trim().startsWith(name));
    if (!pool.length) continue;
    pool.sort((a, b) => {
      const byUpdated = String(b.updated || "").localeCompare(String(a.updated || ""));
      return byUpdated || (Number(b.seq) || 0) - (Number(a.seq) || 0);
    });
    chosen.push(pool[0]);
  }
  return chosen;
}

export function visibleCastItems(s = state.cast) {
  const filtered = Boolean(s.q.trim() || s.peopleFilter.size);
  if (filtered) return s.items;
  const featured = featuredCastItems(s.items);
  if (!featured.length) return s.items;
  const selected = s.items.find((item) => item.id === s.selectedId);
  if (selected && !featured.some((item) => item.id === selected.id)) {
    featured.push(selected);
  }
  return featured;
}

export function castQueryParams() {
  const s = state.cast;
  const params = new URLSearchParams();
  params.set("limit", "300");
  if (s.q.trim()) params.set("q", s.q.trim());
  for (const person of s.peopleFilter) params.append("people", person);
  return params;
}

export async function loadCharacters({ initial = false, silent = false } = {}) {
  const s = state.cast;
  const requestId = ++s.requestSeq;
  s.loading = true;
  const grid = $("#cast-grid");
  if (!silent && !s.items.length) {
    grid.innerHTML = `<div class="loading-panel"><span class="spinner"></span><p>正在翻阅人物档案…</p></div>`;
  }
  try {
    const data = await api(`/api/characters?${castQueryParams().toString()}`);
    if (requestId !== s.requestSeq) return;
    s.items = data.items || [];
    s.peopleFacets = data.people || [];
    s.total = data.total || 0;
    s.loaded = true;
    const visible = visibleCastItems(s);
    $("#cast-count").textContent = visible.length;
    $("#cast-search-clear").hidden = !s.q;
    $("#cast-index-version").textContent = `CAST ${visible.length} ON FILE · ${data.tookMs ?? 0} MS`;
    renderCastPeopleFilters();
    renderCastGrid();
    if (initial && !s.detail && visible.length) {
      await selectCharacter(visible[0].id, { skipSave: true });
    } else if (
      !initial &&
      s.detail &&
      !s.dirty &&
      visible.length &&
      !visible.some((item) => item.id === s.selectedId)
    ) {
      await selectCharacter(visible[0].id, { skipSave: true });
    } else if (!visible.length && !s.detail) {
      renderCastDetail();
    }
    if (s.selectedId) markActiveCharacterCard();
  } catch (error) {
    if (requestId !== s.requestSeq) return;
    grid.innerHTML = `<div class="char-empty"><span class="empty-glyph">!</span><h3>人物档案还没有打开</h3><p>${escapeHtml(error.message)}</p><button type="button" class="button button-ghost" data-cast-retry="1">重试</button></div>`;
    toast(error.message, "error");
  } finally {
    s.loading = false;
  }
}

export function renderCastPeopleFilters() {
  const s = state.cast;
  const container = $("#cast-people-filter");
  if (!container) return;
  const values = s.peopleFacets || [];
  if (!values.length) {
    container.innerHTML = "";
    return;
  }
  container.innerHTML =
    `<button type="button" class="cast-person-chip${s.peopleFilter.size ? "" : " is-active"}" data-cast-person="">全部</button>` +
    values.map((item) => {
      const active = s.peopleFilter.has(item.value);
      return `<button type="button" class="cast-person-chip${active ? " is-active" : ""}" data-cast-person="${escapeAttr(item.value)}">${escapeHtml(item.value)}<span class="cast-person-count">${item.count}</span></button>`;
    }).join("");
}

export function renderCastGrid() {
  const s = state.cast;
  const grid = $("#cast-grid");
  const visible = visibleCastItems(s);
  if (!visible.length) {
    const hasFilters = s.q.trim() || s.peopleFilter.size;
    grid.innerHTML = `<div class="char-empty" style="grid-column:1/-1"><span class="empty-glyph">◒</span><h3>${hasFilters ? "没有匹配的角色" : "还没有人物卡"}</h3><p>${hasFilters ? "换个名字、标签，或放宽人群筛选。" : "把第一个角色的脸、衣服和故事留在这里。"}</p><button type="button" class="button button-ghost" data-cast-empty-action="${hasFilters ? "reset" : "new"}">${hasFilters ? "清空筛选" : "＋ 新建人物卡"}</button></div>`;
    const count = $("#cast-count");
    if (count) count.textContent = "0";
    return;
  }
  grid.innerHTML = visible.map((item, index) => {
    const cover = item.coverImage;
    const initial = Array.from(item.name || "?").slice(0, 1).join("");
    const people = item.people?.length ? item.people.join(" · ") : "未分类";
    return `<button type="button" class="cast-card${s.selectedId === item.id ? " is-active" : ""}" data-character-id="${escapeAttr(item.id)}" style="--i:${Math.min(index, 12)}" aria-pressed="${s.selectedId === item.id}">
      <span class="cast-portrait">
        ${cover ? `<img src="${escapeAttr(cover.thumbUrl)}" alt="${escapeAttr(item.name)}" loading="lazy">` : `<span class="cast-avatar"><span>${escapeHtml(initial)}</span><small>NO REFERENCE</small></span>`}
        <span class="cast-card-id">CH.${pad(item.seq, 3)}</span>
        <span class="cast-card-people">${escapeHtml(item.people?.[0] || "人物")}</span>
        ${item.lora ? `<span class="cast-card-lora" title="身份由 LoRA 承担">LoRA</span>` : ""}
        ${item.favorite ? '<span class="cast-card-fav">♥</span>' : ""}
      </span>
      <span class="cast-card-body">
        <h3>${escapeHtml(item.name)}</h3>
        <p>${escapeHtml(item.excerpt || item.oneLiner || "还没有人物描述。")}</p>
        <span class="cast-card-tags">${(item.tags || []).slice(0, 3).map((tag) => `<span>${escapeHtml(tag)}</span>`).join("")}</span>
        <span class="cast-card-foot"><span>${escapeHtml(people)} · ${escapeHtml(item.identityCode || "")}</span><span><b>${item.variantCount || 0}</b> 变体 · <b>${item.imageCount}</b> 图</span></span>
      </span>
    </button>`;
  }).join("");
  const count = $("#cast-count");
  if (count) count.textContent = String(visible.length);
  markActiveCharacterCard();
}

export function markActiveCharacterCard() {
  for (const card of $$("#cast-grid .cast-card")) {
    const active = card.dataset.characterId === state.cast.selectedId;
    card.classList.toggle("is-active", active);
    card.setAttribute("aria-pressed", String(active));
  }
}

export function refreshCastGridPreservingScroll() {
  const grid = $("#cast-grid");
  const top = grid?.scrollTop || 0;
  renderCastGrid();
  if (grid) grid.scrollTop = top;
}

export function syncCastItemFromDetail() {
  const s = state.cast;
  const detail = s.detail;
  if (!detail) return;
  const item = s.items.find((entry) => entry.id === detail.id);
  if (!item) return;
  Object.assign(item, {
    name: detail.name,
    people: detail.people,
    tags: detail.tags,
    favorite: detail.favorite,
    oneLiner: detail.oneLiner,
    excerpt: detail.excerpt,
    coverImage: detail.coverImage,
    imageCount: detail.imageCount,
    promptCount: detail.promptCount,
    imageIds: detail.imageIds,
    promptIds: detail.promptIds,
    updated: detail.updated,
  });
}

export async function selectCharacter(characterId, options = {}) {
  const s = state.cast;
  if (!characterId) return false;
  if (s.selectedId === characterId && s.detail && !options.force) return true;
  if (s.dirty && !options.skipSave) {
    const saved = await saveCurrentCharacter(false);
    if (!saved) {
      toast("当前人物卡没有保存成功，暂不切换。", "error");
      return false;
    }
  }
  try {
    const data = await api(`/api/characters/${encodeURIComponent(characterId)}`);
    s.detail = data.character;
    s.selectedId = characterId;
    s.dirty = false;
    s.saveTimer && window.clearTimeout(s.saveTimer);
    const visibleCard = $(`#cast-grid .cast-card[data-character-id="${CSS.escape(characterId)}"]`);
    if (!visibleCard) renderCastGrid();
    renderCastDetail();
    markActiveCharacterCard();
    const card = $(`#cast-grid .cast-card[data-character-id="${CSS.escape(characterId)}"]`);
    card?.scrollIntoView({ block: "nearest" });
    return true;
  } catch (error) {
    toast(error.message, "error");
    return false;
  }
}

export function renderCastDetail() {
  const card = state.cast.detail;
  const container = $("#cast-detail");
  if (!card) {
    container.innerHTML = `<div class="detail-empty"><span class="detail-mark">◒</span><p class="eyebrow">CHARACTER INSPECTOR</p><h2>选一个人物</h2><p>姓名、外貌、服装、表演方式与参考图会一起保存在本地。也可以从这里直接生成一条角色提示词。</p></div>`;
    return;
  }
  const peopleValues = [];
  const peopleDimension = state.taxonomy.find((dimension) => dimension.name === "人群");
  for (const value of peopleDimension?.values || []) {
    peopleValues.push(typeof value === "string" ? value : value.name);
  }
  for (const value of card.people || []) if (!peopleValues.includes(value)) peopleValues.push(value);
  const cover = card.coverImage;
  const sourceLook = String(card.appearance || "").trim();
  const currentLook = composeLook(card);
  const hasSeparateSource = Boolean(sourceLook && sourceLook !== currentLook);
  container.innerHTML = `
    <div class="character-editor">
      <div class="char-toolbar">
        <p class="eyebrow">CHARACTER / CH.${pad(card.seq, 4)}</p>
        <div class="char-toolbar-actions">
          <button type="button" class="icon-button small" id="cast-fav" aria-label="${card.favorite ? "取消收藏人物卡" : "收藏人物卡"}" title="${card.favorite ? "取消收藏" : "收藏人物卡"}"><span class="heart" style="color:${card.favorite ? "var(--accent)" : "inherit"}">${card.favorite ? "♥" : "♡"}</span></button>
          <button type="button" class="icon-button small danger-hover" id="cast-delete" aria-label="删除人物卡" title="删除人物卡"><svg viewBox="0 0 24 24"><path d="M4 7h16M9 7V4h6v3M6.5 7l.8 13h9.4l.8-13M10 11v5M14 11v5"/></svg></button>
        </div>
      </div>
      <div class="char-portrait">
        ${cover ? `<button type="button" class="char-portrait-open" data-cast-open-image="${escapeAttr(cover.id)}" aria-label="查看${escapeAttr(card.name)}的封面大图" title="查看大图"><img src="${escapeAttr(cover.imageUrl)}" alt="${escapeAttr(card.name)}"><span class="portrait-zoom">查看大图 ↗</span></button>` : `<div class="char-avatar-large"><strong>${escapeHtml(Array.from(card.name || "?").slice(0, 1).join(""))}</strong><span>NO REFERENCE IMAGE</span></div>`}
        <div class="char-portrait-meta"><span>CH.${pad(card.seq, 3)} / ${escapeHtml(card.people?.[0] || "人物")}</span><button type="button" data-cast-action="pick-images">更换参考图</button></div>
      </div>
      <div class="char-heading">
        <label class="sr-only" for="cast-name">角色名</label>
        <input id="cast-name" class="char-name-input" maxlength="80" value="${escapeAttr(card.name)}" placeholder="角色名">
        <p class="char-title-meta"><span>${card.imageCount} 张参考图 · ${card.promptCount} 条提示词 · ${card.videoCount || 0} 段场景视频</span><span>·</span><span>${relativeTime(card.updated)}</span></p>
        <div class="char-identity-row">
          <span class="mini-label">IDENTITY CORE</span>
          <button type="button" class="char-identity-code" data-cast-action="copy-identity" title="复制角色身份码">${escapeHtml(card.identityCode || "CHR-")}</button>
          <span class="char-style-chip" title="生成角色图时的默认画风">主画风 ${escapeHtml(styleLabel(card.styleKey) || "未锁定")}</span>
          <span class="char-identity-note">${card.variantCount || 0} 张变体 · 换发型/服装不改身份</span>
        </div>
        ${(card.styleWords || []).length ? `<div class="char-style-warning"><span>外观/服装里还留着旧画风词：<b>${escapeHtml(card.styleWords.join("、"))}</b>。生成时会自动剥离，但建议清理掉，避免身份码和描述长期带着旧画风。</span><button type="button" class="text-link" data-cast-action="clean-style-words">移除画风词 ↗</button></div>` : ""}
      </div>
      <div class="char-people-row"><span class="mini-label">人群</span><div class="char-people-options" id="cast-people-options">${peopleValues.map((person) => `<button type="button" class="char-people-option${(card.people || []).includes(person) ? " is-active" : ""}" data-cast-person-value="${escapeAttr(person)}">${escapeHtml(person)}</button>`).join("")}</div></div>
      <div class="char-form">
        <label class="char-field"><span>一句话 / HOOK · 只用于人物列表，不进定妆图</span><input id="cast-one-liner" maxlength="180" value="${escapeAttr(card.oneLiner || "")}" placeholder="这个角色最容易被记住的一句话"></label>
        <div class="char-two-col">
          <label class="char-field"><span>脸部 / FACE · 脸型、五官、肤色、年龄感</span><textarea id="cast-face" rows="3" placeholder="清秀，眉眼温和，鼻梁挺直">${escapeHtml(card.face || "")}</textarea></label>
          <label class="char-field"><span>头发 / HAIR · 发色、长度、发型</span><textarea id="cast-hair" rows="3" placeholder="黑色短发">${escapeHtml(card.hair || "")}</textarea></label>
        </div>
        <div class="char-two-col">
          <label class="char-field"><span>身材 / BODY · 身高、体型、体态</span><textarea id="cast-body" rows="3" placeholder="身高178cm，身形偏瘦">${escapeHtml(card.body || "")}</textarea></label>
          <label class="char-field"><span>上装 / TOP · 衬衫、外套、制服</span><textarea id="cast-outfit-top" rows="3" placeholder="浅色短袖衬衫">${escapeHtml(card.outfitTop || "")}</textarea></label>
        </div>
        <div class="char-two-col">
          <label class="char-field"><span>下装 / BOTTOM · 长裤、裙子</span><textarea id="cast-outfit-bottom" rows="3" placeholder="深色休闲长裤">${escapeHtml(card.outfitBottom || "")}</textarea></label>
          <label class="char-field"><span>鞋袜 / FOOTWEAR · 鞋子、袜子</span><input id="cast-shoes" maxlength="200" value="${escapeAttr(card.shoes || "")}" placeholder="旧帆布鞋"><input id="cast-socks" maxlength="200" value="${escapeAttr(card.socks || "")}" placeholder="白色短袜（可留空）"></label>
        </div>
        <label class="char-field"><span>配饰 / ACCESSORIES · 围巾、帽子、包、首饰（可留空）</span><input id="cast-accessories" maxlength="300" value="${escapeAttr(card.accessories || "")}" placeholder="旧牛皮书包、银色发夹"></label>
        <div class="char-two-col">
          <label class="char-field"><span>整套服装 / OUTFIT · 没拆细项时用这一栏；填了上装/下装后以细项为准</span><textarea id="cast-outfit" rows="3" placeholder="小说没写服装？右边选一个场景补一套">${escapeHtml(card.outfit || "")}</textarea></label>
          <div class="char-field">
            <span>场景造型 / SCENE LOOK · 没写服装时按场景补一套</span>
            <div class="char-scene-row">
              <select id="cast-scene-picker" aria-label="选择场景"><option value="">选一个场景…</option></select>
              <button type="button" class="button button-ghost" data-cast-action="scene-look">补一套 ✦</button>
            </div>
            <div class="char-hint" id="cast-scene-note">出浴、睡觉、淋雨、礼服……按角色补齐服装、发型、发饰，填进左边这一栏，可再改。</div>
          </div>
        </div>
        <div class="char-two-col">
          <label class="char-field"><span>表演 / PERFORMANCE · 进镜头语言，不进定妆图</span><textarea id="cast-personality" rows="3" placeholder="说话方式、小动作、情绪反应">${escapeHtml(card.personality || "")}</textarea></label>
          <label class="char-field"><span>背景 / BACKSTORY · 理解用，不进定妆图</span><textarea id="cast-background" rows="3" placeholder="他从哪里来，正在经历什么">${escapeHtml(card.background || "")}</textarea></label>
        </div>
        ${(!card.face && !card.hair && !card.body && card.appearance) ? `<p class="char-hint">旧版外观描述：${escapeHtml(card.appearance)}（填好上面的拆项后会自动替换；旧描述不会进入新的定妆提示词） <button type="button" class="text-link" data-cast-action="split-legacy-look">按旧描述拆项 ↗</button></p>` : ""}
        <details class="char-source-block"${hasSeparateSource ? " open" : ""}>
          <summary>原文描述 / SOURCE · 只核对，不进定妆图</summary>
          <textarea id="cast-source-look" rows="3" placeholder="把原文里的外观描写留在这里，方便核对；它不会进入图像提示词。">${escapeHtml(hasSeparateSource ? card.appearance : "")}</textarea>
          <p class="char-hint">出图只用上面的脸 / 发 / 身材 / 服装拆项。原文留在这里做对照，不会被拼进定妆或图生图提示词。</p>
        </details>
        <label class="char-field"><span>备注 / NOTES</span><textarea id="cast-notes" rows="2" placeholder="生成时要注意什么">${escapeHtml(card.notes || "")}</textarea></label>
      </div>
      <div class="char-section">
        <div class="char-section-head"><span class="mini-label">ASSET CODES / 资产码</span><button type="button" class="text-link" data-cast-action="open-assets">资产库 ↗</button></div>
        <div class="char-asset-grid">
          <label class="char-field"><span>脸型 FACE</span><input id="cast-asset-face" maxlength="40" value="${escapeAttr(card.assets?.face || "")}" placeholder="FACE-0001"></label>
          <label class="char-field"><span>发型 HAIR</span><input id="cast-asset-hair" maxlength="40" value="${escapeAttr(card.assets?.hair || "")}" placeholder="HAIR-0001"></label>
          <label class="char-field"><span>体型 BODY</span><input id="cast-asset-body" maxlength="40" value="${escapeAttr(card.assets?.body || "")}" placeholder="BODY-0001"></label>
          <label class="char-field"><span>服装 COST（| 分隔）</span><input id="cast-asset-costumes" maxlength="160" value="${escapeAttr((card.assets?.costumes || []).join("|"))}" placeholder="COST-0001|COST-0002"></label>
          <label class="char-field"><span>道具 PROP（| 分隔）</span><input id="cast-asset-props" maxlength="160" value="${escapeAttr((card.assets?.props || []).join("|"))}" placeholder="PROP-0001"></label>
        </div>
        <p class="char-hint">编号会展开进定妆图和分镜提示词；脸/发/体型改动会换身份码，服装和道具不会。</p>
      </div>
      ${castLoraBlock(card)}
      <div class="char-section">
        <div class="char-section-head"><span class="mini-label">LOOKS / 变体卡</span><span class="char-identity-note">${(card.variants || []).length} 张 · 身份 × 发型 × 服饰</span></div>
        <div class="char-variant-strip">
          ${(card.variants || []).length ? (card.variants || []).map((variant) => `<button type="button" class="char-variant-card" data-cast-variant-code="${escapeAttr(variant.code || "")}" data-cast-variant-image="${escapeAttr(variant.imageId || "")}" title="${escapeAttr(variant.code || "")}">
            ${variant.thumbUrl ? `<img src="${escapeAttr(variant.thumbUrl)}" alt="${escapeAttr(variant.name || variant.code)}" loading="lazy">` : `<span class="char-variant-empty">无图</span>`}
            <span class="char-variant-code">${escapeHtml(String(variant.hair || "H00"))} · ${escapeHtml((variant.costumes || []).join("+") || "C00")}</span>
            <small>${escapeHtml(variant.name || "")}</small>
          </button>`).join("") : `<div class="char-links-empty">还没有变体。变装或换发型后会自动生成组合卡；基础卡保持统一基础装。</div>`}
        </div>
      </div>
      <div class="char-section">
        <div class="char-section-head"><span class="mini-label">TAGS</span><span class="text-link" style="font-size:8px">标签也参与人物检索</span></div>
        <div class="tag-list" id="cast-tags">${(card.tags || []).map((tag) => `<span class="tag-pill">${escapeHtml(tag)}<button type="button" data-cast-tag-remove="${escapeAttr(tag)}" aria-label="移除标签">×</button></span>`).join("")}</div>
        <input id="cast-tag-input" class="cast-tag-input" maxlength="40" placeholder="＋ 添加角色标签，回车确认" aria-label="添加人物卡标签">
      </div>
      <div class="char-section">
        <div class="char-section-head"><span class="mini-label">REFERENCE IMAGES / 参考图</span><span class="char-identity-note">${escapeHtml(characterStyleCounts(card).map((item) => `${item.label} ${item.count}`).join(" · ") || "按画风分组建档")}</span><button type="button" class="text-link" data-cast-action="pick-images">管理参考图 ↗</button></div>
        <div class="char-ref-strip">${(card.images || []).length ? card.images.map((image, index) => `<button type="button" class="char-ref-thumb${index === 0 ? " is-cover" : ""}" data-cast-open-image="${escapeAttr(image.id)}" title="查看大图 · ${escapeAttr(image.title)} · ${escapeAttr(styleLabel(imageStyleKey(image, card)) || "未标画风")}${index === 0 ? " · 封面" : ""}" aria-label="查看大图"><img src="${escapeAttr(image.thumbUrl)}" alt="${escapeAttr(image.title)}" loading="lazy"><span>${index === 0 ? "COVER" : `I.${pad(image.seq, 2)}`}</span><em class="char-ref-style">${escapeHtml(styleLabel(imageStyleKey(image, card)) || "未标")}</em></button>`).join("") : `<div class="char-links-empty">还没有参考图。生成或上传一张，再把它关联到人物卡。</div>`}</div>
      </div>
      <div class="char-section">
        <div class="char-section-head"><span class="mini-label">PROMPTS / 关联提示词</span><button type="button" class="text-link" data-cast-action="pick-prompts">关联提示词 ↗</button></div>
        <div class="char-prompt-links">${(card.prompts || []).length ? card.prompts.map((prompt) => `<button type="button" class="char-prompt-link" data-cast-open-prompt="${escapeAttr(prompt.id)}"><span>${escapeHtml(prompt.title)}</span><span>#${pad(prompt.seq, 4)}</span></button>`).join("") : `<div class="char-links-empty">还没有关联提示词。可以新建一条，或从已有档案里挑选。</div>`}</div>
      </div>
      <div class="char-section">
        <div class="char-section-head"><span class="mini-label">MOTION / 角色场景视频</span><button type="button" class="text-link" data-cast-action="character-video"${(card.images || []).length ? "" : " disabled"}>新场景视频 ↗</button></div>
        <div class="char-video-list">
          ${(card.videos || []).length ? card.videos.map((video) => `<div class="video-card"><video controls preload="metadata" src="${escapeAttr(video.videoUrl)}"></video><div class="video-meta"><span>${escapeHtml(video.title)} · ${video.duration}s <em class="video-mode-tag">REFERENCE</em></span><span>${escapeHtml(video.resolution || "")} · ${escapeHtml(video.model || "")}</span></div></div>`).join("") : `<div class="char-links-empty">还没有场景视频。参考图只锁定身份，不限制开场画面；可以先生成一段新场景视频。</div>`}
        </div>
      </div>
      <div class="char-actions">
        <button type="button" class="button button-accent full" data-cast-action="character-video"${(card.images || []).length ? "" : " disabled"}>生成新场景视频 <span style="font-family:var(--mono);font-size:8px;opacity:.7">REFERENCE → SEEDANCE</span></button>
        <button type="button" class="button button-ghost" data-cast-action="seedream">生成角色图 · Seedream 5.5 ↗</button>
        <button type="button" class="button button-ghost" data-cast-action="new-look"${(card.images || []).length ? "" : " disabled"}>同角色变装 ↗</button>
        <button type="button" class="button button-ghost" data-cast-action="open-lab">参数工坊 · 脸/发/服饰 ↗</button>
        <button type="button" class="button button-ghost" data-cast-action="open-bible">角色 Bible · 三视图/表情/服装 ↗</button>
        <button type="button" class="button button-ghost" data-cast-action="new-prompt">写进新提示词 ↗</button>
        <button type="button" class="button button-ghost full" data-cast-action="copy">复制人物描述</button>
      </div>
      <div class="char-save-row">
        <span class="char-save-state is-saved" id="cast-save-state">已保存</span>
        <button type="button" class="button button-paper" id="cast-save">保存 <kbd>⌘S</kbd></button>
      </div>
    </div>`;
  fillCastScenePicker(container);
}

export function castValueFromInput(id, fallback = "") {
  const el = document.getElementById(id);
  return el ? el.value : fallback;
}

export function markCastDirty() {
  const s = state.cast;
  if (!s.detail) return;
  s.dirty = true;
  updateCastSaveState("dirty", "有未保存修改");
  if (s.saveTimer) window.clearTimeout(s.saveTimer);
  s.saveTimer = window.setTimeout(() => saveCurrentCharacter(true), 1600);
}

export function updateCastSaveState(kind, text) {
  const el = $("#cast-save-state");
  if (!el) return;
  el.classList.toggle("is-dirty", kind === "dirty");
  el.classList.toggle("is-saved", kind === "saved");
  el.classList.toggle("is-error", kind === "error");
  el.textContent = text;
}

export function collectCharacterPayload() {
  const card = state.cast.detail;
  if (!card) return null;
  return {
    name: castValueFromInput("cast-name", card.name).trim() || "未命名人物",
    people: card.people || [],
    tags: card.tags || [],
    favorite: Boolean(card.favorite),
    oneLiner: castValueFromInput("cast-one-liner", card.oneLiner),
    face: castValueFromInput("cast-face", card.face),
    hair: castValueFromInput("cast-hair", card.hair),
    body: castValueFromInput("cast-body", card.body),
    appearance: castValueFromInput("cast-source-look", card.appearance),
    outfitTop: castValueFromInput("cast-outfit-top", card.outfitTop),
    outfitBottom: castValueFromInput("cast-outfit-bottom", card.outfitBottom),
    socks: castValueFromInput("cast-socks", card.socks),
    shoes: castValueFromInput("cast-shoes", card.shoes),
    accessories: castValueFromInput("cast-accessories", card.accessories),
    outfit: castValueFromInput("cast-outfit", card.outfit),
    personality: castValueFromInput("cast-personality", card.personality),
    background: castValueFromInput("cast-background", card.background),
    notes: castValueFromInput("cast-notes", card.notes),
    assets: {
      face: castValueFromInput("cast-asset-face", "").trim(),
      hair: castValueFromInput("cast-asset-hair", "").trim(),
      body: castValueFromInput("cast-asset-body", "").trim(),
      costumes: castValueFromInput("cast-asset-costumes", "")
        .split("|").map((item) => item.trim()).filter(Boolean),
      props: castValueFromInput("cast-asset-props", "")
        .split("|").map((item) => item.trim()).filter(Boolean),
    },
    imageIds: card.imageIds || [],
    baseImageId: card.baseImageId || "",
    promptIds: card.promptIds || [],
  };
}

export async function saveCurrentCharacter(silent = false) {
  const s = state.cast;
  if (!s.detail) return true;
  if (!s.dirty && silent) return true;
  if (s.saving) {
    if (s.savePromise) return s.savePromise;
    return false;
  }
  s.saving = true;
  updateCastSaveState("dirty", "正在保存…");
  s.savePromise = (async () => {
    try {
      const payload = collectCharacterPayload();
      const data = await api(`/api/characters/${encodeURIComponent(s.detail.id)}`, {
        method: "PUT",
        body: payload,
      });
      s.detail = data.character;
      s.dirty = false;
      if (s.saveTimer) window.clearTimeout(s.saveTimer);
      s.saveTimer = null;
      if (!$("#cast-name")?.value.trim()) {
        const nameInput = $("#cast-name");
        if (nameInput) nameInput.value = s.detail.name;
      }
      updateCastSaveState("saved", `已保存 · ${formatClock()}`);
      syncCastItemFromDetail();
      refreshCastGridPreservingScroll();
      await syncFilmCastReference(s.detail);
      if (!silent) toast("人物卡已保存。", "success");
      return true;
    } catch (error) {
      updateCastSaveState("error", "保存失败 · 点击重试");
      if (!silent) toast(error.message, "error");
      return false;
    } finally {
      s.saving = false;
      s.savePromise = null;
    }
  })();
  return s.savePromise;
}

export async function syncFilmCastReference(character) {
  const episode = state.film.episode;
  if (!episode || !character?.id) return;
  const used = (episode.cast || []).some(
    (member) => String(member.characterId || "") === String(character.id)
  );
  if (!used) return;
  try {
    const data = await api(`/api/episodes/${encodeURIComponent(episode.id)}`);
    state.film.episode = data.episode;
    state.film.styleDirty = false;
    renderFilm();
  } catch (error) {
    /* 同步失败不影响人物卡本身 */
  }
}

export async function createCharacter() {
  const s = state.cast;
  if (s.dirty) {
    const saved = await saveCurrentCharacter(false);
    if (!saved) return;
  }  try {
    const data = await api("/api/characters", {
      method: "POST",
      body: {
        name: "未命名人物",
        people: [],
        tags: [],
        oneLiner: "",
        face: "",
        hair: "",
        body: "",
        outfit: "",
        personality: "",
        background: "",
        notes: "",
      },
    });
    s.q = "";
    s.peopleFilter.clear();
    $("#cast-search").value = "";
    $("#cast-search-clear").hidden = true;
    await loadCharacters({ silent: true });
    await selectCharacter(data.character.id, { skipSave: true });
    await refreshStats();
    window.setTimeout(() => {
      const input = $("#cast-name");
      input?.focus();
      input?.select();
    }, 90);
    toast("新人物卡已创建。", "success");
    return data.character.id;
  } catch (error) {
    toast(error.message, "error");
    return null;
  }
}

export async function createCharacterWithReference() {
  const createdId = await createCharacter();
  if (!createdId || state.cast.detail?.id !== createdId) return;
  await openCharacterImageGenerator();
  window.setTimeout(() => $("#cast-gen-ref-upload")?.focus(), 120);
}

export async function deleteCharacter() {
  const s = state.cast;
  const card = s.detail;
  if (!card) return;
  const confirmed = await confirmDialog({
    kicker: "DELETE CHARACTER",
    title: "删除这张人物卡？",
    message: `「<strong>${escapeHtml(card.name)}</strong>」的文字与关联关系会从人物档案中移除。参考图和关联提示词本身会保留。`,
    confirmLabel: "删除人物卡",
    danger: true,
  });
  if (!confirmed) return;
  try {
    await api(`/api/characters/${encodeURIComponent(card.id)}`, { method: "DELETE" });
    s.detail = null;
    s.selectedId = null;
    s.dirty = false;
    await loadCharacters({ silent: true });
    if (s.items.length) await selectCharacter(s.items[0].id, { skipSave: true });
    else renderCastDetail();
    await refreshStats();
    toast("人物卡已删除。");
  } catch (error) {
    toast(error.message, "error");
  }
}

export async function toggleCharacterFavorite() {
  const s = state.cast;
  if (!s.detail) return;
  s.detail.favorite = !s.detail.favorite;
  const button = $("#cast-fav");
  if (button) {
    const heart = $(".heart", button);
    if (heart) {
      heart.textContent = s.detail.favorite ? "♥" : "♡";
      heart.style.color = s.detail.favorite ? "var(--accent)" : "inherit";
    }
  }
  markCastDirty();
  await saveCurrentCharacter(true);
}

export function toggleCharacterPeople(value) {
  const s = state.cast;
  if (!s.detail) return;
  const people = new Set(s.detail.people || []);
  if (people.has(value)) people.delete(value);
  else people.add(value);
  s.detail.people = [...people];
  for (const button of $$("#cast-people-options .char-people-option")) {
    button.classList.toggle("is-active", s.detail.people.includes(button.dataset.castPersonValue));
  }
  markCastDirty();
}

export function addCharacterTags(raw) {
  const s = state.cast;
  if (!s.detail) return;
  const values = String(raw || "").split(/[,，、;；]/).map((item) => item.trim()).filter(Boolean);
  if (!values.length) return;
  s.detail.tags = [...new Set([...(s.detail.tags || []), ...values])];
  renderCharacterTags();
  markCastDirty();
}

export function renderCharacterTags() {
  const el = $("#cast-tags");
  const card = state.cast.detail;
  if (!el || !card) return;
  el.innerHTML = (card.tags || []).map((tag) => `<span class="tag-pill">${escapeHtml(tag)}<button type="button" data-cast-tag-remove="${escapeAttr(tag)}" aria-label="移除标签">×</button></span>`).join("");
}

export function removeCharacterTag(tag) {
  const s = state.cast;
  if (!s.detail) return;
  s.detail.tags = (s.detail.tags || []).filter((item) => item !== tag);
  renderCharacterTags();
  markCastDirty();
}

export function characterDescription(card) {
  const look = lookText(card);
  return [
    `【${card.name}】${(card.people || []).join(" / ")}${(card.tags || []).length ? ` · ${card.tags.join(" / ")}` : ""}`,
    card.oneLiner ? `一句话：${card.oneLiner}` : "",
    look ? `外观：${look}` : "",
    card.personality ? `表演：${card.personality}` : "",
    card.background ? `背景：${card.background}` : "",
    card.notes ? `备注：${card.notes}` : "",
  ].filter(Boolean).join("\n");
}

export function characterRolePrompt(card) {
  return characterSeedreamPrompt(card, card.styleKey);
}

export async function copyCharacterDescription() {
  const card = state.cast.detail;
  if (!card) return;
  try {
    await copyText(characterDescription(card));
    toast("人物描述已复制。", "success");
  } catch (error) {
    toast(error.message, "error");
  }
}

export async function cleanCharacterStyleWords() {
  const s = state.cast;
  const card = s.detail;
  if (!card) return;
  try {
    const data = await api(`/api/characters/${encodeURIComponent(card.id)}/clean-style-words`, {
      method: "POST",
      body: {},
    });
    s.detail = data.character;
    s.dirty = false;
    syncCastItemFromDetail();
    refreshCastGridPreservingScroll();
    renderCastDetail();
    const removed = data.removed || [];
    toast(removed.length ? `已移除画风词：${removed.join("、")}` : "外观里没有画风词。", "success", 5000);
  } catch (error) {
    toast(error.message, "error", 5000);
  }
}

export function splitLegacyLook() {
  const card = state.cast.detail;
  if (!card) return;
  const original = `${card.appearance || ""}，${card.outfit || ""}`;
  const text = legacyVisual(cleanLookPart(original));
  const buckets = {
    face: [], hair: [], body: [],
    outfitTop: [], outfitBottom: [], socks: [], shoes: [], accessories: [],
  };
  const rules = [
    ["hair", /短发|长发|中长发|齐肩发|卷发|直发|马尾|辫子|丸子头|发髻|刘海|寸头|黑发|白发|金发|银发|棕发|红发|青发|发色|发型/],
    ["body", /身高|\d+\s*cm|厘米|体型|身形|体态|偏瘦|偏胖|高挑|矮小|魁梧|单薄|匀称/],
    ["socks", /袜/],
    ["shoes", /鞋|靴/],
    ["outfitTop", /衬衫|外套|卫衣|夹克|风衣|上衣|T恤|毛衣|袍|制服|校服/],
    ["outfitBottom", /裤|裙|下装/],
    ["accessories", /围巾|帽|眼镜|包|配饰|披风|斗篷|领带|发夹|发卡|首饰/],
    ["face", /脸|眉|眼|鼻|唇|皮肤|肤色|五官|清秀|英俊|漂亮|可爱|酒窝|疤|痣/],
  ];
  for (const phrase of text.split(/[，,；;。]/)) {
    const value = phrase.trim();
    if (!value) continue;
    const hit = rules.find(([, pattern]) => pattern.test(value));
    if (hit) buckets[hit[0]].push(value);
  }
  const normalized = normalizeFaceBody(buckets.face.join("，"), buckets.body.join("，"));
  buckets.face = normalized.face ? normalized.face.split("，") : [];
  buckets.body = normalized.body ? normalized.body.split("，") : [];
  const setValue = (id, values) => {
    const input = document.getElementById(id);
    if (input) input.value = [...new Set(values)].join("，");
  };
  setValue("cast-face", buckets.face);
  setValue("cast-hair", buckets.hair);
  setValue("cast-body", buckets.body);
  setValue("cast-outfit-top", buckets.outfitTop);
  setValue("cast-outfit-bottom", buckets.outfitBottom);
  setValue("cast-socks", buckets.socks);
  setValue("cast-shoes", buckets.shoes);
  setValue("cast-accessories", buckets.accessories);
  const sourceInput = document.getElementById("cast-source-look");
  if (sourceInput && !sourceInput.value.trim()) {
    sourceInput.value = card.appearance || original;
  }
  markCastDirty();
  toast("已按旧描述拆成脸/发/身材/上装/下装/鞋袜/配饰；原文留在「原文描述」里核对，不会进入提示词。", "success", 6500);
}

export async function createPromptFromCharacter() {
  const s = state.cast;
  const card = s.detail;
  if (!card) return;
  if (s.dirty) {
    const saved = await saveCurrentCharacter(true);
    if (!saved) return;
  }
  const button = document.querySelector('[data-cast-action="new-prompt"]');
  setBusy(button, true, "正在写入提示词…");
  try {
    const created = await api("/api/prompts", {
      method: "POST",
      body: {
        title: `${card.name} · 角色设定`,
        prompt: characterRolePrompt(card),
        categories: {
          ...(card.people?.length ? { 人群: card.people } : {}),
          用途: ["角色设定"],
        },
        tags: ["人物卡", ...(card.tags || [])],
        notes: `由人物卡 ${card.id} 生成。可继续补充场景与镜头。`,
        source: `人物卡 / ${card.name}`,
      },
    });
    const promptId = created.prompt.id;
    const newPromptIds = [...new Set([...(card.promptIds || []), promptId])];
    const updated = await api(`/api/characters/${encodeURIComponent(card.id)}`, {
      method: "PUT",
      body: { promptIds: newPromptIds },
    });
    s.detail = updated.character;
    s.dirty = false;
    syncCastItemFromDetail();
    state.prompts.q = "";
    state.prompts.filters.clear();
    state.prompts.favorite = false;
    state.prompts.imageOnly = false;
    $("#desk-search").value = "";
    $("#desk-search-clear").hidden = true;
    await setView("desk", { skipReload: true });
    await loadPrompts();
    await selectPrompt(promptId, { skipSave: true });
    await refreshStats();
    toast("已在检索台生成一条角色提示词。", "success");
  } catch (error) {
    toast(error.message, "error");
  } finally {
    setBusy(button, false);
  }
}

export function characterSeedreamPrompt(card, styleKey = "") {
  const key = styleKey || card.styleKey || state.styles?.[0]?.key || "";
  const preset = stylePreset(key);
  const look = lookText(card);
  // 尾句必须与 darkroom/styles.py 的 CHARACTER_SHEET_TAIL 一字不差：
  // 以前这里是「三分之四侧身 + 电影级角色设定图」，服务端是「干净中性灰背景」，
  // 同一条提示词就带了两个构图、两个背景。
  return [
    look ? `${look}。` : "",
    preset?.character ? `${preset.character}。` : "",
    "半身像（腰部以上），不要全身和鞋子；干净中性灰背景，柔和棚拍光，统一面部特征与发型，无文字、无水印。",
    preset?.negative ? `反向约束（画面不要出现）：${preset.negative}。` : "",
    "画面中不要出现多余手指、面部畸变。",
  ].filter(Boolean).join("");
}

export function characterReferencePrompt(card, styleKey = "", referenceCount = 1, details = null) {
  const key = styleKey || card.styleKey || state.styles?.[0]?.key || "";
  const preset = stylePreset(key);
  const source = details || {};
  const detailValue = (name, fallback = "") => cleanLookPart(
    source[name] !== undefined ? source[name] : (card?.[name] ?? fallback)
  );
  const look = {
    face: detailValue("face"),
    hair: detailValue("hair"),
    body: detailValue("body"),
    outfitTop: detailValue("outfitTop", card?.outfit || ""),
    outfitBottom: detailValue("outfitBottom"),
    socks: detailValue("socks"),
    shoes: detailValue("shoes"),
    accessories: detailValue("accessories"),
  };
  const detailLines = [];
  let blankCount = 0;
  const addDetail = (value, changed, preserved) => {
    if (value) detailLines.push(changed);
    else {
      detailLines.push(preserved);
      blankCount += 1;
    }
  };
  addDetail(look.face, `脸部改成：${look.face}`, "保留参考图的原脸型、五官比例、肤色与年龄感");
  addDetail(look.hair, `发型改成：${look.hair}`, "保留参考图的原发型、发色与基础发长");
  addDetail(look.body, `身材改成：${look.body}`, "保留参考图的原身高、体型与体态");
  addDetail(look.outfitTop, `上装改成：${look.outfitTop}`, "保留原上装");
  addDetail(look.outfitBottom, `下装改成：${look.outfitBottom}`, "保留原下装");
  addDetail(look.socks, `袜子改成：${look.socks}`, "保留原袜子");
  addDetail(look.shoes, `鞋子改成：${look.shoes}`, "保留原鞋子");
  addDetail(look.accessories, `配饰/发饰改成：${look.accessories}`, "保留原发饰/配饰");
  const parts = [
    `图生图角色卡：以参考图（${Math.max(1, Number(referenceCount) || 1)} 张）为底图，只修改下面明确写出的项目；没有写出的项目保持参考图原样。`,
    `修改与保留：${detailLines.join("；")}。`,
    blankCount === detailLines.length
      ? "这次所有细节都留空：只把参考图重绘成干净的角色设定图，不改变发型、脸型、身材、服装和配饰。"
      : "",
    "构图：不要复制参考图的姿势、构图、背景、文字或水印；生成干净的角色设定图。",
  ];
  if (key === IMG2IMG_STYLE.key) {
    parts.push(
      "画风：完全跟随参考图，保持原图的线条、上色、材质、光影和渲染方式；"
      + "不要添加、替换或升级成别的画风（例如不要把原图改成写实照片、另一种 3D 渲染或扁平 2D）。"
    );
  } else {
    const styleText = stripCompositionText(preset?.character || "");
    if (styleText) parts.push(`画风：${styleText}。`);
    if (preset?.negative) parts.push(`反向约束（画面不要出现）：${preset.negative}。`);
  }
  parts.push("只生成这一个角色；不要文字、水印、签名或多余人物。");
  return parts.filter(Boolean).join("");
}

export function castStyleNote(card, styleKey) {
  const preset = stylePreset(styleKey);
  if (!preset) return "";
  const counts = characterStyleCounts(card);
  const primary = card.styleKey ? styleLabel(card.styleKey) : "未锁定";
  const filmStyle = state.film.episode?.settings?.styleKey || "";
  const parts = counts.map((item) => `${item.label} ${item.count} 张`);
  const mismatch = Boolean(card.styleKey && card.styleKey !== styleKey);
  return [
    `人物卡主画风：${primary}。`,
    filmStyle ? `当前漫剧：${styleLabel(filmStyle)}。` : "",
    counts.length ? `现有定妆：${parts.join(" · ")}。` : "还没有任何定妆图。",
    mismatch ? "本次会为这个画风新增一组定妆，不覆盖旧画风。" : "",
  ].filter(Boolean).join("");
}

export async function openCharacterImageGenerator() {
  const s = state.cast;
  const card = s.detail;
  if (!card) return;
  if (!hasMediaKey()) {
    openSettings({ hint: "生成角色图需要先在设置中配置 Agent Plan Key 或普通方舟 Key。" });
    return;
  }
  if (s.dirty) {
    const saved = await saveCurrentCharacter(true);
    if (!saved) {
      toast("人物卡保存失败，暂不能生成。", "error");
      return;
    }
  }
  const cover = card.coverImage;
  const models = [...new Set([
    SEEDREAM_55_MODEL,
    ...(state.settings.models?.image || []),
    state.settings.imageModel,
  ].filter(Boolean))];
  const styles = state.styles || [];
  const filmStyle = state.film.episode?.settings?.styleKey || "";
  const defaultStyle = filmStyle || card.styleKey || styles[0]?.key || "";
  const prompt = characterSeedreamPrompt(card, defaultStyle);
  const body = `
    <div class="seedance-layout">
      <div class="seedance-preview">
        ${cover ? `<img src="${escapeAttr(cover.imageUrl)}" alt="${escapeAttr(card.name)}">` : `<div class="char-avatar-large" style="min-height:300px;border:1px solid var(--line)"><strong>${escapeHtml(Array.from(card.name || "?").slice(0, 1).join(""))}</strong><span>NO REFERENCE IMAGE</span></div>`}
        <div class="preview-meta">CHARACTER · ${escapeHtml(card.name)}<br>${escapeHtml((card.people || []).join(" / ") || "未分类")}<br>${card.imageCount} 张现有参考图</div>
      </div>
      <div>
        <div class="form-grid">
          <div class="form-field full cast-gen-ref-block">
            <span class="field-label">REFERENCE / 参考图（图生图）</span>
            <div class="ref-strip cast-gen-refs" id="cast-gen-ref-strip"></div>
            <div class="cast-gen-ref-actions">
              <div class="cast-gen-ref-buttons">
                <button type="button" class="text-link" id="cast-gen-ref-upload">上传原图做参考 ↗</button>
                <button type="button" class="text-link" id="cast-gen-ref-library">从资产库选图 ↗</button>
                <button type="button" class="text-link" id="cast-gen-ref-adopt" hidden>直接用选中的图建卡（不生成） ↗</button>
              </div>
              <span class="field-hint" id="cast-gen-ref-note">不选参考图 = 文生图；选一张后自动切到图生图，并可选择「原图画风」。最多 4 张。</span>
            </div>
            <input type="file" id="cast-gen-ref-file" accept="image/png,image/jpeg,image/webp" hidden>
            <div class="cast-gen-lib" id="cast-gen-lib" hidden>
              <div class="cast-picker-toolbar">
                <input id="cast-gen-lib-search" placeholder="搜影像标题、标签…" autocomplete="off">
                <span class="cast-count" id="cast-gen-lib-count">— 张</span>
              </div>
              <div class="cast-picker-grid" id="cast-gen-lib-grid"></div>
            </div>
          </div>
          <div class="form-field full cast-gen-detail" id="cast-gen-detail" hidden>
            <div class="cast-gen-detail-head">
              <span class="field-label">DETAILS / 要改的细节（留空 = 保留参考图原样）</span>
              <div class="cast-gen-detail-actions">
                <button type="button" class="text-link" id="cast-gen-detail-fill">填入当前人物卡字段 ↗</button>
                <button type="button" class="text-link" id="cast-gen-detail-analyze">分析参考图补全留空项 ↗</button>
              </div>
            </div>
            <div class="cast-gen-detail-grid">
              <label class="cast-gen-detail-field"><span>脸部 / FACE</span><textarea id="cast-gen-detail-face" rows="2" placeholder="留空 = 保留原脸型、五官、肤色、年龄感"></textarea></label>
              <label class="cast-gen-detail-field"><span>头发 / HAIR</span><textarea id="cast-gen-detail-hair" rows="2" placeholder="留空 = 保留原发型、发色、发长"></textarea></label>
              <label class="cast-gen-detail-field"><span>身材 / BODY</span><textarea id="cast-gen-detail-body" rows="2" placeholder="留空 = 保留原身高、体型、体态"></textarea></label>
              <label class="cast-gen-detail-field"><span>上装 / TOP</span><textarea id="cast-gen-detail-outfit-top" rows="2" placeholder="留空 = 保留原上装"></textarea></label>
              <label class="cast-gen-detail-field"><span>下装 / BOTTOM</span><textarea id="cast-gen-detail-outfit-bottom" rows="2" placeholder="留空 = 保留原下装"></textarea></label>
              <label class="cast-gen-detail-field"><span>鞋袜 / FOOTWEAR</span><input id="cast-gen-detail-shoes" maxlength="200" placeholder="鞋子；留空 = 保留原鞋"><input id="cast-gen-detail-socks" maxlength="200" placeholder="袜子；留空 = 保留原袜"></label>
              <label class="cast-gen-detail-field"><span>配饰 / ACCESSORIES</span><input id="cast-gen-detail-accessories" maxlength="300" placeholder="发饰、帽子、包、首饰；留空 = 保留原配饰"></label>
            </div>
            <p class="field-hint">只填要改的项。留空项会写成「保留原发型 / 原脸型 / 原身材 / 原服装 / 原发饰」；全部留空 = 只把参考图重绘成干净角色设定图。需要沿用当前卡片的描述时点「填入当前人物卡字段」。</p>
          </div>
          <label class="form-field full"><span class="field-label">STYLE / 画风</span><select id="cast-gen-style"></select><span class="field-hint" id="cast-gen-style-note">${escapeHtml(castStyleNote(card, defaultStyle))}</span></label>
          <label class="form-field full"><span class="field-label">IMAGE PROMPT / 角色图提示词</span><textarea id="cast-gen-prompt" rows="8" spellcheck="false">${escapeHtml(prompt)}</textarea><span class="field-hint" id="cast-gen-prompt-note">文生图模式：基于人物卡字段与画风预设拼接，可直接修改。选了参考图会改写成图生图提示词。</span></label>
          <label class="form-field"><span class="field-label">SEEDREAM MODEL</span><select id="cast-gen-model">${models.map((model) => `<option value="${escapeAttr(model)}"${model === SEEDREAM_55_MODEL ? " selected" : ""}>${escapeHtml(model)}</option>`).join("")}</select></label>
          <label class="form-field"><span class="field-label">CANVAS</span><select id="cast-gen-size"><option value="1728x2304" selected>3:4 · 1728 × 2304</option><option value="2048x2048">1:1 · 2048</option><option value="2304x1728">4:3 · 2304 × 1728</option><option value="1440x2560">9:16 · 1440 × 2560</option><option value="2K">2K · 自动</option></select></label>
        </div>
        <label class="check-line"><input type="checkbox" id="cast-gen-set-default" checked> <span>把这个画风设为人物卡主画风（封面 / 变装默认）</span></label>
        <label class="check-line"><input type="checkbox" id="cast-gen-watermark"> <span>添加“AI 生成”水印</span></label>
        <div class="cast-gen-result" id="cast-gen-result" hidden></div>
      </div>
    </div>`;
  openModal({
    kicker: "CAST / SEEDREAM 5.5",
    title: "生成角色图",
    lede: "按当前画风出一张人物定妆图；同一个角色可以分别保存多种画风的定妆。",
    body,
    wide: true,
    footer: `<span class="foot-note">Seedream 5.5 · 产出会保存到本地影像档案，并自动关联人物卡</span><div class="modal-foot-actions"><button type="button" class="button button-ghost" data-modal-close="1">关闭</button><button type="button" class="button button-accent" id="cast-gen-start">生成角色图 <span>↗</span></button></div>`,
    onMount: (layer) => {
      const refs = Array.isArray(card.images) ? [...card.images] : [];
      const selectedRefs = new Set();
      let styleKey = defaultStyle || state.styles?.[0]?.key || "semi";
      const styleSelect = $("#cast-gen-style", layer);
      const promptInput = $("#cast-gen-prompt", layer);
      const promptNote = $("#cast-gen-prompt-note", layer);
      const refStrip = $("#cast-gen-ref-strip", layer);
      const refNote = $("#cast-gen-ref-note", layer);
      const adoptButton = $("#cast-gen-ref-adopt", layer);
      const detailBox = $("#cast-gen-detail", layer);
      const styleNote = $("#cast-gen-style-note", layer);
      const hasRefs = () => selectedRefs.size > 0;
      const renderRefs = () => {
        if (!refStrip) return;
        refStrip.innerHTML = refs.length
          ? refs.map((image) => {
              const on = selectedRefs.has(image.id);
              return `<button type="button" class="ref-thumb${on ? " is-on" : ""}" data-cast-gen-ref="${escapeAttr(image.id)}" title="${escapeAttr(image.title || "")}">
                <img src="${escapeAttr(image.thumbUrl || image.imageUrl || "")}" alt="" loading="lazy"><span>${on ? "✓" : ""}</span></button>`;
            }).join("")
          : `<p class="mini-empty">还没有参考图。可以上传一张原图，或先用文生图生成一张。</p>`;
      };
      const renderStyleOptions = () => {
        if (!styleSelect) return;
        const choices = [
          ...(state.styles || []).map((item) => ({ key: item.key, label: item.label })),
          { key: IMG2IMG_STYLE.key, label: IMG2IMG_STYLE.label, disabled: !hasRefs() },
        ];
        if (!choices.some((item) => item.key === styleKey && !item.disabled)) {
          styleKey = defaultStyle || (state.styles?.[0]?.key) || "semi";
          if (!choices.some((item) => item.key === styleKey && !item.disabled)) {
            styleKey = choices.find((item) => !item.disabled)?.key || "semi";
          }
        }
        styleSelect.innerHTML = choices.map((item) => (
          `<option value="${escapeAttr(item.key)}"${item.disabled ? " disabled" : ""}${item.key === styleKey ? " selected" : ""}>${escapeHtml(item.label)}${item.disabled ? "（需要参考图）" : ""}</option>`
        )).join("");
        styleSelect.value = styleKey;
        if (styleNote) {
          styleNote.textContent = styleKey === IMG2IMG_STYLE.key
            ? IMG2IMG_STYLE_NOTE
            : castStyleNote(card, styleKey);
        }
      };
      const renderPrompt = () => {
        if (!promptInput) return;
        promptInput.value = hasRefs()
          ? characterReferencePrompt(card, styleKey, selectedRefs.size, collectDetails())
          : characterSeedreamPrompt(card, styleKey);
        if (promptNote) {
          promptNote.textContent = hasRefs()
            ? "图生图模式：只填要改的细节，留空项会写成「保留原图」；提示词仍可直接修改。"
            : "文生图模式：基于人物卡字段与画风预设拼接，可直接修改。选了参考图会改写成图生图提示词。";
        }
      };
      const collectDetails = () => collectGeneratorDetails(layer);
      const updateRefNote = () => {
        if (!refNote) return;
        refNote.textContent = hasRefs()
          ? `图生图：已选 ${selectedRefs.size} 张参考图（最多 4 张）。只填要改的细节，留空项保留原图。`
          : "不选参考图 = 文生图；选一张后自动切到图生图，并可选择「原图画风」。";
        if (adoptButton) adoptButton.hidden = !hasRefs();
        if (detailBox) detailBox.hidden = !hasRefs();
      };
      const libraryBox = $("#cast-gen-lib", layer);
      const libraryGrid = $("#cast-gen-lib-grid", layer);
      const librarySearch = $("#cast-gen-lib-search", layer);
      const libraryCount = $("#cast-gen-lib-count", layer);
      let libraryImages = [];
      let libraryLoaded = false;
      const renderLibrary = () => {
        if (!libraryGrid) return;
        const query = String(librarySearch?.value || "").trim().toLowerCase();
        const filtered = libraryImages.filter((image) => {
          if (!query) return true;
          const haystack = [
            image.title || "",
            ...(image.tags || []),
            ...Object.values(image.categories || {}).flat(),
          ].join(" ").toLowerCase();
          return haystack.includes(query);
        });
        if (libraryCount) libraryCount.textContent = `${filtered.length} 张`;
        libraryGrid.innerHTML = filtered.length
          ? filtered.map((image) => {
              const selected = selectedRefs.has(image.id);
              return `<button type="button" class="cast-picker-card${selected ? " is-added" : ""}" data-cast-gen-lib="${escapeAttr(image.id)}"${selected ? " disabled" : ""}>
                <img src="${escapeAttr(image.thumbUrl || image.imageUrl || "")}" alt="" loading="lazy">
                <span>${escapeHtml(image.title || image.id)}</span>
              </button>`;
            }).join("")
          : `<div class="char-links-empty" style="grid-column:1/-1">没有匹配的影像。</div>`;
      };
      const toggleLibrary = async () => {
        if (!libraryBox) return;
        const opening = libraryBox.hidden;
        libraryBox.hidden = !opening;
        if (!opening) return;
        if (!libraryLoaded) {
          try {
            const data = await api("/api/images?limit=300&sort=newest");
            libraryImages = data.items || [];
            libraryLoaded = true;
          } catch (error) {
            libraryBox.hidden = true;
            toast(error.message, "error", 5000);
            return;
          }
        }
        renderLibrary();
        librarySearch?.focus();
      };
      renderRefs();
      renderStyleOptions();
      updateRefNote();
      let detailTimer = 0;
      detailBox?.addEventListener("input", () => {
        clearTimeout(detailTimer);
        detailTimer = window.setTimeout(() => {
          if (hasRefs()) renderPrompt();
        }, 120);
      });
      $("#cast-gen-detail-fill", layer)?.addEventListener("click", () => {
        const values = {
          "cast-gen-detail-face": card.face || "",
          "cast-gen-detail-hair": card.hair || "",
          "cast-gen-detail-body": card.body || "",
          "cast-gen-detail-outfit-top": card.outfitTop || card.outfit || "",
          "cast-gen-detail-outfit-bottom": card.outfitBottom || "",
          "cast-gen-detail-socks": card.socks || "",
          "cast-gen-detail-shoes": card.shoes || "",
          "cast-gen-detail-accessories": card.accessories || "",
        };
        for (const [id, value] of Object.entries(values)) {
          const input = $(`#${id}`, layer);
          if (input) input.value = value;
        }
        if (hasRefs()) renderPrompt();
        toast(
          Object.values(values).some(Boolean)
            ? "已填入当前人物卡字段；要保留参考图原样的项仍然可以清空。"
            : "当前人物卡字段还是空的；直接填写要改的项，留空项会保留参考图。",
          "info",
          4500
        );
      });
      $("#cast-gen-detail-analyze", layer)?.addEventListener("click", async () => {
        const ids = [...selectedRefs];
        if (!ids.length) {
          toast("先在参考图区选一张图，再分析。", "info", 4000);
          return;
        }
        const button = $("#cast-gen-detail-analyze", layer);
        setBusy(button, true, "分析中…");
        try {
          const data = await api(`/api/images/${encodeURIComponent(ids[0])}/describe-look`, {
            method: "POST",
            body: {},
          });
          const look = data.look || {};
          const map = {
            face: "cast-gen-detail-face",
            hair: "cast-gen-detail-hair",
            body: "cast-gen-detail-body",
            outfitTop: "cast-gen-detail-outfit-top",
            outfitBottom: "cast-gen-detail-outfit-bottom",
            socks: "cast-gen-detail-socks",
            shoes: "cast-gen-detail-shoes",
            accessories: "cast-gen-detail-accessories",
          };
          let filled = 0;
          for (const [key, id] of Object.entries(map)) {
            const input = $(`#${id}`, layer);
            if (input && !input.value.trim() && look[key]) {
              input.value = look[key];
              filled += 1;
            }
          }
          if (hasRefs()) renderPrompt();
          toast(
            filled
              ? `已补全 ${filled} 项留空细节；请核对后再生成。`
              : "没有可补全的留空项（可能都已填写，或图里看不清）。",
            filled ? "success" : "info",
            6000
          );
        } catch (error) {
          toast(error.message, "error", 7000);
        } finally {
          setBusy(button, false);
        }
      });
      styleSelect?.addEventListener("change", () => {
        styleKey = styleSelect.value;
        renderStyleOptions();
        renderPrompt();
      });
      refStrip?.addEventListener("click", (event) => {
        const button = event.target instanceof Element ? event.target.closest("[data-cast-gen-ref]") : null;
        if (!button) return;
        const id = button.dataset.castGenRef;
        if (selectedRefs.has(id)) selectedRefs.delete(id);
        else if (selectedRefs.size >= 4) {
          toast("最多选择 4 张参考图。", "info", 3000);
          return;
        } else selectedRefs.add(id);
        renderRefs();
        renderStyleOptions();
        updateRefNote();
        renderPrompt();
        if (libraryBox && !libraryBox.hidden) renderLibrary();
      });
      $("#cast-gen-ref-upload", layer)?.addEventListener("click", () => $("#cast-gen-ref-file", layer)?.click());
      $("#cast-gen-ref-library", layer)?.addEventListener("click", toggleLibrary);
      $("#cast-gen-ref-adopt", layer)?.addEventListener("click", async () => {
        const current = state.cast.detail;
        const ids = [...selectedRefs];
        if (!current || !ids.length) return;
        try {
          const merged = [...ids, ...(current.imageIds || []).filter((id) => !ids.includes(id))];
          const details = collectGeneratorDetails(layer);
          const detailPayload = Object.fromEntries(
            Object.entries(details).filter(([, value]) => String(value || "").trim())
          );
          const data = await api(`/api/characters/${encodeURIComponent(current.id)}`, {
            method: "PUT",
            body: { imageIds: merged, baseImageId: ids[0], ...detailPayload },
          });
          state.cast.detail = data.character;
          state.cast.dirty = false;
          syncCastItemFromDetail();
          refreshCastGridPreservingScroll();
          renderCastDetail();
          closeModal();
          await refreshStats();
          toast(`已把 ${ids.length} 张图设为人物卡参考（未生成新图）。`, "success", 5000);
        } catch (error) {
          toast(error.message, "error", 6000);
        }
      });
      librarySearch?.addEventListener("input", renderLibrary);
      libraryGrid?.addEventListener("click", (event) => {
        const button = event.target instanceof Element ? event.target.closest("[data-cast-gen-lib]") : null;
        if (!button || button.disabled) return;
        if (selectedRefs.size >= 4) {
          toast("最多选择 4 张参考图。", "info", 3000);
          return;
        }
        const id = button.dataset.castGenLib;
        const image = libraryImages.find((item) => item.id === id);
        if (!image) return;
        if (!refs.some((item) => item.id === id)) refs.unshift(image);
        selectedRefs.add(id);
        renderRefs();
        renderStyleOptions();
        updateRefNote();
        renderPrompt();
        renderLibrary();
      });
      $("#cast-gen-ref-file", layer)?.addEventListener("change", async (event) => {
        const file = event.target.files?.[0];
        if (!file) return;
        try {
          const dataUrl = await readFileAsDataUrl(file);
          const uploaded = await api("/api/images/upload", {
            method: "POST",
            body: { dataUrl, filename: file.name, title: `角色参考 · ${file.name}` },
          });
          if (uploaded.image && !refs.some((item) => item.id === uploaded.image.id)) refs.unshift(uploaded.image);
          if (uploaded.image && selectedRefs.size < 4) selectedRefs.add(uploaded.image.id);
          renderRefs();
          renderStyleOptions();
          updateRefNote();
          renderPrompt();
          if (libraryBox && !libraryBox.hidden) renderLibrary();
          toast("参考图已加入本次生成。", "success", 3500);
        } catch (error) {
          toast(error.message, "error", 6000);
        } finally {
          event.target.value = "";
        }
      });
      $("#cast-gen-start", layer)?.addEventListener("click", () => generateCharacterImage(layer));
    },
  });
}

export function collectGeneratorDetails(layer) {
  return {
    face: $("#cast-gen-detail-face", layer)?.value.trim() || "",
    hair: $("#cast-gen-detail-hair", layer)?.value.trim() || "",
    body: $("#cast-gen-detail-body", layer)?.value.trim() || "",
    outfitTop: $("#cast-gen-detail-outfit-top", layer)?.value.trim() || "",
    outfitBottom: $("#cast-gen-detail-outfit-bottom", layer)?.value.trim() || "",
    socks: $("#cast-gen-detail-socks", layer)?.value.trim() || "",
    shoes: $("#cast-gen-detail-shoes", layer)?.value.trim() || "",
    accessories: $("#cast-gen-detail-accessories", layer)?.value.trim() || "",
  };
}

export async function saveGeneratorDetails(layer, characterId) {
  try {
    const details = collectGeneratorDetails(layer);
    const payload = Object.fromEntries(
      Object.entries(details).filter(([, value]) => String(value || "").trim())
    );
    if (!Object.keys(payload).length) return null;
    const data = await api(`/api/characters/${encodeURIComponent(characterId)}`, {
      method: "PUT",
      body: payload,
    });
    return data.character || null;
  } catch (error) {
    toast(`图片已生成，但人物卡细节保存失败：${error.message}`, "error", 7000);
    return null;
  }
}

export async function generateCharacterImage(layer) {
  const s = state.cast;
  const card = s.detail;
  if (!card) return;
  const referenceIds = $$("[data-cast-gen-ref].is-on", layer).map((button) => button.dataset.castGenRef).filter(Boolean);
  const referenceMode = referenceIds.length > 0;
  const prompt = $("#cast-gen-prompt", layer)?.value.trim() || "";
  if (!prompt) {
    toast("角色图提示词不能为空。", "error");
    return;
  }
  const button = $("#cast-gen-start", layer);
  const resultBox = $("#cast-gen-result", layer);
  const styleKey = $("#cast-gen-style", layer)?.value || card.styleKey || "";
  const setDefault = Boolean($("#cast-gen-set-default", layer)?.checked);
  const styleName = styleLabel(styleKey);
  if (resultBox) {
    resultBox.hidden = false;
    resultBox.innerHTML = `<div class="cast-gen-loading"><span class="spinner"></span><span>${referenceMode ? "正在用参考图重建角色图" : "正在请求 Seedream 5.5"} · 通常需要 30–90 秒</span><div class="gen-progress"></div></div>`;
  }
  setBusy(button, true, "正在生成…");
  let nextButtonLabel = null;
  try {
    if (referenceMode) {
      // Write the filled detail fields before generation so the server-side
      // age/gender guards read the new card, not the empty card.
      await saveGeneratorDetails(layer, card.id);
    }
    const data = await api("/api/generate/image", {
      method: "POST",
      body: {
        characterId: card.id,
        prompt,
        styleKey,
        referenceMode,
        referenceImageIds: referenceMode ? referenceIds : [],
        setDefault,
        model: $("#cast-gen-model", layer)?.value || SEEDREAM_55_MODEL,
        size: $("#cast-gen-size", layer)?.value || "1728x2304",
        watermark: Boolean($("#cast-gen-watermark", layer)?.checked),
      },
    });
    if (data.character) {
      s.detail = data.character;
      s.dirty = false;
      syncCastItemFromDetail();
      refreshCastGridPreservingScroll();
      renderCastDetail();
    }
    await refreshStats();
    const images = data.images || [];
    if (resultBox) {
      resultBox.hidden = false;
      resultBox.innerHTML = `
        <div class="cast-gen-success">
          <div class="cast-gen-success-head"><span class="mini-label">${referenceMode ? "IMG2IMG / 图生图" : "GENERATED / 已归档"}</span><span class="cast-gen-model">${escapeHtml(data.model || "")}</span></div>
          <div class="cast-gen-images">${images.map((image) => `<button type="button" class="cast-gen-image" data-cast-gen-image="${escapeAttr(image.id)}"><img src="${escapeAttr(image.thumbUrl)}" alt="${escapeAttr(image.title)}"><span>${escapeHtml(image.title)}</span></button>`).join("")}</div>
          <p>已自动加入「${escapeHtml(card.name)}」的 <b>${escapeHtml(styleName)}</b> 定妆，不覆盖其他画风的参考图。${setDefault ? "主画风和封面已切到这张。" : "需要改封面时可在“管理参考图”里调整。"}</p>
          <div class="cast-gen-result-actions">
            ${!setDefault && images[0] ? `<button type="button" class="text-link" id="cast-gen-set-primary">把这张设为主参考（本画风） ↗</button>` : ""}
            <button type="button" class="text-link" id="cast-gen-open-archive">在影像档案中查看 ↗</button>
          </div>
        </div>`;
      $("#cast-gen-open-archive", layer)?.addEventListener("click", () => {
        const imageId = images[0]?.id;
        closeModal();
        if (imageId) setView("archive").then(() => selectImage(imageId));
      });
      $("#cast-gen-set-primary", layer)?.addEventListener("click", async () => {
        const imageId = images[0]?.id;
        const current = state.cast.detail;
        if (!imageId || !current) return;
        try {
          const updated = await api(`/api/characters/${encodeURIComponent(current.id)}`, {
            method: "PUT",
            body: {
              imageIds: [imageId, ...(current.imageIds || []).filter((id) => id !== imageId)],
              baseImageId: imageId,
            },
          });
          state.cast.detail = updated.character;
          state.cast.dirty = false;
          syncCastItemFromDetail();
          refreshCastGridPreservingScroll();
          renderCastDetail();
          toast("已设为主参考；流水线会优先使用这张。", "success", 4500);
        } catch (error) {
          toast(error.message, "error", 5000);
        }
      });
    }
    toast(`${referenceMode ? "图生图" : "角色图"}已生成：「${styleName}」定妆已加入人物卡。`, "success", 4200);
    nextButtonLabel = "再生成一张 <span>↗</span>";
  } catch (error) {
    if (resultBox) {
      resultBox.hidden = false;
      resultBox.innerHTML = `<div class="cast-gen-error">${escapeHtml(error.message)}</div>`;
    }
    toast(error.message, "error", 5000);
    nextButtonLabel = "重试生成 <span>↗</span>";
  } finally {
    setBusy(button, false);
    if (button && nextButtonLabel) button.innerHTML = nextButtonLabel;
  }
}

export function bibleLatestItem(bible, kind, role) {
  const items = (bible?.items || []).filter((item) => item.kind === kind && item.role === role);
  return items.length ? items[items.length - 1] : null;
}

export function bibleSlotHtml(bible, kind, slot, outfit = "") {
  const item = bibleLatestItem(bible, kind, slot.role);
  const canonical = item && bible?.canonicalImageId === item.imageId;
  return `<article class="bible-slot${item ? " has-image" : ""}">
    <div class="bible-slot-media">${item ? `<img src="${escapeAttr(item.thumbUrl || item.imageUrl || "")}" alt="${escapeAttr(item.label || slot.label)}" loading="lazy">` : `<span class="bible-slot-empty">${escapeHtml(slot.label)}</span>`}</div>
    <div class="bible-slot-meta"><b>${escapeHtml(slot.label)}</b><small>${escapeHtml(kind)} · ${escapeHtml(slot.role)}</small></div>
    <div class="bible-slot-actions">
      <button type="button" class="text-link" data-bible-generate="${escapeAttr(`${kind}:${slot.role}`)}">${item ? "重做" : "生成"} ↗</button>
      ${item && !canonical ? `<button type="button" class="text-link" data-bible-canonical="${escapeAttr(item.imageId)}">设为主参考</button>` : ""}
      ${canonical ? `<span class="bible-canonical-tag">CANONICAL</span>` : ""}
    </div>
  </article>`;
}

export async function openCharacterBible(card = null) {
  const base = card || state.cast.detail;
  if (!base) return;
  let bible = null;
  let busy = false;
  const renderRoot = (layer) => {
    const root = $("#bible-root", layer);
    if (!root) return;
    const views = bible?.viewSlots || [];
    const expressions = bible?.expressionSlots || [];
    const outfits = bible?.outfitSlots || [];
    const counts = bible?.counts || {};
    const canonical = bible?.canonicalThumbUrl || bible?.canonicalImageUrl;
    root.innerHTML = `
      <div class="bible-head">
        <div class="bible-canonical">${canonical ? `<img src="${escapeAttr(canonical)}" alt="canonical">` : `<span class="bible-slot-empty">NO CANONICAL</span>`}<div><span class="mini-label">CANONICAL / 身份锚点</span><b>${escapeHtml(bible?.characterName || base.name || "")}</b><small>${bible?.ready ? "Bible 已可用" : "还缺视图"} · ${(bible?.referenceIds || []).length} 张参考组</small></div></div>
        <div class="bible-head-actions"><button type="button" class="button button-ghost" id="bible-generate-views">生成四视图（4 张）</button><button type="button" class="button button-outline" id="bible-export">导出 LoRA 数据集</button></div>
      </div>
      <p class="field-hint">同一角色：正面 / 侧面 / 四分之三 / 背面，再补表情和服装。生成时自动引用 canonical 和已有视图；每张会保存进人物卡，并进入 Bible。每次生成消耗一次 Seedream 额度。</p>
      <section class="bible-section"><h4>VIEWS / 视图</h4><div class="bible-grid">${views.map((slot) => bibleSlotHtml(bible, "view", slot)).join("")}</div></section>
      <section class="bible-section"><h4>EXPRESSIONS / 表情</h4><div class="bible-grid">${expressions.map((slot) => bibleSlotHtml(bible, "expression", slot)).join("")}</div></section>
      <section class="bible-section"><h4>OUTFITS / 服装</h4><label class="bible-outfit-input"><span>新服装描述（生成服装项时使用）</span><textarea id="bible-outfit-text" rows="2" placeholder="例如：雨夜风衣，深灰长风衣，黑色高领，旧牛皮书包"></textarea></label><div class="bible-grid">${outfits.map((slot) => bibleSlotHtml(bible, "outfit", slot)).join("")}</div></section>
      <p class="field-hint">当前统计：${Object.entries(counts).map(([key, value]) => `${escapeHtml(key)} ${value}`).join(" · ") || "空"}。可点击已有图设为 canonical；镜头会优先用 canonical，单角色镜头会带上视图参考组。</p>`;
  };
  const load = async (layer) => {
    try {
      const data = await api(`/api/characters/${encodeURIComponent(base.id)}/bible`);
      bible = data.bible || null;
      renderRoot(layer);
    } catch (error) {
      const root = $("#bible-root", layer);
      if (root) root.innerHTML = `<p class="form-error">${escapeHtml(error.message)}</p>`;
    }
  };
  const generate = async (layer, kind, role, label, outfit = "") => {
    if (busy) return;
    busy = true;
    try {
      const data = await api(`/api/characters/${encodeURIComponent(base.id)}/bible/generate`, {
        method: "POST",
        body: {
          kind,
          role,
          label,
          outfit,
          size: kind === "view" || kind === "outfit" ? "1728x2304" : "2048x2048",
        },
      });
      bible = data.bible || bible;
      renderRoot(layer);
      toast(`Bible「${label}」已生成。`, "success", 4500);
    } catch (error) {
      toast(error.message, "error", 6500);
    } finally {
      busy = false;
    }
  };
  const body = `<div id="bible-root"><p class="field-hint">正在读取 Bible…</p></div>`;
  openModal({
    kicker: "BIBLE / MULTI-VIEW",
    title: `角色 Bible · ${base.name || "人物"}`,
    lede: "从单张定妆升级为参考组：三视图、表情、服装，选一个 canonical，再导出 LoRA 数据集。",
    body,
    wide: true,
    footer: `<span class="foot-note">Bible 图片自动保存到人物卡；交付前请确认许可</span><div class="modal-foot-actions"><button type="button" class="button button-ghost" data-modal-close="1">关闭</button></div>`,
    onMount: (layer) => {
      const root = $("#bible-root", layer);
      root.addEventListener("click", async (event) => {
        const gen = event.target.closest("[data-bible-generate]");
        if (gen) {
          const [kind, role] = String(gen.dataset.bibleGenerate || "").split(":");
          const slot = [...(bible?.viewSlots || []), ...(bible?.expressionSlots || []), ...(bible?.outfitSlots || [])].find((item) => item.role === role && (
            (kind === "view" && (bible?.viewSlots || []).includes(item)) ||
            (kind === "expression" && (bible?.expressionSlots || []).includes(item)) ||
            (kind === "outfit" && (bible?.outfitSlots || []).includes(item))
          ));
          const label = slot?.label || role;
          const outfit = kind === "outfit" ? ($("#bible-outfit-text", layer)?.value.trim() || "") : "";
          if (kind === "outfit" && !outfit) {
            toast("先在服装描述里写这次要换的衣服。", "info", 4500);
            $("#bible-outfit-text", layer)?.focus();
            return;
          }
          await generate(layer, kind, role, label, outfit);
          return;
        }
        const canonical = event.target.closest("[data-bible-canonical]");
        if (canonical) {
          try {
            const data = await api(`/api/characters/${encodeURIComponent(base.id)}/bible/canonical`, {
              method: "POST",
              body: { imageId: canonical.dataset.bibleCanonical },
            });
            bible = data.bible || bible;
            renderRoot(layer);
            toast("已设为主参考。", "success", 3500);
          } catch (error) {
            toast(error.message, "error", 6000);
          }
          return;
        }
        if (event.target.closest("#bible-generate-views")) {
          const confirmed = await confirmDialog({
            kicker: "BIBLE / 4 IMAGES",
            title: "生成四视图？",
            message: "会依次生成正面、侧面、四分之三、背面，共 4 张 Seedream 图片。已有同角色参考组会自动作为参考。",
            confirmLabel: "生成四视图",
          });
          if (!confirmed) return;
          for (const slot of bible?.viewSlots || []) {
            await generate(layer, "view", slot.role, slot.label);
          }
          return;
        }
        if (event.target.closest("#bible-export")) {
          try {
            const data = await api(`/api/characters/${encodeURIComponent(base.id)}/bible/export`, { method: "POST", body: {} });
            toast(`已导出 ${data.export?.count || 0} 张：${data.export?.zip || ""}`, "success", 8000);
          } catch (error) {
            toast(error.message, "error", 7000);
          }
        }
      });
      load(layer);
    },
  });
}

export function labParamControl(param, values) {
  const current = String(values[param.key] ?? "");
  return `<label class="lab-field"><span>${escapeHtml(param.label)}</span><select data-lab-param="${escapeAttr(param.key)}">${(param.levels || []).map((level) => `<option value="${escapeAttr(String(level.value))}"${String(level.value) === current ? " selected" : ""}>${escapeHtml(level.label)}</option>`).join("")}</select></label>`;
}

export async function openCharacterLab(card = null, options = {}) {
  const template = Boolean(options.template);
  const base = template
    ? { id: "", name: "", styleKey: "semi", people: [], tags: [], images: [], face: "", hair: "", body: "", outfit: "" }
    : (card || state.cast.detail);
  if (!base) return;
  let schema;
  try {
    schema = await api("/api/lab/parameters");
  } catch (error) {
    toast(error.message, "error", 6000);
    return;
  }
  const groups = schema.groups || [];
  const defaults = schema.defaults || {};
  const presets = schema.presets || {};
  const img2imgStyles = Array.isArray(schema.img2imgStyles) && schema.img2imgStyles.length
    ? schema.img2imgStyles
    : [IMG2IMG_STYLE];
  let styleKey = base.styleKey || (state.styles?.[0]?.key) || "semi";
  const presetName = template
    ? (presets["青年男性"] ? "青年男性" : "")
    : (String(base.name || "").includes("织雪") && presets["原剧织雪"] ? "原剧织雪" : "");
  const values = { ...defaults, ...(presetName ? presets[presetName] : {}) };
  const refs = Array.isArray(base.images) ? [...base.images] : [];
  const selectedRefs = new Set();
  const refsHtml = () => refs.length
    ? refs.map((image) => `<button type="button" class="lab-ref${selectedRefs.has(image.id) ? " is-selected" : ""}" data-lab-ref="${escapeAttr(image.id)}"><img src="${escapeAttr(image.thumbUrl || image.imageUrl || "")}" alt="${escapeAttr(image.title || "")}" loading="lazy"><span>I.${pad(image.seq, 2)}</span></button>`).join("")
    : `<p class="field-hint">没有参考图；可选上传原剧截图，只作为脸型/发型/服装/画风的参考。</p>`;
  const body = `
    <div class="lab-layout">
      <div class="lab-main">
        <div class="lab-toolbar"><span class="mini-label">BASE / ${template ? "模板新建" : "基础卡"}</span><b>${escapeHtml(base.name || (template ? "新角色" : ""))}</b><span>${escapeHtml(base.styleKey || "semi")} · ${template ? "无基础图，先生成第一张身份图" : `${(base.images || []).length} 张定妆`}</span></div>
        <div class="lab-preset-row"><span class="mini-label">PRESET</span>${Object.keys(presets).map((name) => `<button type="button" class="button button-ghost lab-preset${name === presetName ? " is-active" : ""}" data-lab-preset="${escapeAttr(name)}">${escapeHtml(name)}</button>`).join("")}<button type="button" class="button button-ghost lab-preset" data-lab-preset="__default">恢复默认</button></div>
        <div class="lab-groups">${groups.map((group) => `
          <section class="lab-group"><h4>${escapeHtml(group.label)}</h4><div class="lab-grid">${(group.params || []).map((param) => labParamControl(param, values)).join("")}</div></section>`).join("")}</div>
        <div class="lab-options">
          <label class="lab-field lab-name"><span>新卡名 / NAME</span><input id="lab-name" maxlength="60" placeholder="${template ? "先给新角色起名，如 沈砚·少年-冷面剑客" : "留空自动命名；建议写明参数，如 织雪·细眉圆眼·棕发双丸子"}"></label>
          <label class="lab-field"><span>画风 / STYLE</span><select id="lab-style"></select><span class="field-hint" id="lab-style-note">有参考图时可选「原图画风」；选了它就不再追加预设画风词。</span></label>
          <label class="lab-field"><span>画布 / CANVAS</span><select id="lab-size"><option value="2048x2048" selected>1:1 · 2048</option><option value="1728x2304">3:4 · 1728×2304</option><option value="1440x2560">9:16 · 1440×2560</option></select></label>
          <label class="checkbox-field lab-skip"><input type="checkbox" id="lab-skip-image"> <span>只建卡，不生成图（不消耗图片额度）</span></label>
          <label class="lab-field"><span>参考图 / REFERENCE</span><div class="lab-refs" id="lab-refs">${refsHtml()}</div><button type="button" class="text-link" id="lab-ref-upload">上传原图做参考 ↗</button><input type="file" id="lab-ref-file" accept="image/png,image/jpeg,image/webp" hidden></label>
        </div>
      </div>
      <aside class="lab-side">
        <div class="lab-side-head"><span class="mini-label">PROMPT PREVIEW</span><button type="button" class="text-link" id="lab-copy-prompt">复制</button></div>
        <pre class="lab-preview" id="lab-preview">正在组合参数…</pre>
        <details class="lab-source-block" open>
          <summary>基础卡原文 / 旧描述 · 只核对，不进提示词</summary>
          <pre id="lab-source-look">—</pre>
          <p class="field-hint">原文只在这里对照；图像提示词只用上面的参数拆项。旧描述里混进脸部的身材句子会自动归到身材。</p>
        </details>
        <p class="field-hint">每次“生成并建卡”消耗一次 Seedream 图片额度；新卡会保存进人物库，参数记录在备注里，方便复现。</p>
        <div class="lab-result" id="lab-result"></div>
      </aside>
    </div>`;
  openModal({
    kicker: "LAB / FACE · HAIR · OUTFIT",
    title: template ? "从模板新建人物卡" : `参数工坊 · ${base.name || "人物"}`,
    lede: template
      ? "先用模板和参数生成第一张身份图；这张图会自动成为新卡的参考锚点，之后所有变体都从它衍生，不需要再找参考角色。"
      : "每个选项只改动一个可见特征；先看左侧提示词，再决定是否花钱生成。生成结果会作为一张新人物卡保存。",
    body,
    wide: true,
    footer: `<span class="foot-note">参数卡会复制基础卡的故事字段，只替换脸/发/服饰</span><div class="modal-foot-actions"><button type="button" class="button button-ghost" data-modal-close="1">关闭</button><button type="button" class="button button-accent" id="lab-generate">生成并建卡 <span>↗</span></button></div>`,
    onMount: (layer) => {
      let previewTimer = 0;
      const styleSelect = $("#lab-style", layer);
      const styleNote = $("#lab-style-note", layer);
      const sourceLook = $("#lab-source-look", layer);
      const collect = () => {
        const params = {};
        for (const select of $$("[data-lab-param]", layer)) params[select.dataset.labParam] = Number(select.value);
        return params;
      };
      const collectRefs = () => [...selectedRefs];
      const renderStyleOptions = () => {
        if (!styleSelect) return;
        const hasRefs = selectedRefs.size > 0;
        const choices = [
          ...(state.styles || []).map((item) => ({ key: item.key, label: item.label })),
          ...img2imgStyles.map((item) => ({ ...item, disabled: !hasRefs })),
        ];
        if (!choices.some((item) => item.key === styleKey && !item.disabled)) {
          styleKey = base.styleKey || (state.styles?.[0]?.key) || "semi";
        }
        styleSelect.innerHTML = choices.map((item) => (
          `<option value="${escapeAttr(item.key)}"${item.disabled ? " disabled" : ""}${item.key === styleKey ? " selected" : ""}>${escapeHtml(item.label)}${item.disabled ? "（需要参考图）" : ""}</option>`
        )).join("");
        styleSelect.value = styleKey;
        if (styleNote) {
          styleNote.textContent = styleKey === IMG2IMG_STYLE.key
            ? IMG2IMG_STYLE_NOTE
            : (hasRefs
              ? "参考图 + 预设画风：锁脸和体型，再用预设重画；也可切到「原图画风」完全跟随原图。"
              : "没有参考图时走文生图；上传参考图后可选「原图画风」。");
        }
      };
      const renderRefs = () => {
        const box = $("#lab-refs", layer);
        if (box) box.innerHTML = refsHtml();
        renderStyleOptions();
      };
      const updatePreview = async () => {
        const preview = $("#lab-preview", layer);
        if (!preview) return;
        try {
          const data = await api("/api/lab/preview", {
            method: "POST",
            body: {
              baseCharacterId: base.id || "",
              template,
              params: collect(),
              name: $("#lab-name", layer)?.value.trim() || "",
              styleKey,
              referenceImageIds: collectRefs(),
            },
          });
          preview.textContent = data.prompt || "";
          preview.dataset.prompt = data.prompt || "";
          if (sourceLook) {
            sourceLook.textContent = data.sourceLook || "基础卡没有单独的原文描述；上面的参数拆项会直接组成提示词。";
          }
          if (styleNote && data.styleKey === IMG2IMG_STYLE.key) {
            styleNote.textContent = IMG2IMG_STYLE_NOTE;
          }
        } catch (error) {
          preview.textContent = error.message;
          preview.dataset.prompt = "";
          if (sourceLook) sourceLook.textContent = "—";
        }
      };
      renderStyleOptions();
      styleSelect?.addEventListener("change", () => {
        styleKey = styleSelect.value;
        renderStyleOptions();
        schedulePreview();
      });
      const schedulePreview = () => {
        clearTimeout(previewTimer);
        previewTimer = setTimeout(updatePreview, 220);
      };
      const applyPreset = (name) => {
        const next = name === "__default" ? defaults : (presets[name] || {});
        for (const select of $$("[data-lab-param]", layer)) {
          if (next[select.dataset.labParam] !== undefined) select.value = String(next[select.dataset.labParam]);
        }
        for (const button of $$("[data-lab-preset]", layer)) {
          button.classList.toggle("is-active", button.dataset.labPreset === name);
        }
        schedulePreview();
      };
      layer.addEventListener("change", (event) => {
        if (event.target.matches("[data-lab-param]")) schedulePreview();
      });
      for (const button of $$("[data-lab-preset]", layer)) {
        button.addEventListener("click", () => applyPreset(button.dataset.labPreset));
      }
      $("#lab-refs", layer)?.addEventListener("click", (event) => {
        const button = event.target.closest("[data-lab-ref]");
        if (!button) return;
        const id = button.dataset.labRef;
        if (selectedRefs.has(id)) selectedRefs.delete(id);
        else selectedRefs.add(id);
        renderRefs();
        schedulePreview();
      });
      $("#lab-ref-upload", layer)?.addEventListener("click", () => $("#lab-ref-file", layer)?.click());
      $("#lab-ref-file", layer)?.addEventListener("change", async (event) => {
        const file = event.target.files?.[0];
        if (!file) return;
        try {
          const dataUrl = await readFileAsDataUrl(file);
          const uploaded = await api("/api/images/upload", {
            method: "POST",
            body: { dataUrl, filename: file.name, title: `LAB参考 · ${file.name}` },
          });
          if (uploaded.image && !refs.some((item) => item.id === uploaded.image.id)) refs.unshift(uploaded.image);
          if (uploaded.image) selectedRefs.add(uploaded.image.id);
          renderRefs();
          schedulePreview();
          toast("参考图已加入本次实验。", "success", 3500);
        } catch (error) {
          toast(error.message, "error", 6000);
        } finally {
          event.target.value = "";
        }
      });
      $("#lab-copy-prompt", layer)?.addEventListener("click", async () => {
        const text = $("#lab-preview", layer)?.dataset.prompt || $("#lab-preview", layer)?.textContent || "";
        try { await navigator.clipboard.writeText(text); toast("提示词已复制。", "success"); } catch { toast("复制失败，请手动选择。", "error"); }
      });
      $("#lab-generate", layer)?.addEventListener("click", async () => {
        const button = $("#lab-generate", layer);
        const resultBox = $("#lab-result", layer);
        const chosenName = $("#lab-name", layer)?.value.trim() || "";
        if (template && !chosenName) {
          toast("先从模板建卡时，先给新角色起一个名字。", "info", 4500);
          $("#lab-name", layer)?.focus();
          return;
        }
        button.disabled = true;
        button.textContent = "生成中…";
        if (resultBox) resultBox.innerHTML = `<p class="field-hint">正在生成并保存新卡；不要关闭窗口。</p>`;
        try {
          const data = await api("/api/lab/generate", {
            method: "POST",
            body: {
              baseCharacterId: base.id || "",
              template,
              params: collect(),
              name: chosenName,
              styleKey,
              size: $("#lab-size", layer)?.value || "2048x2048",
              referenceImageIds: collectRefs(),
              skipImage: Boolean($("#lab-skip-image", layer)?.checked),
            },
          });
          const image = data.image || {};
          const character = data.character || {};
          if (resultBox) resultBox.innerHTML = image.imageUrl
            ? `<div class="lab-result-card"><img src="${escapeAttr(image.imageUrl)}" alt="${escapeAttr(image.title || "参数卡")}"><div><b>${escapeHtml(character.name || "新卡")}</b><small>${escapeHtml(character.id || "")} · ${escapeHtml(data.styleLabel || "")}</small><button type="button" class="text-link" id="lab-open-card">打开这张新卡 ↗</button></div></div>`
            : `<div class="lab-result-card"><div><b>${escapeHtml(character.name || "新卡")}</b><small>${escapeHtml(character.id || "")} · 仅建卡，未生成图片</small><button type="button" class="text-link" id="lab-open-card">打开这张新卡 ↗</button></div></div>`;
          $("#lab-open-card", layer)?.addEventListener("click", async () => {
            closeModal();
            await loadCharacters({ silent: true });
            if (character.id) await selectCharacter(character.id);
          });
          await loadCharacters({ silent: true });
          toast(image.imageUrl ? `参数卡「${character.name || ""}」已保存。` : `参数卡「${character.name || ""}」已建卡（未生成图）。`, "success", 6000);
        } catch (error) {
          if (resultBox) resultBox.innerHTML = `<p class="form-error">${escapeHtml(error.message)}</p>`;
          toast(error.message, "error", 7000);
        } finally {
          button.disabled = false;
          button.innerHTML = "生成并建卡 <span>↗</span>";
        }
      });
      updatePreview();
    },
  });
}

export async function fillCastScenePicker(container = document) {
  const select = container.querySelector?.("#cast-scene-picker") || $("#cast-scene-picker");
  if (!select) return;
  const wardrobe = await getWardrobeCatalog();
  if (!select.isConnected) return;
  const groups = new Map();
  for (const scene of wardrobe.scenes || []) {
    if (!groups.has(scene.group)) groups.set(scene.group, []);
    groups.get(scene.group).push(scene);
  }
  select.innerHTML = `<option value="">选一个场景…</option>${[...groups.entries()]
    .map(([group, scenes]) => `<optgroup label="${escapeAttr(group)}">${scenes.map((scene) => `<option value="${escapeAttr(scene.key)}">${escapeHtml(scene.label)}</option>`).join("")}</optgroup>`)
    .join("")}`;
}

export async function fillCastBaseLook(option = 0) {
  const card = state.cast.detail;
  if (!card) return;
  const sceneKey = $("#cast-scene-picker")?.value || "";
  const note = $("#cast-scene-note");
  if (!sceneKey) {
    toast("先在右边选一个场景。", "error");
    $("#cast-scene-picker")?.focus();
    return;
  }
  try {
    const data = await api(`/api/characters/${encodeURIComponent(card.id)}/looks/design`, {
      method: "POST",
      body: { sceneKey, option },
    });
    const design = data.design || {};
    const outfitField = $("#cast-outfit");
    if (outfitField && design.outfit) outfitField.value = design.outfit;
    const hairField = $("#cast-hair");
    if (hairField && !hairField.value.trim() && design.hair) hairField.value = design.hair;
    const accField = $("#cast-accessories");
    if (accField && !accField.value.trim() && design.accessories) accField.value = design.accessories;
    markCastDirty();
    if (note) {
      const options = (design.optionCount || 1) > 1
        ? `<span class="cast-look-options">${(design.options || [])
            .map((item) => `<button type="button" class="cast-look-option${item.index === design.optionIndex ? " is-active" : ""}" data-cast-action="scene-look" data-scene-option="${item.index}">${escapeHtml(item.label)}</button>`)
            .join("")}</span>`
        : "";
      const splitFilled = ["cast-outfit-top", "cast-outfit-bottom", "cast-shoes"].some(
        (id) => ($(`#${id}`)?.value || "").trim(),
      );
      note.innerHTML = `${options}<span>${escapeHtml(design.sceneLabel)} · ${escapeHtml(design.outfit)}${splitFilled ? "（已填上装/下装/鞋袜，保存时以细项为准，可先清空细项）" : ""}</span>`;
    }
    toast(`已按「${design.sceneLabel}」补好造型：${design.optionLabel || ""}。`, "success");
  } catch (error) {
    toast(error.message, "error", 7000);
  }
}

export async function getWardrobeCatalog() {
  if (state.wardrobe) return state.wardrobe;
  try {
    const data = await api("/api/wardrobe/scenes");
    state.wardrobe = { scenes: data.scenes || [], eras: data.eras || [] };
  } catch {
    // 后端还没更新或临时失败：这次给空列表，下次重试。
    return { scenes: [], eras: [] };
  }
  return state.wardrobe;
}

export async function designCharacterLook(layer, card, option = 0) {
  const button = $("#cast-look-design", layer);
  const noteBox = $("#cast-look-design-note", layer);
  const sceneKey = $("#cast-look-scene", layer)?.value || "";
  const sceneText = $("#cast-look-scene-text", layer)?.value.trim() || "";
  if (!sceneKey && !sceneText) {
    toast("先选一个场景，或写一句这一场在干嘛。", "error");
    $("#cast-look-scene", layer)?.focus();
    return;
  }
  setBusy(button, true, "正在补全…");
  try {
    const data = await api(`/api/characters/${encodeURIComponent(card.id)}/looks/design`, {
      method: "POST",
      body: { sceneKey, sceneText, era: $("#cast-look-era", layer)?.value || "auto", option },
    });
    const design = data.design || {};
    for (const [id, value] of [
      ["cast-look-name", design.lookName],
      ["cast-look-outfit", design.outfit],
      ["cast-look-hair", design.hair],
      ["cast-look-accessories", design.accessories],
    ]) {
      const field = $(`#${id}`, layer);
      if (field) field.value = value || "";
    }
    const stateBox = $("#cast-look-scene-state", layer);
    if (stateBox) {
      stateBox.textContent = [design.sceneLabel, design.eraLabel, design.genderLabel, design.optionLabel]
        .filter(Boolean)
        .join(" · ");
    }
    if (noteBox) {
      noteBox.classList.add("is-filled");
      const optionsHtml = (design.optionCount || 1) > 1
        ? `<span class="cast-look-options">${(design.options || [])
            .map((item) => `<button type="button" class="cast-look-option${item.index === design.optionIndex ? " is-active" : ""}" data-look-option="${item.index}">${escapeHtml(item.label)}</button>`)
            .join("")}</span>`
        : "";
      noteBox.innerHTML = [
        optionsHtml,
        design.matchedBy ? `<span class="cast-look-tip">${escapeHtml(design.matchedBy)}</span>` : "",
        design.state ? `<span><b>画面状态</b> ${escapeHtml(design.state)}</span>` : "",
        ...(design.notes || []).map((note) => `<span>${escapeHtml(note)}</span>`),
      ]
        .filter(Boolean)
        .join("");
    }
    toast(`已按「${design.sceneLabel || "场景"}」补全造型：${design.optionLabel || ""}。`, "success");
  } catch (error) {
    toast(error.message, "error", 7000);
  } finally {
    setBusy(button, false);
  }
}

export async function openCharacterLookGenerator() {
  const s = state.cast;
  const card = s.detail;
  if (!card) return;
  if (!(card.images || []).length) {
    toast("先给人物卡添加至少一张参考图。", "error");
    return;
  }
  if (!hasMediaKey()) {
    openSettings({ hint: "同角色变装需要先在设置中配置 Agent Plan Key 或普通方舟 Key。" });
    return;
  }
  if (s.dirty) {
    const saved = await saveCurrentCharacter(true);
    if (!saved) {
      toast("人物卡保存失败，暂不能变装。", "error");
      return;
    }
  }
  const lookStyle = state.film.episode?.settings?.styleKey || card.styleKey || state.styles?.[0]?.key || "";
  const lookStyleLabel = styleLabel(lookStyle) || "当前画风";
  const images = (card.images || []).filter((image) => {
    const key = image?.styleKey || card.styleKey || "";
    return !key || key === lookStyle;
  });
  if (!images.length) {
    toast(`「${card.name}」还没有「${lookStyleLabel}」画风的定妆图；先在“生成角色图”里用这个画风出一张，再做变装。`, "error", 7000);
    return;
  }
  const selected = defaultCharacterReferenceIds(card).filter((id) => images.some((image) => image.id === id));
  const models = [...new Set([SEEDREAM_55_MODEL, ...(state.settings.models?.image || []), state.settings.imageModel].filter(Boolean))];
  const refsHtml = images.map((image) => {
    const index = selected.indexOf(image.id);
    return `<button type="button" class="cast-video-ref${index >= 0 ? " is-selected" : ""}" data-look-ref="${escapeAttr(image.id)}"><img src="${escapeAttr(image.thumbUrl)}" alt="${escapeAttr(image.title)}" loading="lazy"><span class="ref-order">${index >= 0 ? index + 1 : ""}</span><span class="ref-label">I.${pad(image.seq, 2)}</span></button>`;
  }).join("");
  const wardrobe = await getWardrobeCatalog();
  const sceneGroups = new Map();
  for (const scene of wardrobe.scenes || []) {
    if (!sceneGroups.has(scene.group)) sceneGroups.set(scene.group, []);
    sceneGroups.get(scene.group).push(scene);
  }
  const sceneOptions = `<option value="">不指定 · 自己写</option>${[...sceneGroups.entries()]
    .map(([group, scenes]) => `<optgroup label="${escapeAttr(group)}">${scenes.map((scene) => `<option value="${escapeAttr(scene.key)}">${escapeHtml(scene.label)}</option>`).join("")}</optgroup>`)
    .join("")}`;
  const eraOptions = (wardrobe.eras || [{ key: "auto", label: "跟随角色" }])
    .map((era) => `<option value="${escapeAttr(era.key)}">${escapeHtml(era.label)}</option>`)
    .join("");
  const body = `
    <div class="seedance-layout">
      <div class="cast-video-ref-panel">
        <div class="cast-video-heading"><span class="field-label">IDENTITY REFERENCES / 身份参考</span><span class="cast-count"><b id="cast-look-ref-count">${selected.length}</b> 张</span></div>
        <p class="cast-picker-hint">只列出「${escapeHtml(lookStyleLabel)}」画风的定妆图；选 1–4 张同一角色参考图。模型只取脸、年龄感、体型、基础发型与画风，不复制旧衣服、姿势或背景。</p>
        <div class="cast-video-refs" id="cast-look-refs">${refsHtml}</div>
        <p class="cast-video-warning">身份码 <strong>${escapeHtml(card.identityCode || "")}</strong> 不变。这里只替换服装、发型与发饰/配饰，生成图会自动加入同一人物卡的「${escapeHtml(lookStyleLabel)}」定妆。</p>
      </div>
      <div>
        <div class="cast-look-scene">
          <div class="cast-video-heading"><span class="field-label">SCENE LOOK / 按场景补造型</span><span class="cast-count" id="cast-look-scene-state">未选</span></div>
          <div class="cast-look-scene-grid">
            <label class="form-field"><span class="field-label">SCENE / 场景</span><select id="cast-look-scene">${sceneOptions}</select></label>
            <label class="form-field"><span class="field-label">ERA / 时代</span><select id="cast-look-era">${eraOptions}</select></label>
          </div>
          <label class="form-field full"><span class="field-label">OR DESCRIBE THE SHOT / 或直接描述这一场</span><input id="cast-look-scene-text" maxlength="120" placeholder="刚从浴室出来、淋了一场雨、半夜被叫起来…"></label>
          <div class="cast-look-scene-actions">
            <button type="button" class="button button-paper" id="cast-look-design">按场景补全 ✦</button>
            <span class="cast-look-hint">本地规则，不消耗额度</span>
          </div>
          <p class="cast-look-note" id="cast-look-design-note">小说没写服装也没关系：选场景后点一下，会按角色补齐造型名、服装、发型和发饰；确认或改完再生成。</p>
        </div>
        <div class="form-grid">
          <label class="form-field full"><span class="field-label">LOOK NAME / 造型名</span><input id="cast-look-name" maxlength="40" placeholder="例如：雨夜风衣、校庆礼服、冬日围巾"></label>
          <label class="form-field full"><span class="field-label">NEW OUTFIT / 新服装</span><textarea id="cast-look-outfit" rows="4" placeholder="描述这次要换的服装、鞋子、包、材质和颜色。例如：深灰长风衣，里面是黑色高领，背旧牛皮书包。"></textarea></label>
          <label class="form-field full"><span class="field-label">HAIR / 发型 · 留空则不改基础发型</span><input id="cast-look-hair" maxlength="300" placeholder="例如：湿发用鲨鱼夹夹在脑后、低马尾、头发收进兜帽"></label>
          <label class="form-field full"><span class="field-label">ACCESSORIES / 发饰与配饰</span><input id="cast-look-accessories" maxlength="300" placeholder="例如：银色发夹、红围巾、工牌"></label>
          <label class="form-field"><span class="field-label">SEEDREAM MODEL</span><select id="cast-look-model">${models.map((model) => `<option value="${escapeAttr(model)}"${model === SEEDREAM_55_MODEL ? " selected" : ""}>${escapeHtml(model)}</option>`).join("")}</select></label>
          <label class="form-field"><span class="field-label">CANVAS</span><select id="cast-look-size"><option value="1728x2304" selected>3:4 · 1728 × 2304</option><option value="1440x2560">9:16 · 1440 × 2560（全身）</option><option value="2048x2048">1:1 · 2048</option></select></label>
        </div>
        <div class="cast-gen-result" id="cast-look-result" hidden></div>
      </div>
    </div>`;
  openModal({
    kicker: "CAST / WARDROBE VARIANT",
    title: `给「${card.name}」换一套造型`,
    lede: "核心身份码不变；用已有角色图作参照，只换服装、发饰与配饰。",
    body,
    wide: true,
    footer: `<span class="foot-note">Seedream 5.5 · 使用参考图生成同一角色的新造型 · 会消耗一次图片额度</span><div class="modal-foot-actions"><button type="button" class="button button-ghost" data-modal-close="1">关闭</button><button type="button" class="button button-accent" id="cast-look-start">生成新造型 <span>↗</span></button></div>`,
    onMount: (layer) => {
      const syncRefs = () => {
        for (const button of $$("[data-look-ref]", layer)) {
          const index = selected.indexOf(button.dataset.lookRef);
          button.classList.toggle("is-selected", index >= 0);
          $(".ref-order", button).textContent = index >= 0 ? String(index + 1) : "";
        }
        $("#cast-look-ref-count", layer).textContent = String(selected.length);
      };
      syncRefs();
      $("#cast-look-refs", layer)?.addEventListener("click", (event) => {
        const button = event.target.closest("[data-look-ref]");
        if (!button) return;
        const id = button.dataset.lookRef;
        const index = selected.indexOf(id);
        if (index >= 0) selected.splice(index, 1);
        else if (selected.length >= 4) {
          toast("最多选择 4 张身份参考图。", "error");
          return;
        } else selected.push(id);
        syncRefs();
      });
      $("#cast-look-start", layer)?.addEventListener("click", () => generateCharacterLook(layer, card, selected, lookStyle));
      $("#cast-look-design", layer)?.addEventListener("click", () => designCharacterLook(layer, card));
      $("#cast-look-design-note", layer)?.addEventListener("click", (event) => {
        const option = event.target.closest("[data-look-option]");
        if (option) designCharacterLook(layer, card, Number(option.dataset.lookOption) || 0);
      });
    },
  });
}

export async function generateCharacterLook(layer, card, selectedIds, styleKey = "") {
  const outfit = $("#cast-look-outfit", layer)?.value.trim() || "";
  if (!outfit) {
    toast("先写清楚要换上的新服装。", "error");
    $("#cast-look-outfit", layer)?.focus();
    return;
  }
  if (!selectedIds.length) {
    toast("至少选择一张身份参考图。", "error");
    return;
  }
  const name = $("#cast-look-name", layer)?.value.trim() || "新造型";
  const hair = $("#cast-look-hair", layer)?.value.trim() || "";
  const sceneKey = $("#cast-look-scene", layer)?.value || "";
  const sceneLabel = (state.wardrobe?.scenes || []).find((scene) => scene.key === sceneKey)?.label || "";
  const button = $("#cast-look-start", layer);
  const resultBox = $("#cast-look-result", layer);
  if (resultBox) {
    resultBox.hidden = false;
    resultBox.innerHTML = `<div class="cast-gen-loading"><span class="spinner"></span><span>Seedream 正在保留身份并换装 · 通常 30–90 秒</span><div class="gen-progress"></div></div>`;
  }
  setBusy(button, true, "正在生成…");
  try {
    const data = await api(`/api/characters/${encodeURIComponent(card.id)}/looks`, {
      method: "POST",
      body: {
        name,
        outfit,
        hair,
        sceneKey,
        sceneLabel,
        accessories: $("#cast-look-accessories", layer)?.value.trim() || "",
        referenceImageIds: selectedIds,
        styleKey,
        setDefault: false,
        model: $("#cast-look-model", layer)?.value || SEEDREAM_55_MODEL,
        size: $("#cast-look-size", layer)?.value || "1728x2304",
      },
    });
    if (data.character) {
      state.cast.detail = data.character;
      state.cast.dirty = false;
      syncCastItemFromDetail();
      refreshCastGridPreservingScroll();
      renderCastDetail();
    }
    await refreshStats();
    const images = data.images || [];
    if (resultBox) {
      resultBox.hidden = false;
      resultBox.innerHTML = `
        <div class="cast-gen-success">
          <div class="cast-gen-success-head"><span class="mini-label">NEW LOOK / 已归档</span><span class="cast-gen-model">${escapeHtml(data.model || "")}</span></div>
          <div class="cast-gen-images">${images.map((image) => `<button type="button" class="cast-gen-image" data-look-image="${escapeAttr(image.id)}"><img src="${escapeAttr(image.thumbUrl)}" alt="${escapeAttr(image.title)}"><span>${escapeHtml(image.title)}</span></button>`).join("")}</div>
          <p>新造型已加入「${escapeHtml(card.name)}」的参考图，身份码 <code>${escapeHtml(card.identityCode)}</code> 保持不变。把它设为主参考后，下一部漫剧会优先使用这套造型。</p>
          ${images[0] ? `<div class="cast-gen-result-actions"><button type="button" class="text-link" data-look-primary="${escapeAttr(images[0].id)}">设为主参考（流水线用） ↗</button></div>` : ""}
        </div>`;
      for (const item of $$("[data-look-image]", layer)) {
        item.addEventListener("click", () => {
          const image = images.find((entry) => entry.id === item.dataset.lookImage);
          if (image) openImageLightbox(image, { characterName: card.name });
        });
      }
      $("[data-look-primary]", layer)?.addEventListener("click", async (event) => {
        const imageId = event.currentTarget.dataset.lookPrimary;
        const current = state.cast.detail;
        if (!current || !imageId) return;
        const imageIds = [imageId, ...(current.imageIds || []).filter((id) => id !== imageId)];
        try {
          const data = await api(`/api/characters/${encodeURIComponent(current.id)}`, {
            method: "PUT",
            body: { imageIds },
          });
          state.cast.detail = data.character;
          state.cast.dirty = false;
          syncCastItemFromDetail();
          refreshCastGridPreservingScroll();
          renderCastDetail();
          toast("已设为主参考；流水线会优先使用这张造型。", "success", 4500);
        } catch (error) {
          toast(error.message, "error", 5000);
        }
      });
    }
    toast(`新造型「${name}」已生成并加入人物卡。`, "success", 5000);
    if (button) button.innerHTML = "再变一套 <span>↗</span>";
  } catch (error) {
    if (resultBox) {
      resultBox.hidden = false;
      resultBox.innerHTML = `<div class="cast-gen-error">${escapeHtml(error.message)}</div>`;
    }
    toast(error.message, "error", 6500);
    if (button) button.innerHTML = "重试生成 <span>↗</span>";
  } finally {
    setBusy(button, false);
  }
}

export function defaultCharacterReferenceIds(card) {
  const images = card.images || [];
  const usable = images.filter((image) => image.source !== "placeholder");
  const chosen = (usable.length ? usable : images).at(0);
  return chosen ? [chosen.id] : [];
}

export function buildCharacterReferencePrompt(card, selectedImages, scenePrompt) {
  const labels = selectedImages.map((_, index) => `图片${index + 1}`).join("、");
  return [
    `素材绑定：${labels} 是同一个角色「${card.name}」的身份参考图，只用于保持面部结构、五官比例、肤色、发型与发色、体型以及固定服装特征一致。`,
    "参考图不是视频首帧，不要求复刻参考图的姿势、构图、背景或光线；视频应从新场景自然开始。",
    `新场景与动作：${scenePrompt.trim()}`,
    "约束：全程保持同一人物身份，不换人、不改变五官与发型；不出现额外人物；动作自然连贯，电影级写实质感；画面中不要出现文字、字幕、水印或签名。",
  ].join("\n");
}

export async function openCharacterVideoGenerator() {
  const card = state.cast.detail;
  if (!card) return;
  if (!(card.images || []).length) {
    toast("先给人物卡添加至少一张参考图。", "error");
    return;
  }
  if (!hasMediaKey()) {
    openSettings({ hint: "生成角色场景视频需要先配置 Agent Plan Key 或普通方舟 Key。" });
    return;
  }
  if (state.cast.dirty) {
    const saved = await saveCurrentCharacter(true);
    if (!saved) {
      toast("人物卡保存失败，暂不能生成视频。", "error");
      return;
    }
  }
  const images = card.images;
  const selected = defaultCharacterReferenceIds(card);
  const models = [...new Set((state.settings.models?.video || [state.settings.videoModel]).filter(Boolean))];
  const referenceHtml = images.map((image) => {
    const index = selected.indexOf(image.id);
    return `<button type="button" class="cast-video-ref${index >= 0 ? " is-selected" : ""}" data-video-ref="${escapeAttr(image.id)}"><img src="${escapeAttr(image.thumbUrl)}" alt="${escapeAttr(image.title)}" loading="lazy"><span class="ref-order">${index >= 0 ? index + 1 : ""}</span><span class="ref-label">I.${pad(image.seq, 2)}</span></button>`;
  }).join("");
  const body = `
    <div class="seedance-layout cast-video-layout">
      <div class="cast-video-ref-panel">
        <div class="cast-video-heading">
          <span class="field-label">IDENTITY REFERENCES / 身份参考</span>
          <span class="cast-count"><b id="cast-video-ref-count">${selected.length}</b> 张已选</span>
        </div>
        <p class="cast-picker-hint">参考图只负责“这是同一个人”，不会决定视频开场画面。建议同一角色选择同一发型版本的正/侧面图；最多 4 张。</p>
        <div class="cast-video-refs" id="cast-video-refs">${referenceHtml}</div>
        <p class="cast-video-warning">当前人物卡有多张不同细节的图时，不要默认全选。先确定这是同一个“版本”的林见夏，再用于后续剧情。</p>
      </div>
      <div>
        <div class="form-grid">
          <label class="form-field full"><span class="field-label">SCENE PROMPT / 新场景与动作</span><textarea id="cast-video-prompt" rows="7" spellcheck="false" placeholder="描述一个新的镜头：她在什么场景、做什么动作、镜头怎么运动。不要写“以首帧为准”。\n例如：傍晚的旧教学楼走廊，林见夏抱着书包快步向前走，听见身后有人叫她，脚步慢下来，回头看向镜头。镜头从侧后方缓慢跟拍，最后停在她的中近景。"></textarea><span class="field-hint">参考图锁定身份；这段文字决定新的剧情画面。模型会重新生成开场，而不是从参考图开始。</span></label>
          <div class="motion-chips full" id="cast-scene-chips"><button type="button" class="motion-chip" data-scene-chip="她走进傍晚的旧教学楼走廊，在窗边停下，回头看向镜头。">走廊回头</button><button type="button" class="motion-chip" data-scene-chip="她站在雨夜便利店门口，把书包抱在胸前，抬头看向门外的霓虹与雨幕。">雨夜等待</button><button type="button" class="motion-chip" data-scene-chip="她沿着海岸慢慢走，风吹动发丝，最后停在礁石边望向远处。">海岸行走</button><button type="button" class="motion-chip" data-scene-chip="镜头从侧后方跟拍她的脚步，随后缓慢推近到她的侧脸。">跟拍推近</button></div>
          <label class="form-field full"><span class="field-label">SEEDANCE MODEL</span><select id="cast-video-model">${models.map((model) => `<option value="${escapeAttr(model)}"${model === state.settings.videoModel ? " selected" : ""}>${escapeHtml(model)}</option>`).join("")}</select></label>
          <label class="form-field"><span class="field-label">RATIO / 画幅</span><select id="cast-video-ratio"><option value="16:9" selected>16:9 · 电影横屏</option><option value="9:16">9:16 · 竖屏短剧</option><option value="1:1">1:1</option><option value="4:3">4:3</option><option value="3:4">3:4</option></select></label>
          <label class="form-field"><span class="field-label">DURATION / 时长</span><select id="cast-video-duration"><option value="5">5 秒</option><option value="10">10 秒</option></select></label>
          <label class="form-field"><span class="field-label">RESOLUTION</span><select id="cast-video-resolution"><option value="480p">480p · 草稿</option><option value="720p" selected>720p</option><option value="1080p">1080p</option></select></label>
          <label class="form-field checkbox-field"><input type="checkbox" id="cast-video-audio"> <span>生成环境声音</span></label>
        </div>
        <div class="task-panel" id="cast-video-task" hidden></div>
      </div>
    </div>`;
  openModal({
    kicker: "CAST / SEEDANCE REFERENCE ROLE",
    title: "生成新场景视频",
    lede: "参考图定义“她是谁”，场景提示词定义“发生什么”。不绑定首帧。",
    body,
    wide: true,
    footer: `<span class="foot-note">参考图只作为角色身份锚点；视频从新场景开始 · 首次生成通常 1–3 分钟</span><div class="modal-foot-actions"><button type="button" class="button button-ghost" data-modal-close="1">关闭</button><button type="button" class="button button-accent" id="cast-video-start">开始生成 <span>↗</span></button></div>`,
    onMount: (layer) => {
      const refs = () => $$(".cast-video-ref", layer);
      const syncRefs = () => {
        for (const button of refs()) {
          const index = selected.indexOf(button.dataset.videoRef);
          button.classList.toggle("is-selected", index >= 0);
          $(".ref-order", button).textContent = index >= 0 ? String(index + 1) : "";
        }
        $("#cast-video-ref-count", layer).textContent = String(selected.length);
      };
      syncRefs();
      $("#cast-video-refs", layer)?.addEventListener("click", (event) => {
        const button = event.target.closest("[data-video-ref]");
        if (!button) return;
        const id = button.dataset.videoRef;
        const index = selected.indexOf(id);
        if (index >= 0) selected.splice(index, 1);
        else if (selected.length >= 4) {
          toast("最多选择 4 张身份参考图。", "error");
          return;
        } else selected.push(id);
        syncRefs();
      });
      $("#cast-scene-chips", layer)?.addEventListener("click", (event) => {
        const chip = event.target.closest("[data-scene-chip]");
        if (!chip) return;
        const textarea = $("#cast-video-prompt", layer);
        textarea.value = `${textarea.value.trim()}${textarea.value.trim() ? "\n" : ""}${chip.dataset.sceneChip}`;
        textarea.focus();
      });
      $("#cast-video-start", layer)?.addEventListener("click", () => startCharacterReferenceVideo(layer, card, selected));
    },
    onClose: () => {
      state.videoModalTaskId = null;
    },
  });
}

export async function startCharacterReferenceVideo(layer, card, selectedIds) {
  const scenePrompt = $("#cast-video-prompt", layer)?.value.trim() || "";
  if (!scenePrompt) {
    toast("先写一段新场景提示词。参考图不是首帧，场景需要由你描述。", "error");
    $("#cast-video-prompt", layer)?.focus();
    return;
  }
  if (!selectedIds.length) {
    toast("至少选择一张人物身份参考图。", "error");
    return;
  }
  const selectedImages = selectedIds
    .map((id) => (card.images || []).find((image) => image.id === id))
    .filter(Boolean);
  if (!selectedImages.length) {
    toast("参考图不存在。", "error");
    return;
  }
  const button = $("#cast-video-start", layer);
  const panel = $("#cast-video-task", layer);
  button.disabled = true;
  button.textContent = "正在创建任务…";
  if (panel) {
    panel.hidden = false;
    panel.innerHTML = `<div class="inline-loading">正在把身份参考图与新场景送进 Seedance…</div>`;
  }
  try {
    const fullPrompt = buildCharacterReferencePrompt(card, selectedImages, scenePrompt);
    const data = await api("/api/generate/character-video", {
      method: "POST",
      body: {
        characterId: card.id,
        referenceImageIds: selectedImages.map((image) => image.id),
        prompt: fullPrompt,
        model: $("#cast-video-model", layer).value,
        ratio: $("#cast-video-ratio", layer).value,
        duration: Number($("#cast-video-duration", layer).value),
        resolution: $("#cast-video-resolution", layer).value,
        generateAudio: $("#cast-video-audio", layer).checked,
      },
    });
    state.videoModalTaskId = data.task.id;
    if (panel) panel.hidden = false;
    updateVideoTaskPanel(data.task);
    toast("角色参考视频任务已创建，正在后台生成。", "info");
    pollVideoTask(data.task.id);
  } catch (error) {
    if (panel) {
      panel.hidden = false;
      panel.innerHTML = `<div class="task-message is-error">${escapeHtml(error.message)}</div>`;
    }
    button.disabled = false;
    button.innerHTML = "重试生成 <span>↗</span>";
    toast(error.message, "error", 5000);
  }
}

export async function openCharacterImagePicker() {
  const card = state.cast.detail;
  if (!card) return;
  let data;
  try {
    data = await api("/api/images?limit=300&sort=newest");
  } catch (error) {
    toast(error.message, "error");
    return;
  }
  const images = data.items || [];
  const selected = new Set(card.imageIds || []);
  let coverId = card.baseImageId || (card.imageIds || [])[0] || "";
  const paint = () => {
    const grid = $("#cast-picker-grid");
    if (!grid) return;
    grid.innerHTML = images.length
      ? images.map((image) => {
          const isSelected = selected.has(image.id);
          const isCover = isSelected && image.id === coverId;
          return `<button type="button" class="cast-picker-card${isSelected ? " is-selected" : ""}${isCover ? " is-cover" : ""}" data-picker-image="${escapeAttr(image.id)}">
            <img src="${escapeAttr(image.thumbUrl)}" alt="${escapeAttr(image.title)}" loading="lazy">
            <span>${escapeHtml(image.title)}</span>
            ${isSelected ? `<em class="picker-cover-chip" data-picker-cover="${escapeAttr(image.id)}">${isCover ? "★ 封面" : "设为封面"}</em>` : ""}
          </button>`;
        }).join("")
      : `<div class="char-links-empty" style="grid-column:1/-1">影像档案还是空的。先在出图台生成或上传一张。</div>`;
  };
  const body = `
    <div class="cast-picker-toolbar"><span class="cast-picker-hint">点图选中/取消；选中后点「设为封面」，那张就会成为项目里这一档的参考图。</span><span class="cast-count"><b>${images.length}</b> 张可选</span></div>
    <div class="cast-picker-grid" id="cast-picker-grid"></div>`;
  openModal({
    kicker: "CAST / REFERENCE IMAGES",
    title: "选择参考图",
    lede: "人物卡的本质是“可复用的视觉锚点”。",
    body,
    footer: `<span class="foot-note">封面那张优先用于准备角色参考 / 生成关键帧</span><div class="modal-foot-actions"><button type="button" class="button button-ghost" data-modal-close="1">取消</button><button type="button" class="button button-accent" id="cast-picker-confirm">保存关联</button></div>`,
    onMount: (layer) => {
      paint();
      $("#cast-picker-grid", layer)?.addEventListener("click", (event) => {
        const cover = event.target.closest("[data-picker-cover]");
        if (cover) {
          event.stopPropagation();
          coverId = cover.dataset.pickerCover;
          paint();
          return;
        }
        const option = event.target.closest("[data-picker-image]");
        if (!option) return;
        const id = option.dataset.pickerImage;
        if (selected.has(id)) {
          selected.delete(id);
          if (coverId === id) coverId = "";
        } else {
          selected.add(id);
          if (!coverId) coverId = id;
        }
        paint();
      });
      $("#cast-picker-confirm", layer)?.addEventListener("click", async () => {
        card.imageIds = [...selected];
        card.baseImageId = selected.has(coverId) ? coverId : ([...selected][0] || "");
        closeModal();
        markCastDirty();
        const saved = await saveCurrentCharacter(false);
        if (saved) renderCastDetail();
      });
    },
  });
}

export async function openCharacterPromptPicker() {
  const card = state.cast.detail;
  if (!card) return;
  let data;
  try {
    data = await api("/api/prompts?limit=300&sort=oldest");
  } catch (error) {
    toast(error.message, "error");
    return;
  }
  const prompts = data.items || [];
  const selected = new Set(card.promptIds || []);
  const body = `
    <div class="cast-picker-toolbar"><span class="cast-picker-hint">把人物卡和已经写好的提示词绑在一起，方便从人物出发复用同一套画面语言。</span><span class="cast-count"><b>${prompts.length}</b> 条可选</span></div>
    <div class="cast-picker-list" id="cast-picker-list">
      ${prompts.length ? prompts.map((prompt) => `<button type="button" class="cast-picker-row${selected.has(prompt.id) ? " is-selected" : ""}" data-picker-prompt="${escapeAttr(prompt.id)}"><span class="picker-seq">${pad(prompt.seq, 4)}</span><span class="picker-title">${escapeHtml(prompt.title)}</span><span class="picker-meta">${escapeHtml(firstCategory(prompt, "画风") || "未分类")}</span></button>`).join("") : `<div class="char-links-empty">提示词库还是空的。</div>`}
    </div>`;
  openModal({
    kicker: "CAST / LINKED PROMPTS",
    title: "关联提示词",
    lede: "人物描述和画面提示词各自保持独立，但可以互相找到。",
    body,
    footer: `<span class="foot-note">点击选择 · 可多选</span><div class="modal-foot-actions"><button type="button" class="button button-ghost" data-modal-close="1">取消</button><button type="button" class="button button-accent" id="cast-picker-prompt-confirm">保存关联</button></div>`,
    onMount: (layer) => {
      $("#cast-picker-list", layer)?.addEventListener("click", (event) => {
        const row = event.target.closest("[data-picker-prompt]");
        if (!row) return;
        const id = row.dataset.pickerPrompt;
        if (selected.has(id)) selected.delete(id);
        else selected.add(id);
        row.classList.toggle("is-selected", selected.has(id));
      });
      $("#cast-picker-prompt-confirm", layer)?.addEventListener("click", async () => {
        card.promptIds = [...selected];
        closeModal();
        markCastDirty();
        const saved = await saveCurrentCharacter(false);
        if (saved) renderCastDetail();
      });
    },
  });
}

export function openImageLightbox(image, options = {}) {
  if (!image?.imageUrl) return;
  const characterName = options.characterName || "";
  const showArchive = options.showArchive !== false && Boolean(image.id);
  const source = SOURCE_LABEL[image.source] || image.source || "IMAGE";
  const dimensions = image.width && image.height ? `${image.width} × ${image.height}` : "";
  const meta = [
    `I.${pad(image.seq, 4)}`,
    source,
    characterName ? `角色：${characterName}` : "",
    dimensions,
    image.model || "",
  ].filter(Boolean).map((part) => `<span>${escapeHtml(part)}</span>`).join("");
  openModal({
    kicker: "FRAME VIEWER / LIGHTBOX",
    title: image.title || "查看大图",
    lede: characterName ? `人物「${characterName}」的参考图。` : "影像档案中的原始画面。",
    body: `<div class="lightbox-meta"><span class="lightbox-tags">${meta}</span><a href="${escapeAttr(image.imageUrl)}" target="_blank" rel="noopener">打开原始文件 ↗</a></div>
      <div class="lightbox-stage"><img src="${escapeAttr(image.imageUrl)}" alt="${escapeAttr(image.title || "影像")}"></div>`,
    wide: true,
    footer: `<span class="foot-note">点击背景或按 Esc 关闭 · 点一下就会让 AI 更懂你</span><div class="modal-foot-actions">
      ${showArchive ? `<button type="button" class="button button-ghost" id="lightbox-vary">照这张再来 ↻</button>` : ""}
      <button type="button" class="button button-ghost" id="lightbox-like">👍 对味</button>
      <button type="button" class="button button-ghost" id="lightbox-dislike">👎 不像</button>
      ${showArchive ? `<button type="button" class="button button-ghost" id="lightbox-open-archive">在影像档案中查看</button>` : ""}
      <button type="button" class="button button-accent" data-modal-close="1">关闭</button>
    </div>
    <div class="lightbox-feedback" id="lightbox-reasons" hidden>
      <span class="mini-label">哪里不对？点一下更准（同一个原因点两次才会写进反向词）</span>
      <div class="facet-values">${["画风漂移","塑料感","过曝","油光","多余人物","文字水印","脸不像","构图不对"].map((reason) => `<button type="button" class="facet-chip" data-dislike-reason="${escapeAttr(reason)}"><span>${escapeHtml(reason)}</span></button>`).join("")}</div>
    </div>`,
    onMount: (layer) => {
      // 口味按「季/书」分档：当前漫剧属于哪一档，反馈就记到哪一档。
      const tasteScope = state.film?.episode?.tasteScope || state.film?.episode?.seasonId || "";
      const feedbackBody = (extra) => ({ imageId: image.id, scope: tasteScope, ...extra });
      $("#lightbox-open-archive", layer)?.addEventListener("click", () => {
        const id = image.id;
        closeModal();
        if (state.view === "archive") selectImage(id, { force: true });
        else setView("archive").then(() => selectImage(id));
      });
      $("#lightbox-like", layer)?.addEventListener("click", async () => {
        try {
          const data = await api("/api/feedback", { method: "POST", body: feedbackBody({ verdict: "like" }) });
          const bias = data?.taste?.styleBias ? ` · 画风偏好已经偏向「${styleLabel(data.taste.styleBias)}」` : "";
          toast(`记下了：这类画面以后多出${bias}`, "success");
        } catch (error) {
          toast(error.message, "error");
        }
      });
      $("#lightbox-dislike", layer)?.addEventListener("click", async () => {
        try {
          await api("/api/feedback", { method: "POST", body: feedbackBody({ verdict: "dislike" }) });
          const box = $("#lightbox-reasons", layer);
          if (box) box.hidden = false;
          toast("记住了，这类以后少出。顺手点一下原因会更准。", "info");
        } catch (error) {
          toast(error.message, "error");
        }
      });
      $("#lightbox-reasons", layer)?.addEventListener("click", async (event) => {
        const chip = event.target.closest("[data-dislike-reason]");
        if (!chip) return;
        const reason = chip.getAttribute("data-dislike-reason") || "";
        try {
          await api("/api/feedback", { method: "POST", body: feedbackBody({ verdict: "dislike", reasons: [reason] }) });
          chip.classList.add("is-active");
          toast(`记下了：${reason}（再点两次同类，它就会自动写进反向词）`, "success");
        } catch (error) {
          toast(error.message, "error");
        }
      });
      $("#lightbox-vary", layer)?.addEventListener("click", async () => {
        const button = $("#lightbox-vary", layer);
        setBusy(button, true, "再来一张…");
        try {
          const data = await api(`/api/images/${encodeURIComponent(image.id)}/vary`, {
            method: "POST",
            body: { count: 1, scope: tasteScope },
          });
          const created = (data.images || [])[0];
          toast(created ? "变体已生成，可在影像档案里看" : "变体生成完成", "success");
          if (created?.id) {
            closeModal();
            if (state.view === "archive") selectImage(created.id, { force: true });
            else setView("archive").then(() => selectImage(created.id));
          }
        } catch (error) {
          toast(error.message, "error", 5000);
        } finally {
          setBusy(button, false);
        }
      });
    },
  });
}

export function openCharacterById(imageId) {
  const image = state.cast.detail?.images?.find((item) => item.id === imageId);
  if (!image) return;
  setView("archive").then(() => selectImage(imageId));
}

export function openPromptFromCharacter(promptId) {
  selectPrompt(promptId);
}

export function defaultMotionPrompt(image) {
  const scene = firstCategory(image, "场景");
  const hints = [];
  if (/雨/.test(scene)) hints.push("雨丝持续落下，积水泛起细微涟漪");
  if (/海/.test(scene)) hints.push("海浪缓慢推近，风带着水汽吹动头发");
  if (/城市/.test(scene)) hints.push("远处灯光轻微闪烁，空气中有细微雾气");
  if (/室内/.test(scene)) hints.push("光线缓慢移动，尘埃在光柱中漂浮");
  if (/自然/.test(scene)) hints.push("草叶随风摆动，云影缓慢掠过地面");
  if (/幻想/.test(scene)) hints.push("环境微粒缓慢漂浮，光晕轻微呼吸");
  const prefix = hints.length ? `${hints.join("；")}。` : "";
  return `以首帧为基准，保持人物相貌、服装与场景一致。${prefix}镜头缓慢推近，人物自然呼吸、轻眨眼，发丝与衣角随风轻动，光影缓慢流动，电影级质感，画面稳定。`;
}

export function openSeedanceModal(image, options = {}) {
  if (!hasMediaKey()) {
    openSettings({ hint: "生成视频需要先配置 Agent Plan Key 或普通方舟 Key。" });
    return;
  }
  const imageData = image || currentReferenceImage();
  if (!imageData) {
    toast("先选一张首帧影像。", "error");
    return;
  }
  const videoModels = [...new Set((state.settings.models?.video || [state.settings.videoModel]).filter(Boolean))];
  const initialPrompt = options.prompt || defaultMotionPrompt(imageData);
  const chips = ["缓慢推近", "环绕半周", "固定机位", "风吹发丝", "雨丝落下", "光影流动", "轻微转头", "景深变化"];
  const linkedFrames = Array.isArray(state.prompts.current?.images) ? state.prompts.current.images : [];
  const lastFrameOptions = ['<option value="">无（只用首帧）</option>']
    .concat(
      linkedFrames
        .filter((item) => item && item.id && item.id !== imageData.id)
        .map((item) => `<option value="${escapeAttr(item.id)}">IMG.${pad(item.seq, 4)} · ${escapeHtml(item.title || "")}</option>`),
    )
    .join("");
  const body = `
    <div class="seedance-layout">
      <div class="seedance-preview">
        <img src="${escapeAttr(imageData.imageUrl)}" alt="${escapeAttr(imageData.title)}">
        <div class="preview-meta">FIRST FRAME · IMG.${pad(imageData.seq, 4)}<br>${escapeHtml(imageData.title)}<br>${escapeHtml(categoryLine(imageData))}</div>
      </div>
      <div class="seedance-form">
        <div class="form-grid">
          <label class="form-field full"><span class="field-label">MOTION PROMPT / 运动提示词</span><textarea id="seedance-prompt" spellcheck="false">${escapeHtml(initialPrompt)}</textarea></label>
          <label class="form-field full"><span class="field-label">LAST FRAME / 尾帧（可选）</span><select id="seedance-last-frame">${lastFrameOptions}</select></label>
          <div class="motion-chips full" id="motion-chips">${chips.map((chip) => `<button type="button" class="motion-chip" data-motion-chip="${escapeAttr(chip)}">＋ ${escapeHtml(chip)}</button>`).join("")}</div>
          <label class="form-field full"><span class="field-label">MODEL / 视频模型</span><select id="seedance-model">${videoModels.map((model) => `<option value="${escapeAttr(model)}">${escapeHtml(model)}</option>`).join("")}</select></label>
          <label class="form-field"><span class="field-label">DURATION</span><select id="seedance-duration"><option value="5"${Number(state.settings.defaultVideoDuration) === 5 ? " selected" : ""}>5 秒</option><option value="10"${Number(state.settings.defaultVideoDuration) === 10 ? " selected" : ""}>10 秒</option></select></label>
          <label class="form-field"><span class="field-label">RESOLUTION</span><select id="seedance-resolution"><option value="480p">480p · 草稿</option><option value="720p" selected>720p</option><option value="1080p">1080p</option></select></label>
          <label class="form-field"><span class="field-label">RATIO</span><select id="seedance-ratio"><option value="adaptive">自适应首帧</option><option value="16:9">16:9</option><option value="9:16">9:16</option><option value="1:1">1:1</option><option value="4:3">4:3</option></select></label>
          <label class="form-field checkbox-field"><input type="checkbox" id="seedance-audio"> <span>生成环境声音 / 对白</span></label>
        </div>
        <div class="task-panel" id="seedance-task" hidden></div>
      </div>
    </div>`;
  openModal({
    kicker: "MOTION PICTURE / SEEDANCE",
    title: "让这一帧动起来",
    lede: "首帧图片与运动提示词会送进 Seedance。本页会持续轮询，完成后自动归档。",
    body,
    wide: true,
    footer: `<span class="foot-note">首次生成通常需要 1–3 分钟 · 关闭弹窗不会取消；请保持本页开启</span><div class="modal-foot-actions"><button type="button" class="button button-ghost" data-modal-close="1">稍后查看</button><button type="button" class="button button-accent" id="seedance-start">开始生成 <span>↗</span></button></div>`,
    onMount: (layer) => {
      $("#seedance-start", layer)?.addEventListener("click", () => startSeedanceTask(imageData));
      $("#motion-chips", layer)?.addEventListener("click", (event) => {
        const chip = event.target.closest("[data-motion-chip]");
        if (!chip) return;
        const textarea = $("#seedance-prompt", layer);
        const addition = chip.dataset.motionChip;
        if (!textarea.value.includes(addition)) {
          textarea.value = `${textarea.value.replace(/[。.\s]*$/, "")}，${addition}。`;
        }
        textarea.focus();
      });
    },
    onClose: () => {
      state.videoModalTaskId = null;
    },
  });
}

export async function startSeedanceTask(image) {
  const prompt = $("#seedance-prompt")?.value.trim();
  if (!prompt) {
    toast("写一点运动提示词，再开始。", "error");
    return;
  }
  const button = $("#seedance-start");
  setBusy(button, true, "正在创建任务…");
  const taskPanel = $("#seedance-task");
  if (taskPanel) {
    taskPanel.hidden = false;
    taskPanel.innerHTML = `<div class="inline-loading">正在把首帧与提示词送进 Seedance…</div>`;
  }
  try {
    const data = await api("/api/generate/video", {
      method: "POST",
      body: {
        imageId: image.id,
        lastFrameImageId: $("#seedance-last-frame")?.value || "",
        prompt,
        model: $("#seedance-model").value,
        resolution: $("#seedance-resolution").value,
        duration: Number($("#seedance-duration").value),
        ratio: $("#seedance-ratio").value,
        generateAudio: $("#seedance-audio").checked,
      },
    });
    state.videoModalTaskId = data.task.id;
    if (taskPanel) taskPanel.hidden = false;
    updateVideoTaskPanel(data.task);
    toast("Seedance 任务已创建，正在后台生成。", "info");
    pollVideoTask(data.task.id);
  } catch (error) {
    if (taskPanel) {
      taskPanel.hidden = false;
      taskPanel.innerHTML = `<div class="task-message is-error">${escapeHtml(error.message)}</div>`;
    }
    toast(error.message, "error", 5000);
  } finally {
    setBusy(button, false);
    button.innerHTML = "再生成一条 <span>↗</span>";
  }
}

export function stopVideoPolling() {
  if (state.videoPoll?.timer) window.clearTimeout(state.videoPoll.timer);
  state.videoPoll = null;
}

export function pollVideoTask(taskId) {
  stopVideoPolling();
  state.videoPoll = { id: taskId, timer: null, attempts: 0, handled: false };
  const tick = async () => {
    if (!state.videoPoll || state.videoPoll.id !== taskId) return;
    state.videoPoll.attempts += 1;
    try {
      const data = await api(`/api/video/tasks/${encodeURIComponent(taskId)}`);
      const task = data.task;
      updateVideoTaskPanel(task);
      const terminal = ["succeeded", "failed", "expired"].includes(task.status);
      if (terminal) {
        stopVideoPolling();
        if (task.status === "succeeded") await handleVideoFinished(task);
        else toast(task.error || "视频任务未完成。", "error", 5000);
        return;
      }
      if (state.videoPoll) {
        const delay = Math.min(12_000, 4_500 + state.videoPoll.attempts * 500);
        state.videoPoll.timer = window.setTimeout(tick, delay);
      }
    } catch (error) {
      if (state.videoPoll) {
        if (state.videoPoll.attempts >= 8) {
          stopVideoPolling();
          toast(`视频状态查询中断：${error.message}`, "error", 6000);
        } else {
          state.videoPoll.timer = window.setTimeout(tick, 6000);
        }
      }
    }
  };
  state.videoPoll.timer = window.setTimeout(tick, 900);
}

export function updateVideoTaskPanel(task) {
  if (state.videoModalTaskId !== task.id) return;
  const panel = $("#seedance-task") || $("#cast-video-task");
  if (!panel) return;
  panel.hidden = false;
  const status = task.status || "queued";
  const terminal = ["succeeded", "failed", "expired"].includes(status);
  const isCharacterVideo = Boolean(task.characterId);
  const statusClass = status === "succeeded" ? " is-done" : ["failed", "expired"].includes(status) ? " is-error" : "";
  const content = task.video
    ? `<div class="task-video"><video controls autoplay muted playsinline src="${escapeAttr(task.video.videoUrl)}"></video></div>`
    : "";
  panel.innerHTML = `
    <div class="task-panel-head">
      <span class="task-status${statusClass}"><span class="task-dot"></span>${escapeHtml(STATUS_LABEL[status] || status)}</span>
      <span class="mini-label">${isCharacterVideo ? "REFERENCE ROLE" : "FIRST FRAME"} · ${escapeHtml(task.id || "")}</span>
    </div>
    <div class="task-prompt">${escapeHtml(task.prompt || "")}</div>
    ${content}
    ${status === "failed" || status === "expired" ? `<div class="task-message is-error">${escapeHtml(task.error || "视频任务未完成。")}</div>` : ""}
    ${!terminal ? `<div class="task-message">任务正在后台运行。可以关闭弹窗，但请保持本页开启；完成后会自动归档。</div><div class="gen-progress"></div>` : ""}
    ${terminal && task.video ? `<div class="task-message">视频已保存到${isCharacterVideo ? "人物卡的场景视频" : "影像档案"}。</div>` : ""}
  `;
  const castStart = $("#cast-video-start");
  if (castStart) {
    castStart.disabled = !terminal;
    castStart.textContent = terminal ? "再生成一条" : "任务运行中…";
  }
  const start = $("#seedance-start");
  if (start) start.disabled = !terminal;
}

export async function handleVideoFinished(task) {
  try {
    if (task.characterId) {
      const data = await api(`/api/characters/${encodeURIComponent(task.characterId)}`);
      if (state.cast.detail?.id === task.characterId) {
        state.cast.detail = data.character;
        syncCastItemFromDetail();
        refreshCastGridPreservingScroll();
        renderCastDetail();
      }
      await refreshStats();
      toast("人物卡场景视频已归档。", "success", 5000);
      return;
    }
    await Promise.all([refreshStats(), state.view === "archive" ? loadImages({ silent: true }) : Promise.resolve()]);
    if (state.prompts.current) {
      const detail = await api(`/api/prompts/${encodeURIComponent(state.prompts.current.id)}`);
      state.prompts.current = detail.prompt;
      renderExposure();
    }
    if (state.view === "archive" && state.archive.detail?.id === task.imageId) {
      await selectImage(task.imageId, { force: true, skipSave: true });
    }
    toast("视频片段已归档到影像档案。", "success", 5000);
  } catch (error) {
    console.warn(error);
  }
}

export async function openStyleBibleModal() {
  let bible;
  let boardIds = [];
  try {
    const data = await api("/api/style-bible");
    bible = data.bible || {};
    boardIds = [...(bible.boardImageIds || [])];
  } catch (error) {
    toast(error.message, "error", 6000);
    return;
  }
  const boardHtml = () => (bible.boardImages || []).length
    ? `<div class="style-board-list">${bible.boardImages.map((image) => `<button type="button" class="style-board-thumb" data-board-remove="${escapeAttr(image.id)}"><img src="${escapeAttr(image.thumbUrl)}" alt="${escapeAttr(image.title || "")}" loading="lazy"><span>×</span></button>`).join("")}</div>`
    : `<p class="field-hint">还没有风格参考图；上传 3–5 张同风格截图，只作为风格板记录，不会自动当身份参考。</p>`;
  const body = `
    <div class="style-bible-modal">
      <div class="style-bible-grid">
        <label class="lab-field"><span>名称 / NAME</span><input id="style-bible-name" maxlength="60" value="${escapeAttr(bible.name || "")}" placeholder="主风格 / 第二季暖调"></label>
        <label class="lab-field"><span>画风预设 / STYLE</span><select id="style-bible-style">${(state.styles || []).map((style) => `<option value="${escapeAttr(style.key)}"${style.key === (bible.styleKey || "semi") ? " selected" : ""}>${escapeHtml(style.label)}</option>`).join("")}</select></label>
        <label class="lab-field full"><span>色板 / PALETTE <small>逗号分隔，#RRGGBB</small></span><input id="style-bible-palette" value="${escapeAttr((bible.palette || []).join("，"))}" placeholder="#F4E9E4，#D8A7B0"></label>
        <label class="lab-field full"><span>风格补充提示词 / PROMPT SUFFIX</span><textarea id="style-bible-prompt" rows="2" placeholder="低饱和、柔和窗光、轻微胶片颗粒">${escapeHtml(bible.promptSuffix || "")}</textarea></label>
        <label class="lab-field full"><span>反向补充 / NEGATIVE TERMS <small>逗号或换行分隔</small></span><textarea id="style-bible-negative" rows="2" placeholder="高饱和，糖果色，冷蓝">${escapeHtml((bible.negativeTerms || []).join("，"))}</textarea></label>
      </div>
      <div class="style-board-section">
        <div class="style-board-head"><span class="field-label">风格参考图 / STYLE BOARD</span><button type="button" class="text-link" id="style-board-upload">上传参考图 ↗</button><input type="file" id="style-board-file" accept="image/png,image/jpeg,image/webp" hidden></div>
        <div id="style-board-list">${boardHtml()}</div>
      </div>
      <div class="style-lut-section">
        <div class="style-lut-head"><span class="field-label">LUT / 统一调色</span><label class="checkbox-field"><input type="checkbox" id="style-lut-enabled" ${bible.lutEnabled !== false ? "checked" : ""}> <span>合成时套用 LUT</span></label></div>
        <div class="style-lut-body"><code id="style-lut-path">${escapeHtml(bible.lutPath || "未上传 .cube")}</code><button type="button" class="button button-ghost" id="style-lut-upload">上传 .cube</button><input type="file" id="style-lut-file" accept=".cube" hidden></div>
        <p class="field-hint">LUT 只在 ffmpeg 合成时套用；不会改写已有图片或视频。建议先上传一个与风格板匹配的 LUT，再合成。</p>
      </div>
      <div class="style-preview"><span class="mini-label">PROMPT PREVIEW</span><p id="style-prompt-preview">${escapeHtml(bible.promptSuffixPreview || "")}</p></div>
    </div>`;
  openModal({
    kicker: "STYLE BIBLE / LOOK DEV",
    title: "项目风格圣经",
    lede: "把风格板、色板、补充提示词、负面库和 LUT 固定下来；角色、镜头和成片都引用同一套，而不是每镜重新描述。",
    body,
    wide: true,
    footer: `<span class="foot-note">风格板只做记录；LUT 在合成时生效，不改写原图</span><div class="modal-foot-actions"><button type="button" class="button button-ghost" data-modal-close="1">关闭</button><button type="button" class="button button-accent" id="style-bible-save">保存风格圣经</button></div>`,
    onMount: (layer) => {
      const renderBoard = () => {
        const box = $("#style-board-list", layer);
        if (box) box.innerHTML = boardHtml();
      };
      const readBoard = async () => {
        const data = await api("/api/style-bible");
        bible = data.bible || {};
        boardIds = [...(bible.boardImageIds || [])];
        renderBoard();
      };
      $("#style-board-upload", layer)?.addEventListener("click", () => $("#style-board-file", layer)?.click());
      $("#style-board-file", layer)?.addEventListener("change", async (event) => {
        const file = event.target.files?.[0];
        if (!file) return;
        try {
          const dataUrl = await readFileAsDataUrl(file);
          const uploaded = await api("/api/images/upload", { method: "POST", body: { dataUrl, filename: file.name, title: `风格板 · ${file.name}` } });
          if (uploaded.image) {
            boardIds.push(uploaded.image.id);
            bible.boardImageIds = [...boardIds];
            await save({ silent: true });
            await readBoard();
          }
        } catch (error) {
          toast(error.message, "error", 6000);
        } finally {
          event.target.value = "";
        }
      });
      $("#style-board-list", layer)?.addEventListener("click", async (event) => {
        const button = event.target.closest("[data-board-remove]");
        if (!button) return;
        boardIds = boardIds.filter((id) => id !== button.dataset.boardRemove);
        bible.boardImageIds = [...boardIds];
        await save({ silent: true });
        await readBoard();
      });
      $("#style-lut-upload", layer)?.addEventListener("click", () => $("#style-lut-file", layer)?.click());
      $("#style-lut-file", layer)?.addEventListener("change", async (event) => {
        const file = event.target.files?.[0];
        if (!file) return;
        try {
          const dataUrl = await readFileAsDataUrl(file);
          const data = await api("/api/style-bible/upload-lut", { method: "POST", body: { filename: file.name, dataUrl } });
          bible = data.bible || bible;
          $("#style-lut-path", layer).textContent = bible.lutPath || "未上传 .cube";
          $("#style-bible-save", layer)?.classList.remove("is-dirty");
          toast("LUT 已上传，合成时会套用。", "success", 5000);
        } catch (error) {
          toast(error.message, "error", 6500);
        } finally {
          event.target.value = "";
        }
      });
      const save = async ({ silent = false } = {}) => {
        const payload = {
          name: $("#style-bible-name", layer)?.value.trim() || "",
          styleKey: $("#style-bible-style", layer)?.value || "semi",
          palette: $("#style-bible-palette", layer)?.value || "",
          promptSuffix: $("#style-bible-prompt", layer)?.value.trim() || "",
          negativeTerms: $("#style-bible-negative", layer)?.value || "",
          boardImageIds: boardIds,
          lutEnabled: Boolean($("#style-lut-enabled", layer)?.checked),
        };
        try {
          const data = await api("/api/style-bible", { method: "PUT", body: payload });
          bible = data.bible || bible;
          $("#style-prompt-preview", layer).textContent = bible.promptSuffixPreview || "";
          if (!silent) toast("风格圣经已保存。", "success", 4500);
        } catch (error) {
          if (!silent) toast(error.message, "error", 6500);
          else throw error;
        }
      };
      $("#style-bible-save", layer)?.addEventListener("click", () => save());
      $("#style-bible-prompt", layer)?.addEventListener("input", () => {
        const base = $("#style-bible-prompt", layer)?.value.trim() || "";
        const preview = $("#style-prompt-preview", layer);
        if (preview) preview.textContent = base;
      });
    },
  });
}

export async function openRegistryModal() {
  const body = `
    <div class="registry-modal">
      <div class="registry-stats" id="registry-stats">正在读取注册表…</div>
      <div class="registry-toolbar">
        <input type="search" id="registry-search" placeholder="搜名称、标签、备注…" autocomplete="off">
        <select id="registry-type"><option value="">全部类型</option><option value="character">人物</option><option value="image">图片</option><option value="video">视频</option><option value="prompt">提示词</option><option value="episode">剧集</option><option value="chapter">章节</option><option value="asset_card">资产卡</option></select>
        <select id="registry-license"><option value="">全部许可</option><option value="own">自有</option><option value="cc0">CC0</option><option value="cc-by">CC-BY</option><option value="authorized">已授权</option><option value="unknown">未知</option></select>
      </div>
      <div class="registry-layout">
        <div class="registry-list" id="registry-list"></div>
        <div class="registry-detail" id="registry-detail"><p class="field-hint">选一条资产查看来源、许可、版本和关系。</p></div>
      </div>
    </div>`;
  openModal({
    kicker: "REGISTRY / P0",
    title: "资产注册表",
    lede: "先登记，再引用。来源、许可、版本、关系和内容哈希都在这里；镜头以后引用资产 ID，而不是重新写一段自由描述。",
    body,
    wide: true,
    footer: `<span class="foot-note">只索引现有文件，不移动、不改写；导入失败不会破坏原 vault</span><div class="modal-foot-actions"><button type="button" class="button button-ghost" data-modal-close="1">关闭</button><button type="button" class="button button-outline" id="registry-import">导入当前 vault</button><button type="button" class="button button-accent" id="registry-export">导出 manifest</button></div>`,
    onMount: (layer) => {
      let selectedId = "";
      let timer = 0;
      const renderStats = (stats) => {
        const box = $("#registry-stats", layer);
        if (!box) return;
        const types = stats.byType || {};
        box.innerHTML = `
          <div><span>ASSETS</span><b>${Number(stats.total || 0).toLocaleString("zh-CN")}</b></div>
          <div><span>FILES</span><b>${Number(stats.files || 0).toLocaleString("zh-CN")}</b></div>
          <div><span>LICENSE UNKNOWN</span><b>${Number(stats.unknownLicense || 0).toLocaleString("zh-CN")}</b></div>
          <div class="registry-type-pills">${Object.entries(types).map(([key, value]) => `<i>${escapeHtml(key)} ${value}</i>`).join("")}</div>`;
      };
      const renderDetail = async (assetId) => {
        selectedId = assetId;
        const box = $("#registry-detail", layer);
        if (!box) return;
        box.innerHTML = `<p class="field-hint">读取中…</p>`;
        try {
          const data = await api(`/api/registry/assets/${encodeURIComponent(assetId)}`);
          const asset = data.asset || {};
          box.innerHTML = `
            <div class="registry-detail-head"><span class="mini-label">${escapeHtml(asset.type || "")}</span><b>${escapeHtml(asset.name || "")}</b><small>${escapeHtml(asset.id || "")}</small></div>
            <dl class="registry-meta">
              <div><dt>许可</dt><dd>${escapeHtml(asset.license || "")}</dd></div>
              <div><dt>来源</dt><dd>${escapeHtml(asset.source || "")}</dd></div>
              <div><dt>版本</dt><dd>v${Number(asset.version || 1)} · ${Number(asset.versionCount || 1)} 个快照</dd></div>
              <div><dt>文件</dt><dd>${(asset.files || []).length} 个</dd></div>
            </dl>
            ${(asset.tags || []).length ? `<div class="registry-tags">${asset.tags.map((tag) => `<span>${escapeHtml(tag)}</span>`).join("")}</div>` : ""}
            <div class="registry-files">${(asset.files || []).map((file) => `<div><span>${escapeHtml(file.role)}</span><code>${escapeHtml(file.path)}</code><small>${escapeHtml((file.sha256 || "").slice(0, 12))}</small></div>`).join("")}</div>
            <div class="registry-relations"><h4>关系</h4>${(asset.relations || []).length || (asset.backlinks || []).length ? `<pre>${escapeHtml(JSON.stringify({ out: asset.relations || [], in: asset.backlinks || [] }, null, 2))}</pre>` : `<p class="field-hint">还没有关系。</p>`}</div>`;
        } catch (error) {
          box.innerHTML = `<p class="form-error">${escapeHtml(error.message)}</p>`;
        }
      };
      const load = async () => {
        const list = $("#registry-list", layer);
        if (!list) return;
        list.innerHTML = `<p class="field-hint">读取中…</p>`;
        try {
          const params = new URLSearchParams({ limit: "120" });
          const q = $("#registry-search", layer)?.value.trim() || "";
          if (q) params.set("q", q);
          const type = $("#registry-type", layer)?.value || "";
          if (type) params.set("type", type);
          const licenseValue = $("#registry-license", layer)?.value || "";
          if (licenseValue) params.set("license", licenseValue);
          const [stats, listed] = await Promise.all([
            api("/api/registry/stats"),
            api(`/api/registry/assets?${params.toString()}`),
          ]);
          renderStats(stats);
          const items = listed.items || [];
          list.innerHTML = items.length ? items.map((item) => `<button type="button" class="registry-row${item.id === selectedId ? " is-selected" : ""}" data-registry-id="${escapeAttr(item.id)}"><span class="registry-row-type">${escapeHtml(item.type)}</span><b>${escapeHtml(item.name)}</b><small>${escapeHtml(item.license)} · ${item.fileCount || 0} 文件</small></button>`).join("") : `<div class="film-empty"><span class="empty-glyph">▤</span><h3>没有匹配的资产</h3><p>先点“导入当前 vault”，或换一个筛选。</p></div>`;
          if (items.length && !selectedId) await renderDetail(items[0].id);
        } catch (error) {
          list.innerHTML = `<p class="form-error">${escapeHtml(error.message)}</p>`;
        }
      };
      $("#registry-list", layer)?.addEventListener("click", (event) => {
        const button = event.target.closest("[data-registry-id]");
        if (!button) return;
        for (const row of $$("[data-registry-id]", layer)) row.classList.toggle("is-selected", row.dataset.registryId === button.dataset.registryId);
        renderDetail(button.dataset.registryId);
      });
      $("#registry-search", layer)?.addEventListener("input", () => {
        clearTimeout(timer);
        timer = setTimeout(load, 250);
      });
      $("#registry-type", layer)?.addEventListener("change", load);
      $("#registry-license", layer)?.addEventListener("change", load);
      $("#registry-import", layer)?.addEventListener("click", async () => {
        const button = $("#registry-import", layer);
        button.disabled = true;
        button.textContent = "导入中…";
        try {
          const data = await api("/api/registry/import", { method: "POST", body: {} });
          toast(`已导入：${data.stats?.total || 0} 条资产。`, "success", 6000);
          selectedId = "";
          await load();
        } catch (error) {
          toast(error.message, "error", 7000);
        } finally {
          button.disabled = false;
          button.textContent = "导入当前 vault";
        }
      });
      $("#registry-export", layer)?.addEventListener("click", async () => {
        try {
          const data = await api("/api/registry/export");
          toast(`manifest 已导出：${data.path || ""}`, "success", 7000);
        } catch (error) {
          toast(error.message, "error", 7000);
        }
      });
      load();
    },
  });
}

export function voiceLocalVerdictLabel(verdict) {
  if (verdict === "ok") return "硬件够";
  if (verdict === "tight") return "勉强";
  return "不适合";
}

export function voiceLocalRunLabel(item) {
  const last = item.lastRun || {};
  if (!last.at) return { tone: "idle", text: "还没试跑过：点「试跑」加载一次，结论会记下来" };
  const when = voiceClock(last.at);
  if (last.ok) {
    return { tone: "ok", text: `上次试跑通过 · ${voiceSeconds(last.seconds)} · ${when}` };
  }
  return {
    tone: "bad",
    text: `上次跑不动${last.errorCode ? `（${last.errorCode}）` : ""} · ${when}${last.hint ? ` — ${last.hint}` : ""}`,
  };
}

export function voiceLocalSummary(data) {
  const parts = [];
  const doubao = (state.voiceEngines || []).find((item) => item.name === "doubao-api");
  parts.push(doubao?.available ? "doubao-api 可用" : "doubao-api 缺 Key");
  for (const item of data.engines || []) {
    const last = item.lastRun || {};
    if (last.ok === false) parts.push(`${item.label} 跑不动${last.errorCode ? `（${last.errorCode}）` : ""}`);
    else if (last.ok) parts.push(`${item.label} 可用`);
    else parts.push(`${item.label} 未验证`);
  }
  const advice = (data.engines || []).some((item) => (item.lastRun || {}).ok === false)
    ? " → 这台机器建议用 doubao-api"
    : "";
  return `这台机器：${parts.join(" · ")}${advice}`;
}

export async function loadVoiceLocalEngines(layer) {
  const box = $("#setting-voice-local", layer);
  if (!box) return;
  try {
    const data = await api("/api/voice/local-engines");
    const rows = (data.engines || []).map((item) => {
      const job = item.job || {};
      const probe = item.probe || {};
      const busy = job.status === "running";
      const probing = probe.status === "running";
      const statusText = item.installed ? "已安装" : item.repoReady ? "有代码、缺模型" : "未安装";
      const lastLog = (job.log || []).slice(-1)[0] || "";
      const run = voiceLocalRunLabel(item);
      return `<div class="voice-local-row" data-engine="${escapeAttr(item.name)}">
        <b>${escapeHtml(item.label)}</b>
        <span>${statusText} · 约 ${item.needGB}GB · 内存 ≥${item.needRamGB}GB</span>
        <span class="voice-local-verdict is-${escapeAttr(item.verdict)}">${voiceLocalVerdictLabel(item.verdict)} · 本机 ${item.ramGB}GB / 提交上限 ${item.commitGB ?? "?"}GB / 剩 ${item.freeDiskGB}GB</span>
        <div class="voice-local-actions">
          <button type="button" class="button button-ghost" data-local-install="${escapeAttr(item.name)}"${busy ? " disabled" : ""}>${busy ? "下载中…" : item.installed ? "重下" : "下载"}</button>
          <button type="button" class="button button-ghost" data-local-probe="${escapeAttr(item.name)}"${probing ? " disabled" : ""}>${probing ? "试跑中…" : "试跑"}</button>
        </div>
        <small class="voice-local-run is-${run.tone}">${escapeHtml(run.text)}</small>
        <small>${busy ? `${escapeHtml(job.stage || "")} · ${escapeHtml(lastLog)}` : job.status === "failed" ? `失败：${escapeHtml(job.error || "")}` : ""}</small>
      </div>`;
    });
    box.innerHTML = `<p class="voice-local-summary">${escapeHtml(voiceLocalSummary(data))}</p>`
      + (rows.join("") || `<p class="field-hint">没有可管理的引擎。</p>`);
    for (const button of $$("[data-local-install]", box)) {
      button.addEventListener("click", () => startLocalEngineInstall(layer, button.dataset.localInstall));
    }
    for (const button of $$("[data-local-probe]", box)) {
      button.addEventListener("click", () => startLocalProbe(layer, button.dataset.localProbe));
    }
    const anyRunning = (data.engines || []).some(
      (item) => (item.job || {}).status === "running" || (item.probe || {}).status === "running",
    );
    if (anyRunning) setTimeout(() => loadVoiceLocalEngines(layer), 3000);
  } catch (error) {
    box.innerHTML = `<p class="field-hint">检测失败：${escapeHtml(error.message)}</p>`;
  }
}

export async function startLocalProbe(layer, name) {
  try {
    await api(`/api/voice/local-engines/${encodeURIComponent(name)}/probe`, {
      method: "POST",
      body: {},
    });
    toast(`开始试跑「${name}」：会真的加载一次模型（最多等 4 分钟）。`, "info", 6000);
  } catch (error) {
    toast(error.message, "error", 6000);
    return;
  }
  for (let attempt = 0; attempt < 85; attempt += 1) {
    await new Promise((resolve) => setTimeout(resolve, 3000));
    if (!document.contains(layer)) return;
    let data;
    try {
      data = await api(`/api/voice/local-engines/${encodeURIComponent(name)}/probe`);
    } catch {
      return;
    }
    const job = data.job || {};
    if (job.status === "running") continue;
    await loadVoiceLocalEngines(layer);
    if (job.status === "done") {
      toast(`「${name}」试跑通过：${job.seconds ?? "?"} 秒。`, "success", 6000);
    } else {
      toast(`「${name}」跑不动：${job.hint || job.error || "未知原因"}`, "error", 11000);
    }
    return;
  }
  await loadVoiceLocalEngines(layer);
}

export async function startLocalEngineInstall(layer, name) {
  try {
    await api(`/api/voice/local-engines/${encodeURIComponent(name)}/install`, {
      method: "POST",
      body: {},
    });
    toast(`已开始下载「${name}」，可以在这一行看进度；完成后点「重新检测」。`, "info", 6000);
  } catch (error) {
    toast(error.message, "error", 6000);
  }
  loadVoiceLocalEngines(layer);
}

export function voiceEngineOptionLabel(item) {
  if (!item.available) return "（未安装）";
  const last = item.lastRun || {};
  if (last.ok === false) return "（上次跑不动）";
  if (last.ok === true) return "（可用）";
  if (item.name === "doubao-api" || item.name === "fake") return "（可用）";
  return "（未试跑）";
}

export function voiceLibraryRowHtml(entry, index) {
  const gender = String(entry?.gender || "");
  const age = String(entry?.ageBand || "");
  return `<div class="voice-lib-row" data-voice-lib-index="${index}">
    <input data-voice-lib="id" value="${escapeAttr(entry?.id || "")}" placeholder="zh_male_…">
    <select data-voice-lib="gender"><option value=""${!gender ? " selected" : ""}>性别?</option><option value="male"${gender === "male" ? " selected" : ""}>男</option><option value="female"${gender === "female" ? " selected" : ""}>女</option><option value="neutral"${gender === "neutral" ? " selected" : ""}>中性</option></select>
    <select data-voice-lib="ageBand"><option value=""${!age ? " selected" : ""}>年龄?</option><option value="child"${age === "child" ? " selected" : ""}>儿童</option><option value="teen"${age === "teen" ? " selected" : ""}>青少年</option><option value="adult"${age === "adult" ? " selected" : ""}>青年</option><option value="middle"${age === "middle" ? " selected" : ""}>中年</option><option value="elder"${age === "elder" ? " selected" : ""}>老年</option></select>
    <input data-voice-lib="label" value="${escapeAttr(entry?.label || "")}" placeholder="男中低·沉稳">
    <button type="button" class="text-link" data-voice-lib-remove="${index}">删除</button>
  </div>`;
}

export function collectVoiceLibraryRows(layer) {
  return $$("[data-voice-lib-index]", layer).map((row) => ({
    id: $('[data-voice-lib="id"]', row)?.value.trim() || "",
    gender: $('[data-voice-lib="gender"]', row)?.value || "",
    ageBand: $('[data-voice-lib="ageBand"]', row)?.value || "",
    label: $('[data-voice-lib="label"]', row)?.value.trim() || "",
  })).filter((entry) => entry.id);
}

export function openSettings(options = {}) {
  const settings = state.settings || {};
  const voiceEngines = (state.voiceEngines && state.voiceEngines.length)
    ? state.voiceEngines
    : [
        { name: "fake", available: true },
        { name: "index-tts", available: false },
        { name: "cosyvoice", available: false },
        { name: "gpt-sovits", available: false },
      ];
  const voiceEngineOptions = voiceEngines
    .map(
      (item) =>
        `<option value="${escapeAttr(item.name)}"${settings.voiceEngine === item.name ? " selected" : ""}>${escapeHtml(item.name)}${voiceEngineOptionLabel(item)}</option>`,
    )
    .join("");
  const keyState = settings.hasApiKey
    ? `已配置 · 来源：${escapeHtml(settings.keySource || "本机设置")}`
    : "未配置 API Key";
  const deepseekKeyState = settings.hasDeepseekKey
    ? `已配置 · 来源：${escapeHtml(settings.deepseekKeySource || "本机设置")}`
    : "未配置 DeepSeek API Key";
  const planKeyState = settings.hasPlanKey
    ? `已配置 · 来源：${escapeHtml(settings.planKeySource || "本机设置")}`
    : "未配置 Agent Plan Key";
  const body = `
    ${options.hint ? `<div class="security-note">${escapeHtml(options.hint)}</div><div style="height:12px"></div>` : ""}
    ${settings.credentialWarning ? `<div class="security-note" style="border-color:rgba(188,83,60,.45);color:#d58a76">${escapeHtml(settings.credentialWarning)}</div><div style="height:12px"></div>` : ""}
    <div class="form-grid">
      <label class="form-field full"><span class="field-label">ARK BASE URL / 普通回退接口</span><input id="setting-base-url" value="${escapeAttr(settings.baseUrl || "")}" spellcheck="false"><span class="field-hint">普通方舟 Key 的 /api/v3 地址；套餐 Key 不填这里。</span></label>
      <label class="form-field full"><span class="field-label">AGENT PLAN BASE URL / 套餐接口</span><input id="setting-plan-base-url" value="${escapeAttr(settings.planBaseUrl || "https://ark.cn-beijing.volces.com/api/plan/v3")}" spellcheck="false"><span class="field-hint">Agent Plan 专属地址，默认 https://ark.cn-beijing.volces.com/api/plan/v3；图像和视频都优先走这里。</span></label>
      <label class="form-field"><span class="field-label">AGENT PLAN SEEDREAM MODEL</span><input id="setting-plan-image-model" value="${escapeAttr(settings.planImageModel || "doubao-seedream-5.5")}" spellcheck="false"><span class="field-hint">套餐模型用不带日期的别名，如 doubao-seedream-5.5；普通模型字段是回退用的带日期 ID。</span></label>
      <label class="form-field"><span class="field-label">AGENT PLAN SEEDANCE MODEL</span><input id="setting-plan-video-model" value="${escapeAttr(settings.planVideoModel || "doubao-seedance-2.5")}" spellcheck="false"><span class="field-hint">套餐视频别名 doubao-seedance-2.5；仅 Large/Max 套餐支持，Small/Medium 会自动回退普通 Key。</span></label>
      <label class="form-field full checkbox-field"><input type="checkbox" id="setting-prefer-plan" ${settings.preferPlan !== false ? "checked" : ""}> <span>Agent Plan Key 优先；额度/鉴权/模型不支持时自动回退普通 ARK Key</span></label>
      <label class="form-field"><span class="field-label">SEEDREAM MODEL</span><input id="setting-image-model" value="${escapeAttr(settings.imageModel || "")}" spellcheck="false" list="image-model-list"><datalist id="image-model-list">${(settings.models?.image || []).map((model) => `<option value="${escapeAttr(model)}">`).join("")}</datalist></label>
      <label class="form-field"><span class="field-label">SEEDANCE MODEL</span><input id="setting-video-model" value="${escapeAttr(settings.videoModel || "")}" spellcheck="false" list="video-model-list"><datalist id="video-model-list">${(settings.models?.video || []).map((model) => `<option value="${escapeAttr(model)}">`).join("")}</datalist></label>
      <label class="form-field"><span class="field-label">TEXT PROVIDER / 章节分析</span><select id="setting-text-provider"><option value="deepseek"${settings.textProvider !== "ark" ? " selected" : ""}>DeepSeek 官方 API</option><option value="ark"${settings.textProvider === "ark" ? " selected" : ""}>火山方舟文本模型</option></select><span class="field-hint">默认 DeepSeek；切换后会使用本页下方对应的 Key。</span></label>
      <label class="form-field"><span class="field-label">TEXT FALLBACK / 主备路由</span><select id="setting-text-fallback-provider">
        <option value=""${!settings.textFallbackProvider ? " selected" : ""}>不启用（失败直接报错）</option>
        <option value="deepseek"${settings.textFallbackProvider === "deepseek" ? " selected" : ""}>DeepSeek 官方 API</option>
        <option value="ark"${settings.textFallbackProvider === "ark" ? " selected" : ""}>火山方舟文本模型</option>
      </select><span class="field-hint">主通道遇到额度耗尽 / 鉴权 / 超时 / 内容审核时自动换备通道；与主通道相同的选项会被忽略。</span></label>
      <label class="form-field"><span class="field-label">IMAGE ROUTER / 出图通道</span><select id="setting-image-provider"><option value="ark"${settings.imageProvider !== "comfy" ? " selected" : ""}>云端 Seedream</option><option value="comfy"${settings.imageProvider === "comfy" ? " selected" : ""}>本机 ComfyUI</option></select></label>
      <label class="form-field"><span class="field-label">IMAGE FALLBACK / 主备路由</span><select id="setting-image-fallback-provider">
        <option value=""${!settings.imageFallbackProvider ? " selected" : ""}>不启用（失败直接报错）</option>
        <option value="ark"${settings.imageFallbackProvider === "ark" ? " selected" : ""}>云端 Seedream</option>
        <option value="comfy"${settings.imageFallbackProvider === "comfy" ? " selected" : ""}>本机 ComfyUI</option>
      </select><span class="field-hint">主通道失败时自动换备通道；跨通道会保留同一份提示词与参考图。</span></label>
      <label class="form-field"><span class="field-label">RETRY ATTEMPTS / 重试次数</span><input id="setting-retry-max-attempts" type="number" min="1" max="6" value="${Number(settings.retryMaxAttempts || 3)}"><span class="field-hint">仅对超时/上游 5xx 做带抖动的指数退避；额度与鉴权错误立即换通道或报错。</span></label>
      <label class="form-field"><span class="field-label">RETRY BASE DELAY / 初始退避秒</span><input id="setting-retry-base-delay" type="number" min="0" max="10" step="0.1" value="${Number(settings.retryBaseDelay ?? 0.8)}"></label>
      <label class="form-field full checkbox-field"><input type="checkbox" id="setting-continuity-auto-chain" ${settings.continuityAutoChain ? "checked" : ""}> <span>同场自动衔接：同一拍拆出多镜时，上一镜末帧自动继承为下一镜首帧；换拍重起新镜（默认关，避免替你决定剪辑点）</span></label>
      <label class="form-field full checkbox-field"><input type="checkbox" id="setting-require-animatic-confirm" ${settings.requireAnimaticConfirm ? "checked" : ""}> <span>付费生成前要求确认预演：生成关键帧 / 视频前，必须先有与当前分镜一致且已人工确认的零成本 Animatic 预演（默认关；单集可在「06 预演」卡覆盖）</span></label>
      <label class="form-field"><span class="field-label">DEEPSEEK MODEL</span><input id="setting-deepseek-model" value="${escapeAttr(settings.deepseekModel || "")}" spellcheck="false" list="deepseek-model-list"><datalist id="deepseek-model-list">${(settings.models?.deepseek || []).map((model) => `<option value="${escapeAttr(model)}">`).join("")}</datalist></label>
      <label class="form-field full"><span class="field-label">DEEPSEEK BASE URL</span><input id="setting-deepseek-base-url" value="${escapeAttr(settings.deepseekBaseUrl || "")}" spellcheck="false"><span class="field-hint">默认 https://api.deepseek.com，服务端会请求 /chat/completions。</span></label>
      <label class="form-field"><span class="field-label">ARK TEXT MODEL / 可选</span><input id="setting-text-model" value="${escapeAttr(settings.textModel || "")}" spellcheck="false" list="text-model-list"><datalist id="text-model-list">${(settings.models?.arkText || []).map((model) => `<option value="${escapeAttr(model)}">`).join("")}</datalist><span class="field-hint">方舟文本模型需要先在控制台开通；DeepSeek 通道不受影响。</span></label>
      <label class="form-field"><span class="field-label">DEFAULT CANVAS</span><select id="setting-default-size"><option value="2048x2048"${settings.defaultImageSize === "2048x2048" ? " selected" : ""}>1:1 · 2048</option><option value="1728x2304"${settings.defaultImageSize === "1728x2304" ? " selected" : ""}>3:4 · 1728×2304</option><option value="2304x1728"${settings.defaultImageSize === "2304x1728" ? " selected" : ""}>4:3 · 2304×1728</option><option value="2560x1440"${settings.defaultImageSize === "2560x1440" ? " selected" : ""}>16:9 · 2560×1440</option><option value="1440x2560"${settings.defaultImageSize === "1440x2560" ? " selected" : ""}>9:16 · 1440×2560</option></select></label>
      <label class="form-field"><span class="field-label">REQUEST TIMEOUT / 秒</span><input id="setting-timeout" type="number" min="30" max="900" value="${Number(settings.requestTimeout || 300)}"></label>
      <label class="form-field"><span class="field-label">网络代理 / NETWORK PROXY</span><input id="setting-network-proxy" value="${escapeAttr(settings.networkProxy || "")}" spellcheck="false" placeholder="留空 = 直连" autocomplete="off"><span class="field-hint">留空时直连，不继承 Windows 系统代理。方舟和 DeepSeek 都是国内接口，开着 Clash 之类的代理但代理没运行时，请求会被本机拒绝（表现为「无法连接火山方舟接口」）。确实要经代理时填 <code>http://127.0.0.1:7890</code>。</span></label>
      <label class="form-field full"><span class="field-label">原文仓库 / CHAPTER SOURCE FOLDER</span><input id="setting-source-dir" value="${escapeAttr(settings.chapterSourceDir || "")}" spellcheck="false" placeholder="留空 = ${escapeAttr(settings.defaultChapterSourceDir || "vault/chapters")}"><span class="field-hint">点击「拖入章节文件解析」时先打开这个文件夹；路径保存在数据目录（vault）里，不随软件安装位置变化。也可以填绝对路径，如 <code>D:\\小说\\原文</code>。</span></label>
      <div class="form-separator"></div>
      <div class="form-field full">
        <span class="field-label">声音模型 / VOICE</span>
        <span class="field-hint">默认走 <b>doubao-api</b>（方舟 Seed-Audio，和出图共用 Key，不用在本机加载模型）。本地三套（IndexTTS / CosyVoice3 / GPT-SoVITS）各自一个 venv，能不能在这台机器跑，下面「本地音频模型」会记结论；装好不等于跑得动，点「试跑」实测一次。fake 只是正弦波占位，用来验证流程，不是配音。</span>
      </div>
      <label class="form-field"><span class="field-label">默认引擎 / ENGINE</span><select id="setting-voice-engine">${voiceEngineOptions}</select></label>
      <div class="form-field full"><span class="field-label">句内语速 / SEGMENT MODE</span><span class="field-hint">整集配音固定走常规模式（1 句 1 次请求），成本和耗时可控。需要逐段控制某一句的轻重缓急时，在「配音」面板那一行点「精修」：它只对这一句分段合成，不会把整集切成分段请求。</span></div>
      <label class="form-field full checkbox-field"><input type="checkbox" id="setting-auto-voice-casting" ${settings.autoVoiceCasting !== false ? "checked" : ""}> <span>缺性别 / 缺声线的角色，自动让文本模型推断（生成计划、定稿前各跑一次；已推断过的角色直接跳过）</span></label>
      <label class="form-field full"><span class="field-label">VOICE ROOT / 语音根目录</span><input id="setting-voice-root" value="${escapeAttr(settings.voiceRoot || "")}" spellcheck="false" placeholder="本机语音引擎目录（可留空）" autocomplete="off"></label>
      <label class="form-field full"><span class="field-label">VOICE MODEL ROOT / 模型目录</span><input id="setting-voice-model-root" value="${escapeAttr(settings.voiceModelRoot || "")}" spellcheck="false" placeholder="留空 = VOICE ROOT\\models" autocomplete="off"></label>
      <label class="form-field full"><span class="field-label">INDEX-TTS PYTHON / 解释器</span><input id="setting-voice-python-index" value="${escapeAttr((settings.voicePythons || {})["index-tts"] || "")}" spellcheck="false" placeholder="…\\envs\\indextts\\Scripts\\python.exe" autocomplete="off"></label>
      <label class="form-field full"><span class="field-label">COSYVOICE PYTHON / 解释器</span><input id="setting-voice-python-cosyvoice" value="${escapeAttr((settings.voicePythons || {}).cosyvoice || "")}" spellcheck="false" placeholder="…\\envs\\cosyvoice\\Scripts\\python.exe" autocomplete="off"></label>
      <label class="form-field full"><span class="field-label">GPT-SOVITS PYTHON / 解释器</span><input id="setting-voice-python-gpt" value="${escapeAttr((settings.voicePythons || {})["gpt-sovits"] || "")}" spellcheck="false" placeholder="…\\envs\\gptsovits\\Scripts\\python.exe" autocomplete="off"></label>
      <div class="form-separator"></div>
      <div class="form-field full">
        <span class="field-label">豆包音频 / DOUBAO AUDIO（API 方式，推荐）</span>
        <span class="field-hint">走方舟 <code>POST /api/v3/contents/generations</code>，和出图共用 ARK Key，不用本机加载模型。音色填 <code>speaker://</code> 后面的 ID，例如 <code>zh_female_vv_uranus_bigtts</code>。</span>
      </div>
      <label class="form-field"><span class="field-label">模型 ID</span><input id="setting-doubao-audio-model" value="${escapeAttr(settings.doubaoAudioModel || "doubao-seed-audio-1-5-261128")}" spellcheck="false" autocomplete="off"></label>
      <label class="form-field"><span class="field-label">BASE URL / 音频接口</span><input id="setting-doubao-base-url" value="${escapeAttr(settings.doubaoBaseUrl || "")}" spellcheck="false" placeholder="留空 = 与图像/视频相同的方舟地址" autocomplete="off"></label>
      <label class="form-field full"><span class="field-label">API KEY / 音频专用</span><input id="setting-doubao-key" type="password" placeholder="${settings.hasDoubaoAudioKey ? "已配置；留空保持不变" : "留空 = 复用方舟普通 Key"}" autocomplete="off"><span class="field-hint">方舟 Seed-Audio 与出图共用 ARK Key；只有想单独计费/换账号时才填这里。</span></label>
      <label class="form-field checkbox-field"><input type="checkbox" id="setting-clear-doubao-key"> <span>清除音频专用 Key（回到复用 ARK Key）</span></label>
      <label class="form-field"><span class="field-label">默认音色 ID（兜底）</span><input id="setting-doubao-voice" value="${escapeAttr(settings.doubaoVoice || "")}" spellcheck="false" autocomplete="off" placeholder="留空 = 只用音色库"><span class="field-hint">只在音色库里找不到匹配时才用；性别和角色不符时不会采用。</span></label>
      <div class="form-field full">
        <span class="field-label">音色库 / VOICE LIBRARY</span>
        <span class="field-hint">按「性别 + 年龄」给角色挑音色：声音卡里留空时自动从这里选，性别不符会在定稿时被拦下。ID 填 <code>speaker://</code> 后面那串，例如 <code>zh_female_vv_uranus_bigtts</code>；男声请填 <code>zh_male_*</code>。</span>
        <div class="voice-lib" id="setting-voice-library">${(settings.voiceLibrary || []).map((entry, index) => voiceLibraryRowHtml(entry, index)).join("") || `<p class="field-hint">还没有音色条目。至少加一条男声、一条女声，声音卡才能按类型自动挑。</p>`}</div>
        <button type="button" class="button button-ghost" id="voice-lib-add">＋ 加一条音色</button>
      </div>
      <div class="form-separator"></div>
      <div class="form-field full">
        <span class="field-label">本地音频模型 / LOCAL TTS（可选下载）</span>
        <span class="field-hint">按内存、<b>提交上限（物理内存 + 页面文件）</b>和磁盘判断能不能跑；「试跑」会真的加载一次模型并记下成功/失败与错误码（1455 = 页面文件太小，0xC0000005 = 原生崩溃）。下载会从 GitHub 拉代码、从 ModelScope 拉权重到 VOICE ROOT，工坊打包时不用带模型。</span>
        <div class="voice-local-list" id="setting-voice-local"><p class="field-hint">正在检测…</p></div>
        <button type="button" class="button button-ghost" id="voice-local-refresh">重新检测</button>
      </div>
      <div class="form-field full">
        <span class="field-hint">引擎状态：${voiceEngines.map((item) => `${escapeHtml(item.name)} ${escapeHtml(voiceEngineOptionLabel(item).replace(/[（）]/g, ""))}`).join(" · ")}</span>
      </div>
      <div class="form-separator"></div>
      <div class="form-field full">
        <span class="field-label">DEEPSEEK API KEY / 章节分析</span>
        <div class="key-status${settings.hasDeepseekKey ? " is-ok" : ""}"><span class="key-light"></span><span>${deepseekKeyState}</span></div>
        <input id="setting-deepseek-key" type="password" placeholder="${settings.hasDeepseekKey ? "已配置；留空保持不变" : "粘贴 DeepSeek 官方 API Key…"}" autocomplete="off" spellcheck="false">
        <span class="field-hint">只写入本机 <code>vault/.secrets.json</code>，不会出现在页面、日志或 API 响应里。Key 可在 <a href="https://platform.deepseek.com/api_keys" target="_blank" rel="noopener">platform.deepseek.com</a> 申请。</span>
        <label class="checkbox-field" style="margin-top:4px"><input type="checkbox" id="setting-clear-deepseek-key"> <span>清除已保存的 DeepSeek Key</span></label>
      </div>
      <div class="form-separator"></div>
      <div class="form-field full">
        <span class="field-label">AGENT PLAN API KEY / 图像与视频（优先）</span>
        <div class="key-status${settings.hasPlanKey ? " is-ok" : ""}"><span class="key-light"></span><span>${planKeyState}</span></div>
        <input id="setting-agent-plan-key" type="password" placeholder="${settings.hasPlanKey ? "已配置；留空保持不变" : "粘贴 Agent Plan 专属 API Key…"}" autocomplete="off" spellcheck="false">
        <span class="field-hint">套餐 Key 只走 /api/plan/v3；额度用完或鉴权失败时自动回退下面的普通方舟 Key。Key 只写入本机 <code>vault/.secrets.json</code>。</span>
        <label class="checkbox-field" style="margin-top:4px"><input type="checkbox" id="setting-clear-agent-plan-key"> <span>清除已保存的 Agent Plan Key</span></label>
      </div>
      <div class="form-separator"></div>
      <div class="form-field full">
        <span class="field-label">普通 ARK API KEY / 图像与视频回退</span>
        <div class="key-status${settings.hasApiKey ? " is-ok" : ""}"><span class="key-light"></span><span>${keyState}</span></div>
        <input id="setting-api-key" type="password" placeholder="${settings.hasApiKey ? "已配置；留空保持不变" : "粘贴火山方舟普通 API Key…"}" autocomplete="off" spellcheck="false">
        <span class="field-hint">套餐额度用尽后使用这把 Key；不要填 DeepSeek 的 <code>sk-...</code> Key。</span>
        <label class="checkbox-field" style="margin-top:4px"><input type="checkbox" id="setting-clear-key"> <span>清除已保存的普通方舟 Key</span></label>
      </div>
      <div class="security-note">如果你刚刚把 DeepSeek Key 填进了方舟 Key 字段，方舟会返回“API key format is incorrect”。把方舟控制台里的原始 API Key 重新填到 ARK API KEY 即可；DeepSeek Key 保持不动。</div>
      <div class="security-note">接口密钥由本地服务端代为请求。请只在本机使用；不要把 API Key 分享给他人。</div>
    </div>`;
  openModal({
    kicker: "PROVIDER / SETTINGS",
    title: "接口与本地存储",
    lede: "Seedream / Seedance 优先使用 Agent Plan 套餐 Key，额度用尽后自动回退普通方舟 Key；章节分析仍走 DeepSeek。",
    body,
    wide: true,
    footer: `<span class="foot-note">更改立即生效 · 无需重启</span><div class="modal-foot-actions"><button type="button" class="button button-ghost" data-modal-close="1">取消</button><button type="button" class="button button-accent" id="save-settings">保存设置</button></div>`,
    onMount: (layer) => {
      loadVoiceLocalEngines(layer);
      const libraryBox = $("#setting-voice-library", layer);
      const rerenderLibrary = (entries) => {
        if (!libraryBox) return;
        libraryBox.innerHTML = entries.length
          ? entries.map((entry, index) => voiceLibraryRowHtml(entry, index)).join("")
          : `<p class="field-hint">还没有音色条目。至少加一条男声、一条女声，声音卡才能按类型自动挑。</p>`;
      };
      $("#voice-lib-add", layer)?.addEventListener("click", () => {
        const entries = collectVoiceLibraryRows(layer);
        entries.push({ id: "", gender: "", ageBand: "", label: "" });
        rerenderLibrary(entries);
        libraryBox?.querySelector(".voice-lib-row:last-child input")?.focus();
      });
      libraryBox?.addEventListener("click", (event) => {
        const remove = event.target.closest("[data-voice-lib-remove]");
        if (!remove) return;
        const entries = collectVoiceLibraryRows(layer);
        entries.splice(Number(remove.dataset.voiceLibRemove || 0), 1);
        rerenderLibrary(entries);
      });
      $("#voice-local-refresh", layer)?.addEventListener("click", () => loadVoiceLocalEngines(layer));
      $("#save-settings", layer)?.addEventListener("click", async (event) => {
        const button = event.currentTarget;
        setBusy(button, true, "正在保存…");
        try {
          const body = {
            baseUrl: $("#setting-base-url", layer).value.trim(),
            planBaseUrl: $("#setting-plan-base-url", layer).value.trim(),
            preferPlan: $("#setting-prefer-plan", layer).checked,
            planImageModel: $("#setting-plan-image-model", layer).value.trim(),
            planVideoModel: $("#setting-plan-video-model", layer).value.trim(),
            imageModel: $("#setting-image-model", layer).value.trim(),
            videoModel: $("#setting-video-model", layer).value.trim(),
            textProvider: $("#setting-text-provider", layer).value,
            textFallbackProvider: $("#setting-text-fallback-provider", layer)?.value || "",
            imageProvider: $("#setting-image-provider", layer)?.value || "ark",
            imageFallbackProvider: $("#setting-image-fallback-provider", layer)?.value || "",
            retryMaxAttempts: Number($("#setting-retry-max-attempts", layer)?.value) || 3,
            retryBaseDelay: Number($("#setting-retry-base-delay", layer)?.value ?? 0.8),
            continuityAutoChain: Boolean($("#setting-continuity-auto-chain", layer)?.checked),
            requireAnimaticConfirm: Boolean($("#setting-require-animatic-confirm", layer)?.checked),
            textModel: $("#setting-text-model", layer).value.trim(),
            deepseekBaseUrl: $("#setting-deepseek-base-url", layer).value.trim(),
            deepseekModel: $("#setting-deepseek-model", layer).value.trim(),
            defaultImageSize: $("#setting-default-size", layer).value,
            requestTimeout: Number($("#setting-timeout", layer).value) || 300,
            networkProxy: $("#setting-network-proxy", layer).value.trim(),
            chapterSourceDir: $("#setting-source-dir", layer).value.trim(),
            voiceEngine: $("#setting-voice-engine", layer).value,
            autoVoiceCasting: $("#setting-auto-voice-casting", layer)?.checked !== false,
            voiceLibrary: collectVoiceLibraryRows(layer),
            doubaoAudioModel: $("#setting-doubao-audio-model", layer).value.trim(),
            doubaoVoice: $("#setting-doubao-voice", layer).value.trim(),
            doubaoBaseUrl: $("#setting-doubao-base-url", layer).value.trim(),
            doubaoAudioApiKey: $("#setting-doubao-key", layer).value.trim(),
            clearDoubaoAudioKey: $("#setting-clear-doubao-key", layer).checked,
            voiceRoot: $("#setting-voice-root", layer).value.trim(),
            voiceModelRoot: $("#setting-voice-model-root", layer).value.trim(),
            voicePythons: {
              "index-tts": $("#setting-voice-python-index", layer).value.trim(),
              cosyvoice: $("#setting-voice-python-cosyvoice", layer).value.trim(),
              "gpt-sovits": $("#setting-voice-python-gpt", layer).value.trim(),
            },
          };
          const planKey = $("#setting-agent-plan-key", layer).value.trim();
          if (planKey) body.agentPlanApiKey = planKey;
          if ($("#setting-clear-agent-plan-key", layer).checked) body.clearAgentPlanApiKey = true;
          const apiKey = $("#setting-api-key", layer).value.trim();
          if (apiKey) body.apiKey = apiKey;
          if ($("#setting-clear-key", layer).checked) body.clearApiKey = true;
          const deepseekKey = $("#setting-deepseek-key", layer).value.trim();
          if (deepseekKey) body.deepseekApiKey = deepseekKey;
          if ($("#setting-clear-deepseek-key", layer).checked) body.clearDeepseekApiKey = true;
          const data = await api("/api/settings", { method: "PUT", body });
          state.settings = data.settings;
          applySettingsToUI();
          closeModal();
          toast("设置已保存。", "success");
        } catch (error) {
          toast(error.message, "error", 5000);
          setBusy(button, false);
        }
      });
    },
  });
}

export async function refreshTaxonomy(force = false) {
  try {
    const data = await api("/api/taxonomy");
    state.taxonomy = data.dimensions || [];
  } catch (error) {
    if (force) toast(error.message, "error");
  }
}

export function renderTaxonomy() {
  const grid = $("#taxonomy-grid");
  if (!grid) return;
  const stats = state.stats || {};
  $("#taxonomy-prompt-count").textContent = stats.prompts ?? "—";
  $("#taxonomy-image-count").textContent = stats.images ?? "—";
  $("#taxonomy-dimension-count").textContent = state.taxonomy.length || "—";
  $("#taxonomy-value-count").textContent = state.taxonomy.reduce((sum, dimension) => sum + (dimension.values?.length || 0), 0);
  const vaultPath = state.settings?.vaultPath || "—";
  $("#vault-path").textContent = vaultPath;
  $("#storage-prompts").textContent = stats.prompts ?? "—";
  $("#storage-characters").textContent = stats.characters ?? "—";
  $("#storage-images").textContent = stats.images ?? "—";
  $("#storage-videos").textContent = stats.videos ?? "—";
  const key = $("#storage-key");
  if (key) key.textContent = state.settings?.hasApiKey ? "已配置" : "未配置";
  if (!state.taxonomy.length) {
    grid.innerHTML = `<div class="empty-results" style="grid-column:1/-1"><span class="empty-glyph">⌗</span><h3>分类词典还是空白</h3><p>创建第一个维度，例如“人群”或“画风”。</p></div>`;
    return;
  }
  grid.innerHTML = state.taxonomy.map((dimension, index) => {
    const values = dimension.values || [];
    const promptTotal = values.reduce((sum, value) => sum + (value.promptCount || 0), 0);
    return `<section class="tax-card">
      <div class="tax-card-head">
        <div>
          <div class="tax-card-index">DIM.${pad(index + 1)} / ${escapeHtml(dimension.id || "")}</div>
          <h3>${escapeHtml(dimension.name)}</h3>
        </div>
        <span class="tax-count">${values.length} VALUES<br>${promptTotal} PROMPT REFS</span>
      </div>
      <p class="tax-hint">${escapeHtml(dimension.hint || "尚未填写这个维度的说明。")}</p>
      <div class="tax-values">
        ${values.map((value) => `<span class="tax-value" title="${escapeAttr((value.aliases || []).join(" / ") || "无别名")}">${escapeHtml(value.name)}<span class="tax-usage">${value.promptCount || 0}</span></span>`).join("") || `<span class="tax-hint">还没有分类值，添加一个开始。</span>`}
      </div>
      <form class="tax-add-value" data-tax-add="${escapeAttr(dimension.id || dimension.name)}">
        <input name="value" placeholder="＋ 添加分类值" maxlength="40" aria-label="给 ${escapeAttr(dimension.name)} 添加分类值">
        <button type="submit" title="添加">＋</button>
      </form>
    </section>`;
  }).join("");
}

export async function addTaxonomyValue(dimension, value) {
  if (!value.trim()) return;
  try {
    await api("/api/taxonomy/values", { method: "POST", body: { dimension, name: value.trim() } });
    await Promise.all([refreshTaxonomy(true), refreshStats()]);
    renderTaxonomy();
    toast(`已加入分类值「${value.trim()}」。`, "success");
  } catch (error) {
    toast(error.message, "error");
  }
}

export function openAddDimensionModal() {
  const body = `<div class="form-grid">
    <label class="form-field full"><span class="field-label">DIMENSION NAME / 维度名称</span><input id="new-dimension-name" placeholder="例如：年代、材质、用途" maxlength="40"><span class="field-hint">维度名会直接出现在检索台的筛选中，也写进每条提示词文件的「分类-名称」一行。</span></label>
    <label class="form-field full"><span class="field-label">HINT / 说明（可选）</span><input id="new-dimension-hint" placeholder="这个维度描述什么？" maxlength="160"></label>
  </div>`;
  openModal({
    kicker: "TAXONOMY / NEW AXIS",
    title: "新增一个分类维度",
    lede: "分类是坐标系，不是限制。一个提示词可以同时属于很多维度。",
    body,
    footer: `<span class="foot-note">创建后可继续添加分类值</span><div class="modal-foot-actions"><button type="button" class="button button-ghost" data-modal-close="1">取消</button><button type="button" class="button button-accent" id="save-dimension">创建维度</button></div>`,
    onMount: (layer) => {
      $("#save-dimension", layer)?.addEventListener("click", async (event) => {
        const button = event.currentTarget;
        const name = $("#new-dimension-name", layer).value.trim();
        const hint = $("#new-dimension-hint", layer).value.trim();
        if (!name) {
          toast("先给维度起个名字。", "error");
          return;
        }
        setBusy(button, true, "正在创建…");
        try {
          await api("/api/taxonomy/dimensions", { method: "POST", body: { name, hint } });
          closeModal();
          await Promise.all([refreshTaxonomy(true), refreshStats()]);
          renderTaxonomy();
          toast(`维度「${name}」已创建。`, "success");
        } catch (error) {
          toast(error.message, "error");
          setBusy(button, false);
        }
      });
      $("#new-dimension-name", layer)?.focus();
    },
  });
}

export async function rebuildIndex() {
  try {
    const button = $("#btn-reindex");
    setBusy(button, true, "重建中…");
    await api("/api/reindex", { method: "POST" });
    await refreshBootstrap();
    await Promise.all([refreshTaxonomy(true), refreshStats()]);
    renderTaxonomy();
    toast("检索索引已重建。", "success");
  } catch (error) {
    toast(error.message, "error");
  } finally {
    setBusy($("#btn-reindex"), false);
  }
}

export const packState = {
  loaded: false,
  list: [],
  current: "",
  items: [],
  total: 0,
  offset: 0,
  q: "",
  group: "",
  loading: false,
  seq: 0,
  selectedId: "",
  promptCache: new Map(),
};

export function activePackMeta() {
  return packState.list.find((pack) => pack.id === packState.current) || null;
}

export function formatPackSize(bytes) {
  if (!bytes) return "—";
  return bytes >= 1e9 ? `${(bytes / 1e9).toFixed(2)} GB` : `${(bytes / 1e6).toFixed(0)} MB`;
}

export function packEmptyMarkup(title, copy) {
  return `<div class="char-empty" style="grid-column:1/-1"><span class="empty-glyph">◫</span><h3>${escapeHtml(title)}</h3><p>${escapeHtml(copy)}</p></div>`;
}

export async function loadPacks({ force = false } = {}) {
  if (packState.loaded && !force) return;
  const grid = $("#pack-grid");
  try {
    const data = await api("/api/packs");
    packState.list = data.packs || [];
    packState.loaded = true;
    if (!packState.list.length) {
      if (grid) grid.innerHTML = packEmptyMarkup("还没有素材包", "把打包好的 zip 放进 vault\\packs\\，再点右上角「重新扫描」。");
      const version = $("#pack-version");
      if (version) version.textContent = "PACK —";
      return;
    }
    if (!packState.list.some((pack) => pack.id === packState.current)) {
      packState.current = packState.list[0].id;
      packState.group = "";
    }
    renderPackChips();
    await loadPackItems({ reset: true });
  } catch (error) {
    packState.loaded = false;
    if (grid) grid.innerHTML = packEmptyMarkup("素材包读取失败", error.message);
  }
}

export function renderPackChips() {
  const packBox = $("#pack-packs");
  const groupBox = $("#pack-groups");
  const meta = activePackMeta();
  if (packBox) {
    const many = packState.list.length > 1;
    packBox.hidden = !many;
    packBox.innerHTML = many
      ? packState.list
          .map(
            (pack) =>
              `<button type="button" class="cast-person-chip${pack.id === packState.current ? " is-active" : ""}" data-pack-key="${escapeAttr(pack.id)}">${escapeHtml(pack.title)}<span class="cast-person-count">${pack.count}</span></button>`
          )
          .join("")
      : "";
  }
  if (groupBox) {
    const groups = (meta?.groups || []).filter((group) => group.key && group.count);
    const many = groups.length > 1;
    groupBox.hidden = !many;
    groupBox.innerHTML = many
      ? `<button type="button" class="cast-person-chip${packState.group ? "" : " is-active"}" data-pack-group="">全部</button>` +
        groups
          .map(
            (group) =>
              `<button type="button" class="cast-person-chip${packState.group === group.key ? " is-active" : ""}" data-pack-group="${escapeAttr(group.key)}">${escapeHtml(group.label)}<span class="cast-person-count">${group.count}</span></button>`
          )
          .join("")
      : "";
  }
  const version = $("#pack-version");
  if (version) version.textContent = meta ? `PACK · ${meta.count} 张 · ${formatPackSize(meta.size)}` : "PACK —";
}

export async function loadPackItems({ reset = false } = {}) {
  if (!packState.current || packState.loading) return;
  const requestId = ++packState.seq;
  packState.loading = true;
  const grid = $("#pack-grid");
  if (reset) {
    packState.items = [];
    packState.offset = 0;
    packState.selectedId = "";
    if (grid) grid.innerHTML = `<div class="loading-panel"><span class="spinner"></span><p>正在从包里取缩略图…</p></div>`;
  }
  const params = new URLSearchParams({ offset: String(packState.offset), limit: "60" });
  if (packState.q.trim()) params.set("q", packState.q.trim());
  if (packState.group) params.set("group", packState.group);
  try {
    const data = await api(`/api/packs/${encodeURIComponent(packState.current)}/items?${params.toString()}`);
    if (requestId !== packState.seq) return;
    const incoming = data.items || [];
    packState.total = data.total || 0;
    const append = !reset && packState.items.length > 0;
    packState.items = append ? packState.items.concat(incoming) : incoming;
    packState.offset = packState.items.length;
    renderPackGrid({ append });
  } catch (error) {
    toast(error.message, "error");
  } finally {
    if (requestId === packState.seq) packState.loading = false;
  }
}

export function packCard(item, index) {
  const active = packState.selectedId === item.id;
  const number = String(item.index || 0).padStart(3, "0");
  return `<button type="button" class="pack-card${active ? " is-active" : ""}" data-pack-item="${escapeAttr(item.id)}" style="--i:${Math.min(index, 12)}" aria-pressed="${active}">
      <span class="pack-thumb">
        <img src="${escapeAttr(item.thumbUrl)}" alt="${escapeAttr(item.name || number)}" loading="lazy" decoding="async">
        <span class="pack-no">#${number}</span>
        ${item.hasPrompt ? '<span class="pack-has-dot"></span>' : ""}
      </span>
      <span class="pack-info">
        <span class="pack-name">${escapeHtml(item.name || `第 ${number} 号`)}</span>
        <span class="pack-ex">${escapeHtml(item.excerpt || item.groupLabel || "—")}</span>
        <span class="pack-foot"><span>${(activePackMeta()?.groups || []).length > 1 ? escapeHtml(item.groupLabel || "") : ""}</span><span>${item.hasPrompt ? "含提示词 · " : ""}${item.width}×${item.height}</span></span>
      </span>
    </button>`;
}

export function renderPackGrid({ append = false } = {}) {
  const grid = $("#pack-grid");
  const more = $("#pack-more");
  const count = $("#pack-count");
  if (!grid) return;
  if (count) count.textContent = String(packState.total);
  if (!packState.items.length) {
    grid.innerHTML = packEmptyMarkup("没有匹配的素材", "换个编号、分类或提示词关键词试试。");
    if (more) more.hidden = true;
    return;
  }
  const cards = packState.items.map((item, index) => packCard(item, index)).join("");
  if (append) grid.insertAdjacentHTML("beforeend", cards);
  else grid.innerHTML = cards;
  if (more) more.hidden = packState.items.length >= packState.total;
}

export async function fetchPackPrompt(item) {
  if (!item?.promptUrl) return null;
  if (packState.promptCache.has(item.id)) return packState.promptCache.get(item.id);
  try {
    const response = await fetch(item.promptUrl, { cache: "force-cache" });
    if (!response.ok) return null;
    const data = await response.json();
    packState.promptCache.set(item.id, data);
    return data;
  } catch {
    return null;
  }
}

export async function openPackItem(itemId) {
  const item = packState.items.find((entry) => entry.id === itemId);
  if (!item) return;
  packState.selectedId = itemId;
  for (const card of $$("#pack-grid .pack-card")) {
    const active = card.dataset.packItem === itemId;
    card.classList.toggle("is-active", active);
    card.setAttribute("aria-pressed", String(active));
  }
  const box = $("#pack-detail");
  if (!box) return;
  const number = String(item.index || 0).padStart(3, "0");
  box.innerHTML = `<div class="pack-inspector">
      <div class="char-toolbar">
        <span class="eyebrow">SHEET · ${escapeHtml(item.cat || "素材")}</span>
        <span class="pack-inspector-id">#${number}</span>
      </div>
      <a class="pack-sheet-link" href="${escapeAttr(item.fullUrl)}" target="_blank" rel="noopener">
        <img class="pack-sheet" src="${escapeAttr(item.fullUrl)}" alt="${escapeAttr(item.name || number)}">
      </a>
      <div class="pack-prompt">
        <div class="pack-prompt-head"><h4>正向提示词</h4><button type="button" class="button button-ghost" data-pack-copy="pos">复制</button></div>
        <textarea class="pack-text" data-pack-field="pos" readonly>正在从包里读取…</textarea>
        <div class="pack-prompt-head"><h4>负面提示词</h4><button type="button" class="button button-ghost" data-pack-copy="neg">复制</button></div>
        <textarea class="pack-text" data-pack-field="neg" readonly></textarea>
      </div>
    </div>`;
  const positive = box.querySelector('[data-pack-field="pos"]');
  const negative = box.querySelector('[data-pack-field="neg"]');
  const data = await fetchPackPrompt(item);
  if (packState.selectedId !== itemId) return;
  if (positive) positive.value = data?.pos || "（这个角色没有配到提示词）";
  if (negative) negative.value = data?.neg || "（无）";
}

export function bindPackEvents() {
  const search = $("#pack-search");
  if (search) {
    const run = debounce(() => {
      packState.q = search.value;
      loadPackItems({ reset: true });
    }, 260);
    search.addEventListener("input", () => {
      if (!search.value.trim()) {
        packState.q = "";
        loadPackItems({ reset: true });
        return;
      }
      run();
    });
  }
  $("#packs-refresh")?.addEventListener("click", async () => {
    packState.loaded = false;
    await loadPacks({ force: true });
    toast("素材包已重新扫描。", "success");
  });
  $("#pack-more")?.addEventListener("click", () => loadPackItems({}));
  $("#pack-grid")?.addEventListener("click", (event) => {
    const card = event.target.closest("[data-pack-item]");
    if (card) openPackItem(card.dataset.packItem);
  });
  $("#pack-packs")?.addEventListener("click", (event) => {
    const chip = event.target.closest("[data-pack-key]");
    if (!chip) return;
    packState.current = chip.dataset.packKey;
    packState.group = "";
    renderPackChips();
    loadPackItems({ reset: true });
  });
  $("#pack-groups")?.addEventListener("click", (event) => {
    const chip = event.target.closest("[data-pack-group]");
    if (!chip) return;
    packState.group = chip.dataset.packGroup || "";
    renderPackChips();
    loadPackItems({ reset: true });
  });
  $("#pack-detail")?.addEventListener("click", async (event) => {
    const button = event.target.closest("[data-pack-copy]");
    if (!button) return;
    const field = button.dataset.packCopy;
    const area = document.querySelector(`[data-pack-field="${field}"]`);
    if (!area || !area.value || area.value.startsWith("（")) return;
    try {
      await copyText(area.value);
      toast("已复制。", "success");
    } catch {
      area.select();
      toast("复制失败，已帮你选中，按 Ctrl+C。", "error");
    }
  });
}
