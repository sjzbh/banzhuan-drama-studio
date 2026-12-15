/* shorts-ui — split from the former shorts.js. */
import { $, PENDING_STATUS, STAGE_BY_TAB, api, escapeAttr, escapeHtml, fmtTime, projectById, projectStatusLabel, shotStatusLabel, state, statusClass, toast } from "./shorts-store.js";
import { bindEvents, flushSave, refreshPublishStatus, schedulePoll } from "./shorts-events.js";

export async function boot() {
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

export function fillNewForm() {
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

export function renderChannelChip() {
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

export function renderProjectList() {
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

export function showEmpty() {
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

export async function openProject(id, options = {}) {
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

export function pickTab(project) {
  if (!project) return "script";
  if (project.finalUrl && project.finalFile) return "final";
  if ((project.shots || []).length) return "shots";
  return "script";
}

export function renderWork() {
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

export function renderTabContent() {
  if (state.tab === "shots") return renderShotsPanel();
  if (state.tab === "final") return renderFinalPanel();
  if (state.tab === "publish") return renderPublishPanel();
  return renderScriptPanel();
}

export function stageForTab(tab) {
  return STAGE_BY_TAB[tab] || "script";
}

export function currentPreflight(stage) {
  const report = state.preflight;
  if (!report || !state.project) return null;
  if (String(report.projectId || "") !== String(state.project.id)) return null;
  if (String(report.stage || "") !== String(stage)) return null;
  return report;
}

export function preflightCounts(report) {
  if (!report) return { errors: 0, warnings: 0, infos: 0 };
  const counts = report.counts || {};
  return {
    errors: Number(counts.errors || 0),
    warnings: Number(counts.warnings || 0),
    infos: Number(counts.infos || 0),
  };
}

export function preflightPill(report) {
  if (!report) return '<span class="shorts-check-pill">待体检</span>';
  const counts = preflightCounts(report);
  if (counts.errors) return `<span class="shorts-check-pill is-error">${counts.errors} 个阻断</span>`;
  if (counts.warnings) return `<span class="shorts-check-pill is-warn">${counts.warnings} 个提醒</span>`;
  return '<span class="shorts-check-pill is-ok">体检通过</span>';
}

export function schedulePreflight() {
  if (!state.project || state.busy) return;
  const stage = stageForTab(state.tab);
  if (!stage) return;
  const key = `${state.project.id}:${stage}`;
  if (state.preflightLoading === key || currentPreflight(stage)) return;
  setTimeout(() => loadPreflight(stage, true), 60);
}

export async function loadPreflight(stage, silent = true) {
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

export function invalidatePreflight() {
  state.preflight = null;
  state.preflightLoading = "";
}

export async function refreshCosts(render = false) {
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

export function checkIssues(report, shotId = "") {
  const issues = (report && report.issues) || [];
  if (!shotId) return issues;
  return issues.filter((item) => String(item.shotId || "") === String(shotId));
}

export function renderIssueList(issues, emptyText = "没有发现问题。") {
  if (!issues.length) return `<p class="shorts-check-empty">${escapeHtml(emptyText)}</p>`;
  return `<ul class="shorts-checklist">${issues
    .map((item) => {
      const level = ["error", "warning", "info"].includes(item.level) ? item.level : "info";
      const label = level === "error" ? "阻断" : level === "warning" ? "提醒" : "说明";
      return `<li class="is-${level}"><span>${label}</span><p>${escapeHtml(item.message || "")}</p>${item.shotId ? `<em>${escapeHtml(String(item.shotId).toUpperCase())}</em>` : ""}</li>`;
    })
    .join("")}</ul>`;
}

export function renderCheckBanner(stage) {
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

export function renderScriptPanel() {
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

export function renderCastPanel() {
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

export function renderShotsPanel() {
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

export function renderFinalPanel() {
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

export function renderAudioCard(project) {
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

export function renderDeliveryCard(stage) {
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

export function renderPublishPanel() {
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
