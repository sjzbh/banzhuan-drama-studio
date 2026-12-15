/* ==========================================================================
   Short-video pipeline — standalone workbench page.
   ========================================================================== */

const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));

const STATUS_LABELS = {
  draft: "待写脚本",
  scripted: "脚本已生成",
  frames: "画面制作中",
  videos: "视频制作中",
  composed: "已合成",
  ready: "发布包就绪",
  published: "已发布",
};

const SHOT_LABELS = {
  pending: "未生成",
  image: "已有首帧",
  queued: "排队中",
  running: "生成中",
  succeeded: "已完成",
  failed: "失败",
};

const state = {
  meta: null,
  projects: [],
  project: null,
  tab: "script",
  publishStatus: null,
  package: null,
  costs: null,
  music: [],
  preflight: null,
  preflightLoading: "",
  busy: false,
  dirty: false,
  editVersion: 0,
  saving: false,
  savePromise: null,
  saveTimer: null,
  pollTimer: null,
  loginTimer: null,
  castCharacter: null,
  booted: false,
};

const PENDING_STATUS = new Set(["queued", "running"]);
const STAGE_BY_TAB = { script: "script", shots: "generation", final: "delivery", publish: "delivery" };

/* --------------------------------------------------------------------------
   small helpers
   -------------------------------------------------------------------------- */
function escapeHtml(value) {
  return String(value == null ? "" : value)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function escapeAttr(value) {
  return escapeHtml(value);
}

function text(value) {
  return String(value == null ? "" : value);
}

function fmtTime(value) {
  if (!value) return "—";
  const raw = String(value);
  return raw.length >= 16 ? `${raw.slice(5, 10)} ${raw.slice(11, 16)}` : raw;
}

function shotStatusLabel(status) {
  return SHOT_LABELS[status] || status || "未生成";
}

function projectStatusLabel(status) {
  return STATUS_LABELS[status] || status || "草稿";
}

function statusClass(status) {
  if (status === "succeeded") return "is-succeeded";
  if (status === "failed") return "is-failed";
  if (PENDING_STATUS.has(status)) return "is-running";
  return "";
}

function toast(message, kind = "info") {
  const stack = $("#toast-stack");
  if (!stack) return;
  const item = document.createElement("div");
  item.className = `toast${kind === "error" ? " is-error" : kind === "success" ? " is-success" : ""}`;
  item.textContent = String(message || "");
  stack.appendChild(item);
  setTimeout(() => {
    item.classList.add("is-leaving");
    setTimeout(() => item.remove(), 240);
  }, kind === "error" ? 6200 : 4200);
}

async function api(path, options = {}) {
  const config = { ...options };
  if (config.body && typeof config.body !== "string") {
    config.body = JSON.stringify(config.body);
    config.headers = { "Content-Type": "application/json", ...(config.headers || {}) };
  }
  const response = await fetch(path, config);
  let payload = {};
  try {
    payload = await response.json();
  } catch (error) {
    payload = {};
  }
  if (!response.ok) {
    throw new Error(payload.error || `请求失败（HTTP ${response.status}）`);
  }
  return payload;
}

async function copyText(value, label = "文案") {
  const content = String(value || "");
  if (!content) {
    toast(`没有可复制的${label}`, "error");
    return false;
  }
  try {
    await navigator.clipboard.writeText(content);
    toast(`已复制${label}`, "success");
    return true;
  } catch (error) {
    try {
      const area = document.createElement("textarea");
      area.value = content;
      area.style.position = "fixed";
      area.style.opacity = "0";
      document.body.appendChild(area);
      area.select();
      document.execCommand("copy");
      area.remove();
      toast(`已复制${label}`, "success");
      return true;
    } catch (fallbackError) {
      toast(`复制失败：${fallbackError.message}`, "error");
      return false;
    }
  }
}

function projectById(id) {
  return state.projects.find((item) => String(item.id) === String(id)) || null;
}

/* --------------------------------------------------------------------------
   boot + meta
   -------------------------------------------------------------------------- */
async function boot() {
  bindEvents();
  try {
    const [meta, list, music] = await Promise.all([
      api("/api/shorts/meta"),
      api("/api/shorts"),
      api("/api/shorts/music").catch(() => ({ items: [] })),
    ]);
    state.meta = meta;
    state.projects = Array.isArray(list.items) ? list.items : [];
    state.music = Array.isArray(music.items) ? music.items : [];
    fillNewForm();
    renderProjectList();
    renderChannelChip();
    state.booted = true;
    // 发布状态要访问 B 站 nav；不要让它拖住整页首屏。
    refreshPublishStatus()
      .then(() => {
        renderChannelChip();
        const active = document.activeElement;
        const editing = active && active.closest && active.closest("#shorts-panel");
        if (state.tab === "publish" && !editing) renderWork();
      })
      .catch(() => renderChannelChip());
    const firstId = new URLSearchParams(location.search).get("id");
    const target = firstId ? projectById(firstId) : state.projects[0];
    if (target) {
      await openProject(target.id, { skipSave: true });
    } else {
      showEmpty();
    }
  } catch (error) {
    toast(`初始化失败：${error.message}`, "error");
  }
}

function fillNewForm() {
  const meta = state.meta;
  if (!meta) return;
  const kind = $("#new-kind");
  const ratio = $("#new-ratio");
  const style = $("#new-style");
  if (kind && !kind.options.length) {
    kind.innerHTML = meta.kinds
      .map((item) => `<option value="${escapeAttr(item.key)}"${item.key === meta.defaults.kind ? " selected" : ""}>${escapeHtml(item.label)}</option>`)
      .join("");
  }
  if (ratio && !ratio.options.length) {
    ratio.innerHTML = meta.ratios
      .map((item) => `<option value="${escapeAttr(item.key)}"${item.key === meta.defaults.ratio ? " selected" : ""}>${escapeHtml(item.label)}</option>`)
      .join("");
  }
  if (style && !style.options.length) {
    style.innerHTML = meta.styles
      .map((item) => `<option value="${escapeAttr(item.key)}"${item.key === meta.defaults.styleKey ? " selected" : ""}>${escapeHtml(item.label)}</option>`)
      .join("");
  }
  const duration = $("#new-duration");
  if (duration) duration.value = String(meta.defaults.targetDuration || 30);
}

function renderChannelChip() {
  const chip = $("#channel-chip");
  if (!chip) return;
  const status = state.publishStatus || {};
  const bili = status.bilibili || {};
  const douyin = status.douyin || {};
  const parts = [];
  if (bili.loggedIn) {
    parts.push(`B站 ${bili.name || "已登录"}`);
    chip.classList.add("is-ok");
    chip.classList.remove("is-warn");
  } else {
    parts.push("B站 未登录");
    chip.classList.remove("is-ok");
    chip.classList.add("is-warn");
  }
  parts.push(douyin.configured ? "抖音 API 已配置" : "抖音 发布包");
  chip.textContent = parts.join(" · ");
}

/* --------------------------------------------------------------------------
   project list
   -------------------------------------------------------------------------- */
function renderProjectList() {
  const box = $("#project-list");
  const count = $("#project-count");
  if (!box) return;
  if (count) count.textContent = String(state.projects.length);
  if (!state.projects.length) {
    box.innerHTML = '<p class="shorts-list-empty">还没有短片项目。</p>';
    return;
  }
  box.innerHTML = state.projects
    .map((project) => {
      const active = state.project && state.project.id === project.id;
      const shots = project.stats ? project.stats.shots : (project.shots || []).length;
      return `<div class="shorts-project${active ? " is-active" : ""}" data-action="open-project" data-id="${escapeAttr(project.id)}" role="button" tabindex="0">
        <div class="shorts-project-title">
          <strong>${escapeHtml(project.title || "未命名短片")}</strong>
          <span>${escapeHtml(project.id)}</span>
        </div>
        <div class="shorts-project-meta">
          <em>${escapeHtml(projectStatusLabel(project.status))}</em>
          <span>${shots} 镜</span>
          <span>约 ${project.targetDuration || 0}s</span>
          <span>${fmtTime(project.updated)}</span>
        </div>
        <button class="shorts-project-del" type="button" data-action="delete-project" data-id="${escapeAttr(project.id)}" title="删除项目" aria-label="删除项目">×</button>
      </div>`;
    })
    .join("");
}

/* --------------------------------------------------------------------------
   open / empty
   -------------------------------------------------------------------------- */
function showEmpty() {
  clearTimeout(state.pollTimer);
  state.pollTimer = null;
  state.project = null;
  state.costs = null;
  invalidatePreflight();
  if (location.search.includes("id=")) {
    history.replaceState(null, "", location.pathname);
  }
  const empty = $("#empty-state");
  const body = $("#work-body");
  if (empty) empty.hidden = false;
  if (body) {
    body.hidden = true;
    body.innerHTML = "";
  }
}

async function openProject(id, options = {}) {
  if (!options.skipSave) await flushSave();
  clearTimeout(state.pollTimer);
  state.pollTimer = null;
  try {
    const data = await api(`/api/shorts/${encodeURIComponent(id)}`);
    state.project = data.project;
    state.package = null;
    state.costs = null;
    invalidatePreflight();
    state.dirty = false;
    state.tab = pickTab(state.project);
    const empty = $("#empty-state");
    const body = $("#work-body");
    if (empty) empty.hidden = true;
    if (body) body.hidden = false;
    renderWork();
    renderProjectList();
    refreshCosts(true);
    const url = new URL(location.href);
    url.searchParams.set("id", state.project.id);
    history.replaceState(null, "", `${url.pathname}${url.search}`);
    if (state.project.shots.some((shot) => PENDING_STATUS.has(shot.status))) schedulePoll(1400);
  } catch (error) {
    toast(`打开项目失败：${error.message}`, "error");
  }
}

function pickTab(project) {
  if (!project) return "script";
  if (project.finalUrl && project.finalFile) return "final";
  if ((project.shots || []).length) return "shots";
  return "script";
}

/* --------------------------------------------------------------------------
   render: shell
   -------------------------------------------------------------------------- */
function renderWork() {
  const body = $("#work-body");
  if (!body || !state.project) return;
  const project = state.project;
  const shots = project.shots || [];
  const planned = project.stats ? project.stats.plannedSeconds : 0;
  const doneVideos = shots.filter((shot) => shot.status === "succeeded").length;
  const pending = shots.some((shot) => PENDING_STATUS.has(shot.status));
  const statusLabel = projectStatusLabel(project.status);
  const statusTone = pending ? "is-live" : project.finalUrl ? "is-ok" : "";
  const budget = project.budget || {};
  const targetSeconds = Number(budget.targetSeconds || project.targetDuration || 0);
  const speechSeconds = Number(budget.speechSeconds || 0);
  const costCount = state.costs ? Number(state.costs.events || 0) : 0;
  const steps = [
    ["script", "01", "选题与脚本"],
    ["shots", "02", `分镜与生成${shots.length ? ` · ${shots.length}` : ""}`],
    ["final", "03", "合成成片"],
    ["publish", "04", "发布"],
  ];
  body.innerHTML = `
    <header class="shorts-work-head">
      <div class="shorts-work-title">
        <p class="eyebrow">${escapeHtml(project.kindLabel || "")} <span class="eyebrow-slash">/</span> ${escapeHtml(project.ratioLabel || "")} <span class="eyebrow-slash">/</span> 目标 ${project.targetDuration || 0}s</p>
        <input class="shorts-title-input" id="project-title" data-project-field="title" maxlength="80" value="${escapeAttr(project.title || "")}" placeholder="给这条短片一个名字">
        <div class="shorts-work-meta">
          <span>${escapeHtml(project.styleLabel || "")}</span>
          <span>${escapeHtml((project.platformLabels || []).join(" · "))}</span>
          <span>${shots.length} 镜 / 计划 ${planned}s${targetSeconds ? ` / 目标 ${targetSeconds}s` : ""}</span>
          <span>旁白 ${speechSeconds.toFixed(1)}s${budget.overBudget ? ' <b class="is-warn">超预算</b>' : ""}</span>
          <span>已出视频 <b>${doneVideos}/${shots.length || 0}</b></span>
          <span>调用 <b>${costCount}</b> 次</span>
          <span>更新 ${fmtTime(project.updated)}</span>
        </div>
      </div>
      <div class="shorts-work-actions">
        <span class="shorts-status-pill ${statusTone}">${escapeHtml(statusLabel)}</span>
        <button class="button button-ghost" type="button" data-action="refresh-status">刷新发布状态 ↻</button>
        <button class="button button-ghost" type="button" data-action="delete-project" data-id="${escapeAttr(project.id)}">删除项目</button>
      </div>
    </header>
    <nav class="shorts-step-nav">
      ${steps.map(([key, index, label]) => `<button class="shorts-step${state.tab === key ? " is-active" : ""}" type="button" data-action="tab" data-tab="${key}"><i>${index}</i>${escapeHtml(label)}${key === "shots" && shots.length && doneVideos === shots.length ? " <em>✓</em>" : ""}${key === "final" && project.finalUrl ? " <em>✓</em>" : ""}</button>`).join("")}
    </nav>
    <section class="shorts-panel" id="shorts-panel">
      ${renderTabContent()}
    </section>
  `;
  schedulePreflight();
}

function renderTabContent() {
  if (state.tab === "shots") return renderShotsPanel();
  if (state.tab === "final") return renderFinalPanel();
  if (state.tab === "publish") return renderPublishPanel();
  return renderScriptPanel();
}

/* --------------------------------------------------------------------------
   preflight / cost
   -------------------------------------------------------------------------- */
function stageForTab(tab) {
  return STAGE_BY_TAB[tab] || "script";
}

function currentPreflight(stage) {
  const report = state.preflight;
  if (!report || !state.project) return null;
  if (String(report.projectId || "") !== String(state.project.id)) return null;
  if (String(report.stage || "") !== String(stage)) return null;
  return report;
}

function preflightCounts(report) {
  if (!report) return { errors: 0, warnings: 0, infos: 0 };
  const counts = report.counts || {};
  return {
    errors: Number(counts.errors || 0),
    warnings: Number(counts.warnings || 0),
    infos: Number(counts.infos || 0),
  };
}

function preflightPill(report) {
  if (!report) return '<span class="shorts-check-pill">待体检</span>';
  const counts = preflightCounts(report);
  if (counts.errors) return `<span class="shorts-check-pill is-error">${counts.errors} 个阻断</span>`;
  if (counts.warnings) return `<span class="shorts-check-pill is-warn">${counts.warnings} 个提醒</span>`;
  return '<span class="shorts-check-pill is-ok">体检通过</span>';
}

function schedulePreflight() {
  if (!state.project || state.busy) return;
  const stage = stageForTab(state.tab);
  if (!stage) return;
  const key = `${state.project.id}:${stage}`;
  if (state.preflightLoading === key || currentPreflight(stage)) return;
  setTimeout(() => loadPreflight(stage, true), 60);
}

async function loadPreflight(stage, silent = true) {
  if (!state.project) return null;
  const projectId = state.project.id;
  const key = `${projectId}:${stage}`;
  if (state.preflightLoading === key) return null;
  if (currentPreflight(stage)) return state.preflight;
  state.preflightLoading = key;
  try {
    const data = await api(`/api/shorts/${encodeURIComponent(projectId)}/check`, {
      method: "POST",
      body: { stage },
    });
    if (!state.project || state.project.id !== projectId) return null;
    state.preflight = { ...data, projectId };
    if (stageForTab(state.tab) === stage) renderWork();
    return state.preflight;
  } catch (error) {
    if (!silent) toast(`体检失败：${error.message}`, "error");
    return null;
  } finally {
    state.preflightLoading = "";
  }
}

function invalidatePreflight() {
  state.preflight = null;
  state.preflightLoading = "";
}

async function refreshCosts(render = false) {
  if (!state.project) return null;
  const projectId = state.project.id;
  try {
    const data = await api(`/api/shorts/${encodeURIComponent(projectId)}/costs`);
    if (!state.project || state.project.id !== projectId) return null;
    state.costs = data;
    if (render && (state.tab === "final" || state.tab === "script")) renderWork();
    return data;
  } catch (error) {
    return null;
  }
}

function checkIssues(report, shotId = "") {
  const issues = (report && report.issues) || [];
  if (!shotId) return issues;
  return issues.filter((item) => String(item.shotId || "") === String(shotId));
}

function renderIssueList(issues, emptyText = "没有发现问题。") {
  if (!issues.length) return `<p class="shorts-check-empty">${escapeHtml(emptyText)}</p>`;
  return `<ul class="shorts-checklist">${issues
    .map((item) => {
      const level = ["error", "warning", "info"].includes(item.level) ? item.level : "info";
      const label = level === "error" ? "阻断" : level === "warning" ? "提醒" : "说明";
      return `<li class="is-${level}"><span>${label}</span><p>${escapeHtml(item.message || "")}</p>${item.shotId ? `<em>${escapeHtml(String(item.shotId).toUpperCase())}</em>` : ""}</li>`;
    })
    .join("")}</ul>`;
}

function renderCheckBanner(stage) {
  const report = currentPreflight(stage);
  const counts = preflightCounts(report);
  if (!report) {
    return `<div class="shorts-check-banner"><span>${preflightPill(null)}</span><p>正在按${stage === "delivery" ? "交付" : "脚本"}标准体检…</p><button class="button button-ghost" type="button" data-action="open-check">查看</button></div>`;
  }
  return `<div class="shorts-check-banner${counts.errors ? " is-error" : counts.warnings ? " is-warn" : " is-ok"}">
    <span>${preflightPill(report)}</span>
    <p>${counts.errors ? "有阻断项，生成/发布前先处理。" : counts.warnings ? "可以通过，但有值得看一眼的提醒。" : "这一阶段的检查都过了。"}</p>
    <button class="button button-ghost" type="button" data-action="open-check">看体检单</button>
  </div>`;
}

/* --------------------------------------------------------------------------
   render: script
   -------------------------------------------------------------------------- */
function renderScriptPanel() {
  const project = state.project;
  const shots = project.shots || [];
  const meta = state.meta || {};
  const kinds = meta.kinds || [];
  const ratios = meta.ratios || [];
  const styles = meta.styles || [];
  const hasAssets = shots.some((shot) => shot.imageId || shot.videoId);
  const rhythm = shots.length
    ? shots
        .map((shot) => {
          const duration = Number(shot.duration || 5);
          const speech = Number(shot.speechSeconds || 0);
          const floor = Number(shot.floorSeconds || 0);
          const fits = shot.durationFits !== false;
          const note = fits
            ? speech
              ? `旁白 ${speech.toFixed(1)}s`
              : "无旁白"
            : `需要 ${floor}s`;
          return `<div class="shorts-rhythm-row">
            <b>${escapeHtml(shot.id.toUpperCase())}</b>
            <span class="${fits ? "" : "is-warn"}">${duration}s · ${note}</span>
            <p>${escapeHtml(shot.onScreenText || shot.narration || shot.imagePrompt || "—")}</p>
          </div>`;
        })
        .join("")
    : '<p class="shorts-hint">生成脚本后，这里会出现镜头节奏。</p>';
  return `<div class="shorts-script-grid">
    <div class="shorts-card">
      <div class="shorts-card-head">
        <div>
          <h3>选题与设定</h3>
          <p>脚本只调用文本模型；改完记得再点一次「生成脚本」。</p>
        </div>
        <span class="shorts-status-pill">${shots.length} 镜</span>
      </div>
      <div class="shorts-script-fields">
        <label class="shorts-field">
          <span>TOPIC / 选题 · 梗概</span>
          <textarea rows="4" maxlength="500" data-project-field="topic" placeholder="这条短片讲什么？">${escapeHtml(project.topic || "")}</textarea>
        </label>
        <div class="shorts-two-col">
          <label class="shorts-field">
            <span>KIND / 类型</span>
            <select data-project-field="kind">${kinds.map((item) => `<option value="${escapeAttr(item.key)}"${project.kind === item.key ? " selected" : ""}>${escapeHtml(item.label)}</option>`).join("")}</select>
          </label>
          <label class="shorts-field">
            <span>RATIO / 画幅</span>
            <select data-project-field="ratio">${ratios.map((item) => `<option value="${escapeAttr(item.key)}"${project.ratio === item.key ? " selected" : ""}>${escapeHtml(item.label)}</option>`).join("")}</select>
          </label>
        </div>
        <div class="shorts-two-col">
          <label class="shorts-field">
            <span>TARGET / 目标时长（秒）</span>
            <select data-project-field="targetDuration">
              ${[15, 30, 45, 60, 90].map((value) => `<option value="${value}"${Number(project.targetDuration) === value ? " selected" : ""}>${value} 秒</option>`).join("")}
            </select>
          </label>
          <label class="shorts-field">
            <span>STYLE / 画面风格</span>
            <select data-project-field="styleKey">${styles.map((item) => `<option value="${escapeAttr(item.key)}"${project.styleKey === item.key ? " selected" : ""}>${escapeHtml(item.label)}</option>`).join("")}</select>
          </label>
        </div>
        <div class="shorts-field">
          <span>PLATFORMS / 发布平台</span>
          <div class="shorts-check-row">
            ${(meta.platforms || []).map((item) => `<label class="shorts-check"><input type="checkbox" data-platform="${escapeAttr(item.key)}"${(project.platforms || []).includes(item.key) ? " checked" : ""}> <span>${escapeHtml(item.label)}</span></label>`).join("")}
          </div>
        </div>
        <label class="shorts-checkline"><input type="checkbox" data-project-field="generateAudio"${project.generateAudio !== false ? " checked" : ""}> 新镜头请求 Seedance 生成环境声 / 对白（已有镜头不回溯）</label>
        <label class="shorts-field">
          <span>HOOK / 第一镜钩子</span>
          <input maxlength="120" data-project-field="hook" value="${escapeAttr(project.hook || "")}" placeholder="前 3 秒要让人停下来">
        </label>
        <label class="shorts-field">
          <span>CAPTION / 发布文案</span>
          <textarea rows="3" maxlength="1000" data-project-field="caption" placeholder="发布时用的文案，口语一点。">${escapeHtml(project.caption || "")}</textarea>
        </label>
        <label class="shorts-field">
          <span>HASHTAGS / 标签 <b>逗号分隔</b></span>
          <input data-project-field="hashtags" value="${escapeAttr((project.hashtags || []).join("，"))}" placeholder="AI短片，社恐，反转">
        </label>
      </div>
      <div class="shorts-actions">
        <button class="button button-accent" type="button" data-action="generate-script">${shots.length ? "重新生成脚本 ↻" : "生成脚本 →"}</button>
        <button class="button button-ghost" type="button" data-action="save-project">保存</button>
        <span class="spacer"></span>
        <span class="shorts-hint">${hasAssets ? "已有画面/视频；重写脚本前会确认。" : "还没有生成任何付费素材。"}</span>
      </div>
      ${shots.length ? '<p class="shorts-hint" style="margin-top:9px">改类型、画幅或画风只影响之后生成的内容；已经出好的图不会自动重做。</p>' : ""}
    </div>
    <div class="shorts-card">
      <div class="shorts-card-head">
        <div>
          <h3>镜头节奏</h3>
          <p>${project.hook ? escapeHtml(project.hook) : "先写一个能停住手指的钩子。"}</p>
        </div>
      </div>
      <div class="shorts-rhythm">${rhythm}</div>
      <div class="shorts-stat-grid">
        <div class="shorts-stat"><span>SHOTS</span><b>${shots.length}</b></div>
        <div class="shorts-stat"><span>PLANNED</span><b>${project.stats ? project.stats.plannedSeconds : 0}s</b></div>
        <div class="shorts-stat"><span>SPEECH</span><b>${Number(project.budget?.speechSeconds || 0).toFixed(1)}s</b></div>
        <div class="shorts-stat"><span>FRAMES</span><b>${project.stats ? project.stats.images : 0}</b></div>
        <div class="shorts-stat"><span>VIDEOS</span><b>${project.stats ? project.stats.videos : 0}</b></div>
      </div>
      ${project.budget?.overBudget ? `<p class="shorts-check-inline is-error">按台词/运镜的下限算，全片至少需要 ${project.budget.floorSeconds}s，超过目标 ${project.budget.targetSeconds}s；删句或减镜头。</p>` : ""}
      ${project.budget?.underBudget ? `<p class="shorts-check-inline">计划 ${project.budget.plannedSeconds}s，比目标 ${project.budget.targetSeconds}s 少；加镜头比把每镜拖长更好。</p>` : ""}
      <div class="shorts-check-banner-wrap">${renderCheckBanner("script")}</div>
      </div>
      ${shots.length ? '<div class="shorts-actions"><button class="button button-outline" type="button" data-action="tab" data-tab="shots">去做分镜 →</button></div>' : ""}
    </div>
  </div>
  ${renderCastPanel()}`;
}

function renderCastPanel() {
  const project = state.project;
  const cast = project.cast || [];
  const members = cast.length
    ? cast
        .map((member) => {
          const images = member.candidateImages || [];
          const candidates = images.length
            ? images
                .map(
                  (image) => `<button class="shorts-cast-candidate${member.selectedImageId === image.id ? " is-selected" : ""}" type="button" data-action="select-cast" data-cast="${escapeAttr(member.id)}" data-image="${escapeAttr(image.id)}" title="选这张">
                    <img src="${escapeAttr(image.thumbUrl)}" alt="${escapeAttr(member.name)} 候选" loading="lazy">
                  </button>`,
                )
                .join("")
            : '<p class="shorts-hint">还没有候选图，点「抽 4 张」。</p>';
          const refs = member.referenceImages || [];
          const referenceRow = `<div class="shorts-cast-refs">
            ${refs.map((image) => `<span class="shorts-cast-ref" title="${escapeAttr(image.title || "")}"><img src="${escapeAttr(image.thumbUrl)}" alt="" loading="lazy"></span>`).join("")}
            <button class="button button-ghost" type="button" data-action="pick-cast-ref" data-cast="${escapeAttr(member.id)}">从资产库选参考 ↗</button>
          </div>`;
          return `<div class="shorts-cast-member">
            <div class="shorts-cast-head">
              <div>
                <b>${escapeHtml(member.name || member.id)}</b>
                <span>${escapeHtml(member.role || "角色")}</span>
                ${member.characterId ? '<span class="shorts-cast-source">人物卡</span>' : ""}
              </div>
              <div class="shorts-cast-actions">
                <button class="button button-ghost" type="button" data-action="gacha-cast" data-cast="${escapeAttr(member.id)}">${refs.length ? "带参考抽 4 张" : "抽 4 张"}</button>
                <button class="button button-ghost" type="button" data-action="delete-cast" data-cast="${escapeAttr(member.id)}">删除</button>
              </div>
            </div>
            <p class="shorts-hint">${escapeHtml(member.description || "写一句外形描述，抽卡会更准。")}</p>
            ${referenceRow}
            <div class="shorts-cast-candidates">${candidates}</div>
          </div>`;
        })
        .join("")
    : '<p class="shorts-hint">还没有角色。先加 2–4 个角色，每个抽 4 张，选 1 张做本集参考。</p>';
  return `<section class="shorts-card shorts-cast-card">
    <div class="shorts-card-head">
      <div>
        <h3>人物抽卡 / CAST</h3>
        <p>只做本集软参考：每个角色抽 4 张选 1 张，不锁身份，不建三视图。</p>
      </div>
      <button class="button button-outline" type="button" data-action="toggle-cast-form">＋ 加角色</button>
    </div>
    <div class="shorts-cast-add" id="cast-add-form" hidden>
      <div class="shorts-two-col">
        <label class="shorts-field"><span>NAME / 角色名</span><input id="cast-name" maxlength="40" placeholder="例：阿强"></label>
        <label class="shorts-field"><span>ROLE / 定位</span><input id="cast-role" maxlength="20" placeholder="主角 / 同事 / 老板"></label>
      </div>
      <label class="shorts-field"><span>DESCRIPTION / 外形与气质</span><textarea id="cast-desc" rows="2" maxlength="300" placeholder="二十多岁，格子衫，永远一脸倒霉，眼睛很大"></textarea></label>
      <div class="shorts-actions">
        <button class="button button-accent" type="button" data-action="add-cast">加入角色表</button>
        <button class="button button-ghost" type="button" data-action="pick-character">从人物卡选 ↗</button>
        <button class="button button-ghost" type="button" data-action="toggle-cast-form">取消</button>
      </div>
    </div>
    <div class="shorts-cast-list">${members}</div>
  </section>`;
}

/* --------------------------------------------------------------------------
   render: shots
   -------------------------------------------------------------------------- */
function renderShotsPanel() {
  const project = state.project;
  const shots = project.shots || [];
  if (!shots.length) {
    return `<div class="shorts-card">
      <div class="shorts-card-head"><div><h3>还没有分镜</h3><p>先回到「选题与脚本」，让文本模型拆出镜头。</p></div></div>
      <button class="button button-accent" type="button" data-action="tab" data-tab="script">← 去生成脚本</button>
    </div>`;
  }
  const wide = project.ratio === "16:9";
  const cast = project.cast || [];
  const report = currentPreflight("generation");
  const cards = shots
    .map((shot) => {
      const castChecks = cast.length
        ? `<div class="shorts-check-row">${cast.map((member) => `<label class="shorts-check"><input type="checkbox" data-shot="${escapeAttr(shot.id)}" data-shot-cast="${escapeAttr(member.id)}"${(shot.castIds || []).includes(member.id) ? " checked" : ""}> <span>${escapeHtml(member.name || member.id)}</span></label>`).join("")}</div>`
        : '<p class="shorts-hint">先在「选题与脚本」页加角色，再给这一镜选人。</p>';
      const media = shot.videoUrl
        ? `<video src="${escapeAttr(shot.videoUrl)}"${shot.thumbUrl ? ` poster="${escapeAttr(shot.thumbUrl)}"` : ""} controls preload="metadata" playsinline></video>`
        : shot.thumbUrl
          ? `<img src="${escapeAttr(shot.thumbUrl)}" alt="${escapeAttr(shot.id)} 首帧" loading="lazy">`
          : `<div class="shorts-placeholder"><b>${escapeHtml(shot.id.toUpperCase())}</b><span>NO FRAME</span></div>`;
      const badge = `<span class="shorts-shot-badge ${statusClass(shot.status)}">${escapeHtml(shotStatusLabel(shot.status))}</span>`;
      const reviewStatus = String(shot.reviewStatus || "");
      const reviewLabels = { pending: "待审图", pass: "审查通过", warn: "审查提醒", fail: "审查不通过", approved: "已人工通过" };
      const reviewLabel = reviewLabels[reviewStatus] || (shot.imageId ? "未审图" : "");
      const reviewBadge = shot.imageId
        ? `<span class="shorts-review-badge is-${escapeAttr(reviewStatus || "none")}">${escapeHtml(reviewLabel)}</span>`
        : "";
      const canVideo = Boolean(shot.imageId) && (!reviewStatus || reviewStatus === "approved");
      const reviewIssues = Array.isArray(shot.reviewIssues) ? shot.reviewIssues : [];
      const reviewIssueList = reviewIssues.length
        ? `<div class="shorts-review-issues">${reviewIssues
            .slice(0, 4)
            .map((item) => `<p class="is-${escapeAttr(item.level || "warning")}">${escapeHtml(item.message || "")}</p>`)
            .join("")}</div>`
        : "";
      const reviewSummary = shot.reviewSummary
        ? `<p class="shorts-hint">审图：${escapeHtml(shot.reviewSummary)}</p>`
        : "";
      const videoActionLabel = shot.videoId ? "重生成视频 ↻" : "生成视频 →";
      const shotIssues = checkIssues(report, shot.id);
      const hasError = shotIssues.some((item) => item.level === "error");
      const issueBadge = shotIssues.length
        ? `<span class="shorts-shot-issue ${hasError ? "is-error" : "is-warn"}" title="${escapeAttr(shotIssues.map((item) => item.message).join("\n"))}">! ${shotIssues.length}</span>`
        : "";
      const candidates = shot.imageCandidates || [];
      const candidateRow = candidates.length > 1
        ? `<div class="shorts-frame-candidates">${candidates
            .map(
              (entry) => `<button class="shorts-frame-candidate${entry.selected ? " is-selected" : ""}" type="button" data-action="select-shot-image" data-shot="${escapeAttr(shot.id)}" data-image="${escapeAttr(entry.imageId)}" title="${escapeAttr(entry.scoreNote || "")}">
                <img src="${escapeAttr(entry.thumbUrl)}" alt="${escapeAttr(shot.id)} 候选" loading="lazy">
                <span>${Number(entry.score || 0).toFixed(2)}</span>
              </button>`,
            )
            .join("")}</div>`
        : "";
      const takes = (shot.takes || []).filter((take) => take && take.id);
      const takeRow = takes.length
        ? `<div class="shorts-takes"><span class="shorts-takes-label">TAKE</span>${takes
            .map(
              (take) => `<span class="shorts-take${take.trashed ? " is-trashed" : ""}">
                <b>${escapeHtml(take.id)}</b>
                ${take.videoUrl ? `<a href="${escapeAttr(take.videoUrl)}" target="_blank" rel="noopener">看</a>` : ""}
                ${take.trashed
                  ? `<button type="button" data-action="take-restore" data-shot="${escapeAttr(shot.id)}" data-take="${escapeAttr(take.id)}">还原</button>`
                  : `<button type="button" data-action="take-primary" data-shot="${escapeAttr(shot.id)}" data-take="${escapeAttr(take.id)}">设为主片</button><button type="button" data-action="take-trash" data-shot="${escapeAttr(shot.id)}" data-take="${escapeAttr(take.id)}">回收</button>`}
              </span>`,
            )
            .join("")}</div>`
        : "";
      return `<article class="shorts-shot${wide ? " is-wide" : ""}${PENDING_STATUS.has(shot.status) ? " is-running" : ""}" data-shot-card="${escapeAttr(shot.id)}">
        <div class="shorts-shot-media">${media}${badge}</div>
        <div class="shorts-shot-main">
          <div class="shorts-shot-head">
            <b>${escapeHtml(shot.id.toUpperCase())}</b>
            <span class="shorts-shot-index">SHOT ${String(shot.order || 0).padStart(2, "0")}</span>
            <select class="shorts-duration" data-shot="${escapeAttr(shot.id)}" data-shot-field="duration" aria-label="${escapeAttr(shot.id)} 时长">
              ${[4, 5, 6, 7, 8, 9, 10, 11, 12].map((value) => `<option value="${value}"${Number(shot.duration) === value ? " selected" : ""}>${value}s</option>`).join("")}
            </select>
            <span class="shorts-shot-budget${shot.durationFits === false ? " is-warn" : ""}">${escapeHtml(shot.durationNote || "")}</span>
            ${issueBadge}
            ${reviewBadge}
          </div>
          <div class="shorts-shot-fields">
            <label class="shorts-field">
              <span>NARRATION / 旁白 · 台词</span>
              <textarea rows="2" maxlength="400" data-shot="${escapeAttr(shot.id)}" data-shot-field="narration" placeholder="念出来的短句；没有就空着">${escapeHtml(shot.narration || "")}</textarea>
            </label>
            <label class="shorts-field">
              <span>ON-SCREEN / 画面大字</span>
              <input maxlength="60" data-shot="${escapeAttr(shot.id)}" data-shot-field="onScreenText" value="${escapeAttr(shot.onScreenText || "")}" placeholder="不超过 14 字">
            </label>
            <div class="shorts-field shorts-field-wide">
              <span>CAST / 出场角色 <b>可多选，仅作软参考</b></span>
              ${castChecks}
            </div>
          </div>
          ${candidateRow}
          <details${!shot.imageId ? " open" : ""}>
            <summary>画面提示词 / IMAGE PROMPT</summary>
            <label class="shorts-field">
              <textarea rows="3" maxlength="1200" data-shot="${escapeAttr(shot.id)}" data-shot-field="imagePrompt" placeholder="这一帧里看得见的东西：主体、动作、环境、光线、景别。">${escapeHtml(shot.imagePrompt || "")}</textarea>
            </label>
          </details>
          <details>
            <summary>运动提示词 / VIDEO PROMPT</summary>
            <label class="shorts-field">
              <textarea rows="2" maxlength="800" data-shot="${escapeAttr(shot.id)}" data-shot-field="videoPrompt" placeholder="从首帧开始怎么动：人物动作、镜头运动、环境变化。">${escapeHtml(shot.videoPrompt || "")}</textarea>
            </label>
          </details>
          <div class="shorts-shot-actions">
            <button class="button button-ghost" type="button" data-action="image-options" data-shot="${escapeAttr(shot.id)}">${shot.imageId ? "重出首帧 ↻" : "生成首帧"} <span class="shorts-cost-note">¥</span></button>
            ${shot.imageId ? `<button class="button button-ghost" type="button" data-action="review-image" data-shot="${escapeAttr(shot.id)}">${reviewStatus === "pass" || reviewStatus === "warn" ? "重新审图" : "审图"}</button>` : ""}
            ${shot.imageId && (reviewStatus === "pass" || reviewStatus === "warn") ? `<button class="button button-primary" type="button" data-action="approve-review" data-shot="${escapeAttr(shot.id)}">通过</button>` : ""}
            <button class="button button-accent" type="button" data-action="generate-video" data-shot="${escapeAttr(shot.id)}"${canVideo ? "" : " disabled"} title="${canVideo ? "" : "先审图并人工通过，才能生成视频"}">${videoActionLabel} <span class="shorts-cost-note">¥</span></button>
            ${shot.videoUrl ? `<a class="shorts-mini-link" href="${escapeAttr(shot.videoUrl)}" target="_blank" rel="noopener">看片段 ↗</a>` : ""}
            ${shot.thumbUrl ? `<a class="shorts-mini-link" href="${escapeAttr(shot.imageUrl)}" target="_blank" rel="noopener">看首帧 ↗</a>` : ""}
            <span class="spacer"></span>
            ${shot.taskId ? `<span class="shorts-hint">TASK ${escapeHtml(shot.taskId)}</span>` : ""}
          </div>
          ${reviewIssueList}
          ${reviewSummary}
          ${takeRow}
          ${shot.error ? `<p class="shorts-shot-error">${escapeHtml(shot.error)}</p>` : ""}
        </div>
      </article>`;
    })
    .join("");
  const pendingCount = shots.filter((shot) => PENDING_STATUS.has(shot.status)).length;
  const counts = preflightCounts(report);
  const checkLabel = counts.errors
    ? `体检 · ${counts.errors} 阻断`
    : counts.warnings
      ? `体检 · ${counts.warnings} 提醒`
      : "体检 · ✓";
  return `<div class="shorts-shot-toolbar">
    <button class="button button-outline" type="button" data-action="gen-all-images">未出首帧的全部生成</button>
    <button class="button button-outline" type="button" data-action="gen-all-videos">未出视频的全部生成</button>
    <button class="button button-ghost" type="button" data-action="poll-now">刷新状态 ↻</button>
    <button class="button button-ghost" type="button" data-action="open-check">${checkLabel}</button>
    <button class="button button-accent" type="button" data-action="compose">合成短片 →</button>
    <span class="shorts-batch-status" id="batch-status">${pendingCount ? `${pendingCount} 镜正在生成` : "每一镜都可以单独重做"}</span>
  </div>
  ${renderCheckBanner("generation")}
  <div class="shorts-shot-list">${cards}</div>
  <p class="shorts-hint" style="margin-top:12px">Seedream 每张首帧、Seedance 每秒视频都会产生真实费用。先试 2–3 镜，确认风格再批量。</p>`;
}

/* --------------------------------------------------------------------------
   render: final
   -------------------------------------------------------------------------- */
function renderFinalPanel() {
  const project = state.project;
  const stats = project.stats || {};
  if (!project.finalUrl) {
    return `<div class="shorts-card">
      <div class="shorts-card-head">
        <div><h3>还没有成片</h3><p>所有镜头都生成完成之后，才能在本机用 ffmpeg 拼成一条短片。</p></div>
        <span class="shorts-status-pill">${stats.videos || 0}/${stats.shots || 0} 镜</span>
      </div>
      <label class="shorts-checkline"><input type="checkbox" id="compose-subtitles" checked> 把旁白 / 画面大字烧进成片（推荐）</label>
      <div class="shorts-actions">
        <button class="button button-accent" type="button" data-action="compose">合成短片 →</button>
        <button class="button button-outline" type="button" data-action="tab" data-tab="shots">去检查分镜</button>
      </div>
      ${project.subtitleError ? `<p class="shorts-error-box" style="margin-top:12px">上次字幕烧录：${escapeHtml(project.subtitleError)}</p>` : ""}
      <div class="shorts-final-audio">${renderAudioCard(project)}</div>
    </div>`;
  }
  const files = [
    ["FINAL", "final.mp4", project.finalUrl],
    ["COVER", "cover.jpg", project.coverUrl],
    ["COVER 16:9", "cover_bili.jpg", project.coverBiliUrl],
    ["SUBTITLES", "subtitles.srt", `/shorts-media/${encodeURIComponent(project.id)}/subtitles.srt`],
  ]
    .filter((item) => item[2])
    .map(
      (item) => `<div class="shorts-file-row"><span>${item[0]}</span><b>${item[1]}</b><a href="${escapeAttr(item[2])}" target="_blank" rel="noopener"${item[1].endsWith(".mp4") ? " download" : ""}>打开 ↗</a></div>`,
    )
    .join("");
  return `<div class="shorts-final-grid">
    <div>
      <div class="shorts-player"><video src="${escapeAttr(project.finalUrl)}" controls playsinline preload="metadata"${project.coverUrl ? ` poster="${escapeAttr(project.coverUrl)}"` : ""}></video></div>
      <div class="shorts-actions">
        <button class="button button-accent" type="button" data-action="prepare-package">生成发布包 →</button>
        <button class="button button-ghost" type="button" data-action="open-folder">打开发布包文件夹 ↗</button>
      </div>
    </div>
    <div class="shorts-final-side">
      <div class="shorts-card">
        <div class="shorts-card-head"><div><h3>成片信息</h3><p>${project.subtitled ? "字幕已烧进画面" : "成片没有烧字幕"}${project.finalHasAudio ? " · 带音频" : " · 无音轨"}${project.musicApplied ? " · 已混 BGM" : ""}</p></div></div>
        <div class="shorts-stat-grid" style="margin-top:0">
          <div class="shorts-stat"><span>DURATION</span><b>${Number(project.finalDuration || 0).toFixed(1)}s</b></div>
          <div class="shorts-stat"><span>SHOTS</span><b>${stats.shots || 0}</b></div>
          <div class="shorts-stat"><span>RATIO</span><b>${escapeHtml(project.ratio)}</b></div>
          <div class="shorts-stat"><span>CALLS</span><b>${state.costs ? Number(state.costs.events || 0) : "—"}</b></div>
          <div class="shorts-stat"><span>VIDEO</span><b>${state.costs ? `${Number(state.costs.videoSeconds || 0).toFixed(0)}s` : "—"}</b></div>
        </div>
        ${project.subtitleError ? `<p class="shorts-error-box" style="margin-top:12px">字幕没有烧进去：${escapeHtml(project.subtitleError)}</p>` : ""}
        <div class="shorts-actions">
          <label class="shorts-checkline"><input type="checkbox" id="compose-subtitles" checked> 重新合成时烧字幕</label>
          <button class="button button-ghost" type="button" data-action="compose">重新合成 ↻</button>
        </div>
      </div>
      ${renderDeliveryCard("delivery")}
      ${renderAudioCard(project)}
      <div class="shorts-file-list">${files}</div>
      ${project.packageReady ? `<div class="shorts-package-box"><b>发布包已生成</b><br>${escapeHtml(project.packagePath)}</div>` : '<p class="shorts-hint">发布前先生成发布包：视频、封面、标题、文案、标签会放进同一个文件夹。</p>'}
    </div>
  </div>`;
}

function renderAudioCard(project) {
  const audio = project.audio || {};
  const music = state.music || [];
  const current = String(audio.musicFile || "");
  const gain = Number(audio.musicGainDb == null ? -18 : audio.musicGainDb);
  const known = music.some((item) => String(item.file) === current);
  const options = [
    '<option value="">不用 BGM</option>',
    ...music.map(
      (item) => `<option value="${escapeAttr(item.file)}"${String(item.file) === current ? " selected" : ""}>${escapeHtml(item.name)}</option>`,
    ),
    current && !known ? `<option value="${escapeAttr(current)}" selected>${escapeHtml(current)}（文件缺失）</option>` : "",
  ].join("");
  return `<div class="shorts-card shorts-audio-card">
    <div class="shorts-card-head">
      <div><h3>声音 / AUDIO</h3><p>${project.musicApplied ? "BGM 已混进成片；改完重新合成生效。" : "BGM 在合成时混入，对白会自动压低它。"}</p></div>
      <span class="shorts-status-pill">${audio.loudness === false ? "不做响度归一" : "-16 LUFS"}</span>
    </div>
    <label class="shorts-field">
      <span>BGM / 背景音乐 <b>vault/music/</b></span>
      <select data-audio-field="musicFile">${options}</select>
    </label>
    ${music.length ? "" : '<p class="shorts-hint">把 mp3/wav 放进 vault/music/，刷新页面就能在这里选。</p>'}
    <label class="shorts-field">
      <span>BGM 音量 <b id="audio-gain-label">${gain.toFixed(0)} dB</b></span>
      <input type="range" min="-40" max="0" step="1" value="${gain}" data-audio-field="musicGainDb">
    </label>
    <label class="shorts-checkline"><input type="checkbox" data-audio-field="musicDucking"${audio.musicDucking !== false ? " checked" : ""}> 对白压 BGM（sidechain ducking）</label>
    <label class="shorts-checkline"><input type="checkbox" data-audio-field="loudness"${audio.loudness !== false ? " checked" : ""}> 响度标准化（-16 LUFS / -1.5 dBTP）</label>
  </div>`;
}

function renderDeliveryCard(stage) {
  const report = currentPreflight(stage);
  const counts = preflightCounts(report);
  const issues = report ? report.issues || [] : [];
  const preview = issues.filter((item) => item.level !== "info").slice(0, 4);
  return `<div class="shorts-card shorts-check-card">
    <div class="shorts-card-head">
      <div><h3>发布前体检</h3><p>成片、字幕、封面、标题、文案、标签、发布包。</p></div>
      ${preflightPill(report)}
    </div>
    ${report ? renderIssueList(preview, "交付门都过了。") : '<p class="shorts-hint">正在按交付标准检查…</p>'}
    ${report && issues.length > preview.length ? `<p class="shorts-hint">还有 ${issues.length - preview.length} 条说明/提醒，点下面看全部。</p>` : ""}
    <div class="shorts-actions">
      <button class="button button-ghost" type="button" data-action="open-check">${issues.length ? `看全部 ${issues.length} 条` : "重新体检"}</button>
      ${counts.errors ? '<span class="shorts-hint is-warn">有阻断项，发布前先处理。</span>' : ""}
    </div>
  </div>`;
}

/* --------------------------------------------------------------------------
   render: publish
   -------------------------------------------------------------------------- */
function renderPublishPanel() {
  const project = state.project;
  const status = state.publishStatus || {};
  const bili = status.bilibili || {};
  const douyin = status.douyin || {};
  const publish = project.publish || {};
  const biliRecord = publish.bilibili || null;
  const douyinRecord = publish.douyin || null;
  const hashtags = (project.hashtags || []).map((tag) => `#${tag}`).join(" ");
  const desc = [project.caption || "", hashtags ? `\n\n${hashtags}` : ""].join("").trim();
  const tags = (project.hashtags || []).join("，");
  const biliAccount = bili.loggedIn
    ? `<div class="shorts-account"><span class="shorts-account-dot is-ok"></span><div class="shorts-account-main"><b>${escapeHtml(bili.name || "已登录")}</b><span>MID ${escapeHtml(bili.mid || "—")}</span></div><div class="shorts-account-actions"><button class="button button-ghost" type="button" data-action="bili-logout">退出</button></div></div>`
    : `<div class="shorts-account"><span class="shorts-account-dot is-warn"></span><div class="shorts-account-main"><b>还没登录 B 站</b><span>${escapeHtml(bili.reason || "扫码后在本机保存 Cookie")}</span></div><div class="shorts-account-actions"><button class="button button-accent" type="button" data-action="bili-login">扫码登录</button></div></div>`;
  const douyinAccount = douyin.configured
    ? `<div class="shorts-account"><span class="shorts-account-dot is-ok"></span><div class="shorts-account-main"><b>开放平台已配置</b><span>OPEN ID …${escapeHtml(douyin.openId || "")}</span></div><div class="shorts-account-actions"><button class="button button-ghost" type="button" data-action="douyin-clear-token">清除</button></div></div>`
    : `<div class="shorts-account"><span class="shorts-account-dot"></span><div class="shorts-account-main"><b>个人号 · 发布包</b><span>官方 API 只对机构开放；最后一步在创作者中心完成</span></div></div>`;
  return `${renderCheckBanner("delivery")}<div class="shorts-publish-grid">
    <section class="shorts-platform">
      <div class="shorts-platform-head"><h3>B 站</h3><span class="shorts-status-pill ${bili.loggedIn ? "is-ok" : ""}">${bili.loggedIn ? "已登录" : "未登录"}</span></div>
      <p class="shorts-platform-sub">扫码登录后，本机会直接调用 B 站创作中心的投稿接口。上传期间保持这个页面开着。</p>
      ${biliAccount}
      <label class="shorts-field"><span>TITLE / 标题 <b>≤ 80 字</b></span><input id="publish-title" maxlength="80" value="${escapeAttr(project.title || "")}"></label>
      <label class="shorts-field"><span>DESC / 简介</span><textarea id="publish-desc" rows="3" maxlength="2000">${escapeHtml(desc)}</textarea></label>
      <label class="shorts-field"><span>TAGS / 标签 <b>逗号分隔，最多 10 个</b></span><input id="publish-tags" value="${escapeAttr(tags)}"></label>
      <label class="shorts-checkline"><input type="checkbox" id="publish-bili-confirm"> 我确认用当前账号发布，标题/简介/封面可再改</label>
      <div class="shorts-platform-actions">
        <button class="button button-accent" type="button" data-action="bili-publish"${project.finalUrl ? "" : " disabled"}>投稿到 B 站 →</button>
        <button class="button button-ghost" type="button" data-action="prepare-package">只生成发布包</button>
        <button class="button button-ghost" type="button" data-action="open-page" data-platform="bilibili">打开创作中心 ↗</button>
      </div>
      ${biliRecord && biliRecord.ok ? `<div class="shorts-record">上次投稿：${biliRecord.url ? `<a href="${escapeAttr(biliRecord.url)}" target="_blank" rel="noopener">${escapeHtml(biliRecord.bvid || biliRecord.url)}</a>` : escapeHtml(biliRecord.bvid || "已提交")} · ${escapeHtml(fmtTime(biliRecord.publishedAt))}</div>` : ""}
    </section>

    <section class="shorts-platform">
      <div class="shorts-platform-head"><h3>抖音</h3><span class="shorts-status-pill ${douyin.configured ? "is-ok" : ""}">${douyin.configured ? "API 可发" : "半自动"}</span></div>
      <p class="shorts-platform-sub">个人号没有官方「代替用户发布」权限。这里把视频、封面和文案装进发布包，再帮你打开创作者中心；粘贴、拖入、点发布。</p>
      ${douyinAccount}
      <div class="shorts-notice">${escapeHtml(douyin.note || "抖音官方代发接口目前只对党政机关/事业单位开放。")}</div>
      <label class="shorts-field"><span>DOUYIN COPY / 文案 <b>可直接粘贴</b></span><textarea id="douyin-text" rows="3" maxlength="1000">${escapeHtml(desc)}</textarea></label>
      <div class="shorts-platform-actions">
        <button class="button button-accent" type="button" data-action="douyin-open"${project.finalUrl ? "" : " disabled"}>准备发布包 · 复制文案 · 打开创作中心 →</button>
        <button class="button button-ghost" type="button" data-action="douyin-copy">只复制文案</button>
        <button class="button button-ghost" type="button" data-action="open-folder">打开文件夹 ↗</button>
      </div>
      ${project.packageReady ? `<div class="shorts-package-box"><b>发布包</b><br>${escapeHtml(project.packagePath)}<br>视频：video.mp4 · 封面：cover.jpg</div>` : '<p class="shorts-hint" style="margin-top:9px">还没有发布包。点上面的按钮会先合成导出，不会额外调用模型。</p>'}
      ${douyinRecord && douyinRecord.ok ? `<div class="shorts-record">上次 API 发布：item ${escapeHtml(douyinRecord.itemId || "—")} · ${escapeHtml(fmtTime(douyinRecord.publishedAt))}</div>` : ""}
      <details class="shorts-advanced">
        <summary>开放平台 API（需 video.create.bind 权限）</summary>
        <div class="shorts-advanced-body">
          <p class="shorts-hint">只有党政机关/事业单位的网站应用，或已获能力的应用才拿得到这个权限。没有就继续用上面的发布包。</p>
          <label class="shorts-field"><span>ACCESS TOKEN</span><input id="douyin-token" type="password" autocomplete="off" placeholder="access_token"></label>
          <label class="shorts-field"><span>OPEN ID</span><input id="douyin-openid" autocomplete="off" placeholder="open_id"></label>
          <div class="shorts-platform-actions">
            <button class="button button-ghost" type="button" data-action="douyin-save-token">保存凭证</button>
            <label class="shorts-checkline"><input type="checkbox" id="douyin-api-confirm"> 确认通过 API 发布</label>
            <button class="button button-outline" type="button" data-action="douyin-api-publish"${douyin.configured && project.finalUrl ? "" : " disabled"}>API 直发</button>
          </div>
        </div>
      </details>
    </section>
  </div>
  <p class="shorts-hint" style="margin-top:14px">发布前请自己再看一遍成片、封面、标题和标签；平台规则和账号状态由发布时为准。</p>`;
}

/* --------------------------------------------------------------------------
   form events
   -------------------------------------------------------------------------- */
function bindEvents() {
  document.addEventListener("click", (event) => {
    const close = event.target.closest("[data-close-modal]");
    if (close) {
      closeModal();
      return;
    }
    const actionEl = event.target.closest("[data-action]");
    if (!actionEl) return;
    const action = actionEl.dataset.action;
    handleAction(action, actionEl, event).catch((error) => {
      state.busy = false;
      closeModal();
      toast(error.message || String(error), "error");
    });
  });

  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && !$("#modal-layer")?.hidden) closeModal();
    if (event.key === "Enter" && event.target.matches("#new-topic") && (event.ctrlKey || event.metaKey)) {
      event.preventDefault();
      handleAction("create-project", null, event).catch((error) => toast(error.message, "error"));
    }
  });

  document.addEventListener("input", onFieldInput);
  document.addEventListener("change", onFieldInput);
}

function onFieldInput(event) {
  const target = event.target;
  if (!state.project) return;
  const projectField = target.dataset.projectField;
  if (projectField) {
    if (projectField === "hashtags") {
      state.project.hashtags = target.value
        .split(/[,，、;；\s]+/)
        .map((item) => item.replace(/^#+/, "").trim())
        .filter(Boolean);
    } else if (projectField === "generateAudio") {
      state.project.generateAudio = !!target.checked;
    } else if (projectField === "targetDuration") {
      state.project.targetDuration = Number(target.value) || 30;
    } else if (projectField === "ratio") {
      state.project.ratio = target.value;
      markDirty();
      if (state.tab === "shots") renderWork();
      return;
    } else {
      state.project[projectField] = target.value;
    }
    markDirty();
    return;
  }
  if (target.dataset.platform) {
    const key = target.dataset.platform;
    const set = new Set(state.project.platforms || []);
    if (target.checked) set.add(key);
    else set.delete(key);
    state.project.platforms = [...set];
    markDirty();
    return;
  }
  if (target.dataset.audioField) {
    const field = target.dataset.audioField;
    if (!state.project.audio) state.project.audio = {};
    if (field === "musicGainDb") {
      const value = Number(target.value);
      state.project.audio.musicGainDb = Number.isFinite(value) ? value : -18;
      const label = $("#audio-gain-label");
      if (label) label.textContent = `${Math.round(state.project.audio.musicGainDb)} dB`;
    } else if (field === "musicDucking" || field === "loudness") {
      state.project.audio[field] = !!target.checked;
    } else {
      state.project.audio[field] = target.value;
    }
    markDirty();
    return;
  }
  if (target.dataset.shotCast) {
    const shot = (state.project.shots || []).find((item) => String(item.id) === String(target.dataset.shot));
    if (!shot) return;
    const set = new Set(shot.castIds || []);
    if (target.checked) set.add(target.dataset.shotCast);
    else set.delete(target.dataset.shotCast);
    shot.castIds = [...set];
    markDirty();
    return;
  }
  const shotId = target.dataset.shot;
  const shotField = target.dataset.shotField;
  if (shotId && shotField) {
    const shot = (state.project.shots || []).find((item) => String(item.id) === String(shotId));
    if (!shot) return;
    if (shotField === "duration") shot.duration = Number(target.value) || 5;
    else shot[shotField] = target.value;
    markDirty();
  }
}

/* --------------------------------------------------------------------------
   actions
   -------------------------------------------------------------------------- */
async function handleAction(action, element, event) {
  if (action === "toggle-new") {
    const panel = $("#new-panel");
    if (!panel) return;
    panel.hidden = !panel.hidden;
    if (!panel.hidden) $("#new-topic")?.focus();
    return;
  }
  if (action === "create-project") {
    await createProject();
    return;
  }
  if (action === "open-project") {
    const id = element.dataset.id;
    if (id) await openProject(id);
    return;
  }
  if (action === "delete-project") {
    await deleteProject(element.dataset.id);
    return;
  }
  if (action === "tab") {
    state.tab = element.dataset.tab || "script";
    if (state.tab === "publish" && !state.publishStatus) {
      try {
        await refreshPublishStatus();
        renderChannelChip();
      } catch (error) {
        toast(`发布状态读取失败：${error.message}`, "error");
      }
    }
    renderWork();
    return;
  }
  if (action === "save-project") {
    await saveProject(false);
    toast("已保存", "success");
    return;
  }
  if (action === "refresh-status") {
    await refreshPublishStatus();
    renderChannelChip();
    if (state.tab === "publish") renderWork();
    toast("发布状态已刷新", "success");
    return;
  }
  if (action === "toggle-cast-form") {
    const form = $("#cast-add-form");
    if (form) {
      const opening = form.hidden;
      form.hidden = !form.hidden;
      state.castCharacter = null;
      if (opening) $("#cast-name")?.focus();
    }
    return;
  }
  if (action === "add-cast") {
    await addCast();
    return;
  }
  if (action === "pick-character") {
    await openShortsCharacterPicker();
    return;
  }
  if (action === "pick-cast-ref") {
    await openShortsCastReferencePicker(element.dataset.cast);
    return;
  }
  if (action === "gacha-cast") {
    await gachaCast(element.dataset.cast);
    return;
  }
  if (action === "select-cast") {
    await selectCast(element.dataset.cast, element.dataset.image);
    return;
  }
  if (action === "delete-cast") {
    await deleteCast(element.dataset.cast);
    return;
  }
  if (action === "generate-script") {
    await generateScript();
    return;
  }
  if (action === "generate-image") {
    await generateShotImage(element.dataset.shot, 1);
    return;
  }
  if (action === "image-options") {
    openImageOptions(element.dataset.shot);
    return;
  }
  if (action === "gen-image-count") {
    closeModal();
    await generateShotImage(element.dataset.shot, Number(element.dataset.count) || 1);
    return;
  }
  if (action === "select-shot-image") {
    await selectShotImage(element.dataset.shot, element.dataset.image);
    return;
  }
  if (action === "review-image") {
    await reviewShotImage(element.dataset.shot);
    return;
  }
  if (action === "approve-review") {
    await approveShotReview(element.dataset.shot);
    return;
  }
  if (action === "take-primary" || action === "take-trash" || action === "take-restore") {
    await changeTake(action, element.dataset.shot, element.dataset.take);
    return;
  }
  if (action === "open-check") {
    await openCheckModal();
    return;
  }
  if (action === "refresh-check") {
    invalidatePreflight();
    const stage = stageForTab(state.tab);
    const report = await loadPreflight(stage, false);
    if (report) {
      closeModal();
      await openCheckModal();
    }
    return;
  }
  if (action === "generate-video") {
    await generateShotVideo(element.dataset.shot);
    return;
  }
  if (action === "gen-all-images") {
    await generateAllImages();
    return;
  }
  if (action === "gen-all-videos") {
    await generateAllVideos();
    return;
  }
  if (action === "poll-now") {
    await pollNow(true);
    return;
  }
  if (action === "compose") {
    await composeProject();
    return;
  }
  if (action === "prepare-package") {
    await preparePackage(true);
    return;
  }
  if (action === "open-folder") {
    await api(`/api/shorts/${encodeURIComponent(state.project.id)}/publish/open-folder`, { method: "POST", body: {} });
    toast("已在文件管理器打开发布包", "success");
    return;
  }
  if (action === "copy-caption") {
    await copyText(text(element.dataset.text), "文案");
    return;
  }
  if (action === "bili-login") {
    await startBilibiliLogin();
    return;
  }
  if (action === "bili-logout") {
    await api("/api/publish/bilibili/logout", { method: "POST", body: {} });
    await refreshPublishStatus();
    renderChannelChip();
    renderWork();
    toast("已退出 B 站", "success");
    return;
  }
  if (action === "bili-publish") {
    await publishBilibili();
    return;
  }
  if (action === "open-page") {
    await api("/api/publish/open-page", { method: "POST", body: { platform: element.dataset.platform } });
    toast("已用默认浏览器打开发布页", "success");
    return;
  }
  if (action === "douyin-open") {
    await douyinOpenFlow();
    return;
  }
  if (action === "douyin-copy") {
    const value = $("#douyin-text")?.value || state.project.caption || "";
    await copyText(value, "抖音文案");
    return;
  }
  if (action === "douyin-save-token") {
    await saveDouyinToken();
    return;
  }
  if (action === "douyin-clear-token") {
    await api("/api/publish/douyin/logout", { method: "POST", body: {} });
    await refreshPublishStatus();
    renderWork();
    toast("已清除抖音开放平台凭证", "success");
    return;
  }
  if (action === "douyin-api-publish") {
    await publishDouyinApi();
    return;
  }
  toast(`未知操作：${action}`, "error");
}

/* --------------------------------------------------------------------------
   create / delete / save
   -------------------------------------------------------------------------- */
async function createProject() {
  const topic = $("#new-topic")?.value.trim();
  if (!topic) {
    toast("先写一句选题或故事梗概", "error");
    $("#new-topic")?.focus();
    return;
  }
  const platforms = [];
  if ($("#new-platform-bilibili")?.checked) platforms.push("bilibili");
  if ($("#new-platform-douyin")?.checked) platforms.push("douyin");
  try {
    const data = await api("/api/shorts", {
      method: "POST",
      body: {
        topic,
        title: $("#new-title")?.value.trim() || "",
        kind: $("#new-kind")?.value || "drama",
        ratio: $("#new-ratio")?.value || "9:16",
        targetDuration: Number($("#new-duration")?.value) || 30,
        styleKey: $("#new-style")?.value || "semi",
        platforms,
      },
    });
    $("#new-topic").value = "";
    $("#new-title").value = "";
    $("#new-panel").hidden = true;
    await refreshProjects();
    await openProject(data.project.id, { skipSave: true });
    toast("短片已建立，下一步生成脚本", "success");
  } catch (error) {
    toast(`建立失败：${error.message}`, "error");
  }
}

async function deleteProject(id) {
  if (!id) return;
  const project = projectById(id) || (state.project?.id === id ? state.project : null);
  if (!window.confirm(`删除短片「${project?.title || id}」？\n影像库里已经生成的首帧和视频不会删。`)) return;
  try {
    await api(`/api/shorts/${encodeURIComponent(id)}`, { method: "DELETE" });
    if (state.project?.id === id) {
      state.project = null;
      showEmpty();
    }
    await refreshProjects();
    toast("项目已删除", "success");
  } catch (error) {
    toast(`删除失败：${error.message}`, "error");
  }
}

async function refreshProjects() {
  const data = await api("/api/shorts");
  state.projects = Array.isArray(data.items) ? data.items : [];
  renderProjectList();
}

function projectPayload() {
  if (!state.project) return null;
  const project = state.project;
  return {
    title: project.title,
    topic: project.topic,
    kind: project.kind,
    ratio: project.ratio,
    targetDuration: project.targetDuration,
    styleKey: project.styleKey,
    platforms: project.platforms,
    generateAudio: project.generateAudio !== false,
    hook: project.hook,
    caption: project.caption,
    hashtags: project.hashtags,
    audio: project.audio || {},
    shots: (project.shots || []).map((shot) => ({
      id: shot.id,
      duration: shot.duration,
      narration: shot.narration,
      onScreenText: shot.onScreenText,
      imagePrompt: shot.imagePrompt,
      videoPrompt: shot.videoPrompt,
      castIds: shot.castIds || [],
    })),
  };
}

function markDirty() {
  state.dirty = true;
  state.editVersion += 1;
  invalidatePreflight();
  clearTimeout(state.saveTimer);
  state.saveTimer = setTimeout(() => saveProject(true), 950);
}

async function saveProject(silent = true) {
  if (!state.project) return;
  if (state.saving) return state.savePromise;
  clearTimeout(state.saveTimer);
  const payload = projectPayload();
  if (!payload) return;
  const projectId = state.project.id;
  const version = state.editVersion;
  state.saving = true;
  state.savePromise = (async () => {
    try {
      const data = await api(`/api/shorts/${encodeURIComponent(projectId)}`, {
        method: "PUT",
        body: payload,
      });
      if (state.editVersion === version) {
        state.dirty = false;
      } else {
        // 保存请求期间又改了字：这次响应不算数，稍后补存一次。
        state.dirty = true;
        clearTimeout(state.saveTimer);
        state.saveTimer = setTimeout(() => saveProject(true), 700);
      }
      if (!silent && state.project && state.project.id === projectId) {
        state.project.updated = data.project.updated;
        state.project.status = data.project.status;
        state.project.stats = data.project.stats;
      }
    } catch (error) {
      state.dirty = true;
      if (!silent) toast(`保存失败：${error.message}`, "error");
      else toast("自动保存失败，稍后再试", "error");
    } finally {
      state.saving = false;
      state.savePromise = null;
    }
  })();
  return state.savePromise;
}

async function flushSave() {
  if (!state.project) return;
  clearTimeout(state.saveTimer);
  if (!state.dirty) return;
  await saveProject(true);
  if (state.dirty) await saveProject(true);
}

/* --------------------------------------------------------------------------
   generation
   -------------------------------------------------------------------------- */
function setBusy(flag) {
  state.busy = flag;
  document.body.classList.toggle("is-busy", flag);
}

async function generateScript() {
  if (!state.project || state.busy) return;
  const hasAssets = (state.project.shots || []).some((shot) => shot.imageId || shot.videoId);
  if (hasAssets && !window.confirm("重新写脚本会清空镜头和已生成素材的映射（影像仍然留在影像库）。继续？")) return;
  await flushSave();
  if (!state.project) return;
  const projectId = state.project.id;
  setBusy(true);
  showWorkingModal("生成脚本", "文本模型正在把选题拆成镜头。一分钟左右，先别关页面。");
  try {
    const data = await api(`/api/shorts/${encodeURIComponent(projectId)}/script`, {
      method: "POST",
      body: { force: true },
    });
    closeModal();
    if (!state.project || state.project.id !== projectId) return;
    state.project = data.project;
    state.dirty = false;
    state.tab = "shots";
    invalidatePreflight();
    refreshCosts();
    renderWork();
    await refreshProjects();
    toast(`脚本完成：${state.project.shots.length} 个镜头`, "success");
  } finally {
    setBusy(false);
  }
}

async function openShortsCharacterPicker() {
  let data;
  try {
    data = await api("/api/characters?limit=300");
  } catch (error) {
    toast(`读取人物卡失败：${error.message}`, "error");
    return;
  }
  const cards = data.items || [];
  const render = (query = "") => {
    const q = String(query || "").trim().toLowerCase();
    const filtered = cards.filter((card) => {
      if (!q) return true;
      return [card.name, ...(card.tags || []), ...(card.people || []), card.excerpt]
        .join(" ")
        .toLowerCase()
        .includes(q);
    });
    const grid = $("#shorts-char-grid");
    if (!grid) return;
    grid.innerHTML = filtered.length
      ? filtered.map((card) => {
          const cover = card.coverImage || {};
          return `<button type="button" class="shorts-character-card" data-shorts-character="${escapeAttr(card.id)}">
            ${cover.thumbUrl ? `<img src="${escapeAttr(cover.thumbUrl)}" alt="${escapeAttr(card.name)}" loading="lazy">` : `<span class="shorts-character-initial">${escapeHtml(Array.from(card.name || "?").slice(0, 1).join(""))}</span>`}
            <b>${escapeHtml(card.name || card.id)}</b>
            <small>${escapeHtml((card.people || []).join(" · ") || card.id)}</small>
            <span>${escapeHtml(card.excerpt || "还没有人物描述")}</span>
          </button>`;
        }).join("")
      : `<p class="shorts-hint">没有匹配的人物卡。</p>`;
  };
  openModal({
    kicker: "ASSET LIBRARY / 人物卡",
    title: "从人物卡选角色",
    body: `<div class="shorts-character-picker">
      <input id="shorts-char-search" placeholder="搜名字、标签、人群、外观…" autocomplete="off">
      <div class="shorts-character-grid" id="shorts-char-grid"></div>
      <p class="shorts-hint">选中后会填入角色名、定位和外形描述，并把该卡的参考图带进候选图；不强制复用整张卡。</p>
    </div>`,
    foot: `<button class="button button-ghost" type="button" data-close-modal="1">关闭</button>`,
  });
  render();
  $("#shorts-char-search")?.addEventListener("input", (event) => render(event.target.value));
  $("#shorts-char-grid")?.addEventListener("click", (event) => {
    const button = event.target.closest("[data-shorts-character]");
    if (!button) return;
    const card = cards.find((item) => String(item.id) === button.dataset.shortsCharacter);
    if (!card) return;
    state.castCharacter = { id: card.id, imageIds: card.imageIds || [] };
    const nameInput = $("#cast-name");
    const roleInput = $("#cast-role");
    const descInput = $("#cast-desc");
    if (nameInput) nameInput.value = card.name || "";
    if (roleInput) roleInput.value = (card.people || [])[0] || "";
    if (descInput) descInput.value = card.excerpt || (card.tags || []).join("，");
    closeModal();
    toast(`已填入「${card.name || card.id}」；点「加入角色表」完成。`, "success", 5000);
  });
}

async function openShortsCastReferencePicker(castId) {
  const project = state.project;
  const member = (project?.cast || []).find((item) => String(item.id) === String(castId));
  if (!project || !member) return;
  let data;
  try {
    data = await api("/api/images?limit=300&sort=newest");
  } catch (error) {
    toast(`读取资产库失败：${error.message}`, "error");
    return;
  }
  const images = data.items || [];
  const selected = new Set((member.referenceImageIds || []).filter((id) => images.some((image) => image.id === id)));
  const render = (query = "") => {
    const q = String(query || "").trim().toLowerCase();
    const filtered = images.filter((image) => {
      if (!q) return true;
      const tags = Object.values(image.categories || {}).flat().join(" ");
      return [image.title, ...(image.tags || []), tags].join(" ").toLowerCase().includes(q);
    });
    const grid = $("#shorts-ref-grid");
    if (!grid) return;
    grid.innerHTML = filtered.length
      ? filtered.map((image) => {
          const on = selected.has(image.id);
          return `<button type="button" class="shorts-ref-card${on ? " is-selected" : ""}" data-shorts-ref="${escapeAttr(image.id)}" title="${escapeAttr(image.title || "")}">
            <img src="${escapeAttr(image.thumbUrl)}" alt="" loading="lazy"><span>${on ? "✓" : ""}</span>
          </button>`;
        }).join("")
      : `<p class="shorts-hint">资产库里还没有图片。</p>`;
  };
  openModal({
    kicker: "ASSET LIBRARY / 参考图",
    title: "从资产库选角色参考",
    body: `<div class="shorts-character-picker">
      <input id="shorts-ref-search" placeholder="搜图片标题、标签、分类…" autocomplete="off">
      <div class="shorts-ref-grid" id="shorts-ref-grid"></div>
      <p class="shorts-hint">选 0–4 张；抽卡时会作为 ${escapeHtml(member.name || member.id)} 的身份/画风参考，不复制背景和姿势。</p>
    </div>`,
    foot: `<button class="button button-ghost" type="button" data-close-modal="1">取消</button><button class="button button-accent" type="button" id="shorts-ref-save">保存参考</button>`,
  });
  render();
  $("#shorts-ref-search")?.addEventListener("input", (event) => render(event.target.value));
  $("#shorts-ref-grid")?.addEventListener("click", (event) => {
    const button = event.target.closest("[data-shorts-ref]");
    if (!button) return;
    const id = button.dataset.shortsRef;
    if (selected.has(id)) selected.delete(id);
    else if (selected.size >= 4) toast("最多选 4 张参考图", "info");
    else selected.add(id);
    render($("#shorts-ref-search")?.value || "");
  });
  $("#shorts-ref-save")?.addEventListener("click", async () => {
    try {
      const result = await api(
        `/api/shorts/${encodeURIComponent(project.id)}/cast/${encodeURIComponent(castId)}/references`,
        { method: "POST", body: { referenceImageIds: [...selected] } },
      );
      state.project = result.project;
      closeModal();
      renderWork();
      toast(selected.size ? `已挂 ${selected.size} 张资产库参考；下次抽卡会带上` : "已清空参考图", "success", 5000);
    } catch (error) {
      toast(`保存参考失败：${error.message}`, "error");
    }
  });
}

async function addCast() {
  if (!state.project) return;
  const name = $("#cast-name")?.value.trim() || "";
  if (!name) {
    toast("先写角色名", "error");
    $("#cast-name")?.focus();
    return;
  }
  try {
    const picked = state.castCharacter;
    const data = await api(`/api/shorts/${encodeURIComponent(state.project.id)}/cast`, {
      method: "POST",
      body: {
        name,
        role: $("#cast-role")?.value.trim() || "",
        description: $("#cast-desc")?.value.trim() || "",
        characterId: picked?.id || "",
        imageIds: picked?.imageIds || [],
        referenceImageIds: picked?.imageIds || [],
      },
    });
    state.project = data.project;
    state.castCharacter = null;
    renderWork();
    toast(`角色「${name}」已加入${picked ? "（来自人物卡）" : ""}，下一步抽卡或直接用参考图`, "success");
  } catch (error) {
    toast(`添加角色失败：${error.message}`, "error");
  }
}

async function gachaCast(castId) {
  if (!state.project || !castId || state.busy) return;
  const member = (state.project.cast || []).find((item) => String(item.id) === String(castId));
  if (!window.confirm(`给「${member?.name || castId}」抽 4 张角色候选？会调用 4 次 Seedream 并计费。`)) return;
  const projectId = state.project.id;
  setBusy(true);
  try {
    const data = await api(
      `/api/shorts/${encodeURIComponent(projectId)}/cast/${encodeURIComponent(castId)}/candidates`,
      { method: "POST", body: { count: 4 } },
    );
    if (!state.project || state.project.id !== projectId) return;
    state.project = data.project;
    renderWork();
    toast("抽卡完成，点一张设为该角色参考", "success");
  } finally {
    setBusy(false);
  }
}

async function selectCast(castId, imageId) {
  if (!state.project || !castId || !imageId) return;
  try {
    const data = await api(
      `/api/shorts/${encodeURIComponent(state.project.id)}/cast/${encodeURIComponent(castId)}/select`,
      { method: "POST", body: { imageId } },
    );
    state.project = data.project;
    renderWork();
    toast("已设为该角色参考", "success");
  } catch (error) {
    toast(`选择失败：${error.message}`, "error");
  }
}

async function deleteCast(castId) {
  if (!state.project || !castId) return;
  const member = (state.project.cast || []).find((item) => String(item.id) === String(castId));
  if (!window.confirm(`删除角色「${member?.name || castId}」？镜头上的引用也会移除，影像仍在影像库。`)) return;
  try {
    const data = await api(
      `/api/shorts/${encodeURIComponent(state.project.id)}/cast/${encodeURIComponent(castId)}`,
      { method: "DELETE" },
    );
    state.project = data.project;
    renderWork();
    toast("角色已删除", "success");
  } catch (error) {
    toast(`删除失败：${error.message}`, "error");
  }
}

async function generateShotImage(shotId, count = 1) {
  if (!state.project || !shotId || state.busy) return;
  await flushSave();
  if (!state.project) return;
  const projectId = state.project.id;
  setBusy(true);
  try {
    const data = await api(
      `/api/shorts/${encodeURIComponent(projectId)}/shots/${encodeURIComponent(shotId)}/image`,
      { method: "POST", body: { count } },
    );
    if (!state.project || state.project.id !== projectId) return;
    state.project = data.project;
    invalidatePreflight();
    refreshCosts();
    renderWork();
    toast(`${shotId.toUpperCase()} 首帧已生成${count > 1 ? `（${count} 张候选）` : ""}`, "success");
  } finally {
    setBusy(false);
  }
}

async function reviewShotImage(shotId) {
  if (!state.project || !shotId || state.busy) return;
  await flushSave();
  if (!state.project) return;
  const projectId = state.project.id;
  setBusy(true);
  try {
    const data = await api(
      `/api/shorts/${encodeURIComponent(projectId)}/shots/${encodeURIComponent(shotId)}/review`,
      { method: "POST", body: {} },
    );
    if (!state.project || state.project.id !== projectId) return;
    state.project = data.project;
    const shot = (state.project.shots || []).find((item) => String(item.id) === String(shotId));
    const status = shot?.reviewStatus || "";
    renderWork();
    toast(`${shotId.toUpperCase()} 审图：${status === "pass" ? "通过" : status === "warn" ? "有提醒" : status === "fail" ? "不通过" : "待确认"}`, status === "fail" ? "error" : "success");
  } finally {
    setBusy(false);
  }
}

async function approveShotReview(shotId) {
  if (!state.project || !shotId || state.busy) return;
  const projectId = state.project.id;
  setBusy(true);
  try {
    const data = await api(
      `/api/shorts/${encodeURIComponent(projectId)}/shots/${encodeURIComponent(shotId)}/review/approve`,
      { method: "POST", body: {} },
    );
    if (!state.project || state.project.id !== projectId) return;
    state.project = data.project;
    renderWork();
    toast(`${shotId.toUpperCase()} 已人工通过，可以生成视频`, "success");
  } finally {
    setBusy(false);
  }
}

function openImageOptions(shotId) {
  if (!state.project || !shotId) return;
  const shot = (state.project.shots || []).find((item) => String(item.id) === String(shotId));
  if (!shot) return;
  const hasFrame = Boolean(shot.imageId);
  openModal({
    kicker: "KEYFRAME / 首帧",
    title: `${shotId.toUpperCase()} · 出几张？`,
    body: `<div class="shorts-check-modal">
      <p class="shorts-hint">${hasFrame ? "重出首帧会把当前首帧留在候选里，随时可以切回。" : "这一镜还没有首帧。"}每张都会调用 Seedream 并计费。</p>
      <ul class="shorts-checklist">
        <li class="is-info"><span>1 张</span><p>直接替换当前首帧，适合小改。</p></li>
        <li class="is-info"><span>2–4 张</span><p>按项目画风的色板打分，默认选分最高的一张，其余留在候选条里。</p></li>
      </ul>
    </div>`,
    foot: `<span class="spacer"></span>
      <button class="button button-ghost" type="button" data-close-modal="1">取消</button>
      <button class="button button-ghost" type="button" data-action="gen-image-count" data-shot="${escapeAttr(shotId)}" data-count="1">1 张</button>
      <button class="button button-ghost" type="button" data-action="gen-image-count" data-shot="${escapeAttr(shotId)}" data-count="2">2 张</button>
      <button class="button button-accent" type="button" data-action="gen-image-count" data-shot="${escapeAttr(shotId)}" data-count="4">4 张</button>`,
  });
}

async function selectShotImage(shotId, imageId) {
  if (!state.project || !shotId || !imageId || state.busy) return;
  const projectId = state.project.id;
  try {
    const data = await api(
      `/api/shorts/${encodeURIComponent(projectId)}/shots/${encodeURIComponent(shotId)}/select-image`,
      { method: "POST", body: { imageId } },
    );
    if (!state.project || state.project.id !== projectId) return;
    state.project = data.project;
    invalidatePreflight();
    renderWork();
    toast(`${shotId.toUpperCase()} 已换首帧`, "success");
  } catch (error) {
    toast(`换首帧失败：${error.message}`, "error");
  }
}

async function changeTake(action, shotId, takeId) {
  if (!state.project || !shotId || !takeId || state.busy) return;
  const endpoint = { "take-primary": "primary", "take-trash": "trash", "take-restore": "restore" }[action];
  if (!endpoint) return;
  if (endpoint === "trash" && !window.confirm("把这条 Take 放进回收站？影像仍在影像库里，可以还原。")) return;
  const projectId = state.project.id;
  try {
    const data = await api(
      `/api/shorts/${encodeURIComponent(projectId)}/shots/${encodeURIComponent(shotId)}/takes/${endpoint}`,
      { method: "POST", body: { takeId } },
    );
    if (!state.project || state.project.id !== projectId) return;
    state.project = data.project;
    invalidatePreflight();
    renderWork();
    toast(endpoint === "primary" ? "已设为主片，重新合成后生效" : endpoint === "trash" ? "已放进回收站" : "已还原", "success");
  } catch (error) {
    toast(`Take 操作失败：${error.message}`, "error");
  }
}

async function openCheckModal() {
  await flushSave();
  const stage = stageForTab(state.tab);
  let report = currentPreflight(stage);
  if (!report) report = await loadPreflight(stage, false);
  if (!report) {
    toast("体检还没回来，稍后再试", "error");
    return;
  }
  const stageLabel = stage === "script" ? "脚本" : stage === "generation" ? "生成前" : "发布前";
  const groups = [
    ["error", "阻断"],
    ["warning", "提醒"],
    ["info", "说明"],
  ];
  const sections = groups
    .map(([level, label]) => {
      const items = (report.issues || []).filter((item) => item.level === level);
      if (!items.length) return "";
      return `<section class="shorts-check-group is-${level}"><h4>${label} · ${items.length}</h4>${renderIssueList(items)}</section>`;
    })
    .join("");
  openModal({
    kicker: "PREFLIGHT / 体检",
    title: `${stageLabel}体检单`,
    body: `<div class="shorts-check-modal">
      <div class="shorts-check-banner${report.ok ? " is-ok" : " is-error"}"><span>${preflightPill(report)}</span><p>${report.ok ? "这一阶段没有阻断项。" : "阻断项处理完再往下走，能省掉一次废片。"}</p></div>
      ${sections || '<p class="shorts-hint">没有需要处理的条目。</p>'}
    </div>`,
    foot: `<span class="spacer"></span><button class="button button-ghost" type="button" data-close-modal="1">关闭</button><button class="button button-ghost" type="button" data-action="refresh-check">重新体检 ↻</button>`,
  });
}

async function generateShotVideo(shotId) {
  if (!state.project || !shotId || state.busy) return;
  await flushSave();
  if (!state.project) return;
  const projectId = state.project.id;
  setBusy(true);
  try {
    const data = await api(
      `/api/shorts/${encodeURIComponent(projectId)}/shots/${encodeURIComponent(shotId)}/video`,
      { method: "POST", body: {} },
    );
    if (!state.project || state.project.id !== projectId) return;
    state.project = data.project;
    invalidatePreflight();
    refreshCosts();
    renderWork();
    schedulePoll(1800);
    toast(`${shotId.toUpperCase()} 已创建视频任务`, "success");
  } finally {
    setBusy(false);
  }
}

async function generateAllImages() {
  if (!state.project || state.busy) return;
  await flushSave();
  const pending = (state.project.shots || []).filter((shot) => !shot.imageId);
  if (!pending.length) {
    toast("所有镜头都已经有首帧了", "info");
    return;
  }
  if (!window.confirm(`将生成 ${pending.length} 张首帧，每张都会调用 Seedream 并计费。继续？`)) return;
  const projectId = state.project.id;
  setBusy(true);
  try {
    for (let index = 0; index < pending.length; index += 1) {
      const shot = pending[index];
      setBatchStatus(`生成首帧 ${index + 1}/${pending.length} · ${shot.id.toUpperCase()}`);
      const data = await api(
        `/api/shorts/${encodeURIComponent(projectId)}/shots/${encodeURIComponent(shot.id)}/image`,
        { method: "POST", body: { count: 1 } },
      );
      if (!state.project || state.project.id !== projectId) return;
      state.project = data.project;
      invalidatePreflight();
      renderWork();
    }
    await refreshCosts();
    toast(`${pending.length} 张首帧完成`, "success");
  } catch (error) {
    toast(`批量出图中断：${error.message}`, "error");
  } finally {
    setBusy(false);
    setBatchStatus("");
  }
}

async function generateAllVideos() {
  if (!state.project || state.busy) return;
  await flushSave();
  const pending = (state.project.shots || []).filter(
    (shot) => shot.imageId && shot.status !== "succeeded" && !PENDING_STATUS.has(shot.status),
  );
  if (!pending.length) {
    toast("没有可生成的镜头（缺首帧或已经在生成）", "info");
    return;
  }
  const seconds = pending.reduce((sum, shot) => sum + Number(shot.duration || 5), 0);
  if (!window.confirm(`将创建 ${pending.length} 条视频任务，共约 ${seconds} 秒，按 Seedance 用量计费。继续？`)) return;
  const projectId = state.project.id;
  setBusy(true);
  try {
    for (let index = 0; index < pending.length; index += 1) {
      const shot = pending[index];
      setBatchStatus(`创建视频任务 ${index + 1}/${pending.length} · ${shot.id.toUpperCase()}`);
      const data = await api(
        `/api/shorts/${encodeURIComponent(projectId)}/shots/${encodeURIComponent(shot.id)}/video`,
        { method: "POST", body: {} },
      );
      if (!state.project || state.project.id !== projectId) return;
      state.project = data.project;
      renderWork();
    }
    schedulePoll(1600);
    invalidatePreflight();
    await refreshCosts();
    toast("视频任务已排队；页面会自动刷新状态", "success");
  } catch (error) {
    toast(`批量生成中断：${error.message}`, "error");
  } finally {
    setBusy(false);
    setBatchStatus("");
  }
}

function setBatchStatus(message) {
  const el = $("#batch-status");
  if (el) el.textContent = message;
}

async function pollNow(manual = false) {
  if (!state.project) return;
  const projectId = state.project.id;
  const pendingBefore = (state.project.shots || []).filter((shot) => PENDING_STATUS.has(shot.status)).length;
  try {
    const data = await api(`/api/shorts/${encodeURIComponent(projectId)}/poll`, { method: "POST", body: {} });
    if (!state.project || state.project.id !== projectId) return;
    const active = document.activeElement;
    const typing = active && active.closest && active.closest("[data-shot-field],[data-project-field]");
    if (typing) {
      // 用户正在改字/改时长：只把后台状态合进来，别用旧文本覆盖输入框。
      const incoming = new Map((data.project.shots || []).map((shot) => [String(shot.id), shot]));
      for (const shot of state.project.shots || []) {
        const fresh = incoming.get(String(shot.id));
        if (!fresh) continue;
        for (const key of ["status", "taskId", "imageId", "imageUrl", "thumbUrl", "videoId", "videoUrl", "videoFile", "error", "takes", "imageCandidates", "durationNote", "durationFits", "speechSeconds", "floorSeconds"]) {
          shot[key] = fresh[key];
        }
      }
      state.project.status = data.project.status;
      state.project.stats = data.project.stats;
    } else {
      state.project = data.project;
    }
    const pendingAfter = (data.project.shots || []).filter((shot) => PENDING_STATUS.has(shot.status)).length;
    if (pendingAfter !== pendingBefore) invalidatePreflight();
    if (!typing && state.tab === "shots") renderWork();
    if (manual) toast("状态已刷新", "success");
  } catch (error) {
    if (manual) toast(`刷新失败：${error.message}`, "error");
  } finally {
    schedulePoll();
  }
}

function schedulePoll(delay = 3500) {
  clearTimeout(state.pollTimer);
  if (!state.project) return;
  const pending = (state.project.shots || []).some((shot) => PENDING_STATUS.has(shot.status));
  if (!pending) return;
  state.pollTimer = setTimeout(() => pollNow(false), delay);
}

async function composeProject() {
  if (!state.project || state.busy) return;
  const missing = (state.project.shots || []).filter((shot) => shot.status !== "succeeded");
  if (missing.length) {
    toast(`还有 ${missing.length} 镜没生成完成，不能合成`, "error");
    return;
  }
  await flushSave();
  if (!state.project) return;
  const projectId = state.project.id;
  const subtitleBox = $("#compose-subtitles");
  const subtitles = subtitleBox ? !!subtitleBox.checked : true;
  setBusy(true);
  showWorkingModal("合成成片", "本机 ffmpeg 正在统一画幅、拼接镜头、烧字幕。不会调用云端。");
  try {
    const data = await api(`/api/shorts/${encodeURIComponent(projectId)}/compose`, {
      method: "POST",
      body: { subtitles },
    });
    closeModal();
    if (!state.project || state.project.id !== projectId) return;
    state.project = data.project;
    state.tab = "final";
    invalidatePreflight();
    refreshCosts();
    renderWork();
    await refreshProjects();
    toast("成片合成完成", "success");
  } finally {
    setBusy(false);
  }
}

async function preparePackage(showToast = false) {
  if (!state.project || state.busy) return null;
  await flushSave();
  if (!state.project) return null;
  const projectId = state.project.id;
  setBusy(true);
  try {
    const data = await api(`/api/shorts/${encodeURIComponent(projectId)}/publish/prepare`, {
      method: "POST",
      body: {},
    });
    if (!state.project || state.project.id !== projectId) return null;
    // `/publish/prepare` 返回的是项目平铺对象 + package，不是 {project, package}。
    state.project = data.project || data;
    state.package = data.package || null;
    if (data.preflight) {
      state.preflight = { ...data.preflight, projectId };
    }
    if (state.tab === "publish" || state.tab === "final") renderWork();
    await refreshProjects();
    if (showToast) {
      const counts = preflightCounts(data.preflight);
      if (counts.errors) toast(`发布包已生成，但体检有 ${counts.errors} 个阻断项`, "error");
      else toast("发布包已生成：视频、封面、文案都在文件夹里", "success");
    }
    return data;
  } finally {
    setBusy(false);
  }
}

/* --------------------------------------------------------------------------
   publishing
   -------------------------------------------------------------------------- */
async function refreshPublishStatus() {
  const data = await api("/api/publish/status");
  state.publishStatus = data;
  return data;
}

async function startBilibiliLogin() {
  if (state.busy) return;
  try {
    const session = await api("/api/publish/bilibili/login/start", { method: "POST", body: {} });
    openModal({
      kicker: "BILIBILI LOGIN",
      title: "用 B 站 App 扫一扫",
      body: `<div class="shorts-qr-wrap">
        <div class="shorts-qr" id="login-qr"></div>
        <div class="shorts-qr-state" id="login-state"><b>等待扫码</b><span>打开哔哩哔哩 App → 我的 → 扫一扫</span></div>
        <a class="shorts-login-link" href="${escapeAttr(session.url)}" target="_blank" rel="noopener">二维码显示不出来？在浏览器打开登录页 ↗</a>
      </div>`,
    });
    renderQr(session.url);
    pollBilibiliLogin(session.key);
  } catch (error) {
    toast(`B 站登录启动失败：${error.message}`, "error");
  }
}

function renderQr(url) {
  const box = $("#login-qr");
  if (!box) return;
  try {
    const qr = qrcode(0, "M");
    qr.addData(url, "Byte");
    qr.make();
    box.innerHTML = qr.createSvgTag(6, 4);
  } catch (error) {
    box.innerHTML = '<span class="shorts-hint">二维码生成失败，请用下面的链接。</span>';
  }
}

function pollBilibiliLogin(key) {
  clearInterval(state.loginTimer);
  let attempts = 0;
  state.loginTimer = setInterval(async () => {
    attempts += 1;
    if (attempts > 100) {
      clearInterval(state.loginTimer);
      updateLoginState("expired", "二维码已过期", "关掉弹窗重新生成。");
      return;
    }
    try {
      const data = await api("/api/publish/bilibili/login/poll", {
        method: "POST",
        body: { key },
      });
      if (data.status === "ok") {
        clearInterval(state.loginTimer);
        updateLoginState("ok", "登录成功", data.name || "B 站账号已写入本机");
        await refreshPublishStatus();
        renderChannelChip();
        setTimeout(() => {
          closeModal();
          renderWork();
          toast(`B 站已登录：${data.name || "账号"}`, "success");
        }, 900);
      } else if (data.status === "scanned") {
        updateLoginState("scanned", "已扫码", "请在手机上点「确认登录」。");
      } else if (data.status === "expired") {
        clearInterval(state.loginTimer);
        updateLoginState("expired", "二维码已过期", "关掉弹窗重新生成。");
      } else {
        updateLoginState("waiting", "等待扫码", "打开哔哩哔哩 App → 我的 → 扫一扫");
      }
    } catch (error) {
      clearInterval(state.loginTimer);
      updateLoginState("error", "轮询失败", error.message);
    }
  }, 1800);
}

function updateLoginState(kind, title, detail) {
  const box = $("#login-state");
  if (!box) return;
  box.className = `shorts-qr-state${kind === "ok" ? " is-ok" : kind === "error" || kind === "expired" ? " is-error" : ""}`;
  box.innerHTML = `<b>${escapeHtml(title)}</b><span>${escapeHtml(detail)}</span>`;
}

async function publishBilibili() {
  if (!state.project || state.busy) return;
  const confirmBox = $("#publish-bili-confirm");
  if (!confirmBox?.checked) {
    toast("先勾选「我确认用当前账号发布」", "error");
    return;
  }
  const title = $("#publish-title")?.value.trim() || state.project.title;
  const description = $("#publish-desc")?.value.trim() || "";
  const tags = ($("#publish-tags")?.value || "")
    .split(/[,，、;；\s]+/)
    .map((item) => item.trim())
    .filter(Boolean);
  await flushSave();
  if (!state.project) return;
  const projectId = state.project.id;
  const report = await loadPreflight("delivery", false);
  if (report && !report.ok) {
    await openCheckModal();
    toast("发布前体检有阻断项，先处理再投", "error");
    return;
  }
  setBusy(true);
  showWorkingModal("正在投稿到 B 站", "先上传视频，再写稿件信息。几十秒到几分钟，取决于视频大小；请不要关闭页面。");
  try {
    const data = await api(`/api/shorts/${encodeURIComponent(projectId)}/publish/bilibili`, {
      method: "POST",
      body: { confirm: true, title, description, tags },
    });
    closeModal();
    if (!state.project || state.project.id !== projectId) return;
    state.project = data.project;
    renderWork();
    await refreshProjects();
    const result = data.result || {};
    toast(result.url ? `投稿成功：${result.bvid}` : "投稿成功", "success");
  } finally {
    setBusy(false);
  }
}

async function douyinOpenFlow() {
  if (!state.project || state.busy) return;
  const projectId = state.project.id;
  const editedText = $("#douyin-text")?.value.trim() || "";
  const prepared = await preparePackage(false);
  if (!state.project || state.project.id !== projectId) return;
  const texts = prepared?.package?.texts || {};
  const content = editedText || texts.douyinText || [state.project.caption || "", (state.project.hashtags || []).map((tag) => `#${tag}`).join(" ")].join(" ").trim();
  await copyText(content, "抖音文案");
  await api("/api/publish/open-page", { method: "POST", body: { platform: "douyin" } });
  toast("发布包已就绪，文案已复制，创作者中心已打开", "success");
}

async function saveDouyinToken() {
  const token = $("#douyin-token")?.value.trim() || "";
  const openId = $("#douyin-openid")?.value.trim() || "";
  if (!token || !openId) {
    toast("access_token 和 open_id 都要填", "error");
    return;
  }
  try {
    await api("/api/publish/douyin", {
      method: "PUT",
      body: { accessToken: token, openId },
    });
    await refreshPublishStatus();
    renderWork();
    renderChannelChip();
    toast("抖音开放平台凭证已保存（只存在本机）", "success");
  } catch (error) {
    toast(`保存失败：${error.message}`, "error");
  }
}

async function publishDouyinApi() {
  if (!state.project || state.busy) return;
  if (!$("#douyin-api-confirm")?.checked) {
    toast("先勾选「确认通过 API 发布」", "error");
    return;
  }
  const text = $("#douyin-text")?.value.trim() || state.project.caption || "";
  const projectId = state.project.id;
  setBusy(true);
  showWorkingModal("正在通过开放平台发布", "上传视频并创建作品。只有已开通 video.create.bind 的应用可用。");
  try {
    const data = await api(`/api/shorts/${encodeURIComponent(projectId)}/publish/douyin`, {
      method: "POST",
      body: { confirm: true, text },
    });
    closeModal();
    if (!state.project || state.project.id !== projectId) return;
    state.project = data.project;
    renderWork();
    await refreshProjects();
    toast(`抖音作品已创建：${data.result?.itemId || "已提交"}`, "success");
  } finally {
    setBusy(false);
  }
}

/* --------------------------------------------------------------------------
   modal
   -------------------------------------------------------------------------- */
function openModal({ kicker = "ACTION", title = "操作", body = "", foot = "" }) {
  const layer = $("#modal-layer");
  if (!layer) return;
  $("#modal-kicker").textContent = kicker;
  $("#modal-title").textContent = title;
  $("#modal-body").innerHTML = body;
  $("#modal-foot").innerHTML = foot;
  layer.hidden = false;
  document.body.classList.add("shorts-modal-open");
}

function closeModal() {
  const layer = $("#modal-layer");
  if (!layer) return;
  layer.hidden = true;
  document.body.classList.remove("shorts-modal-open");
  clearInterval(state.loginTimer);
  state.loginTimer = null;
}

function showWorkingModal(title, detail) {
  openModal({
    kicker: "WORKING",
    title,
    body: `<div class="shorts-working"><span class="shorts-spinner"></span><span>${escapeHtml(detail)}</span></div>`,
    foot: '<span class="spacer"></span><button class="button button-ghost" type="button" data-close-modal="1">收起</button>',
  });
}

document.addEventListener("DOMContentLoaded", boot);
