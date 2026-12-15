/* ui module — split from the former app.js. Maintain this file directly. */
import { $, escapeAttr, escapeHtml } from "./utils.js";
import { IMG2IMG_STYLE, IMG2IMG_STYLE_NOTE, api, state } from "./store.js";
import { renderTaxonomy } from "./library.js";

export function toast(message, type = "info", duration = 3400) {
  const root = $("#toast-root");
  if (!root) return;
  const el = document.createElement("div");
  el.className = `toast${type === "success" ? " is-success" : type === "error" ? " is-error" : ""}`;
  el.textContent = message;
  root.appendChild(el);
  window.setTimeout(() => {
    el.classList.add("is-leaving");
    window.setTimeout(() => el.remove(), 240);
  }, duration);
}

export function openModal({ kicker = "BANZHUAN DRAMA STUDIO", title, lede = "", body = "", footer = "", wide = false, narrow = false, onMount = null, onClose = null }) {
  closeModal();
  state.lastFocused = document.activeElement;
  const root = $("#modal-root");
  root.innerHTML = `
    <div class="modal-layer">
      <div class="modal-backdrop" data-modal-backdrop="1"></div>
      <section class="modal${wide ? " modal-wide" : ""}${narrow ? " modal-narrow" : ""}" role="dialog" aria-modal="true" aria-labelledby="modal-title">
        <header class="modal-head">
          <div>
            <p class="eyebrow">${escapeHtml(kicker)}</p>
            <h2 id="modal-title">${escapeHtml(title || "")}</h2>
            ${lede ? `<p class="lede">${escapeHtml(lede)}</p>` : ""}
          </div>
          <button type="button" class="modal-close" data-modal-close="1" aria-label="关闭">×</button>
        </header>
        <div class="modal-body">${body}</div>
        ${footer ? `<footer class="modal-foot">${footer}</footer>` : ""}
      </section>
    </div>`;
  const layer = $(".modal-layer", root);
  void layer.offsetWidth;
  layer.classList.add("is-open");
  state.modalCleanup = typeof onClose === "function" ? onClose : null;
  if (typeof onMount === "function") onMount(layer);
  window.setTimeout(() => {
    const candidates = Array.from(layer.querySelectorAll(
      ".modal-body input:not([type=hidden]), .modal-body textarea, .modal-body select, .modal-foot .button"
    ));
    const focusable = candidates.find((element) => element.offsetParent !== null);
    if (focusable) focusable.focus();
    else $(".modal-close", layer)?.focus();
  }, 60);
  return layer;
}

export function closeModal() {
  const root = $("#modal-root");
  if (!root || !root.firstElementChild) return;
  const cleanup = state.modalCleanup;
  state.modalCleanup = null;
  root.innerHTML = "";
  if (cleanup) cleanup();
  const focusTarget = state.lastFocused;
  state.lastFocused = null;
  if (focusTarget && typeof focusTarget.focus === "function" && document.contains(focusTarget)) {
    try { focusTarget.focus({ preventScroll: true }); } catch { /* noop */ }
  }
}

export function confirmDialog({ kicker = "CONFIRM", title, message, confirmLabel = "确认", cancelLabel = "取消", danger = false }) {
  return new Promise((resolve) => {
    let settled = false;
    const finish = (value) => {
      if (!settled) {
        settled = true;
        resolve(value);
      }
    };
    openModal({
      kicker,
      title,
      body: `<p class="confirm-copy">${message}</p>`,
      footer: `
        <span class="foot-note">这一步会修改本地文件。</span>
        <div class="modal-foot-actions">
          <button type="button" class="button button-ghost" data-modal-close="1">${escapeHtml(cancelLabel)}</button>
          <button type="button" class="button button-accent" id="confirm-yes" style="${danger ? "background:#9c3d2b;border-color:#9c3d2b;color:#f1eadb;" : ""}">${escapeHtml(confirmLabel)}</button>
        </div>`,
      narrow: true,
      onClose: () => finish(false),
      onMount: (layer) => {
        $("#confirm-yes", layer)?.addEventListener("click", () => {
          finish(true);
          closeModal();
        });
      },
    });
  });
}

export function showBootError(error) {
  const screen = $("#boot-screen");
  if (!screen) return;
  screen.classList.add("is-error");
  screen.querySelector("h1").textContent = "工坊没有亮起来";
  $("#boot-message").textContent = error?.message || "无法连接本地服务。";
  const button = document.createElement("button");
  button.type = "button";
  button.className = "button button-ghost";
  button.textContent = "重新尝试";
  button.style.marginTop = "18px";
  button.addEventListener("click", () => window.location.reload());
  screen.appendChild(button);
}

export function hideBoot() {
  const screen = $("#boot-screen");
  if (!screen) return;
  state.booted = true;
  screen.classList.add("is-hidden");
  window.setTimeout(() => screen.remove(), 600);
}

export async function refreshBootstrap() {
  const data = await api("/api/bootstrap");
  state.taxonomy = data.taxonomy?.dimensions || [];
  state.styles = data.styles || [];
  state.directorStyles = data.directorStyles || [];
  state.tones = data.tones || [];
  state.voiceEngines = data.voiceEngines || [];
  state.settings = data.settings || {};
  const profileBadge = $("#profile-badge");
  if (profileBadge && data.profile) {
    profileBadge.textContent = String(data.profile.id || "local").toUpperCase();
    profileBadge.title = `${data.profile.label || ""} · ${data.profile.vault || ""}`;
    profileBadge.dataset.profile = data.profile.id || "local";
  }
  state.stats = data.stats || {};
  fillStyleSelects();
  fillDirectorSelects();
  fillToneSelects();
  renderGlobalStats();
  applySettingsToUI();
  setTimeout(() => maybeShowOnboarding(data.onboarding), 350);
}

export function maybeShowOnboarding(info) {
  if (!info?.needed || state.onboardingShown) return;
  state.onboardingShown = true;
  const steps = info.steps || [];
  openModal({
    kicker: "FIRST RUN / 第一次打开",
    title: "欢迎进工坊",
    lede: "这是一套本地工作台：文本模型拆解，图片/视频供应商生成，ffmpeg 合成。不会自动发布，也不会把私用素材打进交付包。",
    body: `<div class="onboarding-list">${steps.map((step, index) => `<article class="onboarding-step"><span>${String(index + 1).padStart(2, "0")}</span><div><b>${escapeHtml(step.title || "")}</b><p>${escapeHtml(step.body || "")}</p></div></article>`).join("")}</div><p class="field-hint">第一次启动会生成示例提示词和人物卡；不消耗模型额度。配好 Key 后，建议先用一个小项目跑通「节拍 → 分镜 → 质量门禁」再批量生成。</p>`,
    wide: true,
    footer: `<span class="foot-note">Key 只保存在本机 vault；交付包不包含 vault</span><div class="modal-foot-actions"><button type="button" class="button button-ghost" id="onboarding-later">稍后再说</button><button type="button" class="button button-accent" id="onboarding-start">开始使用</button></div>`,
    onMount: (layer) => {
      const finish = async (complete) => {
        if (complete) {
          try {
            await api("/api/onboarding", { method: "POST", body: {} });
          } catch (error) {
            toast(error.message, "error", 5000);
          }
        }
        closeModal();
      };
      $("#onboarding-later", layer)?.addEventListener("click", () => finish(false));
      $("#onboarding-start", layer)?.addEventListener("click", () => finish(true));
    },
  });
}

export function styleLabel(key) {
  if (key === IMG2IMG_STYLE.key) return IMG2IMG_STYLE.label;
  const found = (state.styles || []).find((item) => item.key === key);
  return found?.label || key || "";
}

export function stylePreset(key) {
  if (key === IMG2IMG_STYLE.key) {
    return { key: IMG2IMG_STYLE.key, label: IMG2IMG_STYLE.label, visual: "", character: "", negative: "", note: IMG2IMG_STYLE_NOTE };
  }
  return (state.styles || []).find((item) => item.key === key) || null;
}

export const STYLE_WORD_MARKERS = [
  "2.5D 半写实", "2.5D", "2.5d", "写实电影感", "写实电影", "写实风格", "写实画风",
  "写实风", "写实", "真人比例", "真人风格", "真人质感", "真人", "照片写实", "照片",
  "摄影", "胶片颗粒", "胶片", "半写实", "拟真", "国漫半厚涂", "国漫", "半厚涂",
  "日系赛璐璐", "日漫", "日系", "赛璐璐", "韩漫", "条漫", "厚涂", "三渲二", "次世代",
  "3D 国漫", "3D", "三维", "水墨", "工笔", "宣纸", "墨色", "连环画", "复古", "Q 版",
  "Q版", "沙雕", "二头身", "二次元", "卡通", "动画风", "插画风", "美式", "素描",
  "线稿", "平涂", "磨皮", "塑料感", "电影感", "画风",
];

export const COMPOSITION_PHRASES = [
  "半身像（腰部以上），不要全身和鞋子",
  "半身像（腰部以上）",
  "不要全身和鞋子",
  "半身像",
  "不要全身",
  "干净中性灰或奶油背景",
  "干净浅灰或奶油背景",
  "干净的中性灰背景",
  "干净中性灰背景",
  "浅灰或奶油背景",
  "奶油背景",
  "柔和暖棚光加轮廓光",
  "柔和棚光加轮廓光",
  "柔和棚拍光",
  "干净背景",
];

export function stripCompositionText(text) {
  let value = String(text || "");
  for (const phrase of COMPOSITION_PHRASES) value = value.split(phrase).join("");
  return value
    .replace(/[；;，,]{2,}/g, "，")
    .replace(/[：:]\s*[，,、；;]/g, "：")
    .replace(/[，,]\s*。/g, "。")
    .replace(/[；;]\s*。/g, "。")
    .replace(/^[\s；;，,。]+|[\s；;，,]+$/g, "")
    .trim();
}

export function stripStyleWords(text) {
  let value = String(text || "");
  if (!value) return "";
  for (const marker of STYLE_WORD_MARKERS) value = value.split(marker).join("");
  value = value.replace(/[ \t]+/g, " ");
  value = value.replace(/[，,、；;：:]{2,}/g, "，");
  value = value.replace(/^[\s，,、；;：:·\-—]+/, "");
  value = value.replace(/[\s，,、；;：:·\-—]+$/, "");
  return value.trim();
}

export function cleanLookPart(value) {
  return stripStyleWords(String(value || "")).trim().replace(/^[，,。；; ]+|[，,。；; ]+$/g, "");
}

export const BODY_MARKERS = [
  "身高", "体重", "体型", "体态", "身材", "三围", "肩宽", "肩膀", "肩背",
  "胸围", "罩杯", "胸部", "腰围", "腰身", "腰肢", "胯", "臀", "腿长",
  "大腿", "小腿", "手臂", "胳膊", "手指", "脚", "足", "比例",
  "高挑", "矮小", "魁梧", "壮硕", "单薄", "清瘦", "纤瘦", "纤细",
  "丰满", "微胖", "偏瘦", "偏胖", "匀称", "瘦", "胖",
  "cm", "厘米", "公斤", "kg",
];

export const FACE_MARKERS = [
  "脸", "面", "眉", "眼", "鼻", "唇", "嘴", "皮肤", "肤色", "五官",
  "下巴", "下颌", "颧骨", "额头", "耳朵", "耳垂", "瞳", "牙",
];

export const IDENTITY_MARKERS = [
  "少年", "少女", "儿童", "青年", "中年", "老年", "成年", "男性", "女性",
  "男孩", "女孩", "萝莉", "正太",
];

export function normalizeFaceBody(face, body = "") {
  const faceParts = [];
  const bodyParts = [];
  for (const phrase of String(face || "").split(/[，,；;。]/).map((item) => item.trim()).filter(Boolean)) {
    const isBody = BODY_MARKERS.some((marker) => phrase.includes(marker));
    const isFace = FACE_MARKERS.some((marker) => phrase.includes(marker));
    const isIdentity = IDENTITY_MARKERS.some((marker) => phrase.includes(marker));
    (isBody && !isFace && !isIdentity ? bodyParts : faceParts).push(phrase);
  }
  for (const phrase of String(body || "").split(/[，,；;。]/).map((item) => item.trim()).filter(Boolean)) {
    if (!bodyParts.includes(phrase) && !faceParts.includes(phrase)) bodyParts.push(phrase);
  }
  return { face: faceParts.join("，"), body: bodyParts.join("，") };
}

export function composeOutfit(card) {
  const parts = [
    cleanLookPart(card?.outfitTop),
    cleanLookPart(card?.outfitBottom),
    cleanLookPart(card?.socks),
    cleanLookPart(card?.shoes),
    cleanLookPart(card?.accessories),
  ].filter(Boolean);
  return parts.length ? parts.join("，") : cleanLookPart(card?.outfit);
}

export function composeLook(card) {
  const normalized = normalizeFaceBody(cleanLookPart(card?.face), cleanLookPart(card?.body));
  const face = normalized.face;
  const hair = cleanLookPart(card?.hair);
  const body = normalized.body;
  const outfit = composeOutfit(card);
  if (!face && !hair && !body) return "";
  const head = [hair, outfit, face].filter(Boolean).join("，");
  if (body) return head ? `${head}。${body}` : body;
  return head;
}

export const NON_VISUAL_MARKERS = [
  "不显眼", "扔进人群", "丢进人群", "普通", "被绑后", "被绑架后", "衣着略显凌乱",
  "略显凌乱", "刚高中毕业", "从小一起长大", "吐槽", "内心戏", "表面怂", "遇到危机",
];

export function legacyVisual(text) {
  const kept = [];
  for (const phrase of String(text || "").split(/[，,；;。]/)) {
    const trimmed = phrase.trim();
    if (!trimmed) continue;
    const visual = trimmed
      .split(/但是|但|不过|只是|而且|并且/)
      .map((chunk) => chunk.trim())
      .filter((chunk) => chunk && !NON_VISUAL_MARKERS.some((marker) => chunk.includes(marker)))
      .join("")
      .trim();
    if (visual) kept.push(visual);
  }
  return kept.join("，");
}

export function lookText(card) {
  const composed = composeLook(card);
  if (composed) return composed;
  let legacy = legacyVisual(cleanLookPart(card?.appearance));
  const outfit = legacyVisual(cleanLookPart(card?.outfit));
  if (outfit && !legacy.includes(outfit)) legacy = legacy ? `${legacy}，${outfit}` : outfit;
  return legacy;
}

export function imageStyleKey(image, card) {
  return image?.styleKey || card?.styleKey || "";
}

export function characterStyleCounts(card) {
  const counts = new Map();
  for (const image of card?.images || []) {
    const key = imageStyleKey(image, card);
    if (!key) continue;
    counts.set(key, (counts.get(key) || 0) + 1);
  }
  return [...counts.entries()]
    .sort((a, b) => b[1] - a[1])
    .map(([key, count]) => ({ key, label: styleLabel(key) || "未标画风", count }));
}

export function fillStyleSelects() {
  const styles = state.styles || [];
  if (!styles.length) return;
  for (const selector of ["#film-style-key", "#source-style-key"]) {
    const select = $(selector);
    if (!select) continue;
    const current = select.value;
    select.innerHTML = styles.map((item) => (
      `<option value="${escapeAttr(item.key)}" title="${escapeAttr(item.note || "")}">${escapeHtml(item.label)}</option>`
    )).join("");
    select.value = current && styles.some((item) => item.key === current) ? current : styles[0].key;
  }
}

export function fillDirectorSelects() {
  const select = $("#film-director-key");
  if (!select) return;
  const styles = state.directorStyles || [];
  const current = select.value || state.film.episode?.settings?.directorStyle || "";
  select.innerHTML = `<option value="">不指定（沿用画风预设）</option>` + styles.map((item) => (
    `<option value="${escapeAttr(item.key)}" title="${escapeAttr(item.core || "")}">${escapeHtml(item.label)}${item.english ? ` · ${escapeHtml(item.english)}` : ""}</option>`
  )).join("");
  select.value = current && styles.some((item) => item.key === current) ? current : "";
}

export function directorStyleLabel(key) {
  const found = (state.directorStyles || []).find((item) => item.key === key);
  return found?.label || key || "";
}

export function fillToneSelects() {
  const select = $("#film-tone-key");
  if (!select) return;
  const tones = state.tones || [];
  const current = select.value || state.film.episode?.settings?.toneKey || "";
  const known = tones.some((item) => item.key === current);
  const extra = current && !known
    ? `<option value="${escapeAttr(current)}">自定义基调</option>`
    : "";
  select.innerHTML = `<option value="">不启用（旧行为）</option>` + tones.map((item) => (
    `<option value="${escapeAttr(item.key)}" title="${escapeAttr(item.description || "")}">${escapeHtml(item.label)}</option>`
  )).join("") + extra;
  select.value = known || (current && !known) ? current : "";
}

export function toneLabel(key) {
  const found = (state.tones || []).find((item) => item.key === key);
  return found?.label || key || "";
}

export function tonePreset(key) {
  return (state.tones || []).find((item) => item.key === key) || null;
}

export async function refreshStats() {
  try {
    state.stats = await api("/api/stats");
    renderGlobalStats();
    if (state.view === "taxonomy") renderTaxonomy();
  } catch (error) {
    console.warn("stats refresh failed", error);
  }
}

export function renderGlobalStats() {
  const stats = state.stats || {};
  $("#global-count").textContent = stats.prompts ?? "—";
  const deskAll = $('[data-filter-scope="desk"] [data-quick="all"] span');
  const archiveAll = $('[data-filter-scope="archive"] [data-quick="all"] span');
  if (deskAll) deskAll.textContent = stats.prompts ?? "—";
  if (archiveAll) archiveAll.textContent = stats.images ?? "—";
  const pulse = $("#pulse-dot");
  pulse.classList.toggle("is-error", Array.isArray(stats.errors) && stats.errors.length > 0);
  titleCounts(stats);
}

export function titleCounts(stats) {
  document.title = `板砖漫剧工坊 · ${stats.prompts ?? 0} 条提示词 / ${stats.images ?? 0} 张影像`;
}

export function hasMediaKey(settings = state.settings) {
  return Boolean(settings?.hasPlanKey || settings?.hasApiKey);
}

export function applySettingsToUI() {
  const settings = state.settings || {};
  const provider = $("#provider-state");
  const dot = $(".provider-dot", provider);
  const label = $("span:last-child", provider);
  const planReady = Boolean(settings.hasPlanKey && settings.preferPlan);
  provider.classList.toggle("is-off", !hasMediaKey(settings));
  provider.title = planReady
    ? `套餐 Key 优先 · 来源：${settings.planKeySource || "本机设置"}`
    : settings.hasApiKey
      ? `普通 Key · 来源：${settings.keySource || "本机设置"}`
      : "没有配置图像/视频 Key";
  if (label) label.textContent = planReady ? "PLAN READY" : settings.hasApiKey ? "ARK READY" : "NO KEY";
  populateModelSelect();
  updateFilmTextHint();
  const keyText = $("#storage-key");
  if (keyText) keyText.textContent = settings.hasApiKey ? "已配置" : "未配置";
  const vaultPath = $("#vault-path");
  if (vaultPath) vaultPath.textContent = settings.vaultPath || "—";
}

export function populateModelSelect() {
  const select = $("#gen-model");
  if (!select || !state.settings) return;
  const models = [...new Set((state.settings.models?.image || [state.settings.imageModel]).filter(Boolean))];
  const current = select.value;
  select.innerHTML = models.map((model) => `<option value="${escapeAttr(model)}">${escapeHtml(model)}</option>`).join("");
  const desired = current && models.includes(current) ? current : state.settings.imageModel || models[0];
  if (desired) select.value = desired;
}

export function filmTextReady(settings = state.settings) {
  if (!settings) return false;
  return settings.textProvider === "deepseek" ? Boolean(settings.hasDeepseekKey) : Boolean(settings.hasApiKey);
}

export function updateFilmTextHint() {
  const hint = $("#film-text-model-hint");
  if (!hint) return;
  const settings = state.settings || {};
  if (settings.textProvider === "deepseek") {
    const model = settings.deepseekModel || "deepseek-flash";
    hint.textContent = `DEEPSEEK · ${model}${settings.hasDeepseekKey ? "" : " · 未配置 KEY"}`;
  } else {
    const model = settings.textModel || "ARK TEXT";
    hint.textContent = `ARK · ${model}${settings.hasApiKey ? "" : " · 未配置 KEY"}`;
  }
  const warning = $("#film-key-warning");
  if (warning) {
    warning.textContent = settings.credentialWarning || "";
    warning.hidden = !settings.credentialWarning;
  }
}
