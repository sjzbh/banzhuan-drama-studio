/* ==========================================================================
   Banzhuan Drama Studio — local-first prompt + image workbench
   Vanilla ES2022, no build step, no external requests.
   ========================================================================== */

"use strict";

/* --------------------------------------------------------------------------
   0. tiny utilities
   -------------------------------------------------------------------------- */

const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));

function pad(value, length = 2) {
  return String(value ?? 0).padStart(length, "0");
}

function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function escapeAttr(value) {
  return escapeHtml(value);
}

function debounce(fn, wait = 200) {
  let timer = null;
  return (...args) => {
    window.clearTimeout(timer);
    timer = window.setTimeout(() => fn(...args), wait);
  };
}

function formatDate(value, withTime = true) {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value);
  const base = `${date.getFullYear()}.${pad(date.getMonth() + 1)}.${pad(date.getDate())}`;
  return withTime ? `${base} ${pad(date.getHours())}:${pad(date.getMinutes())}` : base;
}

function formatClock() {
  const now = new Date();
  return `${pad(now.getHours())}:${pad(now.getMinutes())}`;
}

function relativeTime(value) {
  if (!value) return "从未修改";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value);
  const delta = Math.max(0, Date.now() - date.getTime());
  if (delta < 60_000) return "刚刚更新";
  if (delta < 3_600_000) return `${Math.floor(delta / 60_000)} 分钟前更新`;
  if (delta < 86_400_000) return `${Math.floor(delta / 3_600_000)} 小时前更新`;
  if (delta < 30 * 86_400_000) return `${Math.floor(delta / 86_400_000)} 天前更新`;
  return `${formatDate(value, false)} 更新`;
}

function clamp(value, min, max) {
  return Math.min(max, Math.max(min, value));
}

function firstCategory(item, dimension) {
  return item?.categories?.[dimension]?.[0] || "";
}

function categoryLine(item, dimensions = ["画风", "人群", "镜头"]) {
  const values = dimensions.map((dimension) => firstCategory(item, dimension)).filter(Boolean);
  return values.join(" · ");
}

function categoryChips(categories, limit = 99) {
  const entries = [];
  for (const [dimension, values] of Object.entries(categories || {})) {
    for (const value of values || []) {
      entries.push({ dimension, value });
      if (entries.length >= limit) break;
    }
    if (entries.length >= limit) break;
  }
  return entries;
}

function copyText(text) {
  if (!text) return Promise.reject(new Error("没有可复制的内容"));
  if (navigator.clipboard && window.isSecureContext) {
    return navigator.clipboard.writeText(text);
  }
  return new Promise((resolve, reject) => {
    const textarea = document.createElement("textarea");
    textarea.value = text;
    textarea.style.position = "fixed";
    textarea.style.opacity = "0";
    document.body.appendChild(textarea);
    textarea.select();
    try {
      document.execCommand("copy");
      resolve();
    } catch (error) {
      reject(error);
    } finally {
      textarea.remove();
    }
  });
}

function tokenEstimate(text) {
  const chinese = (text.match(/[\u3400-\u4dbf\u4e00-\u9fff]/g) || []).length;
  const english = (text.match(/[A-Za-z]+/g) || []).length;
  const punctuation = (text.match(/[^\sA-Za-z0-9\u3400-\u4dbf\u4e00-\u9fff]/g) || []).length;
  return Math.round(chinese * 0.78 + english * 1.3 + punctuation * 0.25);
}

function setBusy(button, busy, label) {
  if (!button) return;
  if (busy) {
    if (!button.dataset.originalHtml) button.dataset.originalHtml = button.innerHTML;
    button.disabled = true;
    button.classList.add("is-loading");
    if (label) button.innerHTML = label;
  } else {
    button.disabled = false;
    button.classList.remove("is-loading");
    if (button.dataset.originalHtml) {
      button.innerHTML = button.dataset.originalHtml;
      delete button.dataset.originalHtml;
    }
  }
}

/* --------------------------------------------------------------------------
   1. API + global state
   -------------------------------------------------------------------------- */

async function api(path, options = {}) {
  const init = { method: options.method || "GET", headers: {} };
  if (options.body !== undefined) {
    init.headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(options.body);
  }
  const response = await fetch(path, init);
  let data = null;
  try {
    data = await response.json();
  } catch {
    data = null;
  }
  if (!response.ok) {
    const error = new Error(data?.error || `请求失败（HTTP ${response.status}）`);
    error.status = response.status;
    error.detail = data?.detail;
    throw error;
  }
  return data;
}

const state = {
  view: "desk",
  libraryTab: "desk",
  taxonomy: [],
  styles: [],
  directorStyles: [],
  tones: [],
  wardrobe: null,
  settings: null,
  stats: {},
  booted: false,
  prompts: {
    q: "",
    sort: "relevance",
    filters: new Set(),
    favorite: false,
    imageOnly: false,
    items: [],
    facets: [],
    total: 0,
    took: 0,
    current: null,
    selectedId: null,
    expanded: new Set(),
    loading: false,
    requestSeq: 0,
    dirty: false,
    saving: false,
    saveTimer: null,
    savePromise: null,
    related: [],
    relatedLoading: false,
    autoSizePromptId: null,
  },
  cast: {
    q: "",
    peopleFilter: new Set(),
    peopleFacets: [],
    items: [],
    total: 0,
    selectedId: null,
    detail: null,
    loaded: false,
    loading: false,
    requestSeq: 0,
    dirty: false,
    saving: false,
    saveTimer: null,
    savePromise: null,
  },
  archive: {
    q: "",
    sort: "newest",
    filters: new Set(),
    favorite: false,
    videoOnly: false,
    items: [],
    facets: [],
    total: 0,
    took: 0,
    detail: null,
    selectedId: null,
    expanded: new Set(),
    loading: false,
    requestSeq: 0,
    promptDirty: false,
    promptSaving: false,
    loaded: false,
  },
  film: {
    episodes: [],
    episode: null,
    loaded: false,
    loading: false,
    busy: false,
    importing: false,
    chapters: [],
    chapterText: "",
    busyLabel: "",
    busyKey: "",
    busySince: 0,
    polling: false,
    pollTimer: null,
    dirty: false,
    styleDirty: false,
    page: 0,
    pageSize: 6,
    stage: "plan",
    cards: {},
    videoPreview: null,
  },
  source: {
    seasons: [],
    current: null,
    files: [],
    loaded: false,
    loading: false,
    busy: false,
    importing: false,
    pollTimer: null,
    mode: "bible",
    chapter: null,
    episodes: [],
    episodeChapter: null,
  },
  assets: {
    items: [],
    summary: null,
    current: null,
    characters: [],
    mode: "edit",
    dragging: null,
    category: "",
    q: "",
    loaded: false,
    loading: false,
  },
  poses: {
    items: [],
    total: 0,
    stats: null,
    comfy: null,
    q: "",
    loaded: false,
    loading: false,
  },
  loras: {
    items: [],
    stats: {},
    trainer: null,
    settings: {},
    comfyDir: "",
    dir: "",
    workbench: null,
    workbenchError: "",
    loaded: false,
    loading: false,
    jobs: [],
  },
  videos: {
    items: [],
    loaded: false,
    loading: false,
  },
  refImageId: null,
  generationBusy: false,
  videoModalTaskId: null,
  videoPoll: null,
  uploadContext: null,
  pendingUpload: null,
  modalCleanup: null,
  lastFocused: null,
};

const ASPECT_TO_SIZE = {
  "1:1": "2048x2048",
  "3:4": "1728x2304",
  "4:3": "2304x1728",
  "16:9": "2560x1440",
  "9:16": "1440x2560",
};

const SEEDREAM_55_MODEL = "doubao-seedream-5-5-261028";
// Img2img-only style: the reference image owns the look.  Not part of the
// project style list (the backend hides it from /api/bootstrap).
const IMG2IMG_STYLE = { key: "original", label: "原图画风" };
const IMG2IMG_STYLE_NOTE = "只用于图生图：不追加预设画风，线条、上色、材质、光影全部跟随参考图。";

const TONE_AXES = [
  { key: "bright", label: "明暗", low: "阴郁", high: "明亮" },
  { key: "energy", label: "能量", low: "静", high: "动" },
  { key: "control", label: "控制", low: "退让", high: "压迫" },
  { key: "warmth", label: "温度", low: "冷", high: "暖" },
  { key: "weight", label: "重量", low: "轻", high: "重" },
  { key: "stylization", label: "表演", low: "收着", high: "夸张" },
];
const TONE_FUNCTIONS = ["建立", "升级", "揭示", "爆发", "喘息", "收束", "钩子"];

const SOURCE_LABEL = {
  seedream: "SEEDREAM",
  upload: "UPLOAD",
  placeholder: "SAMPLE / 占位",
  seedance: "SEEDANCE",
};

const STATUS_LABEL = {
  queued: "排队中",
  running: "生成中",
  succeeded: "已完成",
  failed: "生成失败",
  expired: "任务过期",
};

/* --------------------------------------------------------------------------
   2. toasts, modals, boot
   -------------------------------------------------------------------------- */

function toast(message, type = "info", duration = 3400) {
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

function openModal({ kicker = "BANZHUAN DRAMA STUDIO", title, lede = "", body = "", footer = "", wide = false, narrow = false, onMount = null, onClose = null }) {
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

function closeModal() {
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

function confirmDialog({ kicker = "CONFIRM", title, message, confirmLabel = "确认", cancelLabel = "取消", danger = false }) {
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

function showBootError(error) {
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

function hideBoot() {
  const screen = $("#boot-screen");
  if (!screen) return;
  state.booted = true;
  screen.classList.add("is-hidden");
  window.setTimeout(() => screen.remove(), 600);
}

/* --------------------------------------------------------------------------
   3. bootstrap + global chrome
   -------------------------------------------------------------------------- */

async function refreshBootstrap() {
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

function maybeShowOnboarding(info) {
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

function styleLabel(key) {
  if (key === IMG2IMG_STYLE.key) return IMG2IMG_STYLE.label;
  const found = (state.styles || []).find((item) => item.key === key);
  return found?.label || key || "";
}

function stylePreset(key) {
  if (key === IMG2IMG_STYLE.key) {
    return { key: IMG2IMG_STYLE.key, label: IMG2IMG_STYLE.label, visual: "", character: "", negative: "", note: IMG2IMG_STYLE_NOTE };
  }
  return (state.styles || []).find((item) => item.key === key) || null;
}

// Mirrors darkroom/styles.py: style words baked into a character description
// must not be forwarded to the image model, or a new 画风 gets pulled back to
// the old one. Keep longest-first so "写实电影感" leaves "皮肤质感".
const STYLE_WORD_MARKERS = [
  "2.5D 半写实", "2.5D", "2.5d", "写实电影感", "写实电影", "写实风格", "写实画风",
  "写实风", "写实", "真人比例", "真人风格", "真人质感", "真人", "照片写实", "照片",
  "摄影", "胶片颗粒", "胶片", "半写实", "拟真", "国漫半厚涂", "国漫", "半厚涂",
  "日系赛璐璐", "日漫", "日系", "赛璐璐", "韩漫", "条漫", "厚涂", "三渲二", "次世代",
  "3D 国漫", "3D", "三维", "水墨", "工笔", "宣纸", "墨色", "连环画", "复古", "Q 版",
  "Q版", "沙雕", "二头身", "二次元", "卡通", "动画风", "插画风", "美式", "素描",
  "线稿", "平涂", "磨皮", "塑料感", "电影感", "画风",
];

// Mirrors darkroom/styles.py _COMPOSITION_PHRASES: a reference-image prompt
// must not inherit the text-to-image character-sheet staging.
const COMPOSITION_PHRASES = [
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

function stripCompositionText(text) {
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

function stripStyleWords(text) {
  let value = String(text || "");
  if (!value) return "";
  for (const marker of STYLE_WORD_MARKERS) value = value.split(marker).join("");
  value = value.replace(/[ \t]+/g, " ");
  value = value.replace(/[，,、；;：:]{2,}/g, "，");
  value = value.replace(/^[\s，,、；;：:·\-—]+/, "");
  value = value.replace(/[\s，,、；;：:·\-—]+$/, "");
  return value.trim();
}

function cleanLookPart(value) {
  return stripStyleWords(String(value || "")).trim().replace(/^[，,。；; ]+|[，,。；; ]+$/g, "");
}

// Mirrors darkroom/looks.py normalize_face_body.  The face field must only
// describe the head; height/body clauses that leaked into it move to `body`.
const BODY_MARKERS = [
  "身高", "体重", "体型", "体态", "身材", "三围", "肩宽", "肩膀", "肩背",
  "胸围", "罩杯", "胸部", "腰围", "腰身", "腰肢", "胯", "臀", "腿长",
  "大腿", "小腿", "手臂", "胳膊", "手指", "脚", "足", "比例",
  "高挑", "矮小", "魁梧", "壮硕", "单薄", "清瘦", "纤瘦", "纤细",
  "丰满", "微胖", "偏瘦", "偏胖", "匀称", "瘦", "胖",
  "cm", "厘米", "公斤", "kg",
];
const FACE_MARKERS = [
  "脸", "面", "眉", "眼", "鼻", "唇", "嘴", "皮肤", "肤色", "五官",
  "下巴", "下颌", "颧骨", "额头", "耳朵", "耳垂", "瞳", "牙",
];
const IDENTITY_MARKERS = [
  "少年", "少女", "儿童", "青年", "中年", "老年", "成年", "男性", "女性",
  "男孩", "女孩", "萝莉", "正太",
];

function normalizeFaceBody(face, body = "") {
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

// Mirrors darkroom/looks.py: hair, outfit, face. body
function composeOutfit(card) {
  const parts = [
    cleanLookPart(card?.outfitTop),
    cleanLookPart(card?.outfitBottom),
    cleanLookPart(card?.socks),
    cleanLookPart(card?.shoes),
    cleanLookPart(card?.accessories),
  ].filter(Boolean);
  return parts.length ? parts.join("，") : cleanLookPart(card?.outfit);
}

function composeLook(card) {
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

const NON_VISUAL_MARKERS = [
  "不显眼", "扔进人群", "丢进人群", "普通", "被绑后", "被绑架后", "衣着略显凌乱",
  "略显凌乱", "刚高中毕业", "从小一起长大", "吐槽", "内心戏", "表面怂", "遇到危机",
];

function legacyVisual(text) {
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

function lookText(card) {
  const composed = composeLook(card);
  if (composed) return composed;
  let legacy = legacyVisual(cleanLookPart(card?.appearance));
  const outfit = legacyVisual(cleanLookPart(card?.outfit));
  if (outfit && !legacy.includes(outfit)) legacy = legacy ? `${legacy}，${outfit}` : outfit;
  return legacy;
}

function imageStyleKey(image, card) {
  return image?.styleKey || card?.styleKey || "";
}

function characterStyleCounts(card) {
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

function fillStyleSelects() {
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

function fillDirectorSelects() {
  const select = $("#film-director-key");
  if (!select) return;
  const styles = state.directorStyles || [];
  const current = select.value || state.film.episode?.settings?.directorStyle || "";
  select.innerHTML = `<option value="">不指定（沿用画风预设）</option>` + styles.map((item) => (
    `<option value="${escapeAttr(item.key)}" title="${escapeAttr(item.core || "")}">${escapeHtml(item.label)}${item.english ? ` · ${escapeHtml(item.english)}` : ""}</option>`
  )).join("");
  select.value = current && styles.some((item) => item.key === current) ? current : "";
}

function directorStyleLabel(key) {
  const found = (state.directorStyles || []).find((item) => item.key === key);
  return found?.label || key || "";
}

function fillToneSelects() {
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

function toneLabel(key) {
  const found = (state.tones || []).find((item) => item.key === key);
  return found?.label || key || "";
}

function tonePreset(key) {
  return (state.tones || []).find((item) => item.key === key) || null;
}

async function refreshStats() {
  try {
    state.stats = await api("/api/stats");
    renderGlobalStats();
    if (state.view === "taxonomy") renderTaxonomy();
  } catch (error) {
    console.warn("stats refresh failed", error);
  }
}

function renderGlobalStats() {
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

function titleCounts(stats) {
  document.title = `板砖漫剧工坊 · ${stats.prompts ?? 0} 条提示词 / ${stats.images ?? 0} 张影像`;
}

function hasMediaKey(settings = state.settings) {
  return Boolean(settings?.hasPlanKey || settings?.hasApiKey);
}

function applySettingsToUI() {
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

function populateModelSelect() {
  const select = $("#gen-model");
  if (!select || !state.settings) return;
  const models = [...new Set((state.settings.models?.image || [state.settings.imageModel]).filter(Boolean))];
  const current = select.value;
  select.innerHTML = models.map((model) => `<option value="${escapeAttr(model)}">${escapeHtml(model)}</option>`).join("");
  const desired = current && models.includes(current) ? current : state.settings.imageModel || models[0];
  if (desired) select.value = desired;
}

function filmTextReady(settings = state.settings) {
  if (!settings) return false;
  return settings.textProvider === "deepseek" ? Boolean(settings.hasDeepseekKey) : Boolean(settings.hasApiKey);
}

function updateFilmTextHint() {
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

/* --------------------------------------------------------------------------
   4. view switching
   -------------------------------------------------------------------------- */

async function searchLibraryAssets(q) {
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

function clearLibrarySearch() {
  const box = $("#library-results");
  const meta = $("#library-search-meta");
  if (box) {
    box.hidden = true;
    box.innerHTML = "";
  }
  if (meta) meta.textContent = "";
}

function renderLibraryResults(data) {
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

const LIBRARY_VIEWS = new Set(["desk", "archive", "videos", "cast", "packs", "assets", "source", "taxonomy", "poses"]);

function isLibraryView(view) {
  return LIBRARY_VIEWS.has(view);
}

async function setView(view, options = {}) {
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

/* --------------------------------------------------------------------------
   5. facets + filters
   -------------------------------------------------------------------------- */

function normalizeScope(scope) {
  return scope === "archive" ? "archive" : "desk";
}

function stateFor(scope) {
  return normalizeScope(scope) === "archive" ? state.archive : state.prompts;
}

function filterKey(dimension, value) {
  return `${dimension}:${value}`;
}

function splitFilterKey(key) {
  const index = key.indexOf(":");
  return index === -1 ? [key, ""] : [key.slice(0, index), key.slice(index + 1)];
}

function facetsFor(scope) {
  const s = stateFor(scope);
  return s.facets || [];
}

function facetCountMap(facet) {
  const map = new Map();
  for (const item of facet?.values || []) map.set(item.value, item.count ?? 0);
  return map;
}

function renderFacetGroups(scope) {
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

function updateQuickFilters(scope) {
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

function renderActiveFilters(scope) {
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

async function toggleFacet(scope, dimension, value) {
  const s = stateFor(scope);
  const key = filterKey(dimension, value);
  if (s.filters.has(key)) s.filters.delete(key);
  else s.filters.add(key);
  renderFacetGroups(scope);
  if (scope === "archive") await loadImages();
  else await loadPrompts();
}

function toggleFacetExpanded(scope, dimension) {
  const s = stateFor(scope);
  if (s.expanded.has(dimension)) s.expanded.delete(dimension);
  else s.expanded.add(dimension);
  renderFacetGroups(scope);
}

async function removeFilter(scope, key) {
  const s = stateFor(scope);
  s.filters.delete(key);
  renderFacetGroups(scope);
  if (scope === "archive") await loadImages();
  else await loadPrompts();
}

async function removeFlag(scope, flag) {
  const s = stateFor(scope);
  if (flag === "favorite") s.favorite = false;
  if (flag === "image") s.imageOnly = false;
  if (flag === "video") s.videoOnly = false;
  renderFacetGroups(scope);
  if (scope === "archive") await loadImages();
  else await loadPrompts();
}

async function clearAllFilters(scope) {
  const s = stateFor(scope);
  s.filters.clear();
  s.favorite = false;
  if (scope === "archive") s.videoOnly = false;
  else s.imageOnly = false;
  renderFacetGroups(scope);
  if (scope === "archive") await loadImages();
  else await loadPrompts();
}

function openFilterDrawer(scope, open = true) {
  const panel = scope === "archive" ? $("#archive-facets") : $("#desk-facets");
  if (!panel) return;
  panel.classList.toggle("is-open", open);
  const backdrop = document.querySelector(`[data-close-facets="${scope}"]`);
  if (backdrop) backdrop.hidden = !open;
}

function closeFilterDrawer(scope, notify = true) {
  const panel = scope === "archive" ? $("#archive-facets") : $("#desk-facets");
  if (panel) panel.classList.remove("is-open");
  const backdrop = document.querySelector(`[data-close-facets="${scope}"]`);
  if (backdrop) backdrop.hidden = true;
  if (notify) return true;
  return true;
}

/* --------------------------------------------------------------------------
   6. prompt search
   -------------------------------------------------------------------------- */

function promptQueryParams() {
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

async function loadPrompts({ initial = false, silent = false } = {}) {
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

function updateSearchMeta(scope, data) {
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

function resultFoot(item) {
  const style = firstCategory(item, "画风");
  const people = firstCategory(item, "人群");
  const tags = [style, people].filter(Boolean).slice(0, 2)
    .map((tag) => `<span class="mini-tag">${escapeHtml(tag)}</span>`).join("");
  return `${tags}${item.favorite ? '<span class="result-star">★</span>' : ""}<span>#${pad(item.seq, 4)}</span>`;
}

function renderResults() {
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

function markActiveResult() {
  const activeId = state.prompts.selectedId;
  for (const card of $$("#desk-results .result-card")) {
    const active = card.dataset.promptId === activeId;
    card.classList.toggle("is-active", active);
    card.setAttribute("aria-selected", String(active));
  }
}

function syncPromptCardFromCurrent() {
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

/* --------------------------------------------------------------------------
   7. prompt selection + editor
   -------------------------------------------------------------------------- */

async function selectPrompt(promptId, options = {}) {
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

function renderEditor() {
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

function renderCategoryChips() {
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

function renderEditorCharacters() {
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

function openCharacterFromPrompt(characterId) {
  setView("cast").then(() => selectCharacter(characterId, { force: true }));
}

function renderTags() {
  const current = state.prompts.current;
  const container = $("#ed-tags");
  if (!current) {
    container.innerHTML = "";
    return;
  }
  container.innerHTML = (current.tags || []).map((tag) => `<span class="tag-pill">${escapeHtml(tag)}<button type="button" data-tag-remove="${escapeAttr(tag)}" aria-label="移除标签 ${escapeAttr(tag)}">×</button></span>`).join("");
}

function autoGrowPrompt() {
  const textarea = $("#ed-prompt");
  if (!textarea) return;
  textarea.style.height = "auto";
  textarea.style.height = `${Math.max(218, textarea.scrollHeight)}px`;
}

function updatePromptCounts() {
  const current = state.prompts.current;
  const text = current?.prompt || "";
  $("#ed-charcount").textContent = `${Array.from(text).length} 字`;
  $("#ed-tokencount").textContent = `≈ ${tokenEstimate(text)} tokens`;
}

function updateSaveState(kind, text) {
  const el = $("#save-state");
  if (!el) return;
  el.classList.toggle("is-dirty", kind === "dirty");
  el.classList.toggle("is-saved", kind === "saved");
  el.classList.toggle("is-error", kind === "error");
  const label = el.querySelector("span:last-child");
  if (label) label.textContent = text;
}

function markDirty() {
  const s = state.prompts;
  if (!s.current) return;
  s.dirty = true;
  updateSaveState("dirty", "有未保存修改");
  if (s.saveTimer) window.clearTimeout(s.saveTimer);
  s.saveTimer = window.setTimeout(() => saveCurrentPrompt(true), 1600);
}

function collectPromptPayload() {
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

async function saveCurrentPrompt(silent = false) {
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

async function createPrompt() {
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

async function deleteCurrentPrompt() {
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

async function togglePromptFavorite() {
  const current = state.prompts.current;
  if (!current) return;
  current.favorite = !current.favorite;
  $("#btn-fav").querySelector(".heart").textContent = current.favorite ? "♥" : "♡";
  $("#btn-fav").classList.toggle("is-favorite", current.favorite);
  markDirty();
  await saveCurrentPrompt(true);
}

/* --------------------------------------------------------------------------
   8. category editor popover
   -------------------------------------------------------------------------- */

function openCategoryPopover(anchor) {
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

function renderCategoryPopover() {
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

function closeCategoryPopover() {
  const popover = $("#category-popover");
  if (popover && !popover.hidden) popover.hidden = true;
  state.categoryPopoverOpen = false;
}

function toggleCategory(dimension, value) {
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

function removeCategory(dimension, value) {
  const current = state.prompts.current;
  if (!current) return;
  const next = (current.categories[dimension] || []).filter((item) => item !== value);
  if (next.length) current.categories[dimension] = next;
  else delete current.categories[dimension];
  renderCategoryChips();
  markDirty();
}

/* --------------------------------------------------------------------------
   9. tags
   -------------------------------------------------------------------------- */

function addTags(raw) {
  const current = state.prompts.current;
  if (!current) return;
  const values = String(raw || "").split(/[,，、;；]/).map((item) => item.trim()).filter(Boolean);
  if (!values.length) return;
  current.tags = [...new Set([...(current.tags || []), ...values])];
  renderTags();
  markDirty();
}

function removeTag(tag) {
  const current = state.prompts.current;
  if (!current) return;
  current.tags = (current.tags || []).filter((item) => item !== tag);
  renderTags();
  markDirty();
}

/* --------------------------------------------------------------------------
   10. RAG references
   -------------------------------------------------------------------------- */

async function toggleRag() {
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

async function loadRelated(promptId, force = false) {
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

function renderRelated() {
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

/* --------------------------------------------------------------------------
   11. exposure panel + image generation
   -------------------------------------------------------------------------- */

function currentReferenceImage() {
  const images = state.prompts.current?.images || [];
  if (!images.length) return null;
  return images.find((image) => image.id === state.refImageId) || images[0];
}

function renderExposure() {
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

function renderGenRefStrip(images) {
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

function renderLinkedImages(images, ref) {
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

async function generateImage() {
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

/* --------------------------------------------------------------------------
   12. file upload
   -------------------------------------------------------------------------- */

function openFilePicker(promptId = null) {
  state.uploadContext = { promptId };
  $("#file-input").value = "";
  $("#file-input").click();
}

async function handleFileSelected(event) {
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

function openUploadModal() {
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

/* --------------------------------------------------------------------------
   13. image archive
   -------------------------------------------------------------------------- */

function imageQueryParams() {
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

async function loadImages({ initial = false, silent = false } = {}) {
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

function renderArchiveGrid() {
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

function markActiveImage() {
  for (const card of $$("#archive-grid .contact-card")) {
    const active = card.dataset.imageId === state.archive.selectedId;
    card.classList.toggle("is-active", active);
    card.setAttribute("aria-pressed", String(active));
  }
}

async function selectImage(imageId, options = {}) {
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

function renderArchiveDetail() {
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

function updateArchivePromptDirtyUI() {
  const stateEl = $("#archive-save-state");
  const button = $("#archive-prompt-save");
  if (!stateEl || !button) return;
  stateEl.textContent = state.archive.promptDirty ? "有未保存修改" : "修改会保存在关联提示词上";
  button.style.borderColor = state.archive.promptDirty ? "rgba(226,83,47,.7)" : "";
  button.style.color = state.archive.promptDirty ? "#e2532f" : "";
}

function markArchivePromptDirty() {
  if (!state.archive.detail?.prompt) return;
  state.archive.promptDirty = true;
  updateArchivePromptDirtyUI();
}

async function saveArchivePrompt(silent = false) {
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

async function deleteArchiveImage() {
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

async function toggleArchiveFavorite() {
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

/* --------------------------------------------------------------------------
   14. character cards
   -------------------------------------------------------------------------- */

const CAST_FIELD_MAP = {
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

// Default cast board stays clean: only one card per featured name.  Any
// search/people filter opens the full archive, and the currently selected
// card is always shown so a new/hidden card is never invisible while edited.
const FEATURED_CAST_NAMES = ["莉娜", "织雪", "如花"];

function featuredCastItems(items) {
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

function visibleCastItems(s = state.cast) {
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

function castQueryParams() {
  const s = state.cast;
  const params = new URLSearchParams();
  params.set("limit", "300");
  if (s.q.trim()) params.set("q", s.q.trim());
  for (const person of s.peopleFilter) params.append("people", person);
  return params;
}

async function loadCharacters({ initial = false, silent = false } = {}) {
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

function renderCastPeopleFilters() {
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

function renderCastGrid() {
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

function markActiveCharacterCard() {
  for (const card of $$("#cast-grid .cast-card")) {
    const active = card.dataset.characterId === state.cast.selectedId;
    card.classList.toggle("is-active", active);
    card.setAttribute("aria-pressed", String(active));
  }
}

function refreshCastGridPreservingScroll() {
  const grid = $("#cast-grid");
  const top = grid?.scrollTop || 0;
  renderCastGrid();
  if (grid) grid.scrollTop = top;
}

function syncCastItemFromDetail() {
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

async function selectCharacter(characterId, options = {}) {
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

function renderCastDetail() {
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

function castValueFromInput(id, fallback = "") {
  const el = document.getElementById(id);
  return el ? el.value : fallback;
}

function markCastDirty() {
  const s = state.cast;
  if (!s.detail) return;
  s.dirty = true;
  updateCastSaveState("dirty", "有未保存修改");
  if (s.saveTimer) window.clearTimeout(s.saveTimer);
  s.saveTimer = window.setTimeout(() => saveCurrentCharacter(true), 1600);
}

function updateCastSaveState(kind, text) {
  const el = $("#cast-save-state");
  if (!el) return;
  el.classList.toggle("is-dirty", kind === "dirty");
  el.classList.toggle("is-saved", kind === "saved");
  el.classList.toggle("is-error", kind === "error");
  el.textContent = text;
}

function collectCharacterPayload() {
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

async function saveCurrentCharacter(silent = false) {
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

/** 人物卡换了封面之后，已打开的漫剧项目要立刻跟上，否则项目里还挂着旧参考图。 */
async function syncFilmCastReference(character) {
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

async function createCharacter() {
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

async function createCharacterWithReference() {
  const createdId = await createCharacter();
  if (!createdId || state.cast.detail?.id !== createdId) return;
  await openCharacterImageGenerator();
  window.setTimeout(() => $("#cast-gen-ref-upload")?.focus(), 120);
}

async function deleteCharacter() {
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

async function toggleCharacterFavorite() {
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

function toggleCharacterPeople(value) {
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

function addCharacterTags(raw) {
  const s = state.cast;
  if (!s.detail) return;
  const values = String(raw || "").split(/[,，、;；]/).map((item) => item.trim()).filter(Boolean);
  if (!values.length) return;
  s.detail.tags = [...new Set([...(s.detail.tags || []), ...values])];
  renderCharacterTags();
  markCastDirty();
}

function renderCharacterTags() {
  const el = $("#cast-tags");
  const card = state.cast.detail;
  if (!el || !card) return;
  el.innerHTML = (card.tags || []).map((tag) => `<span class="tag-pill">${escapeHtml(tag)}<button type="button" data-cast-tag-remove="${escapeAttr(tag)}" aria-label="移除标签">×</button></span>`).join("");
}

function removeCharacterTag(tag) {
  const s = state.cast;
  if (!s.detail) return;
  s.detail.tags = (s.detail.tags || []).filter((item) => item !== tag);
  renderCharacterTags();
  markCastDirty();
}

function characterDescription(card) {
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

function characterRolePrompt(card) {
  return characterSeedreamPrompt(card, card.styleKey);
}

async function copyCharacterDescription() {
  const card = state.cast.detail;
  if (!card) return;
  try {
    await copyText(characterDescription(card));
    toast("人物描述已复制。", "success");
  } catch (error) {
    toast(error.message, "error");
  }
}

async function cleanCharacterStyleWords() {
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

function splitLegacyLook() {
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

async function createPromptFromCharacter() {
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

function characterSeedreamPrompt(card, styleKey = "") {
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

function characterReferencePrompt(card, styleKey = "", referenceCount = 1, details = null) {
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

function castStyleNote(card, styleKey) {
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

async function openCharacterImageGenerator() {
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

function collectGeneratorDetails(layer) {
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

async function saveGeneratorDetails(layer, characterId) {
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

async function generateCharacterImage(layer) {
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

function bibleLatestItem(bible, kind, role) {
  const items = (bible?.items || []).filter((item) => item.kind === kind && item.role === role);
  return items.length ? items[items.length - 1] : null;
}

function bibleSlotHtml(bible, kind, slot, outfit = "") {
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

async function openCharacterBible(card = null) {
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

function labParamControl(param, values) {
  const current = String(values[param.key] ?? "");
  return `<label class="lab-field"><span>${escapeHtml(param.label)}</span><select data-lab-param="${escapeAttr(param.key)}">${(param.levels || []).map((level) => `<option value="${escapeAttr(String(level.value))}"${String(level.value) === current ? " selected" : ""}>${escapeHtml(level.label)}</option>`).join("")}</select></label>`;
}

async function openCharacterLab(card = null, options = {}) {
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

async function fillCastScenePicker(container = document) {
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

async function fillCastBaseLook(option = 0) {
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

async function getWardrobeCatalog() {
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

async function designCharacterLook(layer, card, option = 0) {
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

async function openCharacterLookGenerator() {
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

async function generateCharacterLook(layer, card, selectedIds, styleKey = "") {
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

function defaultCharacterReferenceIds(card) {
  const images = card.images || [];
  const usable = images.filter((image) => image.source !== "placeholder");
  const chosen = (usable.length ? usable : images).at(0);
  return chosen ? [chosen.id] : [];
}

function buildCharacterReferencePrompt(card, selectedImages, scenePrompt) {
  const labels = selectedImages.map((_, index) => `图片${index + 1}`).join("、");
  return [
    `素材绑定：${labels} 是同一个角色「${card.name}」的身份参考图，只用于保持面部结构、五官比例、肤色、发型与发色、体型以及固定服装特征一致。`,
    "参考图不是视频首帧，不要求复刻参考图的姿势、构图、背景或光线；视频应从新场景自然开始。",
    `新场景与动作：${scenePrompt.trim()}`,
    "约束：全程保持同一人物身份，不换人、不改变五官与发型；不出现额外人物；动作自然连贯，电影级写实质感；画面中不要出现文字、字幕、水印或签名。",
  ].join("\n");
}

async function openCharacterVideoGenerator() {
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

async function startCharacterReferenceVideo(layer, card, selectedIds) {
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

async function openCharacterImagePicker() {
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

async function openCharacterPromptPicker() {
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

function openImageLightbox(image, options = {}) {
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

function openCharacterById(imageId) {
  const image = state.cast.detail?.images?.find((item) => item.id === imageId);
  if (!image) return;
  setView("archive").then(() => selectImage(imageId));
}

function openPromptFromCharacter(promptId) {
  selectPrompt(promptId);
}

/* --------------------------------------------------------------------------
   15. video via Seedance
   -------------------------------------------------------------------------- */

function defaultMotionPrompt(image) {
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

function openSeedanceModal(image, options = {}) {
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

async function startSeedanceTask(image) {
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

function stopVideoPolling() {
  if (state.videoPoll?.timer) window.clearTimeout(state.videoPoll.timer);
  state.videoPoll = null;
}

function pollVideoTask(taskId) {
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

function updateVideoTaskPanel(task) {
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

async function handleVideoFinished(task) {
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

/* --------------------------------------------------------------------------
   15. episode pipeline
   -------------------------------------------------------------------------- */

const FILM_SCENE_LABELS = {
  draft: "未生成",
  queued: "排队中",
  running: "生成中",
  succeeded: "已完成",
  failed: "失败",
  expired: "已过期",
};
const FILM_EPISODE_LABELS = {
  plan: "节拍规划",
  storyboard: "分镜草稿",
  cast_ready: "角色就绪",
  generating: "生成中",
  scenes_ready: "分镜就绪",
  scene_error: "有分镜失败",
  composed: "已合成",
};

function filmPendingScenes(episode = state.film.episode) {
  return (episode?.scenes || []).filter((scene) => ["queued", "running"].includes(scene.status));
}

function updateFilmChapterCount() {
  const length = ($("#film-chapter")?.value || "").length;
  const target = $("#film-chapter-count");
  if (target) target.textContent = `${length.toLocaleString("zh-CN")} 字符`;
}

function readFileAsDataUrl(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result || ""));
    reader.onerror = () => reject(new Error(`读取 ${file.name} 失败`));
    reader.readAsDataURL(file);
  });
}

function applyFilmDocuments(documents) {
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

async function importFilmFiles(fileList) {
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

async function importFilmSourcePaths(paths) {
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

function sourceSizeLabel(size) {
  const value = Number(size) || 0;
  if (value >= 1024 * 1024) return `${(value / 1024 / 1024).toFixed(1)} MB`;
  if (value >= 1024) return `${Math.round(value / 1024)} KB`;
  return `${value} B`;
}

async function openFilmSourceBrowser() {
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

function bindFilmFileDrop() {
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

async function loadVideos() {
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

function renderVideos() {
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

const ASSET_CATEGORY_LABELS = {
  face: "脸型",
  hair: "发型",
  body: "体型",
  costume: "服装",
  palette: "色板",
  prop: "道具",
};

async function loadAssets() {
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

function assetFilteredItems() {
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

function renderAssets() {
  renderAssetCats();
  renderAssetList();
  renderAssetDetail();
}

function renderAssetCats() {
  const container = $("#asset-cats");
  if (!container) return;
  const summary = state.assets.summary || { categories: [], total: 0 };
  const categories = summary.categories || [];
  container.innerHTML = `<button type="button" class="asset-cat${state.assets.category === "" ? " is-active" : ""}" data-asset-cat="">全部 <span>${summary.total || 0}</span></button>`
    + categories.map((item) => `<button type="button" class="asset-cat${state.assets.category === item.key ? " is-active" : ""}" data-asset-cat="${escapeAttr(item.key)}">${escapeHtml(item.label)} <span>${item.count || 0}</span></button>`).join("");
}

function renderAssetList() {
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

function renderAssetDetail() {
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

async function loadAssetCharacters() {
  try {
    const data = await api("/api/characters?limit=200");
    state.assets.characters = data.items || [];
  } catch (error) {
    state.assets.characters = [];
  }
}

function renderAssetWorkbench() {
  const characters = state.assets.characters || [];
  const hint = `<p class="source-hint">服装卡拖上去会调用一次 Seedream，生成该角色穿着这套服装的新造型，并自动把编号挂到人物卡；脸 / 发 / 体型 / 道具只会挂编号，不花钱。</p>`;
  if (!characters.length) {
    return `<div class="asset-workbench">${hint}<div class="film-empty"><span class="empty-glyph">◒</span><p class="eyebrow">NO CHARACTERS</p><h3>还没有人物卡</h3><p>先去「人物卡」建一张，再回来拖资产。</p></div></div>`;
  }
  return `<div class="asset-workbench">${hint}
    <div class="asset-char-grid">
      ${characters.map((character) => {
        const cover = character.coverImage?.thumbUrl;
        const assets = character.assets || {};
        const codes = [
          assets.face, assets.hair, assets.body,
          ...(assets.costumes || []), ...(assets.props || []),
        ].filter(Boolean);
        return `<div class="asset-char-card" data-asset-drop-char="${escapeAttr(character.id)}">
          <div class="asset-char-cover">${cover ? `<img src="${escapeAttr(cover)}" alt="${escapeAttr(character.name)}" loading="lazy">` : `<span>${escapeHtml(Array.from(character.name || "?").slice(0, 1).join(""))}</span>`}</div>
          <b>${escapeHtml(character.name)}</b>
          <small>${codes.length ? escapeHtml(codes.join(" · ")) : "未挂资产"}</small>
        </div>`;
      }).join("")}
    </div>
  </div>`;
}

async function applyAssetToCharacter(characterId, assetId) {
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

async function openAssetImagePicker() {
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

function parseAssetParams(text) {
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

function collectAssetPayload() {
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

async function saveAsset() {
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

async function deleteAsset() {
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

function newAsset() {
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

function openAsset(assetId) {
  const item = (state.assets.items || []).find((entry) => entry.id === assetId);
  if (!item) return;
  state.assets.current = item;
  renderAssetList();
  renderAssetDetail();
}

function startAssetSearch() {
  const input = $("#asset-search");
  if (!input) return;
  let timer = null;
  input.addEventListener("input", () => {
    state.assets.q = input.value;
    if (timer) window.clearTimeout(timer);
    timer = window.setTimeout(renderAssetList, 120);
  });
}

const SOURCE_STATUS = {
  queued: "排队中",
  running: "扫描中",
  done: "季书完成",
  failed: "扫描失败",
  cancelled: "已取消",
};

function sourceStatusLabel(status) {
  return SOURCE_STATUS[status] || status || "未开始";
}

async function loadSourceSeasons() {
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

async function openSourceSeason(seasonId) {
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

function renderSourceEpisodes() {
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

async function openEpisodeChapter(episodeId) {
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

function renderSource() {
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

function renderSourceContent(season) {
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

function renderSourceChapters(season) {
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

async function openSourceChapter(chapterId) {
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

/** 原文阅读器里的「复制全文」：整章原文，不是可见片段。 */
async function copySourceText(kind) {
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

function renderSourceSeasons() {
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

function renderSourceFiles() {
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

function renderSourceBible(season) {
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

async function importSourceFiles(fileList) {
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

async function startSeasonScan() {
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

async function cancelSeason() {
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

async function buildSeason(numbers) {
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

function scheduleSourcePoll(delay = 1800) {
  stopSourcePolling();
  if (state.view !== "source") return;
  const season = state.source.current;
  if (!season) return;
  const scanning = ["queued", "running"].includes(season.status);
  const building = (season.build || {}).status === "running";
  if (!scanning && !building) return;
  state.source.pollTimer = window.setTimeout(pollSourceSeason, delay);
}

function stopSourcePolling() {
  if (state.source.pollTimer) {
    window.clearTimeout(state.source.pollTimer);
    state.source.pollTimer = null;
  }
}

async function pollSourceSeason() {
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

async function openSeasonEpisode(episodeId) {
  if (!episodeId) return;
  await setView("film");
  await openFilmEpisode(episodeId);
}

function renderFilmHistory() {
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

function filmStatusPill(status) {
  const label = FILM_SCENE_LABELS[status] || status || "未生成";
  const running = ["queued", "running"].includes(status);
  const succeeded = status === "succeeded";
  const failed = ["failed", "expired"].includes(status);
  return `<span class="film-scene-status${running ? " is-running" : succeeded ? " is-succeeded" : failed ? " is-failed" : ""}">${escapeHtml(label)}</span>`;
}

function renderFilmPlan(episode) {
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

function renderFilmCast(episode) {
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

function renderFilmWorld(episode) {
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

async function generateLocationScene(index) {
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

async function generateMissingWorldAssets() {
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

function openFilmWorldEditor(kind, index) {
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

function fillFilmCastPeople() {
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

function openFilmCastAdd() {
  const panel = $("#film-cast-add");
  if (!panel) return;
  fillFilmCastPeople();
  panel.hidden = false;
  $("#film-cast-add-name")?.focus();
}

function closeFilmCastAdd() {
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

async function submitFilmCastAdd() {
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

async function removeFilmCastMember(index) {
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

function renderFilmScenes(episode) {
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

function renderFilmTrash(episode) {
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

async function reloadFilmMutation(promise, message) {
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

/** 给这一镜挂程序图形层（面板/通告/报纸）：只走本地渲染，不产生生图费用。 */
async function attachFilmGraphicLayer(sceneId) {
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

/** 真正提交：选中哪一块就画哪一块。 */
function submitFilmGraphic(sceneId, blockIndex) {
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

/** 一拍里有多块（面板 + 通告 + 报纸）时，让人挑一块。 */
function openFilmGraphicPicker(sceneId, blocks, current) {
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

async function detachFilmGraphicLayer(sceneId) {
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

function mapTake(takeId, sceneId) {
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

function trashTake(takeId) {
  const episode = state.film.episode;
  if (!episode) return;
  return reloadFilmMutation(
    api(`/api/episodes/${encodeURIComponent(episode.id)}/takes/${encodeURIComponent(takeId)}/trash`, {
      method: "POST", body: {},
    }),
    "成片已移入废片回收站。"
  );
}

function restoreTrash(kind, id) {
  const episode = state.film.episode;
  if (!episode) return;
  return reloadFilmMutation(
    api(`/api/episodes/${encodeURIComponent(episode.id)}/${kind === "take" ? "takes" : "scenes"}/${encodeURIComponent(id)}/restore`, {
      method: "POST", body: {},
    }),
    "已从回收站还原。"
  );
}

function trashScene(sceneId) {
  const episode = state.film.episode;
  if (!episode) return;
  return reloadFilmMutation(
    api(`/api/episodes/${encodeURIComponent(episode.id)}/scenes/${encodeURIComponent(sceneId)}/trash`, {
      method: "POST", body: {},
    }),
    "镜头及其成片已移入废片回收站。"
  );
}

function primaryTake(takeId) {
  const episode = state.film.episode;
  if (!episode) return;
  return reloadFilmMutation(
    api(`/api/episodes/${encodeURIComponent(episode.id)}/takes/${encodeURIComponent(takeId)}/primary`, {
      method: "POST", body: {},
    }),
    "已切换主成片。"
  );
}

function reorderScenes(draggedId, targetId) {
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

function renderFilmFinal(episode) {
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

function renderFilmStagebar(episode) {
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

async function setFilmAudio(enabled) {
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

async function setFilmResolution(resolution) {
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

function chooseFilmStage(episode) {
  if (!episode) return "chapter";
  if (episode.finalVideoUrl) return "final";
  const beats = episode.beats || [];
  const scenes = episode.scenes || [];
  const missingDirector = beats.some((beat) => !beat.director);
  const missingShots = beats.some((beat) => !(beat.sceneIds || []).length);
  if (!beats.length) return "plan";
  if (missingDirector) return "director";
  if (!scenes.length || missingShots) return "shots";
  return "video";
}

const FLOW_CARDS = [
  { id: "chapter", stage: "chapter", name: "原文", sub: "CHAPTER · 章节正文与分段", seq: "00" },
  { id: "beats", stage: "plan", name: "拆节拍", sub: "BEATS · 原文 → 可确认的叙事节拍表", seq: "01" },
  { id: "director", stage: "director", name: "导演计划", sub: "DIRECTOR · 每拍 coverage / mustNotDo", seq: "02" },
  { id: "cast", stage: "cast", name: "角色资产", sub: "CAST · 身份码与定妆参考图", seq: "03" },
  { id: "world", stage: "world", name: "世界资产", sub: "WORLD · 场景卡 / 道具卡 / 空镜底图", seq: "04" },
  { id: "shots", stage: "shots", name: "分镜", sub: "SHOTS · 镜头语言、提示词与关键帧", seq: "05" },
  { id: "voice", stage: "voice", name: "声音", sub: "VOICE · 台词时长 / TTS 预演", seq: "06" },
  { id: "video", stage: "video", name: "视频", sub: "VIDEO · Seedance 生成与成片条", seq: "07" },
  { id: "final", stage: "final", name: "成片", sub: "FINAL · 本地合成与质量门禁", seq: "08" },
];

const FLOW_CARD_BY_STAGE = FLOW_CARDS.reduce((map, card) => {
  map[card.stage] = card.id;
  return map;
}, {});

const FLOW_STAGES = ["chapter", "plan", "director", "cast", "world", "shots", "voice", "video", "final"];

/* 「桌面」上的吸附布局：右侧三档就是用户要的 右半 / 右上 / 右下，左边与全屏顺手给上。 */
const FLOW_SNAP_LAYOUTS = {
  left: { x: 0, y: 0, w: 0.5, h: 1, label: "左半屏" },
  right: { x: 0.5, y: 0, w: 0.5, h: 1, label: "右半屏" },
  tl: { x: 0, y: 0, w: 0.5, h: 0.5, label: "左上" },
  tr: { x: 0.5, y: 0, w: 0.5, h: 0.5, label: "右上" },
  bl: { x: 0, y: 0.5, w: 0.5, h: 0.5, label: "左下" },
  br: { x: 0.5, y: 0.5, w: 0.5, h: 0.5, label: "右下" },
  max: { x: 0, y: 0, w: 1, h: 1, label: "全屏" },
};

const FLOW_SNAP_GAP = 8;
let flowWindowZ = 500;
let flowDrag = null;
let flowLayoutTimer = null;

function flowDesktop() { return $("#film-workspace"); }
function flowLayer() { return $("#film-window-layer"); }
function flowTileNode(cardId) { return document.querySelector(`[data-flow-card="${cardId}"]`); }
function flowWindowNode(cardId) { return document.querySelector(`[data-flow-window="${cardId}"]`); }
function flowBodyNode(cardId) { return document.querySelector(`[data-flow-body="${cardId}"]`); }
function flowCardDef(cardId) { return FLOW_CARDS.find((card) => card.id === cardId); }
function flowCardOpen(cardId) { return Boolean(flowWindowNode(cardId)); }

function flowDesktopRect() {
  const node = flowDesktop();
  return node ? node.getBoundingClientRect() : null;
}

/** 把吸附布局换算成桌面内的像素矩形（四周留 8px 空隙，贴边窗口之间留缝）。 */
function flowLayoutRect(key) {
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

function clampFlowRect(rect) {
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

function placeFlowWindow(cardId, rect) {
  const win = flowWindowNode(cardId);
  if (!win) return;
  const next = clampFlowRect(rect);
  win.style.left = `${Math.round(next.x)}px`;
  win.style.top = `${Math.round(next.y)}px`;
  win.style.width = `${Math.round(next.w)}px`;
  win.style.height = `${Math.round(next.h)}px`;
}

/** 默认窗口：从磁贴放大到 16:9 的浮窗，多开时依次错位。 */
function flowDefaultWindowRect() {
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

function bringFlowWindowToFront(cardId) {
  const win = flowWindowNode(cardId);
  if (!win) return;
  flowWindowZ += 1;
  win.style.zIndex = String(flowWindowZ);
  for (const node of document.querySelectorAll(".flow-window")) {
    node.classList.toggle("is-front", node === win);
  }
}

function updateFlowWindowMeta(cardId) {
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

function updateFlowWindowPositions() {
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

function scheduleFlowLayoutSync() {
  window.clearTimeout(flowLayoutTimer);
  flowLayoutTimer = window.setTimeout(updateFlowWindowPositions, 140);
}

/* ── 窗口开合 ─────────────────────────────────────────────── */

function openFlowWindow(cardId) {
  const desktop = flowDesktop();
  const layer = flowLayer();
  const def = flowCardDef(cardId);
  const body = flowBodyNode(cardId);
  if (!desktop || !layer || !def || !body) return;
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

function closeFlowWindow(cardId) {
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

function closeAllFlowWindows() {
  for (const card of FLOW_CARDS) closeFlowWindow(card.id);
}

/** 兼容旧调用点：true=展开窗口，false=收回到磁贴。 */
function setFlowCardOpen(cardId, open) {
  if (!cardId) return;
  if (open) openFlowWindow(cardId);
  else closeFlowWindow(cardId);
}

function toggleFlowCard(cardId) {
  if (flowCardOpen(cardId)) closeFlowWindow(cardId);
  else openFlowWindow(cardId);
}

/** 记一下「现在走到哪一步」，并顺手把对应步骤展开成窗口。 */
function noteFilmStage(stage) {
  state.film.stage = stage;
  const cardId = FLOW_CARD_BY_STAGE[stage];
  if (cardId) openFlowWindow(cardId);
}

function setFilmStage(stage) {
  if (!FLOW_STAGES.includes(stage)) return;
  state.film.stage = stage;
  const cardId = FLOW_CARD_BY_STAGE[stage] || "chapter";
  openFlowWindow(cardId);
  renderFilm();
}

/* ── 吸附 ─────────────────────────────────────────────────── */

function applyFlowSnap(cardId, key, { keepPrev = false } = {}) {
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

function snapFlowWindowTo(cardId, key) {
  if (!FLOW_SNAP_LAYOUTS[key]) return;
  applyFlowSnap(cardId, key);
  bringFlowWindowToFront(cardId);
}

function toggleFlowWindowMax(cardId) {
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

function flowSnapZone(clientX, clientY) {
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

function showFlowSnapPreview(key) {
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

/* ── 拖动窗口 ─────────────────────────────────────────────── */

function startFlowWindowDrag(event, cardId) {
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

function onFlowWindowDragMove(event) {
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

function onFlowWindowDragEnd(event) {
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

/* ── 卡片之间的箭头：主线实线 + 支线虚线 ───────────────────── */

function flowEdgePath(a, b, offsetX = 0) {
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

function drawFlowLinks() {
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
/* ── 流程卡布局：主线 + 增强支线（拖动可换位，位置存 localStorage） ───────── */

const FLOW_SLOT_KEY = "flowTileSlots.v2";
const FLOW_MAIN_IDS = ["chapter", "beats", "shots", "video", "final"];
const FLOW_BRANCH_IDS = ["director", "cast", "world", "voice"];

// 默认摆位：上排支线、中排主线、下排声音
const FLOW_DEFAULT_SLOTS = {
  director: { row: 1, col: 2 },
  cast: { row: 1, col: 3 },
  world: { row: 1, col: 4 },
  chapter: { row: 2, col: 1 },
  beats: { row: 2, col: 2 },
  shots: { row: 2, col: 3 },
  video: { row: 2, col: 4 },
  final: { row: 2, col: 5 },
  voice: { row: 3, col: 3 },
};

// 箭头：主线实线；支线挂载虚线；声音 → 视频 带箭头（定时长）
const FLOW_EDGES = [
  { from: "chapter", to: "beats", kind: "main" },
  { from: "beats", to: "shots", kind: "main" },
  { from: "shots", to: "video", kind: "main" },
  { from: "video", to: "final", kind: "main" },
  { from: "beats", to: "director", kind: "branch" },
  { from: "shots", to: "cast", kind: "branch" },
  { from: "shots", to: "world", kind: "branch", aDx: 0.3 },
  { from: "shots", to: "voice", kind: "branch" },
  { from: "voice", to: "video", kind: "branch-arrow" },
];

let flowTileDrag = null;
let suppressFlowTileClickUntil = 0;

function flowTileNode(cardId) {
  return document.querySelector(`#film-tiles-inner .flow-tile[data-flow-card="${cardId}"]`);
}

function flowSlotMap() {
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

function applyFlowSlots(map) {
  for (const [id, slot] of Object.entries(map || {})) {
    const tile = flowTileNode(id);
    if (!tile) continue;
    tile.style.gridRow = String(slot.row);
    tile.style.gridColumn = String(slot.col);
  }
  requestAnimationFrame(drawFlowLinks);
}

function saveFlowSlots(map) {
  try {
    localStorage.setItem(FLOW_SLOT_KEY, JSON.stringify(map));
  } catch {
    // localStorage 不可用只是记不住
  }
}

function restoreFlowSlots() {
  applyFlowSlots(flowSlotMap());
}

function currentSlots() {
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

function swapFlowSlots(aId, bId) {
  const map = currentSlots();
  if (!map[aId] || !map[bId]) return;
  const a = map[aId];
  map[aId] = map[bId];
  map[bId] = a;
  applyFlowSlots(map);
  saveFlowSlots(map);
}

function resetFlowSlots() {
  try {
    localStorage.removeItem(FLOW_SLOT_KEY);
  } catch {
    // ignore
  }
  applyFlowSlots(FLOW_DEFAULT_SLOTS);
  toast("流程卡已恢复默认布局（上支线 / 中主线 / 下声音）。", "success", 4500);
}

/** 拖动结束后的那一下点击不算"展开卡片"（浏览器仍会补发 click）。 */
function installFlowTileClickSuppressor() {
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

function startFlowTileDrag(event, tile) {
  if (event.pointerType === "mouse" && event.button !== 0) return;
  if (flowTileDrag) return;
  flowTileDrag = { tile, startX: event.clientX, startY: event.clientY, active: false };
  window.addEventListener("pointermove", onFlowTileDragMove);
  window.addEventListener("pointerup", endFlowTileDrag);
  window.addEventListener("pointercancel", endFlowTileDrag);
}

function onFlowTileDragMove(event) {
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

function endFlowTileDrag() {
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

const FLOW_BRANCH_LABELS = { director: "导演计划", cast: "角色资产", world: "世界资产", voice: "声音" };

function flowBranchFlags(episode) {
  const saved = (episode && episode.branchFlags) || {};
  const flags = { director: true, cast: true, world: true, voice: true };
  for (const key of Object.keys(flags)) {
    if (typeof saved[key] === "boolean") flags[key] = saved[key];
  }
  return flags;
}

async function toggleFlowBranch(cardId) {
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

function ensureFlowTileGrips() {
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

/* ── 磁贴上的计数与状态灯 ─────────────────────────────────── */

function setFlowCount(cardId, text) {
  const node = document.querySelector(`#flow-count-${cardId}`);
  if (node) node.textContent = text;
}

function setFlowPill(cardId, text, tone) {
  const node = document.querySelector(`#flow-pill-${cardId}`);
  if (!node) return;
  node.textContent = text;
  if (tone) node.dataset.tone = tone;
  else delete node.dataset.tone;
}

function filmFlowStats(episode) {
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

/** 哪张卡是「现在该动手的那张」：只在磁贴上点一盏小灯，不做任何自动跳转。 */
function filmFlowFrontier(episode, stats) {
  if (!String(episode.chapter || "").trim()) return "chapter";
  if (!stats.beats.length) return "beats";
  if (stats.directedBeats < stats.beats.length) return "director";
  if (!stats.cast.length || stats.castReady < stats.cast.length || stats.castStale) return "cast";
  if (!stats.scenes.length) return "shots";
  if (stats.succeeded < stats.scenes.length) return "video";
  if (!episode.finalVideoUrl) return "final";
  return "";
}

function renderFlowCards(episode) {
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

function renderFilmChapter(episode) {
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

/** 复制整章原文（不是被截断的预览）。fallback 走 copyText 的 textarea 方案。 */
async function copyFilmChapter(episodeId) {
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

function renderDirectorStylePreview(episode) {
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

function renderFilmDirector(episode) {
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

function renderFilmVideoBoard(episode) {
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

function renderFilmQuality(episode) {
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


/** 叙述分诊的载体分布，例：画面 3 · 台词 2 · 图形层 1 · 画面文字 1 · 旁白 0 · 可删 4 */
function narrationSummary(counts) {
  const labels = { visual: "画面", dialogue: "台词", graphic: "图形层", text: "画面文字", voiceover: "旁白", cut: "可删" };
  return Object.entries(labels)
    .map(([kind, label]) => `${label} ${Number((counts || {})[kind]) || 0}`)
    .join(" · ");
}

/** 忙碌计时：busyLabel 一换（换节拍、换步骤）就重新从 0:00 计。 */
function markFilmBusy(label) {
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

function filmElapsedLabel(since) {
  const seconds = Math.max(0, Math.floor((Date.now() - since) / 1000));
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
}

// 一条 interval 管所有长任务：只改计时那个 span，不触发整页重渲染。
setInterval(() => {
  const node = document.getElementById("film-busy-timer");
  if (!node) return;
  const since = Number(state.film.busySince) || 0;
  node.textContent = since ? ` · 已等 ${filmElapsedLabel(since)}` : "";
}, 1000);

function renderFilm() {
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
  renderFilmFinal(episode);
  renderFilmQuality(episode);
  renderFilmStagebar(episode);
  renderFlowCards(episode);
  renderFilmHistory();
}

async function loadFilmEpisodes() {
  try {
    const data = await api("/api/episodes");
    state.film.episodes = data.episodes || [];
    state.film.loaded = true;
    renderFilmHistory();
  } catch (error) {
    toast(error.message, "error", 5000);
  }
}

async function openFilmEpisode(episodeId) {
  if (state.film.busy) return;
  if (state.film.dirty) {
    const saved = await saveFilmStoryboard(true);
    if (!saved) return;
  }
  stopFilmPolling();
  try {
    const data = await api(`/api/episodes/${encodeURIComponent(episodeId)}`);
    state.film.episode = data.episode;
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

/* --------------------------------------------------------------------------
   14b. voice panel — 声音卡 / 逐句试听 / 质检与适配

   四个动作的语义（按钮上就这么写）：
     生成/更新计划 = 免费，重建逐句计划
     试配         = 1 次 TTS 请求，只合成这一句（覆盖这句现有的 take）
     整集配音     = 按待配句数计费，只补没配/需重配/失败的句子
     时长适配     = 免费（本地 ffmpeg），按镜头实测时长变速并回填镜头时长
   -------------------------------------------------------------------------- */

const VOICE_ENGINE_LABELS = {
  "doubao-api": "豆包音频",
  fake: "fake 占位",
  "index-tts": "IndexTTS",
  cosyvoice: "CosyVoice",
  "gpt-sovits": "GPT-SoVITS",
};

const VOICE_CARD_HINTS = {
  "doubao-api": "有官方 speaker ID 就填 ID；没有就点「设计音色」，生成一段参考音频存成自建音色——两种都能用。",
  fake: "fake 出的是正弦波，只适合冒烟测试，不是配音。",
  "index-tts": "零样本克隆：参考音频要 vault 内 3–10 秒干声，转写可留空。",
  cosyvoice: "零样本克隆：参考音频要 vault 内 3–10 秒干声。",
  "gpt-sovits": "需要参考音频 + 它的逐字转写，两样都填才能用。",
};

const VOICE_LINE_STATES = {
  ready: { label: "已配", tone: "ok" },
  draft: { label: "未配", tone: "idle" },
  stale: { label: "需重配", tone: "warn" },
  failed: { label: "失败", tone: "bad" },
  missing_voice: { label: "缺声音", tone: "bad" },
};

const VOICE_PANEL_TABS = [
  { id: "lines", label: "逐句试听" },
  { id: "cards", label: "角色声音卡" },
  { id: "lock", label: "定稿" },
  { id: "qc", label: "质检与适配" },
];

const VOICE_GAP_SECONDS = 0.12;

function voiceEngineLabel(name) {
  return VOICE_ENGINE_LABELS[name] || name || "—";
}

function voiceSeconds(value, digits = 1) {
  const number = Number(value || 0);
  return number > 0 ? `${number.toFixed(digits)}s` : "";
}

function voiceClock(value) {
  if (!value) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  const pad = (number) => String(number).padStart(2, "0");
  return `${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

function voicePlanLines(episode) {
  return Array.isArray(episode?.voicePlan?.lines) ? episode.voicePlan.lines : [];
}

function voiceSceneMap(episode) {
  const map = new Map();
  for (const scene of episode?.scenes || []) {
    if (scene && !scene.trashed && scene.id !== undefined) map.set(String(scene.id), scene);
  }
  return map;
}

function voiceStateOf(line) {
  return VOICE_LINE_STATES[line?.status] || { label: line?.status || "未知", tone: "idle" };
}

/** 这句在成片里占多长：有适配副本就用适配后的。 */
function voiceLineSeconds(line, fitted = true) {
  const value = fitted
    ? (Number(line?.fitDuration) || Number(line?.duration) || 0)
    : (Number(line?.duration) || 0);
  return value > 0 ? value : 0;
}

/** 与 voice.py 的 _scene_need 同口径，UI 上先给个数。 */
function voiceSceneNeed(lines, fitted = false) {
  let total = 0;
  let ready = 0;
  let overlap = 0;
  for (const line of lines) {
    if (line.status !== "ready") continue;
    ready += 1;
    total += voiceLineSeconds(line, fitted);
    total += Number(line.pauseBefore || 0) + Number(line.pauseAfter || 0);
    overlap += Number(line.overlap || 0);
  }
  total -= overlap;
  total += VOICE_GAP_SECONDS * Math.max(0, ready - 1);
  return Math.max(0, total);
}

function voiceCounts(lines) {
  const counts = { total: lines.length, ready: 0, draft: 0, stale: 0, failed: 0, missing: 0, placeholder: 0, pending: 0 };
  for (const line of lines) {
    if (line.status === "ready") {
      counts.ready += 1;
      if (line.placeholder) counts.placeholder += 1;
    } else if (line.status === "stale") counts.stale += 1;
    else if (line.status === "failed") counts.failed += 1;
    else if (line.status === "missing_voice") counts.missing += 1;
    else counts.draft += 1;
  }
  counts.pending = Math.max(0, counts.total - Math.max(0, counts.ready - counts.placeholder));
  counts.realReady = Math.max(0, counts.ready - counts.placeholder);
  return counts;
}

function voiceJobLabel(job) {
  const done = Number(job?.done || 0);
  const total = Number(job?.total || 0);
  const speaker = job?.speaker ? ` · ${job.speaker}` : "";
  const eta = voiceEta(job);
  return `配音中 ${done}/${total}${speaker}${eta ? ` · ${eta}` : ""}${job?.stop ? " · 当前句完成后停止" : ""}`;
}

function voiceEta(job) {
  const done = Number(job?.done || 0);
  const total = Number(job?.total || 0);
  const startedTs = Number(job?.startedTs || 0);
  if (!startedTs || done <= 0 || total <= 0 || done >= total) return "";
  const elapsed = Date.now() / 1000 - startedTs;
  const per = elapsed / done;
  const remain = Math.max(0, (total - done) * per);
  if (!Number.isFinite(remain) || remain <= 0) return "";
  return remain > 90 ? `预计还剩约 ${Math.round(remain / 60)} 分钟` : `预计还剩约 ${Math.round(remain)} 秒`;
}

const VOICE_GENDER_LABELS = { male: "男", female: "女", neutral: "中性", unknown: "未知", "": "" };
const VOICE_AGE_LABELS = { child: "儿童", teen: "青少年", adult: "青年", middle: "中年", elder: "老年", "": "" };

function voiceGenderLabel(value) {
  return VOICE_GENDER_LABELS[value] || value || "";
}

function voiceLibraryEntries() {
  const list = state.settings?.voiceLibrary;
  return Array.isArray(list) ? list : [];
}

function voiceRecommendVoice(card, character) {
  const gender = String(character?.characterGender || card?.voiceGender || "").toLowerCase();
  const age = String(character?.characterAgeBand || "").toLowerCase();
  const entries = voiceLibraryEntries().filter((entry) => entry && entry.id);
  const match = (entry, withAge) => {
    if (gender && entry.gender && entry.gender !== gender) return false;
    if (withAge && age && entry.ageBand && entry.ageBand !== age) return false;
    return true;
  };
  return (
    entries.find((entry) => entry.default && match(entry, true))
    || entries.find((entry) => match(entry, true))
    || entries.find((entry) => entry.default && match(entry, false))
    || entries.find((entry) => match(entry, false))
    || null
  );
}

function voiceGenderFromPeople(people) {
  const text = (Array.isArray(people) ? people : []).join(" ");
  const male = /男性|男生|男童|少年|哥哥|弟弟|父亲|爸爸|老爷|少爷|男主/.test(text);
  const female = /女性|女生|女童|少女|姐姐|妹妹|母亲|妈妈|小姐|夫人|女主/.test(text);
  if (male && !female) return "male";
  if (female && !male) return "female";
  return "";
}

function voicePanelCharacters(ctx) {
  const lines = voicePlanLines(ctx.episode);
  const map = new Map();
  const touch = (id, name, inCast, people) => {
    const key = String(id || name || "").trim();
    if (!key) return null;
    if (!map.has(key)) {
      map.set(key, { id: key, name: String(name || key), inCast: Boolean(inCast), lines: [], card: null, people: people || [] });
    }
    const entry = map.get(key);
    if (inCast) entry.inCast = true;
    if (people && people.length) entry.people = people;
    if ((!entry.name || entry.name === entry.id) && name) entry.name = String(name);
    return entry;
  };
  for (const member of ctx.episode?.cast || []) {
    touch(member.characterId || member.name, member.name, true, member.people);
  }
  for (const line of lines) touch(line.characterId || line.speaker, line.speaker, false);
  const list = [...map.values()];
  for (const entry of list) {
    entry.lines = lines.filter((line) => String(line.characterId || line.speaker || "") === entry.id);
    entry.card = ctx.cards[entry.id] || null;
    entry.engine = entry.card?.engine || entry.lines[0]?.engine || "";
    entry.characterGender = entry.lines[0]?.characterGender || voiceGenderFromPeople(entry.people);
    entry.characterAgeBand = entry.lines[0]?.characterAgeBand || "";
    entry.voiceId = entry.lines[0]?.voiceId || "";
    entry.voiceGender = entry.lines[0]?.voiceGender || "";
    entry.genderConflict = entry.lines.some((line) => line.voiceGenderConflict);
    entry.autoFixed = entry.lines.some((line) => line.voiceAutoFixed);
    entry.voiceNote = entry.lines.find((line) => line.voiceNote)?.voiceNote || "";
    // hasCard 只看服务端：本地新建的草稿卡还没保存时不该伪装成「建过卡」
    entry.hasCard = Boolean(ctx.serverCards[entry.id]) || entry.lines.some((line) => line.hasCard);
    entry.ready = entry.lines.filter((line) => line.status === "ready" && !line.placeholder).length;
    entry.placeholder = entry.lines.filter((line) => line.placeholder).length;
    entry.pending = Math.max(0, entry.lines.length - entry.ready - entry.placeholder);
    entry.missing = entry.lines.filter((line) => line.status === "missing_voice");
    const stamps = [];
    let hasTake = false;
    let staleOnly = false;
    for (const line of entry.lines) {
      const readyTakes = (line.takes || []).filter((take) => take.status === "ready" && take.wav);
      if (!readyTakes.length) continue;
      hasTake = true;
      const current = readyTakes.filter((take) => !take.stamp || !line.stamp || take.stamp === line.stamp);
      const stale = readyTakes.filter((take) => take.stamp && line.stamp && take.stamp !== line.stamp);
      for (const take of current) if (take.created) stamps.push(take.created);
      if (!current.length && stale.length) {
        staleOnly = true;
        for (const take of stale) if (take.created) stamps.push(take.created);
      }
      if (!readyTakes.some((take) => take.created) && line.created) stamps.push(line.created);
    }
    stamps.sort();
    const seconds = entry.lines.find((line) => line.status === "ready")?.duration || 0;
    entry.lastTrial = hasTake && stamps.length ? { at: stamps[stamps.length - 1], seconds, stale: staleOnly } : null;
  }
  return list.sort(
    (a, b) => (b.lines.length - a.lines.length) || String(a.name).localeCompare(String(b.name), "zh"),
  );
}

function voiceEngineBadge(name, ctx) {
  if (name === "fake") return { tone: "warn", text: "占位引擎（不是真配音）" };
  if (name === "doubao-api") {
    const configured = Boolean(state.settings?.hasDoubaoAudioKey || state.settings?.hasApiKey);
    return configured
      ? { tone: "ok", text: "方舟 Key 已配置" }
      : { tone: "bad", text: "缺方舟 Key，去设置里填" };
  }
  const info = (ctx.localEngines?.engines || []).find((item) => item.name === name);
  if (!info) return { tone: "idle", text: "本地状态未知" };
  const last = info.lastRun || {};
  if (last.ok === false) {
    return {
      tone: "bad",
      text: `上次试跑跑不动${last.errorCode ? `（${last.errorCode}）` : ""}`,
    };
  }
  if (last.ok) return { tone: "ok", text: `上次试跑通过 · ${voiceSeconds(last.seconds)}` };
  if (!info.installed) return { tone: "idle", text: "模型没装齐" };
  if (!info.pythonReady) return { tone: "bad", text: "解释器路径不对" };
  return { tone: "idle", text: "还没试跑过" };
}

function voiceLineUrl(ctx, lineId, options = {}) {
  const params = new URLSearchParams({ line: String(lineId || ""), t: String(Date.now()) });
  if (options.take) params.set("take", String(options.take));
  if (options.raw) params.set("raw", "1");
  return `/api/episodes/${encodeURIComponent(ctx.episode.id)}/voice/audio?${params.toString()}`;
}

function voiceStopPlayback(ctx) {
  if (ctx.audio) {
    try { ctx.audio.pause(); } catch { /* noop */ }
    ctx.audio = null;
  }
  if (ctx.timer) {
    window.clearTimeout(ctx.timer);
    ctx.timer = 0;
  }
  ctx.playingLine = "";
}

function voicePlayUrl(ctx, url, lineId) {
  voiceStopPlayback(ctx);
  try {
    const audio = new Audio(url);
    audio.addEventListener("ended", () => {
      if (ctx.audio === audio) ctx.playingLine = "";
    });
    ctx.audio = audio;
    ctx.playingLine = lineId || "";
    audio.play().catch(() => toast("这一句还播不了（文件可能还没落盘）。", "error", 4000));
  } catch {
    toast("浏览器不支持音频播放。", "error", 4000);
  }
}

/** 整场连听：按句顺序排队播，句间按后停留白。 */
function voicePlayQueue(ctx, items) {
  voiceStopPlayback(ctx);
  const next = (index) => {
    if (index >= items.length || !ctx.alive) return;
    const item = items[index];
    try {
      const audio = new Audio(item.url);
      ctx.audio = audio;
      ctx.playingLine = item.lineId;
      audio.addEventListener("ended", () => {
        ctx.audio = null;
        ctx.timer = window.setTimeout(() => next(index + 1), Math.round(Math.max(0, item.gap) * 1000) + 60);
      });
      audio.addEventListener("error", () => next(index + 1));
      audio.play().catch(() => next(index + 1));
    } catch {
      next(index + 1);
    }
  };
  next(0);
}

function voiceStatusBarHtml(ctx) {
  const episode = ctx.episode;
  const counts = voiceCounts(voicePlanLines(episode));
  const mode = episode.settings?.audioMode || "native";
  const fit = episode.voiceFit || {};
  const fitRows = Array.isArray(fit.scenes) ? fit.scenes : [];
  const speeded = fitRows.filter((row) => Number(row.speed || 1) > 1.001).length;
  const overflow = (Array.isArray(fit.overflow) ? fit.overflow : []).length;
  const engineName = state.settings?.voiceEngine || "";
  const running = ctx.job?.status === "running";
  const modeWarn = mode === "native" && counts.ready > 0;
  const dirtyTotal = ctx.dirtyLines.size + ctx.dirtyCards.size;
  return `<div class="vp-status">
    <div class="vp-status-row">
      <span class="vp-stat"><b>${counts.total}</b> 句</span>
      <span class="vp-stat is-ok"><b>${counts.realReady}</b> 已配</span>
      <span class="vp-stat is-warn"><b>${counts.pending}</b> 待配</span>
      ${counts.placeholder ? `<span class="vp-stat is-bad" title="正弦波占位，整集配音会把它们重录成真音频"><b>${counts.placeholder}</b> 句占位音</span>` : ""}
      ${counts.stale ? `<span class="vp-stat is-warn"><b>${counts.stale}</b> 需重配</span>` : ""}
      ${counts.missing ? `<span class="vp-stat is-bad"><b>${counts.missing}</b> 缺声音</span>` : ""}
      ${counts.failed ? `<span class="vp-stat is-bad"><b>${counts.failed}</b> 失败</span>` : ""}
      <span class="vp-stat ${ctx.episode.voicePlan?.locked ? "is-ok" : "is-warn"}" title="定稿后才允许整集配音">${ctx.episode.voicePlan?.locked ? "已定稿" : "未定稿"}</span>
      <span class="vp-stat is-dim">语速分段 ${ctx.episode.voiceSummary?.paced ?? 0}/${ctx.episode.voiceSummary?.count ?? 0}</span>
      <span class="vp-stat is-dim">默认引擎：${escapeHtml(voiceEngineLabel(engineName))}</span>
    </div>
    <div class="vp-mode${modeWarn ? " is-warn" : ""}">
      <span class="vp-mode-label">合成模式</span>
      <select data-vp-mode>
        <option value="native"${mode === "native" ? " selected" : ""}>保留视频原声</option>
        <option value="tts_post"${mode === "tts_post" ? " selected" : ""}>整条替换为配音</option>
        <option value="tts_post_keep_bed"${mode === "tts_post_keep_bed" ? " selected" : ""}>保留环境声，只换对白</option>
      </select>
      ${modeWarn
        ? `<span class="vp-mode-warn">⚠ 成片会保留视频原声，这套配音不会进片</span><button type="button" class="text-link" data-vp-action="mode-replace">改成「整条替换」</button>`
        : mode === "tts_post_keep_bed"
          ? `<button type="button" class="text-link" data-vp-action="stems" title="用 Seed-Audio 把每镜原声拆成人声/音效/音乐（计费）">分轨</button>`
          : ""}
    </div>
    <div class="vp-fitline">
      <span>时长适配：${speeded} 镜变速 · ${overflow ? `<b class="is-bad">${overflow} 镜塞不进</b>` : "0 镜塞不进"}</span>
      ${fit.updated ? `<span class="is-dim">更新于 ${escapeHtml(voiceClock(fit.updated))}</span>` : `<span class="is-dim">还没适配过</span>`}
      <button type="button" class="text-link" data-vp-action="fit">适配一次</button>
    </div>
    <div class="vp-dirty" id="vp-dirty-note"${dirtyTotal ? "" : " hidden"}>有未保存的修改：${ctx.dirtyLines.size} 处表演/语速 · ${ctx.dirtyCards.size} 张声音卡</div>
    ${running ? `<div class="vp-progress" id="vp-progress">${escapeHtml(voiceJobLabel(ctx.job))}</div>` : ""}
  </div>`;
}

function voiceGroupStats(groupLines, sceneMap) {
  const byScene = new Map();
  for (const line of groupLines) {
    const key = String(line.sceneId || "");
    if (!byScene.has(key)) byScene.set(key, []);
    byScene.get(key).push(line);
  }
  let shots = 0;
  let need = 0;
  let over = 0;
  for (const [sceneId, sceneLines] of byScene) {
    shots += 1;
    const scene = sceneMap.get(sceneId) || {};
    const play = Number(scene.duration || 0);
    const sceneNeed = voiceSceneNeed(sceneLines, false);
    need += sceneNeed;
    if (play > 0 && sceneNeed > play + 0.02) over += 1;
  }
  return { shots, need, over };
}

function voiceLineRowHtml(line, ctx, options = {}) {
  const placeholder = Boolean(line.placeholder);
  const state = placeholder && line.status === "ready"
    ? { label: "占位音", tone: "bad" }
    : (line.voiceGenderConflict
      ? { label: "音色不符", tone: "bad" }
      : (line.status === "missing_voice" && /性别/.test(line.error || "")
        ? { label: "缺性别", tone: "bad" }
        : voiceStateOf(line)));
  const seconds = voiceLineSeconds(line, true);
  const fitRate = Number(line.fitRate || 0);
  const takes = (line.takes || []).filter((take) => take.status === "ready");
  const selected = line.selectedTakeId || takes[0]?.id || "";
  const otherTakes = takes.filter((take) => take.id !== selected);
  const expanded = ctx.expandedLines.has(String(line.id));
  const sceneTitle = options.showShot ? String(options.sceneTitle || "").slice(0, 12) : "";
  return `<div class="vp-line${ctx.highlight === line.id ? " is-flash" : ""}" data-vp-line="${escapeAttr(line.id || "")}">
    <div class="vp-line-main">
      ${sceneTitle ? `<span class="vp-shot" title="${escapeAttr(options.sceneTitle || "")}">${escapeHtml(sceneTitle)}</span>` : ""}
      <span class="vp-speaker">${escapeHtml(line.speaker || "—")}</span>
      <span class="vp-text" title="${escapeAttr(line.text || "")}">${escapeHtml(line.text || "")}</span>
      <span class="vp-chip is-${state.tone}" title="${escapeAttr(line.error || "")}">${escapeHtml(state.label)}</span>
      ${seconds && (line.status === "ready" || line.status === "stale") ? `<span class="vp-chip is-dim">${voiceSeconds(seconds)}${fitRate > 1.001 ? ` · ×${fitRate.toFixed(2)}` : ""}</span>` : ""}
      ${line.estimate?.seconds ? `<span class="vp-chip is-dim" title="按分句语速估的时长">预计 ${voiceSeconds(line.estimate.seconds)}</span>` : ""}
      ${line.voiceUncertain && line.status !== "missing_voice" ? `<span class="vp-chip is-warn" title="这个角色还没标性别，用的是卡上写死的音色，可能不对">性别未定</span>` : ""}
      ${line.voiceAutoFixed ? `<span class="vp-chip is-warn" title="${escapeAttr(line.voiceNote || "卡上音色性别不对，已按角色性别自动改配")}">已自动改配</span>` : ""}
      ${line.hasCard === false ? `<span class="vp-chip is-warn" title="这句话的角色在 vault 里还没有声音卡">未建卡</span>` : ""}
      <span class="vp-line-actions">
        ${line.status === "ready" ? `<button type="button" class="text-link" data-vp-action="play" data-line="${escapeAttr(line.id)}" data-raw="0">试听</button>` : ""}
        ${line.fitWav ? `<button type="button" class="text-link" data-vp-action="play" data-line="${escapeAttr(line.id)}" data-raw="1" title="变速前的原始 take">原速</button>` : ""}
        <button type="button" class="text-link" data-vp-action="preview" data-line="${escapeAttr(line.id)}" title="只合成这一句：约 60 秒、1 次请求，会覆盖这句现在的 take">试配</button>
        <button type="button" class="text-link" data-vp-action="toggle-tune" data-line="${escapeAttr(line.id)}" title="前停 / 后停 / 抢话 / 表演提示">气口${expanded ? "▴" : "▾"}</button>
      </span>
    </div>
    ${takes.length ? `<div class="vp-takes"><span class="vp-takes-label">take</span>${takes.map((take) => {
      const staleTake = Boolean(take.stamp && line.stamp && take.stamp !== line.stamp);
      return `<button type="button" class="vp-take${take.id === selected ? " is-selected" : ""}${take.provider === "fake" ? " is-placeholder" : ""}${staleTake ? " is-stale" : ""}" data-vp-action="play-take" data-line="${escapeAttr(line.id)}" data-take="${escapeAttr(take.id)}" title="${escapeAttr(`${take.provider || "旧 take"} · ${voiceSeconds(take.duration)}${take.id === selected ? " · 正在使用" : ""}${staleTake ? " · 旧音色/旧表演，需重配" : ""}`)}">${escapeHtml(take.id)} · ${voiceSeconds(take.duration)}${take.id === selected ? " ✓" : ""}</button>`;
    }).join("")}${otherTakes.map((take) => `<button type="button" class="vp-take-use" data-vp-action="select-take" data-line="${escapeAttr(line.id)}" data-take="${escapeAttr(take.id)}">改用 ${escapeHtml(take.id)}</button>`).join("")}</div>` : ""}
    ${expanded && Array.isArray(line.segments) && line.segments.length ? `<div class="vp-segments">
      <span class="vp-takes-label">语速分段</span>
      ${line.segments.map((seg, index) => `<span class="vp-segment">
        <b title="${escapeAttr(seg.text || "")}">${escapeHtml(String(seg.text || "").slice(0, 12))}</b>
        <input type="number" min="0.7" max="1.6" step="0.01" data-vp-segment-field data-line="${escapeAttr(line.id)}" data-segment-index="${index}" value="${escapeAttr(seg.rate ?? 1)}" title="这一段相对常态的倍率">
        <em>${Number(line.estimate?.segments?.[index]?.seconds || 0).toFixed(1)}s</em>
      </span>`).join("")}
    </div>` : ""}
    ${expanded ? `<div class="vp-tune">
      <label>前停<input type="number" min="0" max="1.5" step="0.05" data-vp-line-field="pauseBefore" data-line="${escapeAttr(line.id)}" value="${escapeAttr(line.pauseBefore ?? 0.15)}"></label>
      <label>后停<input type="number" min="0" max="1.5" step="0.05" data-vp-line-field="pauseAfter" data-line="${escapeAttr(line.id)}" value="${escapeAttr(line.pauseAfter ?? 0.15)}"></label>
      <label>抢话<input type="number" min="0" max="1" step="0.05" data-vp-line-field="overlap" data-line="${escapeAttr(line.id)}" value="${escapeAttr(line.overlap ?? 0)}"></label>
      <label class="vp-direction">表演提示<input type="text" maxlength="300" data-vp-line-field="direction" data-line="${escapeAttr(line.id)}" value="${escapeAttr(line.performance?.direction || "")}" placeholder="半笑、压低、尾音收住…"></label>
    </div>` : ""}
  </div>`;
}

function voiceGroups(ctx) {
  const lines = voicePlanLines(ctx.episode);
  const sceneBeat = new Map();
  for (const beat of ctx.episode.beats || []) {
    if (!beat || !beat.id) continue;
    for (const sceneId of beat.sceneIds || []) sceneBeat.set(String(sceneId), beat);
  }
  const order = [];
  const groups = new Map();
  for (const line of lines) {
    const sceneId = String(line.sceneId || "");
    const beat = sceneBeat.get(sceneId);
    const key = beat ? `beat:${beat.id}` : `scene:${sceneId}`;
    if (!groups.has(key)) {
      groups.set(key, { key, beat, lines: [] });
      order.push(key);
    }
    groups.get(key).lines.push(line);
  }
  return order.map((key) => groups.get(key));
}

function voiceGroupLines(ctx, key) {
  return voiceGroups(ctx).find((group) => group.key === key)?.lines || [];
}

function voiceLinesPaneHtml(ctx) {
  const lines = voicePlanLines(ctx.episode);
  if (!lines.length) {
    return `<div class="vp-empty">还没有逐句计划。点底部「生成 / 更新计划」，按现在的台词和声音卡算一份（免费）。</div>`;
  }
  const sceneMap = voiceSceneMap(ctx.episode);
  return `<div class="vp-groups">${voiceGroups(ctx).map((group) => {
    const groupLines = group.lines;
    const collapsed = ctx.collapsed.has(group.key);
    const stats = voiceGroupStats(groupLines, sceneMap);
    const readyLines = groupLines.filter((line) => line.status === "ready");
    const firstSceneId = String(groupLines[0]?.sceneId || "");
    const firstScene = sceneMap.get(firstSceneId) || {};
    const title = group.beat?.title || firstScene.title || firstSceneId || "未分场";
    const meta = stats.shots === 1
      ? `镜 ${Number(firstScene.duration || 0) ? `${Number(firstScene.duration).toFixed(1)}s` : "待定"} · ${readyLines.length ? `需 ${stats.need.toFixed(1)}s` : "还没配"} · ${groupLines.length} 句`
      : `${stats.shots} 镜 · ${groupLines.length} 句${readyLines.length ? "" : " · 还没配"}${stats.over ? ` · <b class="is-bad">${stats.over} 句超出镜头</b>` : ""}`;
    return `<section class="vp-group">
      <header class="vp-group-head">
        <button type="button" class="vp-caret" data-vp-action="toggle-group" data-scene="${escapeAttr(group.key)}" aria-label="折叠这一组">${collapsed ? "▸" : "▾"}</button>
        <b title="${escapeAttr(String(title))}">${escapeHtml(String(title).slice(0, 22))}</b>
        <span class="vp-group-meta">${meta}</span>
        <span class="vp-group-actions">
          ${readyLines.length ? `<button type="button" class="text-link" data-vp-action="play-scene" data-scene="${escapeAttr(group.key)}">连听这一组</button>` : ""}
        </span>
      </header>
      ${collapsed ? "" : `<div class="vp-lines">${groupLines.map((line) => voiceLineRowHtml(line, ctx, {
        showShot: stats.shots > 1,
        sceneTitle: sceneMap.get(String(line.sceneId || ""))?.title || "",
      })).join("")}</div>`}
    </section>`;
  }).join("")}</div>`;
}

function voiceCardsPaneHtml(ctx) {
  const characters = voicePanelCharacters(ctx);
  if (!characters.length) return `<div class="vp-empty">还没有角色。先在分镜里确认人物表。</div>`;
  const engines = ["doubao-api", "fake", "index-tts", "cosyvoice", "gpt-sovits"];
  return `<div class="vp-cards">${characters.map((entry) => {
    const card = entry.card || {};
    const engine = card.engine || entry.engine || "doubao-api";
    const badge = voiceEngineBadge(engine, ctx);
    const trial = entry.lastTrial;
    const dirty = ctx.dirtyCards.has(entry.id);
    const need = entry.missing[0]?.error || "";
    const usage = entry.lines.length
      ? `用于 ${entry.lines.length} 句 · 已配 ${entry.ready}${entry.placeholder ? ` · 占位 ${entry.placeholder}` : ""}${entry.pending ? ` · 待配 ${entry.pending}` : ""}`
      : "剧本里还没有台词";
    // 引擎决定哪些字段有意义：豆包只要音色 ID，本地克隆引擎要参考音频，GPT-SoVITS 还要转写。
    const isDoubao = engine === "doubao-api";
    const isFake = engine === "fake";
    const isLocal = !isDoubao && !isFake;
    const showSpeaker = isDoubao || Boolean(card.doubaoVoice);
    const showRef = isLocal || Boolean(card.refAudio);
    const showRefText = engine === "gpt-sovits" || Boolean(card.refText);
    return `<article class="vp-card${dirty ? " is-dirty" : ""}" data-vp-card="${escapeAttr(entry.id)}" data-vp-name="${escapeAttr(entry.name)}">
      <header class="vp-card-head">
        <b>${escapeHtml(entry.name)}</b>
        ${entry.inCast ? "" : `<span class="vp-chip is-warn" title="不在 cast 表里（旁白 / 临时角色），用的是说话人名下的卡">未入 cast</span>`}
        ${entry.genderConflict ? `<span class="vp-chip is-bad" title="卡上的音色性别和角色不符，定稿会拦下">音色性别不符</span>` : ""}
        ${!entry.characterGender && !card.voiceGender ? `<span class="vp-chip is-warn" title="这个角色没有性别信息（不在 cast 表里），先在「声线细节」里标一下">未标性别</span>` : ""}
        ${card.voiceInference?.source === "ai" ? `<span class="vp-chip is-dim" title="${escapeAttr(card.voiceInference.reason || "")}">AI 推断</span>` : ""}
        ${card.voiceDesign?.wav ? `<span class="vp-chip is-ok" title="${escapeAttr(card.voiceDesign.hint || "")}">自建音色</span>` : ""}
        ${card.voicePreset ? `<span class="vp-chip is-dim" title="按原型预设补的声线（可手改）">${escapeHtml(card.voicePreset)}</span>` : ""}
        ${Array.isArray(card.voicePool?.users) && card.voicePool.users.length > 1 ? `<span class="vp-chip is-dim" title="群演音色池：${escapeAttr(card.voicePool.users.join("、"))}">群演音色 · ${card.voicePool.users.length}人共用</span>` : ""}
        ${entry.autoFixed ? `<span class="vp-chip is-warn" title="${escapeAttr(entry.voiceNote || "")}">已自动改配</span>` : ""}
        <span class="vp-card-usage">${escapeHtml(usage)}</span>
        <span class="vp-chip is-${trial ? "ok" : "idle"}">${trial ? `试听过 · ${escapeHtml(voiceClock(trial.at))}${trial.seconds ? ` · ${voiceSeconds(trial.seconds)}` : ""}${trial.stale ? " · 旧音色" : ""}` : "还没试听过"}</span>
      </header>
      ${need ? `<p class="vp-card-need">⚠ ${escapeHtml(need)}</p>` : ""}
      <div class="vp-card-body">
        <label>引擎<select data-vp-card-field="engine">${engines.map((name) => `<option value="${name}"${engine === name ? " selected" : ""}>${escapeHtml(voiceEngineLabel(name))}</option>`).join("")}</select></label>
        <span class="vp-engine-badge is-${badge.tone}">${escapeHtml(badge.text)}</span>
        ${showSpeaker ? `<label class="${showRef ? "" : "vp-wide"}">豆包音色 ID<input type="text" maxlength="120" data-vp-card-field="doubaoVoice" value="${escapeAttr(card.doubaoVoice || "")}" placeholder="留空 = 用自建音色 / 音色库"><button type="button" class="vp-mini" data-vp-action="recommend-voice" data-card="${escapeAttr(entry.id)}" title="按角色的性别/年龄从音色库挑一条">推荐音色</button></label>` : ""}
        ${showRef ? `<label class="${showSpeaker ? "" : "vp-wide"}">参考音频<input type="text" maxlength="240" data-vp-card-field="refAudio" value="${escapeAttr(card.refAudio || "")}" placeholder="voices/refs/xxx.wav"></label>` : ""}
        ${showRefText ? `<label class="vp-full">参考音频转写<input type="text" maxlength="240" data-vp-card-field="refText" value="${escapeAttr(card.refText || "")}" placeholder="GPT-SoVITS 必填：这段参考音频说了什么"></label>` : ""}
      </div>
      <div class="vp-preset-pick">
        <span class="vp-hint">音色卡</span>
        <select data-vp-preset-select="${escapeAttr(entry.id)}">
          <option value="">（不套用）</option>
          ${(ctx.presets || []).map((preset) => `<option value="${escapeAttr(preset.id)}"${card.voicePreset === preset.label ? " selected" : ""}>${escapeHtml(preset.label)} · ${escapeHtml(preset.category)}</option>`).join("")}
        </select>
        <button type="button" class="button button-outline" data-vp-action="apply-preset" data-card="${escapeAttr(entry.id)}">套用</button>
        <span class="vp-preset-summary">${escapeHtml(voicePresetSummary(ctx, card.voicePreset))}</span>
      </div>
      <details class="vp-profile"${entry.genderConflict ? " open" : ""}>
        <summary>声线细节 · ${escapeHtml([voiceGenderLabel(card.voiceGender || entry.characterGender), card.voiceProfile?.pitch, card.voiceProfile?.texture].filter(Boolean).join(" · ") || "未填")}</summary>
        <div class="vp-profile-grid">
          <label>性别<select data-vp-card-field="voiceGender">
            <option value=""${!card.voiceGender ? " selected" : ""}>自动（从音色 ID 推断）</option>
            <option value="male"${card.voiceGender === "male" ? " selected" : ""}>男</option>
            <option value="female"${card.voiceGender === "female" ? " selected" : ""}>女</option>
            <option value="neutral"${card.voiceGender === "neutral" ? " selected" : ""}>中性</option>
          </select></label>
          <label>年龄带<select data-vp-card-field="voiceAgeBand">
            <option value=""${!card.voiceAgeBand ? " selected" : ""}>未知</option>
            <option value="child"${card.voiceAgeBand === "child" ? " selected" : ""}>儿童</option>
            <option value="teen"${card.voiceAgeBand === "teen" ? " selected" : ""}>青少年</option>
            <option value="adult"${card.voiceAgeBand === "adult" ? " selected" : ""}>青年</option>
            <option value="middle"${card.voiceAgeBand === "middle" ? " selected" : ""}>中年</option>
            <option value="elder"${card.voiceAgeBand === "elder" ? " selected" : ""}>老年</option>
          </select></label>
          <label>音高<input type="text" maxlength="40" data-vp-card-field="voiceProfile.pitch" value="${escapeAttr(card.voiceProfile?.pitch || "")}" placeholder="中低 / 低 / 高"></label>
          <label>质感<input type="text" maxlength="40" data-vp-card-field="voiceProfile.texture" value="${escapeAttr(card.voiceProfile?.texture || "")}" placeholder="略沙 / 气声 / 清亮"></label>
          <label>能量<input type="text" maxlength="40" data-vp-card-field="voiceProfile.energy" value="${escapeAttr(card.voiceProfile?.energy || "")}" placeholder="收着说 / 放开"></label>
          <label>口音<input type="text" maxlength="60" data-vp-card-field="voiceProfile.accent" value="${escapeAttr(card.voiceProfile?.accent || "")}" placeholder="普通话 / 文白夹杂"></label>
          <label>语速基线<input type="number" min="0.7" max="1.3" step="0.01" data-vp-card-field="voiceProfile.baseRate" value="${escapeAttr(card.voiceProfile?.baseRate ?? 1)}"></label>
          <label>口头禅<input type="text" maxlength="60" data-vp-card-field="catchphrase" value="${escapeAttr(card.catchphrase || "")}" placeholder="汝等 / 罢了"></label>
          <label>默认情绪<input type="text" maxlength="80" data-vp-card-field="defaultEmotion" value="${escapeAttr(card.defaultEmotion || "")}" placeholder="压抑的坚决，不笑"></label>
        </div>
        <p class="vp-profile-note">音高/质感/能量会写进 Seed-Audio 的「角色画像」，语速基线乘在每句的 rate 上。</p>
      </details>
      ${card.voiceDesign?.wav ? `<p class="vp-infer vp-design">自建音色：${escapeHtml(String(card.voiceDesign.seconds || "?"))}s · ${escapeHtml(card.voiceDesign.hint || "")}</p>` : ""}
      ${card.voiceVariant ? `<p class="vp-infer vp-variant">个体差异：${escapeHtml(voiceVariantText(card) || "标准")}</p>` : ""}
      ${card.voiceInference?.source === "ai" ? `<p class="vp-infer">模型推断：${escapeHtml(card.voiceType || "—")} · ${escapeHtml(voiceGenderLabel(card.voiceGender) || "?")}${card.voiceAgeBand ? ` ${escapeHtml(VOICE_AGE_LABELS[card.voiceAgeBand] || card.voiceAgeBand)}` : ""}${card.voiceInference.confidence ? ` · 置信度 ${escapeHtml(card.voiceInference.confidence)}` : ""}${Array.isArray(card.voiceInference.fields) && card.voiceInference.fields.length ? ` · 补全 ${card.voiceInference.fields.length} 项` : ""}${card.voiceInference.voiceHint ? ` — ${escapeHtml(card.voiceInference.voiceHint)}` : ""}</p>` : ""}
      <footer class="vp-card-foot">
        <span class="vp-hint">${escapeHtml(VOICE_CARD_HINTS[engine] || "")}</span>
        ${card.voiceDesign?.wav
          ? `<button type="button" class="button button-ghost" data-vp-action="play-voice" data-card="${escapeAttr(entry.id)}">试听音色</button><button type="button" class="button button-ghost" data-vp-action="design" data-card="${escapeAttr(entry.id)}" title="重新用当前声线描述生成一段参考音频">重新设计</button>`
          : `<button type="button" class="button button-ghost" data-vp-action="design" data-card="${escapeAttr(entry.id)}" title="用声音卡的声线描述生成一段参考音频（1 次音频生成，约 30–90 秒），存进 vault 作为自建音色">设计音色</button>`}
        <button type="button" class="button button-ghost" data-vp-action="infer-card" data-card="${escapeAttr(entry.id)}" data-card-name="${escapeAttr(entry.name)}" title="让文本模型根据角色名和台词推断性别/年龄段/声线">推断声线</button>
        <button type="button" class="button button-ghost" data-vp-action="save-card" data-card="${escapeAttr(entry.id)}"${dirty ? "" : " disabled"}>${dirty ? "保存这张卡" : "已保存"}</button>
      </footer>
    </article>`;
  }).join("")}</div>`;
}

function voiceQcPaneHtml(ctx) {
  const qc = ctx.episode.voiceQc || {};
  const fit = ctx.episode.voiceFit || {};
  const issues = Array.isArray(qc.issues) ? qc.issues : [];
  const rows = Array.isArray(fit.scenes) ? fit.scenes : [];
  const sceneMap = voiceSceneMap(ctx.episode);
  const overflow = Array.isArray(fit.overflow) ? fit.overflow : [];
  // 「还没配音」23 条会把真正需要处理的问题淹掉：只列要动手的，其余折成一行计数。
  const undubbed = issues.filter((issue) => issue.code === "draft").length;
  const actionable = issues.filter((issue) => issue.code !== "draft");
  const actionErrors = actionable.filter((issue) => issue.level === "error").length;
  const actionWarnings = actionable.length - actionErrors;
  const readyReal = Math.max(0, Number(qc.ready || 0) - Number(qc.placeholder || 0));
  return `<div class="vp-qc">
    <div class="vp-qc-head">
      <b>质检</b>
      <span>${qc.updated ? `更新于 ${escapeHtml(voiceClock(qc.updated))}` : "还没跑过"}</span>
      <span>${qc.lines ? `${readyReal}/${qc.lines} 句就绪${qc.placeholder ? ` · ${qc.placeholder} 句占位` : ""} · ${Number(qc.seconds || 0).toFixed(1)}s` : "—"}</span>
      <span>${actionable.length ? `需处理：错误 ${actionErrors} · 警告 ${actionWarnings}` : "没有需要处理的问题"}</span>
      ${undubbed ? `<span class="is-dim">${undubbed} 句未配（整集配音会补）</span>` : ""}
    </div>
    ${actionable.length
      ? `<ul class="vp-issues">${actionable.map((issue) => `<li class="is-${issue.level === "error" ? "bad" : "warn"}"${issue.lineId ? ` data-vp-action="jump" data-line="${escapeAttr(issue.lineId)}" title="跳到这一句"` : ""}>${issue.level === "error" ? "⛔" : "⚠"} ${escapeHtml(issue.message || issue.code || "")}</li>`).join("")}</ul>`
      : `<p class="vp-empty">${undubbed ? "没有需要你处理的问题（剩下的未配句整集配音会补）。" : "没有质检问题。"}</p>`}
    <div class="vp-qc-head">
      <b>时长适配</b>
      <span>头 ${fit.headPad ?? 0.12}s / 尾 ${fit.tailPad ?? 0.25}s · 变速上限 ×${fit.speedMax ?? 1.18}</span>
    </div>
    ${rows.length
      ? `<table class="vp-fit-table"><thead><tr><th>场次</th><th>镜头</th><th>需要</th><th>可用</th><th>变速</th><th>结果</th></tr></thead><tbody>${rows.map((row) => {
        const scene = sceneMap.get(String(row.sceneId)) || {};
        return `<tr${row.overflow > 0 ? ' class="is-bad"' : ""}>
          <td>${escapeHtml(String(scene.title || row.sceneId || "").slice(0, 16))}</td>
          <td>${row.mode === "audio_first" ? "待生成" : `${Number(row.play || 0).toFixed(1)}s`}</td>
          <td>${Number(row.need || 0).toFixed(1)}s</td>
          <td>${Number(row.usable || 0).toFixed(1)}s</td>
          <td>${Number(row.speed || 1) > 1.001 ? `×${Number(row.speed).toFixed(2)}` : "—"}</td>
          <td>${row.overflow > 0 ? `仍超 ${Number(row.overflow).toFixed(1)}s` : row.mode === "audio_first" ? "镜头跟着配音定" : "放得下"}</td>
        </tr>`;
      }).join("")}</tbody></table>`
      : `<p class="vp-empty">还没有可适配的镜头。</p>`}
    ${overflow.length ? `<p class="vp-overflow">${overflow.map((item) => `⚠ ${escapeHtml(item)}`).join("<br>")}</p>` : ""}
  </div>`;
}

function voicePlanChecks(episode) {
  const plan = episode?.voicePlan || {};
  if (plan.checks && Array.isArray(plan.checks.blockers)) {
    return {
      blockers: [...new Set(plan.checks.blockers)],
      notes: Array.isArray(plan.checks.notes) ? plan.checks.notes : [],
    };
  }
  const lines = voicePlanLines(episode);
  const blockers = [];
  const notes = [];
  for (const line of lines) {
    if (line.status === "missing_voice") blockers.push(`「${line.speaker || line.characterId}」${line.error || "缺声音"}`);
    else if (line.voiceGenderConflict) {
      blockers.push(
        `「${line.speaker || line.characterId}」音色性别不符（角色 ${voiceGenderLabel(line.characterGender) || "?"} / `
        + `音色 ${voiceGenderLabel(line.voiceGender) || "?"}）`,
      );
    }
  }
  const paced = lines.filter((line) => Array.isArray(line.segments) && line.segments.length > 1).length;
  if (lines.length && !paced) notes.push("全片还是整句匀速：可以点「重排语速」让文本模型分句配速，也可以保持现状。");
  else if (lines.length) notes.push(`${lines.length - paced} 句还没做语速分段（短句匀速也可以接受）。`);
  const uncertain = lines.filter((line) => line.voiceUncertain);
  if (uncertain.length) {
    const names = [...new Set(uncertain.map((line) => line.speaker || line.characterId || ""))];
    notes.push(`这些角色还没标性别（用的是卡上写死的音色，可能和角色对不上）：${names.slice(0, 8).join("、")}`);
  }
  const autoFixed = lines.filter((line) => line.voiceAutoFixed);
  if (autoFixed.length) {
    const names = [...new Set(autoFixed.map((line) => line.speaker || line.characterId || ""))];
    notes.push(`这些角色的卡上音色性别不对，已按角色性别自动改配音色库里的声音（卡本身未改）：${names.slice(0, 8).join("、")}`);
  }
  return { blockers, notes };
}

function voiceLockPaneHtml(ctx) {
  const plan = ctx.episode.voicePlan || {};
  const lines = voicePlanLines(ctx.episode);
  const summary = ctx.episode.voiceSummary || {};
  const checks = voicePlanChecks(ctx.episode);
  const locked = Boolean(plan.locked);
  const sceneMap = voiceSceneMap(ctx.episode);
  const rows = lines.map((line) => {
    const scene = sceneMap.get(String(line.sceneId || "")) || {};
    const shot = Number(scene.duration || 0);
    const estimate = Number(line.estimate?.seconds || 0);
    const over = shot > 0 && estimate > shot + 0.02;
    const segments = Array.isArray(line.segments) ? line.segments : [];
    return `<tr${line.voiceGenderConflict || line.status === "missing_voice" ? ' class="is-bad"' : over || line.voiceUncertain || line.voiceAutoFixed ? ' class="is-warn"' : ""}>
      <td>${escapeHtml(line.id || "")}</td>
      <td>${escapeHtml(line.speaker || "")}</td>
      <td>${escapeHtml(line.voiceId || "—")}</td>
      <td>${escapeHtml(voiceGenderLabel(line.voiceGender) || "—")}${line.voiceGenderConflict ? " ⚠" : ""}</td>
      <td>${segments.length > 1 ? segments.map((seg) => Number(seg.rate || 1).toFixed(2)).join(" / ") : "匀速"}</td>
      <td>${estimate ? `${estimate.toFixed(1)}s` : "—"}</td>
      <td>${shot ? `${shot.toFixed(1)}s` : (scene.videoFile ? "?" : "待生成")}</td>
      <td>${line.voiceGenderConflict ? "性别不符" : line.status === "missing_voice" ? "缺声音" : line.voiceAutoFixed ? "已按性别改配" : line.voiceUncertain ? "性别未定" : over ? `超 ${(estimate - shot).toFixed(1)}s` : shot ? "放得下" : "由配音定镜"}</td>
    </tr>`;
  }).join("");
  return `<div class="vp-lock">
    <div class="vp-lock-head">
      <b class="${locked ? "is-ok" : "is-warn"}">${locked ? "已定稿" : "未定稿"}</b>
      <span>${locked ? `定稿于 ${escapeHtml(voiceClock(plan.lockedAt))}` : "定稿后才允许整集配音；单句试配随时可以"}</span>
      <span>语速分段 ${summary.paced ?? 0}/${summary.count ?? 0} 句</span>
      <span>预计 ${Number(summary.estimated || 0).toFixed(1)}s</span>
      <span class="vp-lock-actions">
        <button type="button" class="button button-ghost" data-vp-action="pacing" title="让文本模型给台词分句并配速（会重写 dialogue[].segments）">重排语速</button>
        <button type="button" class="button ${locked ? "button-ghost" : "button-accent"}" data-vp-action="${locked ? "unlock" : "lock"}">${locked ? "解除定稿" : "确认定稿"}</button>
      </span>
    </div>
    ${checks.blockers?.length
      ? `<ul class="vp-issues">${checks.blockers.map((item) => `<li class="is-bad">⛔ ${escapeHtml(item)}</li>`).join("")}</ul>
         ${checks.blockers.some((item) => item.includes("性别")) ? `<button type="button" class="button button-outline vp-infer-btn" data-vp-action="infer" title="让文本模型根据角色名和台词推断性别/年龄段/声线，写进声音卡（之后仍需选实际音色 ID）">让推理模型补全性别 / 声线</button>` : ""}`
      : `<p class="vp-empty">没有必须先解决的阻塞项。</p>`}
    ${checks.notes?.length ? `<p class="vp-note">${checks.notes.map((item) => escapeHtml(item)).join("<br>")}</p>` : ""}
    ${lines.length
      ? `<table class="vp-lock-table"><thead><tr><th>句</th><th>角色</th><th>音色</th><th>性别</th><th>分段倍率</th><th>预计</th><th>镜头</th><th>结论</th></tr></thead><tbody>${rows}</tbody></table>`
      : `<p class="vp-empty">还没有逐句计划。</p>`}
  </div>`;
}

function voiceActionsHtml(ctx) {
  const counts = voiceCounts(voicePlanLines(ctx.episode));
  const job = ctx.job || {};
  const running = job.status === "running";
  const locked = Boolean(ctx.episode.voicePlan?.locked);
  return `<button type="button" class="button button-ghost" data-vp-action="plan">生成 / 更新计划</button>
      <button type="button" class="button button-ghost" data-vp-action="cast" title="按台词数分主要/次要：主要角色独立设计，次要角色套音色卡 + 个体差异并优先复用群演音色池（不生成、不花钱）">分配音色</button>
      <button type="button" class="button button-outline" data-vp-action="perf"${ctx.dirtyLines.size ? "" : " disabled"}>保存气口与表演${ctx.dirtyLines.size ? `（${ctx.dirtyLines.size}）` : ""}</button>
      <button type="button" class="button button-outline" data-vp-action="fit" title="本地 ffmpeg，免费；会按镜头实测时长变速，并把没镜头的场次时长回填">时长适配</button>
      ${running
        ? `<button type="button" class="button button-ghost" data-vp-action="stop"${job.stop ? " disabled" : ""}>跑完这句就停</button>`
        : `<button type="button" class="button button-accent" data-vp-action="synth" title="${locked ? "只补没配 / 需重配 / 失败的句子" : "计划还没定稿，点一下会带你去定稿页"}">整集配音（${counts.pending} 句${locked ? "" : " · 需先定稿"}）</button>`}`;
}

function renderVoicePanel(layer, ctx) {
  const panel = $("#voice-panel", layer);
  if (!panel) return;
  const body = layer.querySelector(".modal-body");
  const scrollTop = body ? body.scrollTop : 0;
  const counts = voiceCounts(voicePlanLines(ctx.episode));
  const cardCount = voicePanelCharacters(ctx).length;
  const issueCount = (ctx.episode.voiceQc?.issues || []).length;
  const blockers = voicePlanChecks(ctx.episode).blockers.length;
  const tabCounts = { lines: counts.total, cards: cardCount, lock: blockers, qc: issueCount };
  panel.innerHTML = `
    ${voiceStatusBarHtml(ctx)}
    <div class="voice-tabs vp-tabs">
      ${VOICE_PANEL_TABS.map((tab) => `<button type="button" class="voice-tab${ctx.tab === tab.id ? " is-active" : ""}" data-vp-tab="${tab.id}">${tab.label}（${tabCounts[tab.id]}）</button>`).join("")}
    </div>
    <div class="vp-pane">${ctx.tab === "lines" ? voiceLinesPaneHtml(ctx) : ctx.tab === "cards" ? voiceCardsPaneHtml(ctx) : ctx.tab === "lock" ? voiceLockPaneHtml(ctx) : voiceQcPaneHtml(ctx)}</div>`;
  const actions = $("#voice-actions", layer);
  if (actions) actions.innerHTML = voiceActionsHtml(ctx);
  const footNote = $("#voice-foot-note", layer);
  if (footNote) {
    footNote.textContent = "免费：生成计划 · 时长适配　｜　计费：试配 1 次/句 · 整集配音 = 待配句数（豆包约 60 秒/句）";
  }
  if (body) body.scrollTop = scrollTop;
  if (ctx.highlight) {
    const target = panel.querySelector(`[data-vp-line="${ctx.highlight}"]`);
    if (target) {
      target.scrollIntoView({ block: "center", behavior: "smooth" });
      window.setTimeout(() => target.classList.remove("is-flash"), 1600);
    }
  }
}

function collectVoiceEdits(layer, ctx) {
  for (const field of $$("[data-vp-line-field]", layer)) {
    const line = voicePlanLines(ctx.episode).find((item) => String(item.id) === String(field.dataset.line));
    if (!line) continue;
    const key = field.dataset.vpLineField;
    if (key === "direction") {
      line.performance = { ...(line.performance || {}), direction: field.value.trim() };
    } else {
      line[key] = Number(field.value || 0);
    }
  }
  for (const field of $$("[data-vp-segment-field]", layer)) {
    const line = voicePlanLines(ctx.episode).find((item) => String(item.id) === String(field.dataset.line));
    const index = Number(field.dataset.segmentIndex ?? -1);
    if (!line || !Array.isArray(line.segments) || !line.segments[index]) continue;
    const value = Math.max(0.7, Math.min(1.6, Number(field.value || 1)));
    line.segments[index] = { ...line.segments[index], rate: Number(value.toFixed(3)) };
  }
  for (const row of $$("[data-vp-card]", layer)) collectCardRow(row, ctx);
}

function collectCardRow(row, ctx) {
  const id = row.dataset.vpCard;
  if (!id) return;
  const card = { ...(ctx.cards[id] || {}) };
  card.characterId = id;
  card.name = row.dataset.vpName || card.name || "";
  for (const field of $$("[data-vp-card-field]", row)) {
    const key = field.dataset.vpCardField || "";
    if (key.includes(".")) {
      const [group, sub] = key.split(".");
      const bucket = { ...(card[group] || {}) };
      bucket[sub] = sub === "baseRate" ? Number(field.value || 1) : field.value.trim();
      card[group] = bucket;
    } else if (key === "voiceGender") {
      card[key] = field.value;
    } else {
      card[key] = field.value.trim();
    }
  }
  ctx.cards[id] = card;
}

function refreshVoiceDirty(layer, ctx) {
  const note = $("#vp-dirty-note", layer);
  const total = ctx.dirtyLines.size + ctx.dirtyCards.size;
  if (note) {
    note.hidden = total === 0;
    note.textContent = total
      ? `有未保存的修改：${ctx.dirtyLines.size} 处表演/语速 · ${ctx.dirtyCards.size} 张声音卡`
      : "";
  }
  const perf = $('[data-vp-action="perf"]', layer);
  if (perf) {
    perf.disabled = ctx.dirtyLines.size === 0;
    perf.textContent = ctx.dirtyLines.size ? `保存气口与表演（${ctx.dirtyLines.size}）` : "保存气口与表演";
  }
  const saveButtons = $$('[data-vp-action="save-card"]', layer);
  for (const button of saveButtons) {
    const dirty = ctx.dirtyCards.has(button.dataset.card);
    button.disabled = !dirty;
    button.textContent = dirty ? "保存这张卡" : "已保存";
  }
}

function markVoiceDirty(event, layer, ctx) {
  const lineField = event.target.closest?.("[data-vp-line-field], [data-vp-segment-field]");
  if (lineField) {
    ctx.dirtyLines.add(String(lineField.dataset.line || ""));
    refreshVoiceDirty(layer, ctx);
    return;
  }
  const cardRow = event.target.closest?.("[data-vp-card]");
  if (cardRow && event.target.closest("[data-vp-card-field]")) {
    const id = String(cardRow.dataset.vpCard || "");
    ctx.dirtyCards.add(id);
    collectCardRow(cardRow, ctx);
    refreshVoiceDirty(layer, ctx);
  }
}

async function voiceSaveCard(ctx, characterId) {
  const card = ctx.cards[characterId] || {};
  const body = {
    characterId,
    name: card.name || "",
    engine: card.engine || "fake",
    refAudio: card.refAudio || "",
    refText: card.refText || "",
    doubaoVoice: card.doubaoVoice || "",
    voiceGender: card.voiceGender || "",
    voiceAgeBand: card.voiceAgeBand || "",
    voiceProfile: card.voiceProfile || {},
    catchphrase: card.catchphrase || "",
    defaultEmotion: card.defaultEmotion || "",
    avoidReference: card.avoidReference || "",
  };
  const data = await api(`/api/voices/${encodeURIComponent(characterId)}`, { method: "PUT", body });
  if (data.voice) {
    ctx.cards[characterId] = { ...(ctx.cards[characterId] || {}), ...data.voice };
    ctx.serverCards[characterId] = data.voice;
  }
  return data.voice;
}

async function voiceSavePerformance(ctx) {
  const lines = voicePlanLines(ctx.episode);
  if (!lines.length) return null;
  const payload = lines.map((line) => ({
    id: line.id,
    pauseBefore: Number(line.pauseBefore ?? 0.15),
    pauseAfter: Number(line.pauseAfter ?? 0.15),
    overlap: Number(line.overlap ?? 0),
    direction: line.performance?.direction || "",
    selectedTakeId: line.selectedTakeId || "",
    segments: Array.isArray(line.segments) ? line.segments : [],
  }));
  const data = await api(`/api/episodes/${encodeURIComponent(ctx.episode.id)}/voice/performance`, {
    method: "POST",
    body: { lines: payload },
  });
  if (data.episode) voiceApplyEpisode(ctx, data.episode);
  return data;
}

function voiceApplyEpisode(ctx, episode) {
  if (!episode) return;
  ctx.episode = episode;
  state.film.episode = episode;
}

async function voiceFlushDirty(layer, ctx) {
  collectVoiceEdits(layer, ctx);
  let saved = 0;
  for (const id of [...ctx.dirtyCards]) {
    await voiceSaveCard(ctx, id);
    ctx.dirtyCards.delete(id);
    saved += 1;
  }
  if (ctx.dirtyLines.size) {
    await voiceSavePerformance(ctx);
    ctx.dirtyLines.clear();
    saved += 1;
  }
  if (saved) refreshVoiceDirty(layer, ctx);
  return saved;
}

async function voicePreviewLine(layer, ctx, lineId, node) {
  if (ctx.previewing) {
    toast("上一句还在合成，等它回来再试下一句。", "info", 3200);
    return;
  }
  ctx.previewing = true;
  const label = node ? node.textContent : "";
  if (node) {
    node.disabled = true;
    node.textContent = "合成中…";
  }
  try {
    await voiceFlushDirty(layer, ctx);
    const data = await api(`/api/episodes/${encodeURIComponent(ctx.episode.id)}/voice/preview`, {
      method: "POST",
      body: { lineId },
    });
    voiceApplyEpisode(ctx, data.episode);
    renderVoicePanel(layer, ctx);
    voicePlayUrl(ctx, `${data.audioUrl}&t=${Date.now()}`, lineId);
    toast("试配完成，正在播放（只合成了这一句）。", "success", 4000);
    renderFilm();
  } catch (error) {
    toast(`试配失败：${error.message}`, "error", 9000);
    if (node) {
      node.disabled = false;
      node.textContent = label || "试配";
    }
  } finally {
    ctx.previewing = false;
  }
}

async function voicePollJob(layer, ctx) {
  if (ctx.polling) return;
  ctx.polling = true;
  try {
    for (;;) {
      await new Promise((resolve) => window.setTimeout(resolve, 2000));
      if (!ctx.alive) return;
      let status;
      try {
        status = await api(`/api/episodes/${encodeURIComponent(ctx.episode.id)}/voice/status`);
      } catch {
        return;
      }
      if (!ctx.alive) return;
      ctx.job = status;
      const progress = $("#vp-progress", layer);
      if (progress) progress.textContent = voiceJobLabel(status);
      const stopButton = $('[data-vp-action="stop"]', layer);
      if (stopButton) stopButton.disabled = Boolean(status.stop);
      if (status.status === "running") continue;
      const fresh = await api(`/api/episodes/${encodeURIComponent(ctx.episode.id)}`).catch(() => null);
      if (fresh?.episode) voiceApplyEpisode(ctx, fresh.episode);
      ctx.job = null;
      renderVoicePanel(layer, ctx);
      renderFilm();
      const summary = status.summary || ctx.episode.voiceSummary || {};
      if (status.status === "done") {
        toast(`配音完成：${summary.ready ?? 0}/${summary.count ?? 0} 句就绪。`, "success", 6000);
      } else if (status.status === "stopped") {
        toast(`已停在当前句之后：${summary.ready ?? 0}/${summary.count ?? 0} 句就绪。`, "info", 6500);
      } else {
        toast(`配音失败：${status.error || "未知原因"}`, "error", 9000);
      }
      return;
    }
  } finally {
    ctx.polling = false;
  }
}

async function voiceAction(action, node, layer, ctx) {
  const episodeId = ctx.episode.id;
  const voiceUrl = (suffix) => `/api/episodes/${encodeURIComponent(episodeId)}/voice/${suffix}`;
  try {
    switch (action) {
      case "tab": {
        collectVoiceEdits(layer, ctx);
        ctx.tab = node.dataset.vpTab || "lines";
        renderVoicePanel(layer, ctx);
        return;
      }
      case "toggle-group": {
        collectVoiceEdits(layer, ctx);
        const key = String(node.dataset.scene || "");
        if (ctx.collapsed.has(key)) ctx.collapsed.delete(key);
        else ctx.collapsed.add(key);
        renderVoicePanel(layer, ctx);
        return;
      }
      case "play": {
        const lineId = node.dataset.line;
        voicePlayUrl(ctx, voiceLineUrl(ctx, lineId, { raw: node.dataset.raw === "1" }), lineId);
        return;
      }
      case "play-take": {
        const lineId = node.dataset.line;
        voicePlayUrl(ctx, voiceLineUrl(ctx, lineId, { take: node.dataset.take }), lineId);
        return;
      }
      case "play-scene": {
        const key = String(node.dataset.scene || "");
        const groupLines = voiceGroupLines(ctx, key).filter((line) => line.status === "ready");
        if (!groupLines.length) {
          toast("这一组还没有可播的句子。", "info", 3000);
          return;
        }
        voicePlayQueue(ctx, groupLines.map((line) => ({
          url: voiceLineUrl(ctx, line.id),
          lineId: line.id,
          gap: Number(line.pauseAfter || 0),
        })));
        return;
      }
      case "toggle-tune": {
        collectVoiceEdits(layer, ctx);
        const lineId = String(node.dataset.line || "");
        if (ctx.expandedLines.has(lineId)) ctx.expandedLines.delete(lineId);
        else ctx.expandedLines.add(lineId);
        renderVoicePanel(layer, ctx);
        return;
      }
      case "preview": {
        await voicePreviewLine(layer, ctx, node.dataset.line, node);
        return;
      }
      case "select-take": {
        await voiceFlushDirty(layer, ctx);
        const lineId = node.dataset.line;
        const takeId = node.dataset.take;
        const line = voicePlanLines(ctx.episode).find((item) => String(item.id) === String(lineId));
        if (!line) return;
        line.selectedTakeId = takeId;
        await voiceSavePerformance(ctx);
        renderVoicePanel(layer, ctx);
        toast(`这句改用 ${takeId}。`, "success", 3000);
        return;
      }
      case "save-card": {
        collectVoiceEdits(layer, ctx);
        const id = node.dataset.card;
        node.disabled = true;
        await voiceSaveCard(ctx, id);
        ctx.dirtyCards.delete(id);
        refreshVoiceDirty(layer, ctx);
        toast("声音卡已保存。", "success", 3000);
        return;
      }
      case "mode": {
        await voiceFlushDirty(layer, ctx);
        const mode = node.value;
        const data = await api(voiceUrl("mode"), { method: "POST", body: { mode } });
        voiceApplyEpisode(ctx, data.episode);
        renderVoicePanel(layer, ctx);
        renderFilm();
        const labels = {
          native: "合成时保留视频原声（这套配音不会进片）。",
          tts_post: "合成时用配音整条替换原声。",
          tts_post_keep_bed: "合成时保留环境声与音乐，只替换对白。",
        };
        toast(labels[mode] || "已更新。", "success", 4200);
        return;
      }
      case "mode-replace": {
        await voiceFlushDirty(layer, ctx);
        const data = await api(voiceUrl("mode"), { method: "POST", body: { mode: "tts_post" } });
        voiceApplyEpisode(ctx, data.episode);
        renderVoicePanel(layer, ctx);
        renderFilm();
        toast("已改成「整条替换为配音」，合成时会用这套配音。", "success", 5000);
        return;
      }
      case "stems": {
        await voiceFlushDirty(layer, ctx);
        node.disabled = true;
        const previous = node.textContent;
        node.textContent = "分轨中…";
        try {
          const data = await api(`/api/episodes/${encodeURIComponent(episodeId)}/stems`, { method: "POST", body: {} });
          voiceApplyEpisode(ctx, data.episode);
          renderVoicePanel(layer, ctx);
          const failed = (data.failed || []).length;
          toast(
            failed
              ? `分轨完成 ${data.separated} 镜，${failed} 镜失败（${String((data.failed || [])[0] || "").slice(0, 60)}）`
              : `分轨完成：${data.separated} 镜，跳过 ${data.skipped} 镜。`,
            failed ? "error" : "success",
            7000,
          );
          renderFilm();
        } finally {
          if (document.contains(node)) {
            node.disabled = false;
            node.textContent = previous;
          }
        }
        return;
      }
      case "cast": {
        await voiceFlushDirty(layer, ctx);
        node.disabled = true;
        const label = node.textContent;
        node.textContent = "分配中…";
        try {
          const data = await api(voiceUrl("cast"), { method: "POST", body: {} });
          voiceApplyEpisode(ctx, data.episode);
          for (const row of data.rows || []) {
            if (!row.characterId) continue;
            ctx.cards[row.characterId] = row.card;
            ctx.serverCards[row.characterId] = row.card;
          }
          renderVoicePanel(layer, ctx);
          renderFilm();
          openVoiceCastModal(data);
        } finally {
          if (document.contains(node)) {
            node.disabled = false;
            node.textContent = label;
          }
        }
        return;
      }
      case "plan": {
        await voiceFlushDirty(layer, ctx);
        const data = await api(voiceUrl("plan"), { method: "POST", body: {} });
        voiceApplyEpisode(ctx, data.episode);
        renderVoicePanel(layer, ctx);
        renderFilm();
        const summary = data.episode?.voiceSummary || {};
        const autoNames = (data.episode?.autoInferred || []).map((row) => row.name).filter(Boolean);
        const extra = [
          summary.missing ? `${summary.missing} 句缺声音` : "",
          summary.stale ? `${summary.stale} 句需重配` : "",
          autoNames.length ? `模型自动补全：${autoNames.join("、")}` : "",
        ].filter(Boolean).join(" · ");
        toast(
          `声音计划：${summary.count ?? 0} 句，已配 ${summary.ready ?? 0}${extra ? ` · ${extra}` : ""}。`,
          "success",
          7000,
        );
        return;
      }
      case "perf": {
        collectVoiceEdits(layer, ctx);
        const count = ctx.dirtyLines.size;
        await voiceSavePerformance(ctx);
        ctx.dirtyLines.clear();
        renderVoicePanel(layer, ctx);
        toast(`气口与表演已保存${count ? `（${count} 处）` : ""}；重配这一句后生效。`, "success", 4500);
        return;
      }
      case "fit": {
        await voiceFlushDirty(layer, ctx);
        node.disabled = true;
        const previous = node.textContent;
        node.textContent = "适配中…";
        try {
          const data = await api(voiceUrl("fit"), { method: "POST", body: {} });
          voiceApplyEpisode(ctx, data.episode);
          renderVoicePanel(layer, ctx);
          renderFilm();
          const rows = Array.isArray(data.fit?.scenes) ? data.fit.scenes : [];
          const speeded = rows.filter((row) => Number(row.speed || 1) > 1.001).length;
          const overflow = (data.fit?.overflow || []).length;
          toast(
            overflow
              ? `时长适配：${speeded} 镜变速，${overflow} 镜压到 ×1.18 仍塞不进，去「质检与适配」看哪一镜。`
              : `时长适配完成：${speeded ? `${speeded} 镜变速，其余放得下` : "全部放得下"}。`,
            overflow ? "error" : "success",
            7000,
          );
        } finally {
          if (document.contains(node)) {
            node.disabled = false;
            node.textContent = previous;
          }
        }
        return;
      }
      case "stop": {
        const data = await api(voiceUrl("stop"), { method: "POST", body: {} });
        if (data.job) ctx.job = data.job;
        const progress = $("#vp-progress", layer);
        if (progress) progress.textContent = voiceJobLabel(ctx.job);
        node.disabled = true;
        toast("当前这一句合成完就停。", "info", 4000);
        return;
      }
      case "recommend-voice": {
        collectVoiceEdits(layer, ctx);
        const id = node.dataset.card;
        const character = voicePanelCharacters(ctx).find((item) => item.id === id);
        const card = ctx.cards[id] || {};
        const pick = voiceRecommendVoice(card, character);
        if (!pick) {
          toast("音色库里没有匹配的条目：先到设置里加一条（ID + 性别 + 年龄）。", "error", 6500);
          return;
        }
        ctx.cards[id] = {
          ...card,
          doubaoVoice: pick.id,
          voiceGender: pick.gender || card.voiceGender || "",
        };
        ctx.dirtyCards.add(id);
        renderVoicePanel(layer, ctx);
        toast(`已填入 ${pick.label || pick.id}（${voiceGenderLabel(pick.gender) || "性别未标"}）`, "success", 4500);
        return;
      }
      case "pacing": {
        await voiceFlushDirty(layer, ctx);
        node.disabled = true;
        const label = node.textContent;
        node.textContent = "排语速中…";
        try {
          const data = await api(voiceUrl("pacing"), { method: "POST", body: {} });
          voiceApplyEpisode(ctx, data.episode);
          renderVoicePanel(layer, ctx);
          renderFilm();
          const summary = data.episode?.voiceSummary || {};
          const autoNames = (data.episode?.autoInferred || []).map((row) => row.name).filter(Boolean);
          toast(
            `语速分段完成：${summary.paced ?? 0}/${summary.count ?? 0} 句已分段${autoNames.length ? `；模型自动补全：${autoNames.join("、")}` : ""}。`,
            "success",
            7000,
          );
        } finally {
          if (document.contains(node)) {
            node.disabled = false;
            node.textContent = label;
          }
        }
        return;
      }
      case "lock": {
        await voiceFlushDirty(layer, ctx);
        const data = await api(voiceUrl("lock"), { method: "POST", body: { locked: true } });
        voiceApplyEpisode(ctx, data.episode);
        renderVoicePanel(layer, ctx);
        renderFilm();
        const autoNames = (data.episode?.autoInferred || []).map((row) => row.name).filter(Boolean);
        toast(
          `已定稿：现在可以整集配音了。${autoNames.length ? `（模型自动补全了 ${autoNames.join("、")}）` : ""}`,
          "success",
          6500,
        );
        return;
      }
      case "unlock": {
        const data = await api(voiceUrl("lock"), { method: "POST", body: { locked: false } });
        voiceApplyEpisode(ctx, data.episode);
        renderVoicePanel(layer, ctx);
        renderFilm();
        toast("已解除定稿；改完可以重新确认。", "info", 4200);
        return;
      }
      case "play-voice": {
        const id = node.dataset.card;
        voicePlayUrl(ctx, `/api/voices/${encodeURIComponent(id)}/ref?t=${Date.now()}`, "");
        return;
      }
      case "apply-preset": {
        await voiceFlushDirty(layer, ctx);
        const id = node.dataset.card;
        const select = Array.from(layer.querySelectorAll("[data-vp-preset-select]")).find(
          (item) => item.dataset.vpPresetSelect === id,
        );
        const presetId = select?.value || "";
        if (!presetId) {
          toast("先在下拉里选一张音色卡。", "info", 4200);
          return;
        }
        node.disabled = true;
        const label = node.textContent;
        node.textContent = "套用中…";
        try {
          const data = await api(voiceUrl("preset"), {
            method: "POST",
            body: { characterId: id, preset: presetId },
          });
          voiceApplyEpisode(ctx, data.episode);
          ctx.cards[id] = { ...(ctx.cards[id] || {}), ...(data.card || {}) };
          ctx.serverCards[id] = { ...(ctx.serverCards[id] || {}), ...(data.card || {}) };
          renderVoicePanel(layer, ctx);
          renderFilm();
          const needsDesign = Boolean(data.card?.voiceDesign?.wav);
          toast(
            `已套用「${data.preset?.label || presetId}」：${(data.applied || []).length} 项${needsDesign ? "；点「重新设计」才会换掉自建音色的音质" : ""}`,
            "success",
            8500,
          );
        } finally {
          if (document.contains(node)) {
            node.disabled = false;
            node.textContent = label;
          }
        }
        return;
      }
      case "design": {
        await voiceFlushDirty(layer, ctx);
        const id = node.dataset.card;
        node.disabled = true;
        const label = node.textContent;
        node.textContent = "设计音色中…";
        try {
          const data = await api(voiceUrl("design"), { method: "POST", body: { characterId: id } });
          voiceApplyEpisode(ctx, data.episode);
          const design = data.design || {};
          if (design.wav) {
            const patch = {
              refAudio: design.wav,
              doubaoVoice: "",
              engine: "doubao-api",
              voiceDesign: design,
              voicePool: design.pool || {},
            };
            ctx.cards[id] = { ...(ctx.cards[id] || {}), ...patch };
            ctx.serverCards[id] = { ...(ctx.serverCards[id] || {}), ...patch };
          }
          renderVoicePanel(layer, ctx);
          renderFilm();
          const poolUsers = (design.pool?.users || []).length;
          toast(
            design.shared
              ? `已从群演音色池分配：与 ${Math.max(0, poolUsers - 1)} 个角色共用这把音色，本次没有消耗生成。`
              : `音色已生成并存入资产库（${design.seconds ?? "?"} 秒）：之后每句都用它做参考音频。`,
            "success",
            9000,
          );
          voicePlayUrl(ctx, `/api/voices/${encodeURIComponent(id)}/ref?t=${Date.now()}`, "");
        } finally {
          if (document.contains(node)) {
            node.disabled = false;
            node.textContent = label;
          }
        }
        return;
      }
      case "infer":
      case "infer-card": {
        await voiceFlushDirty(layer, ctx);
        const names = [];
        if (action === "infer-card") {
          if (node.dataset.cardName) names.push(node.dataset.cardName);
          if (node.dataset.card) names.push(node.dataset.card);
        }
        node.disabled = true;
        const label = node.textContent;
        node.textContent = "推断中…";
        try {
          const data = await api(voiceUrl("infer"), {
            method: "POST",
            body: { names, force: action === "infer-card" },
          });
          voiceApplyEpisode(ctx, data.episode);
          renderVoicePanel(layer, ctx);
          renderFilm();
          const inferred = data.inferred || [];
          const unresolved = data.unresolved || [];
          if (!inferred.length) {
            toast("没有需要推断的角色（都已经有性别了）。", "info", 4200);
          } else {
            const namesText = inferred
              .map((row) => `${row.name}（${voiceGenderLabel(row.gender) || row.gender}${row.ageBand ? `/${VOICE_AGE_LABELS[row.ageBand] || row.ageBand}` : ""}）`)
              .join("、");
            toast(
              `模型推断：${namesText}${unresolved.length ? `；还缺可用音色：${unresolved.join("、")}，去设置音色库加一条对应性别的 ID` : ""}`,
              unresolved.length ? "info" : "success",
              9000,
            );
          }
        } finally {
          if (document.contains(node)) {
            node.disabled = false;
            node.textContent = label;
          }
        }
        return;
      }
      case "synth": {
        await voiceFlushDirty(layer, ctx);
        if (!ctx.episode.voicePlan?.locked) {
          ctx.tab = "lock";
          renderVoicePanel(layer, ctx);
          toast("先把选角和语速在「定稿」页确认，再整集配音（单句试配不受限制）。", "info", 6500);
          return;
        }
        const counts = voiceCounts(voicePlanLines(ctx.episode));
        node.disabled = true;
        node.textContent = "准备中…";
        const data = await api(voiceUrl("synthesize"), { method: "POST", body: { onlyMissing: true } });
        ctx.job = data.job || { status: "running", done: 0, total: counts.pending, startedTs: Date.now() / 1000 };
        ctx.tab = "lines";
        renderVoicePanel(layer, ctx);
        if (counts.pending > 3) {
          toast(`已开始整集配音：${counts.pending} 句，大约 ${Math.max(1, Math.round(counts.pending))} 分钟（每句一次请求）。`, "info", 7000);
        }
        void voicePollJob(layer, ctx);
        return;
      }
      case "jump": {
        const lineId = String(node.dataset.line || "");
        if (!lineId) return;
        collectVoiceEdits(layer, ctx);
        const line = voicePlanLines(ctx.episode).find((item) => String(item.id) === lineId);
        if (line) {
          const group = voiceGroups(ctx).find((item) => item.lines.some((entry) => entry.id === line.id));
          if (group) ctx.collapsed.delete(group.key);
          ctx.expandedLines.add(String(line.id));
        }
        ctx.tab = "lines";
        ctx.highlight = lineId;
        renderVoicePanel(layer, ctx);
        window.setTimeout(() => { ctx.highlight = ""; }, 1800);
        return;
      }
      default:
        return;
    }
  } catch (error) {
    toast(error.message || "操作失败", "error", 7000);
    if (node && node.tagName === "BUTTON" && document.contains(node)) {
      node.disabled = false;
    }
  }
}

function bindVoicePanel(layer, ctx) {
  layer.addEventListener("click", (event) => {
    const tab = event.target.closest?.("[data-vp-tab]");
    if (tab) {
      void voiceAction("tab", tab, layer, ctx);
      return;
    }
    const action = event.target.closest?.("[data-vp-action]");
    if (action) void voiceAction(action.dataset.vpAction, action, layer, ctx);
  });
  layer.addEventListener("change", (event) => {
    if (event.target.matches?.("[data-vp-mode]")) {
      void voiceAction("mode", event.target, layer, ctx);
      return;
    }
    markVoiceDirty(event, layer, ctx);
    // 换引擎会改变哪些字段有意义（豆包=音色 / 克隆=参考音频 / GPT-SoVITS=还要转写）
    if (event.target.matches?.('[data-vp-card-field="engine"]')) {
      collectVoiceEdits(layer, ctx);
      renderVoicePanel(layer, ctx);
    }
  });
  layer.addEventListener("input", (event) => {
    markVoiceDirty(event, layer, ctx);
  });
}

function voicePresetSummary(ctx, label) {
  const row = (ctx.presets || []).find((preset) => preset.label === label);
  return row?.summary || "";
}

function voiceVariantText(card) {
  const variant = card?.voiceVariant || {};
  const parts = [];
  if (variant.pitch && variant.pitch !== "标准") parts.push(`音高比同类${variant.pitch}`);
  if (variant.texture) parts.push(`质感${variant.texture}`);
  if (variant.energy && variant.energy !== "标准") parts.push(`能量${variant.energy}`);
  if (variant.tail) parts.push(variant.tail);
  const delta = Math.round(((Number(variant.rate) || 1) - 1) * 100);
  if (delta) parts.push(`语速比同类${delta > 0 ? "+" : ""}${delta}%`);
  return parts.join(" · ");
}

function openVoiceCastModal(data) {
  const rows = data.rows || [];
  const summary = data.summary || {};
  const labels = { unique: "独立设计", pool: "群演池复用", "pool-new": "待设计（进池）" };
  const body = `<p class="vp-hint" style="margin:0 0 8px">主要 ${summary.major || 0} 人独立设计；已复用群演池 ${summary.pool || 0} 人；待首次设计进池 ${summary.poolNew || 0} 人。判据：台词 ≥ ${summary.majorLines || 8} 句算主要，池里一把音色最多 ${summary.poolReuse || 3} 人共用。</p>
    <div class="vp-cast-table">
      <table>
        <thead><tr><th>角色</th><th>台词</th><th>层级</th><th>音色卡</th><th>个体差异</th><th>分配</th></tr></thead>
        <tbody>${rows.map((row) => `<tr>
          <td>${escapeHtml(row.name || "")}</td>
          <td>${Number(row.lines) || 0}</td>
          <td>${escapeHtml(row.tier || "")}</td>
          <td>${escapeHtml(row.preset || "—")}</td>
          <td>${escapeHtml(row.variant || "标准")}</td>
          <td>${escapeHtml(labels[row.status] || row.status || "")}${Array.isArray(row.poolUsers) && row.poolUsers.length > 1 ? ` · ${row.poolUsers.length}人共用` : ""}</td>
        </tr>`).join("")}</tbody>
      </table>
    </div>`;
  openModal({
    kicker: "VOICE / 音色分配",
    title: "音色分配",
    lede: "同一原型下靠个体差异与群演池区分不同角色；这一步不生成音频、不花钱。",
    body,
    wide: true,
    footer: `<div class="modal-foot-actions"><button type="button" class="button button-ghost" data-modal-close="1">知道了</button></div>`,
  });
}

async function openFilmVoice() {
  const base = state.film.episode;
  if (!base) return;
  let episode = base;
  let cards = {};
  let localEngines = { engines: [] };
  let status = null;
  let presets = [];
  try {
    const [episodeData, voiceData, engineData, statusData, presetData] = await Promise.all([
      api(`/api/episodes/${encodeURIComponent(base.id)}`),
      api("/api/voices").catch(() => ({ voices: [] })),
      api("/api/voice/local-engines").catch(() => ({ engines: [] })),
      api(`/api/episodes/${encodeURIComponent(base.id)}/voice/status`).catch(() => null),
      api("/api/voice-presets").catch(() => ({ presets: [] })),
    ]);
    episode = episodeData.episode || base;
    cards = Object.fromEntries((voiceData.voices || []).map((card) => [card.characterId, card]));
    localEngines = engineData || { engines: [] };
    status = statusData;
    presets = presetData.presets || [];
  } catch (error) {
    toast(`读取配音数据失败：${error.message}`, "error", 7000);
  }
  state.film.episode = episode;
  const ctx = {
    episode,
    cards,
    serverCards: { ...cards },
    localEngines,
    presets,
    tab: voicePlanLines(episode).length ? "lines" : "cards",
    collapsed: new Set(),
    expandedLines: new Set(),
    highlight: "",
    dirtyCards: new Set(),
    dirtyLines: new Set(),
    job: status && status.status === "running" ? status : null,
    alive: true,
    polling: false,
    previewing: false,
    audio: null,
    timer: 0,
    playingLine: "",
  };
  openModal({
    kicker: "VOICE / 配音",
    title: `配音 · ${episode.title || "未命名"}`,
    lede: "逐句页试听与重配，声音卡页定每个角色的声音，质检页看适配结果。四个动作各自花不花钱写在按钮上。",
    body: `<div class="voice-editor" id="voice-panel"></div>`,
    footer: `<span class="foot-note" id="voice-foot-note"></span><div class="modal-foot-actions" id="voice-actions"></div>`,
    wide: true,
    onMount: (layer) => {
      layer.querySelector(".modal")?.classList.add("modal-voice");
      bindVoicePanel(layer, ctx);
      renderVoicePanel(layer, ctx);
      if (ctx.job) void voicePollJob(layer, ctx);
    },
    onClose: () => {
      ctx.alive = false;
      voiceStopPlayback(ctx);
    },
  });
}

async function planFilmVoice() {
  const episode = state.film.episode;
  if (!episode || state.film.busy) return;
  state.film.busy = true;
  state.film.busyLabel = "正在按台词生成声音计划…";
  renderFilm();
  try {
    const data = await api(`/api/episodes/${encodeURIComponent(episode.id)}/voice/plan`, {
      method: "POST",
      body: {},
    });
    state.film.episode = data.episode;
    renderFilm();
    const summary = data.episode?.voiceSummary;
    const extra = [
      summary?.missing ? `${summary.missing} 句缺声音` : "",
      summary?.stale ? `${summary.stale} 句需重配` : "",
      summary?.placeholder ? `${summary.placeholder} 句是占位音` : "",
    ].filter(Boolean).join(" · ");
    toast(
      summary
        ? `声音计划：${summary.count} 句，已配 ${summary.ready ?? 0}${extra ? ` · ${extra}` : ""}；合成后镜头时长按实测音频回填。`
        : "声音计划已生成。",
      "success",
      7000,
    );
  } catch (error) {
    toast(error.message, "error", 6000);
  } finally {
    state.film.busy = false;
    state.film.busyLabel = "";
    renderFilm();
  }
}

function newFilmProject() {
  stopFilmPolling();
  state.film.episode = null;
  state.film.dirty = false;
  state.film.busy = false;
  state.film.chapters = [];
  state.film.chapterText = "";
  state.film.busyLabel = "";
  $("#film-title").value = "";
  $("#film-chapter").value = "";
  $("#film-style").value = "";
  const toneSelect = $("#film-tone-key");
  if (toneSelect) toneSelect.value = "";
  const notesInput = $("#film-notes");
  if (notesInput) notesInput.value = "";
  const audioOption = $("#film-audio-option");
  if (audioOption) audioOption.checked = true;
  const gagOption = $("#film-gag-option");
  if (gagOption) gagOption.checked = false;
  updateFilmChapterCount();
  $("#film-analyze-status").textContent = "分析默认调用 DeepSeek 官方 API；需在设置里填入 DeepSeek API Key。图片与视频仍走方舟。";
  $("#film-analyze-status").classList.remove("is-error");
  renderFilm();
  $("#film-chapter").focus();
}

function filmToneValue() {
  const episode = state.film.episode;
  if (!episode) return null;
  const preset = tonePreset(episode.settings?.toneKey || "");
  return episode.tone || preset || null;
}

function toneCurveSvg(rows) {
  if (!rows.length) return "";
  const width = 600;
  const height = 120;
  const pad = 12;
  const step = rows.length > 1 ? (width - pad * 2) / (rows.length - 1) : 0;
  const point = (index, value) => `${(pad + index * step).toFixed(1)},${(height - pad - Number(value || 0) * (height - pad * 2)).toFixed(1)}`;
  const line = (key, color) => `<polyline fill="none" stroke="${color}" stroke-width="2" stroke-linejoin="round" points="${rows.map((row, index) => point(index, row.target?.[key])).join(" ")}"/>`;
  const grid = [0, 0.25, 0.5, 0.75, 1].map((value) => {
    const y = (height - pad - value * (height - pad * 2)).toFixed(1);
    return `<line x1="${pad}" y1="${y}" x2="${width - pad}" y2="${y}" stroke="rgba(80,70,55,.12)" stroke-width="1"/>`;
  }).join("");
  return `<div class="tone-curve-wrap">
    <svg class="tone-curve" viewBox="0 0 ${width} ${height}" preserveAspectRatio="none">${grid}${line("bright", "#d97745")}${line("weight", "#6b7fa8")}${line("energy", "#8a9a5b")}</svg>
    <div class="tone-legend"><span style="color:#d97745">明暗</span><span style="color:#6b7fa8">重量</span><span style="color:#8a9a5b">能量</span><small>从左到右：本集场次</small></div>
  </div>`;
}

function openFilmTone() {
  const episode = state.film.episode;
  if (!episode) return;
  const presetKey = episode.settings?.toneKey || "";
  const preset = tonePreset(presetKey);
  const tone = episode.tone || null;
  const presetKnown = (state.tones || []).some((item) => item.key === presetKey);
  const customOption = presetKey && !presetKnown
    ? `<option value="${escapeAttr(presetKey)}" selected>自定义基调</option>`
    : "";
  const home = tone?.home || preset?.home || Object.fromEntries(TONE_AXES.map((axis) => [axis.key, 0.5]));
  const curve = new Map((episode.toneSummary?.curve || []).map((row) => [row.id, row]));
  const warnings = episode.toneSummary?.warnings || [];
  const scenes = (episode.scenes || []).filter((scene) => !scene.trashed);
  const formatValue = (value) => Number(value || 0).toFixed(2);
  const body = `
    <div class="tone-editor">
      <label class="film-field"><span>TONE PRESET / 基调预设</span>
        <select id="tone-preset">
          <option value="">不启用（保持旧行为）</option>
          ${(state.tones || []).map((item) => `<option value="${escapeAttr(item.key)}"${item.key === presetKey ? " selected" : ""}>${escapeHtml(item.label)} · ${escapeHtml(item.description || "")}</option>`).join("")}
          ${customOption}
        </select>
      </label>
      <p class="field-hint" id="tone-desc">${escapeHtml(preset?.description || "选一个预设，再微调六轴；场景只能偏移，不能改主基调。")}</p>
      ${warnings.length ? `<div class="tone-warnings">${warnings.map((item) => `<p>⚠ ${escapeHtml(item)}</p>`).join("")}</div>` : ""}
      <div class="tone-axes">
        ${TONE_AXES.map((axis) => `
          <label class="tone-axis">
            <span>${axis.label}<b data-tone-value="${axis.key}">${formatValue(home[axis.key])}</b></span>
            <input type="range" min="0" max="1" step="0.01" data-tone-axis="${axis.key}" value="${formatValue(home[axis.key])}">
            <small>${axis.low} ↔ ${axis.high}</small>
          </label>`).join("")}
      </div>
      ${toneCurveSvg(episode.toneSummary?.curve || [])}
      <div class="tone-scene-head">
        <span>SCENE / 场景</span><span>功能</span><span>偏移强度</span><span>目标</span>
      </div>
      <div class="tone-scene-list">
        ${scenes.length ? scenes.map((scene) => {
          const row = curve.get(scene.id);
          const functionValue = scene.tone?.function || row?.function || "";
          const scale = scene.tone?.scale ?? 1;
          const target = row?.target
            ? TONE_AXES.map((axis) => `${axis.label[0]}${formatValue(row.target[axis.key])}`).join(" ")
            : "—";
          return `<div class="tone-scene-row">
            <span title="${escapeAttr(scene.title || scene.id)}">${escapeHtml(scene.title || scene.id)}</span>
            <select data-tone-function="${escapeAttr(scene.id)}">
              <option value="">自动</option>
              ${TONE_FUNCTIONS.map((name) => `<option value="${name}"${name === functionValue ? " selected" : ""}>${name}</option>`).join("")}
            </select>
            <input type="range" min="0" max="1.5" step="0.05" data-tone-scale="${escapeAttr(scene.id)}" value="${Number(scale).toFixed(2)}">
            <em>${escapeHtml(target)}</em>
          </div>`;
        }).join("") : `<p class="field-hint">还没有分镜；先拆镜头，再调场景偏移。</p>`}
      </div>
      <p class="field-hint">场景只写偏移量；主基调（home）由整个项目持有。偏移会被上限夹住，不会让一场戏偷偷换类型。</p>
      <div class="tone-music">
        <label class="film-field"><span>BGM / 配乐文件（vault 相对路径，可选）</span>
          <input id="tone-music" maxlength="240" placeholder="例如：music/权谋-drone.wav" value="${escapeAttr(episode.musicFile || "")}">
        </label>
        <div class="film-options">
          <label class="film-field"><span>BGM 音量</span>
            <input id="tone-music-gain" type="range" min="-40" max="0" step="1" value="${Number(episode.musicGainDb ?? -18)}">
          </label>
          <label class="film-checkbox-line"><input type="checkbox" id="tone-music-ducking"${episode.musicDucking === false ? "" : " checked"}> <span>对白时自动压低 BGM（ducking）</span></label>
        </div>
        <p class="field-hint">文件放在 vault/music/ 下；合成时只读本地文件，不上传。没有文件就保持纯对白/环境声。</p>
      </div>
    </div>`;
  openModal({
    kicker: "TONE / 基调",
    title: `基调 · ${escapeHtml(episode.title || "未命名")}`,
    lede: "画面风格决定长什么样；基调决定演成什么样。预设给家域，场景只写偏移。",
    body,
    wide: true,
    footer: `<span class="foot-note">保存后只影响之后生成的提示词；已生成的镜头需要重做才会变。</span><div class="modal-foot-actions"><button type="button" class="button button-ghost" data-modal-close="1">取消</button><button type="button" class="button button-accent" id="tone-save">保存基调</button></div>`,
    onMount: (layer) => {
      const presetSelect = $("#tone-preset", layer);
      const desc = $("#tone-desc", layer);
      const setSlider = (key, value) => {
        const input = $(`[data-tone-axis="${key}"]`, layer);
        const label = $(`[data-tone-value="${key}"]`, layer);
        if (input) input.value = Number(value || 0).toFixed(2);
        if (label) label.textContent = Number(value || 0).toFixed(2);
      };
      const applyPreset = () => {
        const next = tonePreset(presetSelect?.value || "");
        if (desc) desc.textContent = next?.description || "自定义：六轴由你定，场景只写偏移。";
        for (const axis of TONE_AXES) {
          setSlider(axis.key, next?.home?.[axis.key] ?? 0.5);
        }
      };
      presetSelect?.addEventListener("change", applyPreset);
      for (const input of $$("[data-tone-axis]", layer)) {
        input.addEventListener("input", () => {
          const label = $(`[data-tone-value="${input.dataset.toneAxis}"]`, layer);
          if (label) label.textContent = Number(input.value).toFixed(2);
        });
      }
      $("#tone-save", layer)?.addEventListener("click", async () => {
        const key = presetSelect?.value || "";
        const homeValues = Object.fromEntries(
          TONE_AXES.map((axis) => [axis.key, Number($(`[data-tone-axis="${axis.key}"]`, layer)?.value || 0.5)])
        );
        const scenePatches = $$("[data-tone-function]", layer).map((select) => ({
          id: select.dataset.toneFunction,
          tone: {
            function: select.value,
            scale: Number($(`[data-tone-scale="${CSS.escape(select.dataset.toneFunction)}"]`, layer)?.value || 1),
          },
        }));
        try {
          const payload = {
            musicFile: ($("#tone-music", layer)?.value || "").trim(),
            musicGainDb: Number($("#tone-music-gain", layer)?.value ?? -18),
            musicDucking: Boolean($("#tone-music-ducking", layer)?.checked),
            scenes: scenePatches,
          };
          if (key) payload.tone = { key, home: homeValues };
          else payload.toneKey = "";
          const data = await api(`/api/episodes/${encodeURIComponent(episode.id)}`, {
            method: "PUT",
            body: payload,
          });
          state.film.episode = data.episode;
          closeModal();
          renderFilm();
          toast(key ? "基调已保存；之后生成的分镜会按这套基调写。" : "已关闭基调。", "success");
        } catch (error) {
          toast(error.message, "error", 6000);
        }
      });
    },
  });
}

function syncFilmStoryboardFromDom() {
  const episode = state.film.episode;
  if (!episode) return;
  for (const card of $$("[data-film-scene-card]")) {
    const scene = (episode.scenes || []).find((item) => item.id === card.dataset.filmSceneCard);
    if (!scene) continue;
    const title = $(`[data-film-scene-title="${CSS.escape(scene.id)}"]`);
    const prompt = $(`[data-film-scene-prompt="${CSS.escape(scene.id)}"]`);
    const script = $(`[data-film-scene-script="${CSS.escape(scene.id)}"]`);
    const selected = $(`[data-film-scene-selected="${CSS.escape(scene.id)}"]`);
    if (title) scene.title = title.value;
    if (prompt) {
      if (scene.script || scene.videoPrompt) scene.videoPrompt = prompt.value;
      else scene.prompt = prompt.value;
    }
    if (script) scene.script = script.value;
    if (selected) scene.selected = selected.checked;
  }
}

function markFilmDirty() {
  if (!state.film.episode) return;
  state.film.dirty = true;
  const button = $("#film-save");
  if (button && !button.disabled) button.textContent = "保存分镜 *";
}

async function saveFilmStoryboard(silent = false) {
  const episode = state.film.episode;
  if (!episode || state.film.busy) return false;
  syncFilmStoryboardFromDom();
  try {
    const data = await api(`/api/episodes/${encodeURIComponent(episode.id)}`, {
      method: "PUT",
      body: {
        scenes: (episode.scenes || []).map((scene) => ({
          id: scene.id,
          title: scene.title,
          prompt: scene.prompt,
          videoPrompt: scene.videoPrompt || "",
          script: scene.script || "",
          selected: scene.selected,
        })),
      },
    });
    state.film.episode = data.episode;
    state.film.dirty = false;
    renderFilm();
    if (!silent) toast("分镜已保存。", "success");
    return true;
  } catch (error) {
    toast(error.message, "error", 5000);
    return false;
  }
}

async function updateFilmStyle(styleKey) {
  const episode = state.film.episode;
  if (!episode || !styleKey) return;
  let impact;
  try {
    impact = await api(
      `/api/episodes/${encodeURIComponent(episode.id)}/restyle-impact?styleKey=${encodeURIComponent(styleKey)}`,
    );
  } catch (error) {
    toast(error.message, "error", 5000);
    return;
  }
  const label = styleLabel(styleKey);
  if (impact.identical) {
    toast(`已经是「${label}」了。`, "info", 4000);
    return;
  }
  // 没有参考图 / 关键帧 / 视频 = 无损，直接原地切。
  if (impact.seamless) {
    const ok = await confirmDialog({
      kicker: "RESTYLE / SEAMLESS",
      title: `无缝切到「${label}」`,
      message: `这个项目还没有参考图、关键帧或视频，切换只影响之后生成的文本提示词，零损失。切完如果要按新画风重新拆戏，再点节拍卡上的「重做」。`,
      confirmLabel: "直接切换",
    });
    if (!ok) {
      renderFilm();
      return;
    }
    await applyFilmStyle(episode.id, styleKey, label);
    return;
  }
  const counts = impact.counts || {};
  const rows = [
    ["人物卡参考图", Number(counts.castRefs || 0), "撤下，人物卡回到「待准备」"],
    ["分镜关键帧", Number(counts.keyframes || 0), "撤下，镜头回到「未生成」"],
    ["已生成视频", Number(counts.videos || 0), "撤下，文件保留在成片回收站"],
    ["导演计划", Number(counts.directed || 0), "清空，稍后按新画风重新生成"],
  ].filter(([, count]) => count > 0);
  openModal({
    kicker: "RESTYLE / ONE-WAY",
    title: `切到「${label}」会清空已出的画`,
    lede: "画风只能整体换：下面这些按旧画风出的资产会从流水线撤下（文件不删，进回收站），镜头和人物卡回到「没生成」的状态。节拍保留，文本里的旧风格词会被抠掉，导演计划和分镜要重做。",
    body: `<div class="restyle-options">
      ${rows.map(([name, count, note]) => `<div class="restyle-option"><span><b>${escapeHtml(name)}</b> <em>${count} 项</em><small>${escapeHtml(note)}</small></span></div>`).join("")}
      <p class="field-hint">换完的顺序：生成导演计划 → 按导演计划拆镜头 → 出关键帧 → 出视频。这样整条流水线才是同一个画风。</p>
    </div>`,
    footer: `<div class="modal-foot-actions">
      <button type="button" class="button button-ghost" data-modal-close="1">取消</button>
      <button type="button" class="button button-ghost" id="restyle-clone">新开项目重做</button>
      <button type="button" class="button button-accent" id="restyle-cascade">切换并撤下旧资产</button>
    </div>`,
    onMount: (layer) => {
      $("[data-modal-close]", layer)?.addEventListener("click", () => setTimeout(renderFilm, 0));
      $("#restyle-cascade", layer)?.addEventListener("click", () => {
        $("[data-modal-close]", layer)?.click();
        applyFilmStyleCascade(episode.id, styleKey, label);
      });
      $("#restyle-clone", layer)?.addEventListener("click", () => {
        $("[data-modal-close]", layer)?.click();
        replanFilmFromChapter();
      });
    },
  });
}

async function applyFilmStyle(episodeId, styleKey, label) {
  try {
    const data = await api(`/api/episodes/${encodeURIComponent(episodeId)}`, {
      method: "PUT",
      body: { styleKey },
    });
    state.film.episode = data.episode;
    state.film.styleDirty = false;
    renderFilm();
    toast(`画风已切到「${label}」，没有视觉资产受影响。`, "success", 6000);
  } catch (error) {
    toast(error.message, "error", 5000);
  }
}

async function applyFilmStyleCascade(episodeId, styleKey, label) {
  state.film.busy = true;
  state.film.busyLabel = "正在切换画风并撤下旧资产…";
  renderFilm();
  try {
    const data = await api(`/api/episodes/${encodeURIComponent(episodeId)}/restyle`, {
      method: "POST",
      body: { styleKey },
    });
    state.film.episode = data.episode;
    state.film.styleDirty = false;
    state.film.page = 0;
    noteFilmStage("plan");
    renderFilm();
    const dropped = data.dropped || {};
    toast(
      `已切到「${label}」：撤下 ${dropped.castRefs || 0} 张参考图 / ${dropped.keyframes || 0} 组关键帧 / ${dropped.videos || 0} 条视频，清空 ${dropped.director || 0} 个导演计划。先从「生成导演计划」重新往下走。`,
      "success",
      11000,
    );
  } catch (error) {
    toast(error.message, "error", 7000);
  } finally {
    state.film.busy = false;
    state.film.busyLabel = "";
    renderFilm();
  }
}

async function replanFilmInPlace() {
  const episode = state.film.episode;
  if (!episode || state.film.busy) return;
  if (!filmTextReady()) {
    const provider = state.settings?.textProvider === "ark" ? "火山方舟文本模型" : "DeepSeek API";
    openSettings({ hint: `重排节拍需要先配置 ${provider} 的 Key。` });
    return;
  }
  const shots = (episode.scenes || []).filter((scene) => !scene.trashed).length;
  const ok = await confirmDialog({
    kicker: "RESTYLE / REPLAN IN PLACE",
    title: "原地重排节拍",
    message: shots
      ? `这一集已经有 ${shots} 个镜头，原地重排会让它们全部进回收站（成片不删，但镜头和关键帧要重做）。节拍和人物表按当前画风重做，项目 id 不变。继续？`
      : "按当前画风重排节拍和人物表：只调用文本模型，不出图；项目 id 不变，不会多出一个「重制」项目。继续？",
    confirmLabel: "原地重排",
  });
  if (!ok) return;
  state.film.busy = true;
  state.film.busyLabel = "文本模型正在按当前画风重排节拍…";
  renderFilm();
  try {
    const data = await api(`/api/episodes/${encodeURIComponent(episode.id)}/replan-in-place`, {
      method: "POST",
      body: { force: shots > 0 },
    });
    state.film.episode = data.episode;
    state.film.dirty = false;
    state.film.page = 0;
    noteFilmStage("plan");
    await loadFilmEpisodes();
    renderFilm();
    toast(
      `已原地重排：${(data.episode.beats || []).length} 个节拍，项目 ${data.episode.id.toUpperCase()} 不变。`,
      "success",
      7000,
    );
  } catch (error) {
    toast(error.message, "error", 8000);
  } finally {
    state.film.busy = false;
    state.film.busyLabel = "";
    renderFilm();
  }
}

async function updateFilmDirectorStyle(directorStyle) {
  const episode = state.film.episode;
  if (!episode) return;
  try {
    const data = await api(`/api/episodes/${encodeURIComponent(episode.id)}`, {
      method: "PUT",
      body: { directorStyle: directorStyle || "" },
    });
    state.film.episode = data.episode;
    renderFilm();
    if (directorStyle) {
      toast(
        `导演风格已切换为「${directorStyleLabel(directorStyle)}」。导演计划/拆镜头只注入核心风格一句；机型、滤镜、调色和后缀只在关键帧/视频阶段拼接。已生成的导演计划仍是旧风格，点那一拍的「重做」后生效。`,
        "info",
        9000,
      );
    } else {
      toast("已取消导演风格覆盖，导演计划回到画风预设的统一视觉。", "info", 6000);
    }
  } catch (error) {
    toast(error.message, "error", 5000);
    renderFilm();
  }
}

async function updateFilmGag(enabled) {
  const episode = state.film.episode;
  if (!episode) return;
  try {
    const data = await api(`/api/episodes/${encodeURIComponent(episode.id)}`, {
      method: "PUT",
      body: { gagEnabled: Boolean(enabled) },
    });
    state.film.episode = data.episode;
    renderFilm();
    toast(
      enabled
        ? "喜剧变形能力已开启：之后重拆的镜头会注入缩小 / 方块头 / 2D 白眼等演出，体检也会跑表情复核。"
        : "喜剧变形能力已关闭：提示词不再注入梗，体检不再跑表情复核。",
      "info",
      7000,
    );
  } catch (error) {
    const toggle = $("#film-gag-option");
    if (toggle) toggle.checked = !enabled;
    toast(error.message, "error", 5000);
  }
}

async function analyzeFilmChapter() {
  if (!filmTextReady()) {
    const provider = state.settings?.textProvider === "ark" ? "火山方舟文本模型" : "DeepSeek API";
    openSettings({ hint: `章节分析需要先配置 ${provider} 的 Key。` });
    return;
  }
  if (state.film.importing) {
    toast("文件还在解析中，稍等一下。", "info");
    return;
  }
  if (state.film.busy) return;
  const title = $("#film-title").value.trim();
  const novelTitle = ($("#film-novel")?.value || "").trim();
  const chapter = $("#film-chapter").value.trim();
  const targetSeconds = Number($("#film-target").value);
  const duration = Number($("#film-duration").value);
  const ratio = $("#film-ratio").value;
  const style = $("#film-style").value.trim();
  const styleKey = $("#film-style-key")?.value || "";
  const toneKey = $("#film-tone-key")?.value || "";
  const notes = ($("#film-notes")?.value || "").trim();
  const generateAudio = Boolean($("#film-audio-option")?.checked);
  const gagEnabled = Boolean($("#film-gag-option")?.checked);
  const status = $("#film-analyze-status");
  if (chapter.length < 80) {
    status.textContent = "章节太短了，至少需要 80 个字符。";
    status.classList.add("is-error");
    $("#film-chapter").focus();
    return;
  }
  if (chapter.length > 30000) {
    status.textContent = "章节超过 30,000 字符，请先拆成单章再分析。";
    status.classList.add("is-error");
    return;
  }
  state.film.busy = true;
  state.film.busyLabel = "文本模型正在拆解章节与分镜…";
  const button = $("#film-analyze");
  button.disabled = true;
  button.querySelector(".expose-label b").textContent = "分析中…";
  status.textContent = "正在调用文本模型。它只生成分镜与人物，不会生成图片或视频。";
  status.classList.remove("is-error");
  try {
    const body = { title, novelTitle, chapter, targetSeconds, duration, ratio, style, styleKey, toneKey, notes, generateAudio, gagEnabled };
    if (state.film.chapters.length > 1 && state.film.chapterText === chapter) {
      // 多章导入：让服务端保留章界，规划节拍时不跨章合并。
      body.chapters = state.film.chapters;
    }
    const data = await api("/api/episodes/analyze", {
      method: "POST",
      body,
    });
    state.film.episode = data.episode;
    state.film.dirty = false;
    state.film.page = 0;
    noteFilmStage("plan");
    await loadFilmEpisodes();
    renderFilm();
    status.textContent = `已规划 ${data.episode.beats?.length || 0} 个节拍，预计 ${(data.episode.beats || []).reduce((total, beat) => total + (Number(beat.estimatedShots) || 1), 0)} 个镜头。先确认节拍，再逐段拆镜头。`;
    toast("章节节拍规划已生成；确认后再拆镜头。", "success", 5500);
  } catch (error) {
    status.textContent = error.message;
    status.classList.add("is-error");
    toast(error.message, "error", 6000);
  } finally {
    state.film.busy = false;
    state.film.busyLabel = "";
    button.disabled = false;
    button.querySelector(".expose-label b").textContent = "分析章节 · 生成分镜";
    renderFilm();
  }
}

async function viewFilmChapter(episodeId) {
  const targetId = typeof episodeId === "string" && episodeId
    ? episodeId
    : state.film.episode?.id;
  if (!targetId) return;
  try {
    const data = await api(`/api/episodes/${encodeURIComponent(targetId)}/chapter`);
    const chapterText = String(data.chapter || "");
    openModal({
      kicker: "CHAPTER / SAVED SOURCE",
      title: `已保存章节 · ${targetId.toUpperCase()}`,
      lede: "整章原文。这里是可编辑框：可以直接拖选、Ctrl+A 全选、Ctrl+C 复制，不受页面样式影响。",
      // 用 readonly textarea 而不是 <pre>：textarea 的选中/复制是浏览器原生行为，
      // 任何全局样式或事件都改不掉它，这是「像常见文本那样」唯一的稳妥做法。
      body: `<textarea class="chapter-preview-text" id="modal-chapter-text" readonly spellcheck="false" wrap="soft">${escapeHtml(chapterText || "这个项目还没有保存章节原文。")}</textarea>`,
      footer: `<span class="foot-note">${chapterText ? `${chapterText.length.toLocaleString("zh-CN")} 字 · 已全选，可直接 Ctrl+C` : "没有原文"}</span>
        <div class="modal-foot-actions">
          <button type="button" class="button button-ghost" data-modal-close="1">关闭</button>
          <button type="button" class="button button-ghost" id="modal-open-plain"${chapterText ? "" : " disabled"}>纯文本页 ↗</button>
          <button type="button" class="button button-accent" id="modal-copy-chapter"${chapterText ? "" : " disabled"}>全选并复制</button>
        </div>`,
      wide: true,
      onMount: (layer) => {
        const area = layer.querySelector("#modal-chapter-text");
        if (area) {
          area.focus();
          area.setSelectionRange(0, area.value.length);
        }
        // 最后一道保险：把正文塞进一个新标签页的纯文本文档里（浏览器原生文本页），
        // 在那里 Ctrl+A / Ctrl+C / 右键复制一定是好的，跟本页的样式和脚本完全无关。
        layer.querySelector("#modal-open-plain")?.addEventListener("click", (event) => {
          event.preventDefault();
          if (!chapterText) return;
          const url = URL.createObjectURL(new Blob([chapterText], { type: "text/plain;charset=utf-8" }));
          const opened = window.open(url, "_blank");
          if (!opened) toast("浏览器拦了新标签页，请允许弹窗后重试。", "error", 5000);
          window.setTimeout(() => URL.revokeObjectURL(url), 60_000);
        });
        layer.querySelector("#modal-copy-chapter")?.addEventListener("click", async (event) => {
          event.preventDefault();
          if (area) {
            area.focus();
            area.setSelectionRange(0, area.value.length);
          }
          try {
            await copyText(chapterText);
            toast(`已复制整章 ${chapterText.length.toLocaleString("zh-CN")} 字。`, "success", 4000);
          } catch {
            toast("浏览器拦了剪贴板：正文已全选，按 Ctrl+C 即可。", "info", 6000);
          }
        });
      },
    });
  } catch (error) {
    toast(error.message, "error", 5000);
  }
}

async function newFilmProjectFromChapter(episodeId) {
  if (!episodeId || state.film.busy) return;
  if (!filmTextReady()) {
    const provider = state.settings?.textProvider === "ark" ? "火山方舟文本模型" : "DeepSeek API";
    openSettings({ hint: `用原章节新开项目需要先配置 ${provider} 的 Key。` });
    return;
  }
  const source = (state.film.episodes || []).find((item) => item.id === episodeId);
  const baseTitle = String(source?.title || "").replace(/ · (重制|新项目)$/, "") || "未命名漫剧";
  const confirmed = await confirmDialog({
    kicker: "CHAPTER / NEW PROJECT",
    title: "用这一章新开项目",
    message: `会读取 ${episodeId.toUpperCase()} 已保存的章节原文，按当前设置重新规划节拍，新开一个项目（标题「${baseTitle} · 新项目」）。旧项目的镜头和成片不受影响。继续？`,
    confirmLabel: "新开项目",
  });
  if (!confirmed) return;
  state.film.busy = true;
  state.film.busyLabel = "正在用原章节创建新项目…";
  renderFilm();
  try {
    const data = await api(`/api/episodes/${encodeURIComponent(episodeId)}/replan`, {
      method: "POST",
      body: { title: `${baseTitle} · 新项目` },
    });
    state.film.episode = data.episode;
    state.film.dirty = false;
    state.film.page = 0;
    noteFilmStage("plan");
    await loadFilmEpisodes();
    renderFilm();
    toast(`已用原章节新开 ${data.episode.id.toUpperCase()}「${data.episode.title}」。`, "success", 6500);
  } catch (error) {
    toast(error.message, "error", 7000);
  } finally {
    state.film.busy = false;
    state.film.busyLabel = "";
    renderFilm();
  }
}

async function splitFilmEpisode() {
  const episode = state.film.episode;
  if (!episode || state.film.busy) return;
  const beats = episode.beats || [];
  if (beats.length < 2) {
    toast("至少需要 2 个节拍才能切集。", "info");
    return;
  }
  const defaultCount = Math.min(3, beats.length);
  const options = [];
  for (let count = 2; count <= Math.min(4, beats.length); count += 1) {
    options.push(`<option value="${count}"${count === defaultCount ? " selected" : ""}>${count} 集（按节拍顺序均衡）</option>`);
  }
  openModal({
    kicker: "SERIES / SPLIT",
    title: "按节拍切集",
    lede: "把当前节拍表按顺序切成几集。每集都是新项目，沿用母版的人物卡与参考图；母版保留为系列母版，原来的镜头和成片不动。只读本地节拍，不调用模型。",
    body: `<div class="beat-editor">
      <label><span>切成几集</span><select id="split-count">${options.join("")}</select></label>
      <label><span>系列名（可空）</span><input id="split-series" maxlength="80" value="${escapeAttr(episode.seriesTitle || episode.title || "")}"></label>
      <p class="field-hint">切点按节拍顺序均分；要精确控制切点，走 API 的 <code>beatRanges</code>（如 <code>[[1,4],[5,8]]</code>）。</p>
    </div>`,
    footer: `<span class="foot-note">母版不会被删除，也不会重复生成视频</span><div class="modal-foot-actions"><button type="button" class="button button-ghost" data-modal-close="1">取消</button><button type="button" class="button button-accent" id="split-confirm">切成多集</button></div>`,
    onMount: (layer) => {
      $("#split-confirm", layer)?.addEventListener("click", async () => {
        const count = Number($("#split-count", layer).value) || defaultCount;
        const seriesTitle = $("#split-series", layer).value.trim();
        $("[data-modal-close]", layer)?.click();
        await runFilmSplit(episode.id, count, seriesTitle);
      });
    },
  });
}

async function runFilmSplit(episodeId, episodes, seriesTitle) {
  state.film.busy = true;
  state.film.busyLabel = `正在把 ${episodeId.toUpperCase()} 切成 ${episodes} 集…`;
  renderFilm();
  try {
    const data = await api(`/api/episodes/${encodeURIComponent(episodeId)}/split`, {
      method: "POST",
      body: { episodes, seriesTitle },
    });
    if (data.source) state.film.episode = data.source;
    await loadFilmEpisodes();
    renderFilm();
    const created = (data.episodes || [])
      .map((item) => `${item.id.toUpperCase()}「${item.title}」`)
      .join("、");
    toast(`已切出 ${(data.episodes || []).length} 集：${created}`, "success", 7000);
  } catch (error) {
    toast(error.message, "error", 7000);
  } finally {
    state.film.busy = false;
    state.film.busyLabel = "";
    renderFilm();
  }
}

async function replanFilmFromChapter() {
  const episode = state.film.episode;
  if (!episode || state.film.busy) return;
  if (!filmTextReady()) {
    const provider = state.settings?.textProvider === "ark" ? "火山方舟文本模型" : "DeepSeek API";
    openSettings({ hint: `重新规划节拍需要先配置 ${provider} 的 Key。` });
    return;
  }
  const styleKey = $("#film-style-key")?.value || episode.settings?.styleKey || "";
  const label = styleLabel(styleKey);
  openModal({
    kicker: "RESTYLE / REPLAN",
    title: `按「${label}」重新规划`,
    lede: "先把当前画风锁定到项目，再用已保存的章节原文新建一个重制项目；旧项目的镜头和成片保留，不会删除。",
    body: `<div class="restyle-options">
      <label class="restyle-option"><input type="radio" name="restyle-mode" value="beats" checked><span><b>只重做节拍</b><small>一次文本调用。之后点「生成导演计划」→「按导演计划拆镜头」继续。</small></span></label>
      <label class="restyle-option"><input type="radio" name="restyle-mode" value="full"><span><b>节拍 + 导演计划 + 分镜</b><small>逐节拍多次文本调用，耗时较长；不生成视频，不产生 Seedance 费用。</small></span></label>
    </div>`,
    footer: `<span class="foot-note">新项目画风：${escapeHtml(label)} · 旧项目保留</span><div class="modal-foot-actions"><button type="button" class="button button-ghost" data-modal-close="1">取消</button><button type="button" class="button button-accent" id="restyle-confirm">开始重规划</button></div>`,
    onMount: (layer) => {
      $("#restyle-confirm", layer)?.addEventListener("click", async () => {
        const mode = $("input[name='restyle-mode']:checked", layer)?.value || "beats";
        $("[data-modal-close]", layer)?.click();
        await runRestyleReplan(episode, styleKey, label, mode === "full");
      });
    },
  });
}

async function runRestyleReplan(episode, styleKey, label, full) {
  if (state.film.dirty) {
    const saved = await saveFilmStoryboard(true);
    if (!saved) {
      toast("分镜保存失败，先取消重规划。", "error", 5000);
      return;
    }
  }
  state.film.busy = true;
  state.film.busyLabel = `正在按「${label}」重做节拍…`;
  renderFilm();
  try {
    if (styleKey) {
      await api(`/api/episodes/${encodeURIComponent(episode.id)}`, {
        method: "PUT",
        body: { styleKey },
      });
    }
    const baseTitle = String(episode.title || "未命名章节").replace(/ · (重制|新项目|新画风|.*画风.*)$/, "");
    const data = await api(`/api/episodes/${encodeURIComponent(episode.id)}/replan`, {
      method: "POST",
      body: { title: `${baseTitle} · ${label}` },
    });
    let planned = data.episode;
    state.film.episode = planned;
    state.film.dirty = false;
    state.film.styleDirty = false;
    state.film.page = 0;
    noteFilmStage("plan");
    const styleSelect = $("#film-style-key");
    if (styleSelect) styleSelect.value = styleKey;
    await loadFilmEpisodes();
    renderFilm();

    if (full) {
      for (const beat of planned.beats || []) {
        state.film.busyLabel = `导演 B.${pad(beat.index, 2)}「${beat.title || "节拍"}」…`;
        renderFilm();
        const result = await api(
          `/api/episodes/${encodeURIComponent(planned.id)}/beats/${beat.index}/direct`,
          { method: "POST", body: {} },
        );
        planned = result.episode;
        state.film.episode = planned;
      }
      for (const beat of planned.beats || []) {
        state.film.busyLabel = `拆镜头 B.${pad(beat.index, 2)}「${beat.title || "节拍"}」…`;
        renderFilm();
        const result = await api(
          `/api/episodes/${encodeURIComponent(planned.id)}/beats/${beat.index}/breakdown`,
          { method: "POST", body: {} },
        );
        planned = result.episode;
        state.film.episode = planned;
      }
      noteFilmStage("shots");
      await loadFilmEpisodes();
      renderFilm();
    }

    toast(
      `已按「${label}」新开 ${planned.id.toUpperCase()}：${planned.beats?.length || 0} 个节拍${full ? `、${planned.scenes?.length || 0} 个镜头` : ""}。旧项目保留。`,
      "success",
      7500,
    );
  } catch (error) {
    toast(error.message, "error", 8000);
  } finally {
    state.film.busy = false;
    state.film.busyLabel = "";
    renderFilm();
  }
}

async function generateFilmChain(chainId) {
  if (!state.film.episode || state.film.busy) return;
  const chainScenes = (state.film.episode.scenes || []).filter((scene) => scene.chainId === chainId && !scene.trashed);
  if (!chainScenes.length) {
    toast("这个节拍还没有长镜头链。先按导演计划拆镜头。", "error");
    return;
  }
  const confirmed = await confirmDialog({
    kicker: "LONG TAKE / CONTINUITY CHAIN",
    title: "生成长镜头链",
    message: `将按 ${chainScenes.length} 段顺序生成，每段完成后提取最后一帧，作为下一段首帧；每段 ${chainScenes[0]?.duration || 5} 秒，会调用 Seedance 并产生费用。关闭窗口不会取消已创建的任务。继续？`,
    confirmLabel: "开始长镜头链",
  });
  if (!confirmed) return;
  state.film.busy = true;
  state.film.busyLabel = "正在启动长镜头链第一段…";
  renderFilm();
  try {
    const data = await api(`/api/episodes/${encodeURIComponent(state.film.episode.id)}/chains/${encodeURIComponent(chainId)}/generate`, {
      method: "POST",
      body: {},
    });
    state.film.episode = data.episode;
    state.film.dirty = false;
    await loadFilmEpisodes();
    renderFilm();
    toast(`长镜头链已启动：${chainScenes.length} 段将逐段衔接生成。`, "success", 6500);
    scheduleFilmPoll(1800);
  } catch (error) {
    toast(error.message, "error", 7500);
  } finally {
    state.film.busy = false;
    state.film.busyLabel = "";
    renderFilm();
  }
}

function pendingFilmCast() {
  const cast = state.film.episode?.cast || [];
  return cast
    .map((member, index) => ({ member, index }))
    .filter((item) => item.member.status !== "ready" || item.member.styleStale);
}

async function prepareFilmCastMember(index, force = false) {
  const episode = state.film.episode;
  if (!episode) return;
  const data = await api(`/api/episodes/${encodeURIComponent(episode.id)}/cast/${index}/prepare`, {
    method: "POST",
    body: { force },
  });
  state.film.episode = data.episode;
}

async function redoFilmCastMember(index) {
  const episode = state.film.episode;
  const member = episode?.cast?.[index];
  if (!episode || !member || state.film.busy) return;
  const styleKey = episode.settings?.styleKey || episode.currentStyleKey || "";
  const confirmed = await confirmDialog({
    kicker: "CAST / RESTYLE",
    title: `按当前画风重做「${member.name}」`,
    message: `会为「${member.name}」按「${styleLabel(styleKey)}」重新生成一张定妆参考，并消耗一次 Seedream 图片额度。人物卡里其他画风的定妆会保留。继续？`,
    confirmLabel: "重做参考图",
  });
  if (!confirmed) return;
  state.film.busy = true;
  state.film.busyLabel = `正在按「${styleLabel(styleKey)}」重做「${member.name}」· 可能需要 30–90 秒`;
  renderFilm();
  try {
    await prepareFilmCastMember(index, true);
    await Promise.all([loadFilmEpisodes(), refreshStats()]);
    state.cast.loaded = false;
    toast(`「${member.name}」的「${styleLabel(styleKey)}」定妆已更新。`, "success", 5000);
  } catch (error) {
    toast(error.message, "error", 7000);
  } finally {
    state.film.busy = false;
    state.film.busyLabel = "";
    renderFilm();
  }
}

// 原文还没写外形的形态（如「星瑕·变化后（待揭晓）」）：这一章没出场，
// 现在建卡只会编出一张脸，和后面对不上。先晾着，等原文给了描写再建。
function filmCastUndesigned(member) {
  if (String(member?.designStatus || "") === "placeholder") return true;
  const appearance = String(member?.appearance || "");
  return /原文未描写|原文尚未描写|待补/.test(appearance);
}

async function prepareFilmCast() {
  const episode = state.film.episode;
  if (!episode || state.film.busy) return;
  const pending = pendingFilmCast();
  if (!pending.length) {
    toast("所有角色参考图都已按当前画风准备好。", "info");
    return;
  }
  const labelFor = (items) => items.map(({ member }) => `「${member.name}」`).join("、");
  const deferred = pending.filter(({ member }) => filmCastUndesigned(member));
  const buildable = pending.filter(({ member }) => !filmCastUndesigned(member));
  if (!buildable.length) {
    toast(`${labelFor(deferred)} 原文还没给外形，先不建卡；补完外观再点这里。`, "info", 9000);
    return;
  }
  const staleCount = buildable.filter((item) => item.member.styleStale).length;
  const styleKey = episode.settings?.styleKey || episode.currentStyleKey || "";
  const deferredNote = deferred.length
    ? ` 原文还没写外形的 ${deferred.length} 个先跳过：${labelFor(deferred)}。`
    : "";
  const confirmed = await confirmDialog({
    kicker: "CAST / COST GATE",
    title: "准备角色参考图",
    message: `将处理 ${buildable.length} 个角色（${staleCount ? `${staleCount} 个画风不一致、需要按「${styleLabel(styleKey)}」重做` : "首次准备"}）。有当前画风定妆的直接复用；没有的才调用 Seedream 5.5 生成 1 张。同一人物卡的其他画风定妆会保留。${deferredNote}继续？`,
    confirmLabel: "开始准备",
  });
  if (!confirmed) return;
  state.film.busy = true;
  const failed = [];
  try {
    for (const { member, index } of buildable) {
      state.film.busyLabel = `正在准备角色「${member.name}」· 可能需要 30–90 秒`;
      renderFilm();
      try {
        await prepareFilmCastMember(index, false);
      } catch (error) {
        // 单条失败不中断整批：后面的角色照常建卡。
        failed.push({ name: member.name, message: error?.message || String(error) });
      }
      renderFilm();
    }
    await Promise.all([loadFilmEpisodes(), refreshStats()]);
    state.cast.loaded = false;
    const done = buildable.length - failed.length;
    if (failed.length) {
      const names = failed.map((item) => `「${item.name}」`).join("、");
      toast(`${done} 个已就绪；${names} 建卡失败：${failed[0].message}`, "error", 9000);
    } else {
      const tail = deferred.length ? `（另有 ${deferred.length} 个未定形，已跳过）` : "";
      toast(`角色卡与参考图已按当前画风准备完成${tail}。`, "success", 5000);
    }
  } catch (error) {
    toast(error.message, "error", 7000);
  } finally {
    state.film.busy = false;
    state.film.busyLabel = "";
    renderFilm();
  }
}

function jumpToBeatShots(beatIndex) {
  const episode = state.film.episode;
  if (!episode) return;
  const beat = (episode.beats || []).find((item) => Number(item.index) === Number(beatIndex));
  if (!beat) return;
  const shots = (episode.scenes || []).filter(
    (scene) => scene.beatId === beat.id || Number(scene.beatIndex) === Number(beat.index)
  );
  if (!shots.length) {
    toast("这个节拍还没有拆镜头；先做导演计划并按 coverage 拆镜头。", "info", 5000);
    return;
  }
  const first = shots.reduce((best, scene) => (Number(scene.index) < Number(best.index) ? scene : best), shots[0]);
  const position = (episode.scenes || []).findIndex((scene) => scene.id === first.id);
  state.film.page = Math.max(0, Math.floor(Math.max(0, position) / state.film.pageSize));
  renderFilm();
  setTimeout(() => {
    const card = document.querySelector(`[data-film-scene-card="${CSS.escape(first.id)}"]`);
    card?.scrollIntoView({ behavior: "smooth", block: "center" });
    openFilmShotInspector(first.id);
  }, 180);
}

async function runFilmAutomation() {
  const episode = state.film.episode;
  if (!episode || state.film.busy) return;
  state.film.busy = true;
  state.film.busyLabel = "自动叙事 → 导演 → 拆镜 → 质量门禁…";
  renderFilm();
  try {
    const result = await api("/api/automation/run", {
      method: "POST",
      body: {
        episodeId: episode.id,
        stages: ["narrative", "director", "breakdown", "quality"],
        allowPaid: false,
      },
    });
    const data = await api(`/api/episodes/${encodeURIComponent(episode.id)}`);
    state.film.episode = data.episode;
    state.film.dirty = false;
    state.film.busy = false;
    state.film.busyLabel = "";
    renderFilm();
    const quality = result.quality || {};
    toast(
      `自动流程完成：叙事已由 AI 决定，质量门禁 ${quality.ready ? "通过" : `有 ${Number(quality.errors || 0)} 个错误`}。`,
      quality.ready ? "success" : "error",
      7000,
    );
  } catch (error) {
    state.film.busy = false;
    state.film.busyLabel = "";
    renderFilm();
    toast(error.message, "error", 7500);
  }
}

async function openNarrativeModal() {
  const episode = state.film.episode;
  if (!episode) return;
  let plan = null;
  let strategy = "auto";
  let busy = false;
  const modeLabel = (mode) => ({
    present: "现在",
    flashback: "回忆",
    mixed: "现在/回忆混合",
    voiceover: "旁白",
  }[mode] || mode || "现在");
  const renderRoot = (layer) => {
    const root = $("#narrative-root", layer);
    if (!root) return;
    const beats = episode.beats || [];
    const byIndex = new Map(beats.map((beat) => [Number(beat.index), beat]));
    const notes = new Map((plan?.beatNotes || []).map((note) => [Number(note.index), note]));
    const order = plan?.order || beats.map((beat) => Number(beat.index));
    root.innerHTML = `
      <div class="narrative-head"><div><span class="mini-label">SCREEN ORDER / 屏幕顺序</span><b>${escapeHtml(episode.title || "")}</b><small>${plan ? `${plan.source === "heuristic" ? "规则分析" : "AI 分析"} · ${escapeHtml(plan.recommendation || "")}` : "正在分析…"}</small></div><div class="narrative-actions"><select id="narrative-strategy">${["auto", "cold_open", "group_flashback", "intercut", "keep", "heuristic"].map((key) => `<option value="${key}"${key === strategy ? " selected" : ""}>${escapeHtml({auto: "AI 推荐", cold_open: "回忆前置 / 冷开场", group_flashback: "回忆集中成组", intercut: "现在/回忆交错", keep: "保持原文顺序", heuristic: "仅规则分析"}[key])}</option>`).join("")}</select><button type="button" class="button button-outline" id="narrative-run">分析</button></div></div>
      ${plan ? `<p class="narrative-reason">${escapeHtml(plan.reason || "")}</p>${(plan.warnings || []).length ? `<div class="narrative-warnings">${plan.warnings.map((warning) => `<p>${escapeHtml(warning)}</p>`).join("")}</div>` : ""}
      <div class="narrative-lanes"><div class="narrative-lane"><span class="mini-label">PRESENT / 现在</span>${beats.filter((beat) => (notes.get(Number(beat.index))?.mode || "present") === "present").map((beat) => `<i>${escapeHtml(String(beat.title || ""))}</i>`).join("") || "<small>无</small>"}</div><div class="narrative-lane is-flash"><span class="mini-label">FLASHBACK / 回忆</span>${beats.filter((beat) => (notes.get(Number(beat.index))?.mode || "present") === "flashback").map((beat) => `<i>${escapeHtml(String(beat.title || ""))}</i>`).join("") || "<small>无</small>"}</div></div>
      <ol class="narrative-order">${order.map((index, position) => { const beat = byIndex.get(Number(index)) || {}; const note = notes.get(Number(index)) || {}; return `<li><span>${String(position + 1).padStart(2, "0")}</span><div><b>${escapeHtml(String(beat.title || ""))}</b><small>${escapeHtml(modeLabel(note.mode))}${note.label ? ` · ${escapeHtml(note.label)}` : ""}${note.reveal ? ` · ${escapeHtml(note.reveal)}` : ""}</small></div></li>`; }).join("")}</ol>
      <p class="field-hint">应用只改变节拍/已有镜头的顺序，不重写台词、不重新生成视频。混合节拍（同时含现在和回忆）建议先拆再排。</p>` : ""}`;
    const applyButton = $("#narrative-apply", layer);
    if (applyButton) applyButton.disabled = !plan;
    $("#narrative-strategy", layer)?.addEventListener("change", (event) => { strategy = event.target.value; });
    $("#narrative-run", layer)?.addEventListener("click", () => load(layer));
  };
  const load = async (layer) => {
    if (busy) return;
    busy = true;
    try {
      const data = await api(`/api/episodes/${encodeURIComponent(episode.id)}/narrative-plan`, { method: "POST", body: { strategy } });
      plan = data.plan || null;
      renderRoot(layer);
    } catch (error) {
      toast(error.message, "error", 7000);
    } finally {
      busy = false;
    }
  };
  openModal({
    kicker: "NARRATIVE / SCREEN ORDER",
    title: "叙事重构",
    lede: "小说可以按写作顺序，漫剧更在意观看顺序。AI 只提方案；你确认后才改变节拍/镜头顺序，不改台词和事件结果。",
    body: `<div id="narrative-root"><p class="field-hint">正在分析…</p></div>`,
    wide: true,
    footer: `<span class="foot-note">应用顺序不重新生成视频；混合节拍建议先拆</span><div class="modal-foot-actions"><button type="button" class="button button-ghost" data-modal-close="1">关闭</button><button type="button" class="button button-accent" id="narrative-apply"${plan ? "" : " disabled"}>应用这个顺序</button></div>`,
    onMount: (layer) => {
      renderRoot(layer);
      $("#narrative-apply", layer)?.addEventListener("click", async () => {
        if (!plan || busy) return;
        try {
          const data = await api(`/api/episodes/${encodeURIComponent(episode.id)}/narrative-apply`, {
            method: "POST",
            body: { strategy, order: plan.order },
          });
          state.film.episode = data.episode;
          renderFilm();
          closeModal();
          toast("叙事顺序已应用；旧视频文件没有被删除或重生成。", "success", 6000);
        } catch (error) {
          toast(error.message, "error", 7000);
        }
      });
      load(layer);
    },
  });
}

async function openDirectorKb() {
  try {
    const data = await api("/api/director-kb?limit=12");
    const rules = data.rules || [];
    openModal({
      kicker: "DIRECTOR KB / FILM GRAMMAR",
      title: "导演知识库",
      lede: "这是导演/拆镜头节点实际收到的规则节选：轴线、景别、动作拆解、空间连续、机位物理、对话覆盖。",
      body: `<div class="director-kb-list">${rules.map((rule) => `<article class="director-kb-item"><span>${escapeHtml(rule.id || "")}</span><div><b>${escapeHtml(rule.title || "")}</b><p>${escapeHtml(rule.text || "")}</p></div></article>`).join("")}</div><p class="field-hint">动作拆解模板会在节拍识别到破门/抢人、追逐、打斗时自动注入导演计划；如果 LLM 少拆，程序会补足最低 coverage。</p>`,
      wide: true,
      footer: `<span class="foot-note">规则摘要来自经典镜头语法，不替代你的创作判断</span><div class="modal-foot-actions"><button type="button" class="button button-ghost" data-modal-close="1">关闭</button></div>`,
    });
  } catch (error) {
    toast(error.message, "error", 6000);
  }
}

async function openQualityModal() {
  const episode = state.film.episode;
  if (!episode) return;
  let mode = "preflight";
  let report = null;
  const render = (layer) => {
    const root = $("#quality-root", layer);
    if (!root) return;
    const gates = report?.gates || [];
    const costs = state.qualityCosts || {};
    const totals = costs.totals || {};
    root.innerHTML = `
      <div class="quality-head">
        <div><span class="mini-label">EPISODE ${escapeHtml(episode.id || "")}</span><b>${escapeHtml(episode.title || "")}</b><small>${report ? `ERROR ${report.errors} · WARN ${report.warnings}` : "正在体检…"}</small></div>
        <div class="quality-actions"><select id="quality-mode"><option value="preflight"${mode === "preflight" ? " selected" : ""}>生成前 / PREFLIGHT</option><option value="delivery"${mode === "delivery" ? " selected" : ""}>交付 / DELIVERY</option></select><button type="button" class="button button-outline" id="quality-run">重新体检</button></div>
      </div>
      <div class="quality-gate-list">${gates.map((gate) => `<article class="quality-gate is-${gate.status}"><div><b>${escapeHtml(gate.label)}</b><small>${gate.errors ? `${gate.errors} 个错误` : gate.warnings ? `${gate.warnings} 个警告` : "通过"}</small></div><span>${gate.status === "pass" ? "PASS" : gate.status === "warn" ? "WARN" : "FAIL"}</span>${gate.issues.length ? `<ul>${gate.issues.slice(0, 8).map((issue) => `<li class="is-${issue.level}">${escapeHtml(issue.message)}</li>`).join("")}</ul>` : ""}</article>`).join("")}</div>
      <div class="quality-costs"><span class="mini-label">COST LEDGER / 本地计数</span><div>${Object.entries(totals).length ? Object.entries(totals).map(([kind, value]) => `<span><b>${value}</b> ${escapeHtml(kind)}</span>`).join("") : "<span>还没有付费调用记录</span>"}</div><small>只记次数，不记价格；图片和视频分开计数。</small></div>
      <p class="field-hint">门禁只读，不生成、不花钱。交付模式会要求每个分镜已有视频和最终成片，并拦截未知许可/私用项目。</p>`;
    $("#quality-mode", layer)?.addEventListener("change", async (event) => {
      mode = event.target.value;
      await load(layer);
    });
    const deliveryButton = $("#quality-deliver", layer);
    if (deliveryButton) deliveryButton.disabled = !(report?.ready && mode === "delivery");
    $("#quality-run", layer)?.addEventListener("click", () => load(layer));
  };
  const load = async (layer) => {
    try {
      const response = await fetch(`/api/episodes/${encodeURIComponent(episode.id)}/quality`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ mode }),
      });
      const data = await response.json();
      report = data.report || null;
      const costs = await api(`/api/costs?episodeId=${encodeURIComponent(episode.id)}`);
      state.qualityCosts = costs;
      render(layer);
    } catch (error) {
      toast(error.message || "门禁检查失败", "error", 6500);
    }
  };
  openModal({
    kicker: "QUALITY / P5",
    title: `质量门禁 · ${episode.title || episode.id}`,
    lede: "身份、项目、资产、画风、许可、连续性、时长、表情、交付九道门。错误阻断，警告可见但不拦。",
    body: `<div id="quality-root"><p class="field-hint">正在体检…</p></div>`,
    wide: true,
    footer: `<span class="foot-note">交付包只包含成片/字幕/manifest；私用项目和未知许可会被拦截</span><div class="modal-foot-actions"><button type="button" class="button button-ghost" data-modal-close="1">关闭</button><button type="button" class="button button-accent" id="quality-deliver"${report?.ready && mode === "delivery" ? "" : " disabled"}>生成交付包</button></div>`,
    onMount: (layer) => {
      render(layer);
      $("#quality-deliver", layer)?.addEventListener("click", async () => {
        try {
          const data = await api(`/api/episodes/${encodeURIComponent(episode.id)}/delivery`, { method: "POST", body: {} });
          toast(`交付包已生成：${data.zip || ""}`, "success", 8000);
        } catch (error) {
          toast(error.message, "error", 7500);
        }
      });
      load(layer);
    },
  });
}

function openKeyframeModal(sceneId) {
  const episode = state.film.episode;
  let scene = (episode?.scenes || []).find((item) => item.id === sceneId);
  if (!episode || !scene) return;
  const renderRoot = (layer) => {
    const root = $("#keyframe-root", layer);
    if (!root) return;
    const firstCandidates = scene.keyframeCandidates || [];
    const lastCandidates = scene.lastFrameCandidates || [];
    const ordered = (episode.scenes || []).filter((item) => !item.trashed)
      .slice().sort((a, b) => Number(a.index || 0) - Number(b.index || 0));
    const position = ordered.findIndex((item) => item.id === scene.id);
    const prevScene = position > 0 ? ordered[position - 1] : null;
    const prevLastId = prevScene?.lastFrameImageId || "";
    const imageUrlFor = (imageId) => {
      if (!imageId) return "";
      const pool = [].concat(
        scene.keyframeCandidates || [],
        scene.lastFrameCandidates || [],
        (scene.keyframes || []).map((kf) => ({ imageId: kf.imageId, imageUrl: kf.imageUrl, thumbUrl: kf.thumbUrl })),
        (state.images || []).map((img) => ({ imageId: img.id, imageUrl: img.imageUrl, thumbUrl: img.thumbUrl })),
      );
      const hit = pool.find((item) => item && String(item.imageId || item.id) === String(imageId));
      return hit ? (hit.thumbUrl || hit.imageUrl || "") : "";
    };
    const lockedThumb = (imageId, label) => {
      const url = imageUrlFor(imageId);
      const caption = imageId ? `已锁定 ${escapeHtml(String(imageId))}` : `未锁定${label}`;
      return `<span class="keyframe-locked">${url ? `<img src="${escapeAttr(url)}" alt="${escapeAttr(label)}已锁定">` : `<span class="kf-empty">无图</span>`}<small>${caption}</small></span>`;
    };
    const frameMode = scene.frameMode || null;
    const frameModeHint = (() => {
      if (!frameMode) return "";
      if (frameMode.mode === "cross_scale") return `⚠ ${frameMode.label}：${frameMode.hint || "首尾帧一起送视频容易中途变形"}`;
      if (!scene.firstFrameImageId) return `⚠ 还没有首帧：现在出尾帧会各自成图，视频中途会变形。先锁首帧，再回来出尾帧。`;
      return `${frameMode.label}：尾帧会以首帧为底图派生（只改动作/位移），不会重新构图。`;
    })();
    const sourceLabel = (source) => source === "prev_last"
      ? ` · 取自上一镜${scene.firstFrameFromSceneId ? `（${scene.firstFrameFromSceneId}）` : ""}尾帧`
      : source === "generated_from_prev" ? " · 按上一镜续画" : "";
    const grid = (list, role, selectedId) => list.length
      ? `<div class="keyframe-grid">${list.map((candidate) => `<article class="keyframe-card${selectedId === candidate.imageId ? " is-selected" : ""}"><img src="${escapeAttr(candidate.thumbUrl || candidate.imageUrl || "")}" alt="${role === "last" ? "尾帧候选" : "首帧候选"}" loading="lazy"><div class="keyframe-meta"><span>SCORE ${Math.round(Number(candidate.score || 0) * 100)}%</span><small>${escapeHtml(candidate.scoreNote || "")}</small>${role === "last" && candidate.similarity != null ? `<small>与首帧 ${Math.round(Number(candidate.similarity) * 100)}%</small>` : ""}</div><div class="keyframe-actions"><button type="button" class="text-link" data-keyframe-set="${escapeAttr(candidate.imageId)}" data-keyframe-role="${role}">${role === "last" ? "设为尾帧" : "设为首帧"}</button><button type="button" class="text-link" data-frame-candidate-delete="${escapeAttr(candidate.imageId)}" data-frame-candidate-role="${role}">删除</button></div></article>`).join("")}</div>`
      : `<div class="film-empty"><span class="empty-glyph">▣</span><h3>还没有${role === "last" ? "尾帧" : "首帧"}候选</h3><p>点上面的「生成${role === "last" ? "尾帧" : "首帧"}候选」；每张消耗一次 Seedream 额度。</p></div>`;
    const chain = (scene.keyframes || []).slice().sort((a, b) => Number(a.order || 0) - Number(b.order || 0));
    const roleLabel = (role) => (role === "first" ? "首帧" : role === "last" ? "尾帧" : "事件");
    const chainBlock = `
      <div class="keyframe-chain">
        <div class="keyframe-chain-head">
          <span class="mini-label">EVENT CHAIN / 事件链</span>
          <small>首帧代表镜头，其余是该镜之后必定发生的事件；每张都能重出</small>
        </div>
        ${chain.length
          ? `<div class="keyframe-chain-list">${chain
              .map(
                (kf) => `<article class="keyframe-chain-item${kf.role === "first" ? " is-first" : ""}">
            <div class="keyframe-chain-thumb">${
              kf.thumbUrl || kf.imageUrl
                ? `<img src="${escapeAttr(kf.thumbUrl || kf.imageUrl)}" alt="${escapeAttr(kf.event || "关键帧")}" loading="lazy">`
                : `<span class="kf-empty">无图</span>`
            }</div>
            <div class="keyframe-chain-body">
              <div class="keyframe-chain-meta">
                <span class="mini-tag${kf.role === "first" ? " is-ready" : ""}">${roleLabel(kf.role)}</span>
                <small>${escapeHtml(kf.keyframeId || "")}</small>
              </div>
              <input class="keyframe-chain-event" data-kf-event="${escapeAttr(kf.keyframeId)}" maxlength="400"
                value="${escapeAttr(kf.event || "")}" placeholder="这个镜头后必定发生什么？" aria-label="关键帧事件">
              <div class="keyframe-chain-actions">
                <button type="button" class="text-link" data-kf-regen="${escapeAttr(kf.keyframeId)}">重新生成 ↻</button>
                ${kf.role === "first" ? "" : `<button type="button" class="text-link" data-kf-promote="${escapeAttr(kf.keyframeId)}">设为首帧</button>`}
                <button type="button" class="text-link" data-kf-delete="${escapeAttr(kf.keyframeId)}">删除</button>
              </div>
            </div>
          </article>`
              )
              .join("")}</div>`
          : `<p class="field-hint">还没有关键帧。可以先「+ 添加事件」写一条，再对单张重新生成出图。</p>`}
        <button type="button" class="button button-ghost" id="keyframe-add">+ 添加事件</button>
      </div>`;
    root.innerHTML = `
      <div class="keyframe-toolbar">
        <div><span class="mini-label">SCENE ${escapeHtml(String(scene.id || ""))}</span><b>${escapeHtml(scene.title || "")}</b><small>首帧 ${escapeHtml(scene.firstFrameImageId || "未锁定")} · 尾帧 ${escapeHtml(scene.lastFrameImageId || "未锁定")}</small></div>
        <div class="keyframe-actions"><label>候选数 <select id="keyframe-count"><option value="1">1</option><option value="2" selected>2</option><option value="4">4</option></select></label><button type="button" class="button" id="keyframe-generate-first">生成首帧候选</button><button type="button" class="button button-accent" id="keyframe-generate-last">生成尾帧候选</button></div>
      </div>
      ${chainBlock}
      <div class="keyframe-frame-block">
        <div class="keyframe-toolbar"><div><span class="mini-label">FIRST FRAME / 首帧 · 起幅</span><small>画这一镜开始的一瞬（entryState）；大远景/航拍不把人物放大成特写</small></div>${lockedThumb(scene.firstFrameImageId, "首帧")}${escapeHtml(sourceLabel(scene.firstFrameSource || scene.firstFrameKind === "chain" ? (scene.firstFrameSource || "prev_last") : ""))}</small></div>
        <div class="keyframe-actions"><button type="button" class="text-link" id="keyframe-clear-first">清空首帧候选</button><button type="button" class="text-link" id="keyframe-unlock-first">取消首帧锁定</button><button type="button" class="button button-ghost" id="keyframe-link-prev"${prevLastId ? "" : " disabled"} title="${escapeAttr(prevScene ? `上一镜 ${prevScene.id} 的尾帧` : "这是第一镜，前面没有上一镜")}">用上一镜尾帧作首帧${prevScene ? `（${prevScene.id}）` : ""}</button><button type="button" class="button button-ghost" id="keyframe-gen-first-prev"${prevLastId ? "" : " disabled"} title="把上一镜尾帧当参考图续画一张新的首帧（会消耗一次 Seedream 额度）">按上一镜续画首帧</button><small>${prevLastId ? "上一镜尾帧已就绪：直接沿用=0 成本、切点严丝合缝；续画=保留构图但重新出一张图" : "上一镜还没有尾帧，先去出尾帧"}</small></div>
        ${grid(firstCandidates, "first", scene.keyframeImageId)}
        <details><summary class="text-link">首帧提示词</summary><p class="field-hint">${escapeHtml(scene.keyframePrompt || "还没有生成过首帧提示词")}</p></details>
      </div>
      <div class="keyframe-frame-block">
        <div class="keyframe-toolbar"><div><span class="mini-label">LAST FRAME / 尾帧 · 落幅</span><small>画这一镜结束的一瞬（exitState）：动作已经完成、人物停在落幅位置</small></div>${lockedThumb(scene.lastFrameImageId, "尾帧")}${scene.needsLastFrame ? `<span class="mini-tag">这一镜起落幅跨度大，建议出尾帧</span>` : ""}</div>
        ${frameModeHint ? `<p class="field-hint">${escapeHtml(frameModeHint)}</p>` : ""}
        ${grid(lastCandidates, "last", scene.lastFrameImageId)}
        <div class="keyframe-actions"><button type="button" class="text-link" id="keyframe-check-consistency">检查首尾帧一致性</button><button type="button" class="text-link" id="keyframe-clear-last">清空尾帧候选</button><button type="button" class="text-link" id="keyframe-unlock-last">取消尾帧锁定</button></div>
        <details><summary class="text-link">尾帧提示词</summary><p class="field-hint">${escapeHtml(scene.lastFramePrompt || "还没有生成过尾帧提示词")}</p></details>
      </div>
      <p class="field-hint">首帧和尾帧分开出图、分开提示词：首帧按起幅画空间与人物位置，尾帧按落幅画动作完成后的静止状态。视频生成时首帧+尾帧一起送进 Seedance，中间的运动交给模型。</p>`;
  };
  openModal({
    kicker: "KEYFRAMES / P4",
    title: `关键帧候选 · ${scene.title || scene.id}`,
    lede: "先生成几张单帧，再选一张作为本镜首帧。候选评分只做色板接近度；最终仍以人物身份/构图人工判断为准。",
    body: `<div id="keyframe-root"></div>`,
    wide: true,
    footer: `<span class="foot-note">生成候选会消耗 Seedream 额度；不改写原视频</span><div class="modal-foot-actions"><button type="button" class="button button-ghost" data-modal-close="1">关闭</button></div>`,
    onMount: (layer) => {
      const root = $("#keyframe-root", layer);
      renderRoot(layer);
      root.addEventListener("click", async (event) => {
        const regen = event.target.closest("[data-kf-regen]");
        if (regen) {
          regen.disabled = true;
          regen.textContent = "生成中…";
          try {
            const data = await api(
              `/api/episodes/${encodeURIComponent(episode.id)}/keyframes/${encodeURIComponent(regen.dataset.kfRegen)}/generate`,
              { method: "POST", body: { count: 1 } }
            );
            state.film.episode = data.episode;
            scene = (data.episode.scenes || []).find((item) => item.id === scene.id) || scene;
            renderFilm();
            renderRoot(layer);
            toast("关键帧已重新生成。", "success", 4000);
          } catch (error) {
            toast(error.message, "error", 6000);
            regen.disabled = false;
            regen.textContent = "重新生成 ↻";
          }
          return;
        }
        const promote = event.target.closest("[data-kf-promote]");
        if (promote) {
          try {
            const data = await api(
              `/api/episodes/${encodeURIComponent(episode.id)}/keyframes/${encodeURIComponent(promote.dataset.kfPromote)}`,
              { method: "PUT", body: { role: "first" } }
            );
            state.film.episode = data.episode;
            scene = (data.episode.scenes || []).find((item) => item.id === scene.id) || scene;
            renderFilm();
            renderRoot(layer);
            toast("已设为首帧。", "success", 4000);
          } catch (error) {
            toast(error.message, "error", 6000);
          }
          return;
        }
        const remove = event.target.closest("[data-kf-delete]");
        if (remove) {
          try {
            const data = await api(
              `/api/episodes/${encodeURIComponent(episode.id)}/keyframes/${encodeURIComponent(remove.dataset.kfDelete)}`,
              { method: "DELETE" }
            );
            state.film.episode = data.episode;
            scene = (data.episode.scenes || []).find((item) => item.id === scene.id) || scene;
            renderFilm();
            renderRoot(layer);
            toast("关键帧已删除。", "success", 4000);
          } catch (error) {
            toast(error.message, "error", 6000);
          }
          return;
        }
        if (event.target.closest("#keyframe-add")) {
          try {
            const data = await api(
              `/api/episodes/${encodeURIComponent(episode.id)}/scenes/${encodeURIComponent(scene.id)}/keyframes`,
              { method: "POST", body: { role: "event", event: "" } }
            );
            state.film.episode = data.episode;
            scene = (data.episode.scenes || []).find((item) => item.id === scene.id) || scene;
            renderFilm();
            renderRoot(layer);
          } catch (error) {
            toast(error.message, "error", 6000);
          }
          return;
        }
        const setButton = event.target.closest("[data-keyframe-set]");
        if (setButton) {
          try {
            const data = await api(`/api/episodes/${encodeURIComponent(episode.id)}/scenes/${encodeURIComponent(scene.id)}/keyframe`, {
              method: "POST",
              body: { imageId: setButton.dataset.keyframeSet, role: setButton.dataset.keyframeRole || "first" },
            });
            state.film.episode = data.episode;
            scene = (data.episode.scenes || []).find((item) => item.id === scene.id) || scene;
            renderFilm();
            renderRoot(layer);
            toast("关键帧已锁定。", "success", 4000);
          } catch (error) {
            toast(error.message, "error", 6000);
          }
          return;
        }
        if (event.target.closest("#keyframe-link-prev")) {
          try {
            const data = await api(`/api/episodes/${encodeURIComponent(episode.id)}/scenes/${encodeURIComponent(scene.id)}/first-frame/from-prev-last`, { method: "POST", body: {} });
            state.film.episode = data.episode;
            scene = (data.episode.scenes || []).find((item) => item.id === scene.id) || scene;
            renderFilm();
            renderRoot(layer);
            toast("已沿用上一镜尾帧作首帧（没有出图费用）。", "success", 4500);
          } catch (error) {
            toast(error.message, "error", 6000);
          }
          return;
        }
        if (event.target.closest("#keyframe-gen-first-prev")) {
          const button = event.target.closest("#keyframe-gen-first-prev");
          const count = Number($("#keyframe-count", layer)?.value || 1);
          button.disabled = true;
          button.textContent = "生成中…";
          try {
            const data = await api(`/api/episodes/${encodeURIComponent(episode.id)}/keyframes/generate`, {
              method: "POST",
              body: { sceneIds: [scene.id], count, role: "first", usePrevLast: true, size: episode.ratio === "9:16" ? "1152x2048" : "2048x1152" },
            });
            state.film.episode = data.episode;
            scene = (data.episode.scenes || []).find((item) => item.id === scene.id) || scene;
            renderFilm();
            renderRoot(layer);
            toast(`已按上一镜续画 ${data.generated || 0} 张首帧候选。`, "success", 5000);
          } catch (error) {
            toast(error.message, "error", 7000);
            button.disabled = false;
          }
          return;
        }
        const deleteCandidate = event.target.closest("[data-frame-candidate-delete]");
        if (deleteCandidate) {
          try {
            const role = deleteCandidate.dataset.frameCandidateRole || "first";
            const data = await api(`/api/episodes/${encodeURIComponent(episode.id)}/scenes/${encodeURIComponent(scene.id)}/frame-candidates/${role}/${encodeURIComponent(deleteCandidate.dataset.frameCandidateDelete)}`, { method: "DELETE" });
            state.film.episode = data.episode;
            scene = (data.episode.scenes || []).find((item) => item.id === scene.id) || scene;
            renderFilm();
            renderRoot(layer);
            toast("已删除这张候选。", "success", 3000);
          } catch (error) {
            toast(error.message, "error", 6000);
          }
          return;
        }
        if (event.target.closest("#keyframe-check-consistency")) {
          try {
            const data = await api(`/api/episodes/${encodeURIComponent(episode.id)}/scenes/${encodeURIComponent(scene.id)}/frame-consistency`);
            const percent = Math.round(Number(data.score || 0) * 100);
            toast(`首尾帧 ${percent}%（${data.verdict || "?"}）：${data.note || ""}`, percent >= 82 ? "success" : "info", 9000);
          } catch (error) {
            toast(error.message, "error", 6000);
          }
          return;
        }
        const clearFirst = event.target.closest("#keyframe-clear-first");
        const clearLast = event.target.closest("#keyframe-clear-last");
        const unlockFirst = event.target.closest("#keyframe-unlock-first");
        const unlockLast = event.target.closest("#keyframe-unlock-last");
        if (clearFirst || clearLast || unlockFirst || unlockLast) {
          const role = (clearLast || unlockLast) ? "last" : "first";
          const lockOnly = Boolean(unlockFirst || unlockLast);
          try {
            const data = await api(`/api/episodes/${encodeURIComponent(episode.id)}/scenes/${encodeURIComponent(scene.id)}/frame-candidates/clear`, {
              method: "POST",
              body: { role, lockOnly },
            });
            state.film.episode = data.episode;
            scene = (data.episode.scenes || []).find((item) => item.id === scene.id) || scene;
            renderFilm();
            renderRoot(layer);
            toast(lockOnly ? "已取消锁定（候选保留）。" : "候选已清空，可以重新生成。", "success", 3500);
          } catch (error) {
            toast(error.message, "error", 6000);
          }
          return;
        }
        const genFirst = event.target.closest("#keyframe-generate-first");
        const genLast = event.target.closest("#keyframe-generate-last");
        if (genFirst || genLast) {
          const role = genLast ? "last" : "first";
          const count = Number($("#keyframe-count", layer)?.value || 2);
          const button = genFirst || genLast;
          button.disabled = true;
          button.textContent = "生成中…";
          try {
            const data = await api(`/api/episodes/${encodeURIComponent(episode.id)}/keyframes/generate`, {
              method: "POST",
              body: { sceneIds: [scene.id], count, role, size: episode.ratio === "9:16" ? "1152x2048" : "2048x1152" },
            });
            state.film.episode = data.episode;
            scene = (data.episode.scenes || []).find((item) => item.id === scene.id) || scene;
            renderFilm();
            renderRoot(layer);
            toast(`已生成 ${data.generated || 0} 张${role === "last" ? "尾帧" : "首帧"}候选。`, "success", 5000);
            const alerts = Array.isArray(data.alerts) ? data.alerts : [];
            if (alerts.length) {
              const alert = alerts[alerts.length - 1];
              toast(alert.message || "有镜头自动重试后仍没有合格候选，可以稍后一键重跑。", "info", 9000);
            }
          } catch (error) {
            toast(error.message, "error", 7000);
          } finally {
            button.disabled = false;
            button.textContent = "生成候选";
          }
        }
      });
      root.addEventListener("change", async (event) => {
        const input = event.target.closest("[data-kf-event]");
        if (!input) return;
        try {
          const data = await api(
            `/api/episodes/${encodeURIComponent(episode.id)}/keyframes/${encodeURIComponent(input.dataset.kfEvent)}`,
            { method: "PUT", body: { event: input.value.trim() } }
          );
          state.film.episode = data.episode;
          scene = (data.episode.scenes || []).find((item) => item.id === scene.id) || scene;
          renderFilm();
        } catch (error) {
          toast(error.message, "error", 6000);
        }
      });
    },
  });
}

function openFilmShotInspector(sceneId) {
  const episode = state.film.episode;
  const scene = (episode?.scenes || []).find((item) => item.id === sceneId);
  if (!episode || !scene) return;
  const beat = (episode.beats || []).find((item) => Number(item.index) === Number(scene.beatIndex));
  const functionOptions = ["", "establishing", "insert", "action", "reaction", "dialogue", "transition", "climax"]
    .map((value) => `<option value="${value}"${scene.function === value ? " selected" : ""}>${value || "未记录"}</option>`)
    .join("");
  const dialogueText = (scene.dialogue || [])
    .map((item) => `${item.speaker}${item.delivery ? `（${item.delivery}）` : ""}：${item.line}`)
    .join("\n");
  openModal({
    kicker: "SHOT LANGUAGE / 镜头语言",
    title: `编辑 S.${pad(scene.index, 2)}「${scene.title || "未命名镜头"}」`,
    lede: beat ? `所属节拍 B.${pad(beat.index, 2)}「${beat.title || "未命名"}」 · ${beat.sentenceStart && beat.sentenceEnd ? `原文 S${beat.sentenceStart}–S${beat.sentenceEnd}` : "手工节拍"}` : "镜头语言可人工修改；保存不会自动重生成视频。",
    body: `<div class="beat-editor shot-editor">
      <label><span>标题</span><input id="shot-edit-title" maxlength="40" value="${escapeAttr(scene.title || "")}"></label>
      <div class="shot-editor-grid">
        <label><span>FUNCTION / 功能</span><select id="shot-edit-function">${functionOptions}</select></label>
        <label><span>DURATION / 时长 <small>秒 · 4–15</small></span><input id="shot-edit-duration" type="number" min="4" max="15" step="1" value="${Number(scene.duration) || 5}"></label>
        <label><span>SHOT SIZE / 景别</span><input id="shot-edit-size" maxlength="40" value="${escapeAttr(scene.shotSize || "")}" placeholder="远景 / 中景 / 特写"></label>
        <label><span>ACTION KEY / 动作归属</span><input id="shot-edit-action-key" maxlength="60" value="${escapeAttr(scene.actionKey || "")}" placeholder="establish_sect_gate"></label>
      </div>
      <label><span>CAMERA / 运镜</span><textarea id="shot-edit-camera" rows="2">${escapeHtml(scene.camera || "")}</textarea></label>
      <label><span>ACTION / 动作</span><textarea id="shot-edit-action" rows="3">${escapeHtml(scene.action || "")}</textarea></label>
      <div class="shot-editor-grid">
        <label><span>PERFORMANCE / 微表演</span><textarea id="shot-edit-performance" rows="3">${escapeHtml(scene.performance || "")}</textarea></label>
        <label><span>SUBTEXT / 潜台词</span><textarea id="shot-edit-subtext" rows="3">${escapeHtml(scene.subtext || "")}</textarea></label>
      </div>
      <div class="shot-editor-grid">
        <label><span>ENTRY STATE / 入点</span><textarea id="shot-edit-entry" rows="2">${escapeHtml(scene.entryState || "")}</textarea></label>
        <label><span>EXIT STATE / 出点</span><textarea id="shot-edit-exit" rows="2">${escapeHtml(scene.exitState || "")}</textarea></label>
        <label><span>SOUND / 声音</span><textarea id="shot-edit-sound" rows="2">${escapeHtml(scene.sound || "")}</textarea></label>
        <label><span>TRANSITION / 转场</span><textarea id="shot-edit-transition" rows="2">${escapeHtml(scene.transition || "")}</textarea></label>
      </div>
      <label><span>READABLE TEXT / 画面文字 <small>逗号分隔，最多 2 个</small></span><input id="shot-edit-readable" value="${escapeAttr((scene.readableText || []).join("，"))}" placeholder="逍遥"></label>
      <label><span>DIALOGUE / 对白 <small>每行：角色（语气）：台词</small></span><textarea id="shot-edit-dialogue" rows="4">${escapeHtml(dialogueText)}</textarea></label>
      <label><span>VIDEO PROMPT / 送进 Seedance 的提示词</span><textarea id="shot-edit-video-prompt" rows="7">${escapeHtml(scene.videoPrompt || scene.prompt || "")}</textarea></label>
      ${scene.durationReason ? `<div class="shot-inspector-section"><span>TIMING / 时长依据</span><p>${escapeHtml(scene.durationReason)}</p>${scene.timing?.driver ? `<p>主导：${escapeHtml(scene.timing.driver === "speech" ? "台词语速" : scene.timing.driver === "move" ? "运镜跨度" : scene.timing.driver === "action" ? "动作段数" : "特写/读图")}</p>` : ""}${scene.needsLastFrame ? "<p>起幅落幅差得远：生成时要首帧（起幅）+ 尾帧（落幅）才稳。</p>" : ""}</div>` : ""}
      ${beat?.director ? `<div class="shot-inspector-section"><span>DIRECTOR COVERAGE / 导演计划</span><p>${escapeHtml(beat.director.purpose || "")} · ${escapeHtml(beat.director.audienceTakeaway || "")}</p><p>路径：${(beat.director.revealOrder || []).map((item) => escapeHtml(item)).join(" → ")}</p></div>` : ""}
    </div>`,
    wide: true,
    footer: `<span class="foot-note">人工修改只更新本地镜头，不自动重生成视频</span><div class="modal-foot-actions"><button type="button" class="button button-ghost" data-modal-close="1">取消</button><button type="button" class="button button-accent" id="shot-edit-save">保存镜头</button></div>`,
    onMount: (layer) => {
      $("#shot-edit-save", layer)?.addEventListener("click", async () => {
        const dialogue = $("#shot-edit-dialogue", layer).value
          .split("\n")
          .map((lineText) => {
            const match = lineText.match(/^([^：:（(]+?)(?:[（(]([^）)]*)[）)])?[：:]\s*(.*)$/);
            if (!match) return null;
            return { speaker: match[1].trim(), delivery: (match[2] || "").trim(), line: match[3].trim() };
          })
          .filter(Boolean);
        const readable = $("#shot-edit-readable", layer).value
          .split(/[,，/、]+/)
          .map((value) => value.trim())
          .filter(Boolean)
          .slice(0, 2);
        const payload = {
          scenes: [{
            id: scene.id,
            title: $("#shot-edit-title", layer).value.trim(),
            function: $("#shot-edit-function", layer).value,
            duration: Math.min(15, Math.max(4, Number($("#shot-edit-duration", layer).value) || 5)),
            shotSize: $("#shot-edit-size", layer).value.trim(),
            actionKey: $("#shot-edit-action-key", layer).value.trim(),
            camera: $("#shot-edit-camera", layer).value.trim(),
            action: $("#shot-edit-action", layer).value.trim(),
            performance: $("#shot-edit-performance", layer).value.trim(),
            subtext: $("#shot-edit-subtext", layer).value.trim(),
            entryState: $("#shot-edit-entry", layer).value.trim(),
            exitState: $("#shot-edit-exit", layer).value.trim(),
            sound: $("#shot-edit-sound", layer).value.trim(),
            transition: $("#shot-edit-transition", layer).value.trim(),
            readableText: readable,
            dialogue,
            videoPrompt: $("#shot-edit-video-prompt", layer).value.trim(),
          }],
        };
        try {
          const data = await api(`/api/episodes/${encodeURIComponent(episode.id)}`, {
            method: "PUT",
            body: payload,
          });
          state.film.episode = data.episode;
          state.film.dirty = false;
          closeModal();
          renderFilm();
          toast("镜头语言已保存。", "success", 5000);
        } catch (error) {
          toast(error.message, "error", 6000);
        }
      });
    },
  });
}

function openFilmDirectorEditor(beatIndex) {
  const episode = state.film.episode;
  const beat = (episode?.beats || []).find((item) => Number(item.index) === Number(beatIndex));
  if (!episode || !beat || !beat.director) {
    toast("这一拍还没有导演计划；先生成或重做一次再改。", "info", 4000);
    return;
  }
  const director = beat.director;
  const functions = ["establishing", "insert", "action", "reaction", "dialogue", "transition", "climax"];
  const coverageLines = (director.coverage || [])
    .map((item) => [item.function || "action", item.content || "", item.actionKey || ""].join(" | "))
    .join("\n");
  openModal({
    kicker: "DIRECTOR / MANUAL EDIT",
    title: `编辑 B.${pad(beat.index, 2)} 的导演计划`,
    lede: "只改这一拍的导演层，不调用模型。改完如果想让它落实到镜头，用「重拆」重建这一拍的镜头语言；已经生成的视频不受影响。",
    body: `<div class="beat-editor">
      <label><span>叙事功能 / PURPOSE</span><select id="director-edit-purpose">
        ${functions.map((item) => `<option value="${item}"${(director.purpose || "action") === item ? " selected" : ""}>${item}</option>`).join("")}
      </select></label>
      <label><span>观众读到 / TAKEAWAY</span><textarea id="director-edit-takeaway" rows="2">${escapeHtml(director.audienceTakeaway || "")}</textarea></label>
      <label><span>潜台词 / SUBTEXT</span><textarea id="director-edit-subtext" rows="2">${escapeHtml(director.subtext || "")}</textarea></label>
      <label><span>表演 / PERFORMANCE</span><textarea id="director-edit-performance" rows="2">${escapeHtml(director.performanceNotes || "")}</textarea></label>
      <div class="beat-editor-grid">
        <label><span>信息顺序 / REVEAL ORDER</span><textarea id="director-edit-reveal" rows="4" placeholder="一行一条：先看见什么，再看见什么">${escapeHtml((director.revealOrder || []).join("\n"))}</textarea></label>
        <label><span>禁止提前 / MUST NOT DO</span><textarea id="director-edit-ban" rows="4" placeholder="一行一条：这一拍里绝不能提前出现的东西">${escapeHtml((director.mustNotDo || []).join("\n"))}</textarea></label>
      </div>
      <label><span>COVERAGE</span><textarea id="director-edit-coverage" rows="${Math.max(5, (director.coverage || []).length + 2)}" placeholder="一行一镜：功能 | 内容 | actionKey">${escapeHtml(coverageLines)}</textarea></label>
      <p class="field-hint">功能可选 establishing / insert / action / reaction / dialogue / transition / climax。actionKey 留空就按序号补，全章唯一即可。</p>
    </div>`,
    wide: true,
    footer: `<span class="foot-note">只改本地导演计划，不调用模型</span><div class="modal-foot-actions"><button type="button" class="button button-ghost" data-modal-close="1">取消</button><button type="button" class="button button-accent" id="director-edit-save">保存导演计划</button></div>`,
    onMount: (layer) => {
      $("#director-edit-save", layer)?.addEventListener("click", async () => {
        const coverage = $("#director-edit-coverage", layer).value
          .split(/\n+/)
          .map((line) => line.trim())
          .filter(Boolean)
          .map((line, index) => {
            const [rawFunction, rawContent, rawKey] = line.split(/[|｜]/).map((part) => (part || "").trim());
            const content = rawContent || rawFunction;
            return {
              function: functions.includes(rawFunction) ? rawFunction : "action",
              content,
              actionKey: rawKey || `${beat.id || `beat${beat.index}`}_${index + 1}`,
            };
          })
          .filter((item) => item.content);
        if (!coverage.length) {
          toast("coverage 至少留一条：功能 | 内容。", "error", 4500);
          return;
        }
        const payload = {
          director: {
            purpose: $("#director-edit-purpose", layer).value,
            audienceTakeaway: $("#director-edit-takeaway", layer).value.trim(),
            subtext: $("#director-edit-subtext", layer).value.trim(),
            performanceNotes: $("#director-edit-performance", layer).value.trim(),
            revealOrder: $("#director-edit-reveal", layer).value
              .split(/\n+/)
              .map((line) => line.trim())
              .filter(Boolean),
            mustNotDo: $("#director-edit-ban", layer).value
              .split(/\n+/)
              .map((line) => line.trim())
              .filter(Boolean),
            coverage,
          },
        };
        try {
          const data = await api(`/api/episodes/${encodeURIComponent(episode.id)}/beats/${beat.index}`, {
            method: "PUT",
            body: payload,
          });
          state.film.episode = data.episode;
          closeModal();
          renderFilm();
          toast(`B.${pad(beat.index, 2)} 的导演计划已保存；点「重拆」后才会应用到镜头。`, "success", 6000);
        } catch (error) {
          toast(error.message, "error", 6000);
        }
      });
    },
  });
}

function openFilmBeatEditor(beatIndex) {
  const episode = state.film.episode;
  const beat = (episode?.beats || []).find((item) => Number(item.index) === Number(beatIndex));
  if (!episode || !beat) return;
  const range = beat.sentenceStart && beat.sentenceEnd ? `S${beat.sentenceStart}–S${beat.sentenceEnd}` : "手工段落";
  openModal({
    kicker: "BEAT / SOURCE EDITOR",
    title: `编辑 B.${pad(beat.index, 2)}「${beat.title || "节拍"}」`,
    lede: "原文段落只用于人工追溯（找出问题视频对应哪段原文），不会进入镜头语言或人物卡提示词；镜头看的是摘要、戏眼、台词和场景。已经生成的镜头和视频不会自动变化。",
    body: `<div class="beat-editor">
      <label><span>标题</span><input id="beat-edit-title" maxlength="40" value="${escapeAttr(beat.title || "")}"></label>
      <label><span>摘要 / 叙事任务</span><textarea id="beat-edit-summary" rows="3">${escapeHtml(beat.summary || "")}</textarea></label>
      <label><span>戏眼 / INTENT · 镜头语言的依据</span><textarea id="beat-edit-intent" rows="3" placeholder="谁在掩饰、争夺、害怕或让步；观众应感到什么。不要写镜头。">${escapeHtml(beat.intent || "")}</textarea></label>
      <label><span>台词 / DIALOGUE · 一行一句「角色：台词」；没有就留空</span><textarea id="beat-edit-dialogue" rows="3" placeholder="老师：别客气，跟我走。">${escapeHtml((beat.dialogue || []).map((line) => `${line.speaker || ""}${line.speaker ? "：" : ""}${line.line || ""}`).join("\n"))}</textarea></label>
      <label><span>原文段落 <b>${escapeHtml(range)}</b> · 只做追溯，不进镜头</span><textarea id="beat-edit-source" rows="8">${escapeHtml(beat.sourceText || "")}</textarea></label>
      <div class="beat-editor-grid">
        <label><span>场景卡 / LOCATION</span><input id="beat-edit-location" maxlength="80" value="${escapeAttr(beat.location || "")}" placeholder="与场景卡名称一致"></label>
        <label><span>道具卡 / PROPS <small>逗号分隔</small></span><input id="beat-edit-props" maxlength="200" value="${escapeAttr((beat.props || []).join("，"))}" placeholder="图鉴，钥匙"></label>
      </div>
      <div class="beat-editor-grid">
        <label><span>场景设定</span><input id="beat-edit-setting" maxlength="300" value="${escapeAttr(beat.setting || "")}" placeholder="地点、时间、光线、服装"></label>
        <label><span>预计镜头</span><input id="beat-edit-shots" type="number" min="1" max="8" value="${Number(beat.estimatedShots) || 1}"></label>
        <label><span>目标时长</span><input id="beat-edit-duration" type="number" min="5" max="60" step="5" value="${Number(beat.targetDuration) || 5}"></label>
      </div>
      <div class="beat-editor-grid">
        <label><span>制作模式</span><select id="beat-edit-mode">
          ${["standard","dialogue","oner","action","montage","atmosphere"].map((mode) => `<option value="${mode}"${(beat.productionMode || "standard") === mode ? " selected" : ""}>${mode}</option>`).join("")}
        </select></label>
        <label><span>约束标签 <small>逗号分隔</small></span><input id="beat-edit-tags" value="${escapeAttr((beat.modeTags || []).join("，"))}" placeholder="verbatim_dialogue，long_scene，continuity_chain"></label>
      </div>
      <p class="field-hint">改成 oner 或加 continuity_chain 后，需要点“重拆”重新生成该拍镜头，才会创建长镜头链。</p>
    </div>`,
    wide: true,
    footer: `<span class="foot-note">只修改本地节拍，不调用模型</span><div class="modal-foot-actions"><button type="button" class="button button-ghost" data-modal-close="1">取消</button><button type="button" class="button button-accent" id="beat-edit-save">保存节拍</button></div>`,
    onMount: (layer) => {
      $("#beat-edit-save", layer)?.addEventListener("click", async () => {
        const payload = {
          title: $("#beat-edit-title", layer).value.trim(),
          summary: $("#beat-edit-summary", layer).value.trim(),
          intent: $("#beat-edit-intent", layer).value.trim(),
          location: $("#beat-edit-location", layer).value.trim(),
          props: $("#beat-edit-props", layer).value
            .split(/[,，、]+/)
            .map((value) => value.trim())
            .filter(Boolean),
          dialogue: $("#beat-edit-dialogue", layer).value
            .split(/\n+/)
            .map((line) => line.trim())
            .filter(Boolean)
            .map((line) => {
              const match = line.match(/^([^：:]{1,40})[：:]\s*(.+)$/);
              return match
                ? { speaker: match[1].trim(), line: match[2].trim(), delivery: "" }
                : { speaker: "", line, delivery: "" };
            }),
          sourceText: $("#beat-edit-source", layer).value.trim(),
          setting: $("#beat-edit-setting", layer).value.trim(),
          estimatedShots: Number($("#beat-edit-shots", layer).value) || 1,
          targetDuration: Number($("#beat-edit-duration", layer).value) || 5,
          productionMode: $("#beat-edit-mode", layer).value,
          modeTags: $("#beat-edit-tags", layer).value
            .split(/[,，]+/)
            .map((value) => value.trim())
            .filter(Boolean),
        };
        try {
          const data = await api(`/api/episodes/${encodeURIComponent(episode.id)}/beats/${beat.index}`, {
            method: "PUT",
            body: payload,
          });
          state.film.episode = data.episode;
          closeModal();
          renderFilm();
          toast("节拍已保存；重拆后才应用到镜头。", "success", 5000);
        } catch (error) {
          toast(error.message, "error", 6000);
        }
      });
    },
  });
}

async function scanFilmSources() {
  const episode = state.film.episode;
  if (!episode || state.film.busy) return;
  if (!filmTextReady()) {
    const provider = state.settings?.textProvider === "ark" ? "火山方舟文本模型" : "DeepSeek API";
    openSettings({ hint: `补原文段落需要先配置 ${provider} 的 Key。` });
    return;
  }
  const missing = (episode.beats || []).filter((beat) => !beat.sourceText).length;
  if (!missing) {
    toast("所有节拍都已有原文段落。", "info");
    return;
  }
  const confirmed = await confirmDialog({
    kicker: "SOURCE SCAN / LLM",
    title: "把原文对回节拍",
    message: `将为 ${missing} 个缺少原文的节拍重新按句子编号对齐。只补原文段落和 setting，不改节拍标题、数量或镜头。只调用文本模型。继续？`,
    confirmLabel: "开始对齐",
  });
  if (!confirmed) return;
  state.film.busy = true;
  state.film.busyLabel = "正在逐句对齐原文段落…";
  renderFilm();
  try {
    const data = await api(`/api/episodes/${encodeURIComponent(episode.id)}/scan-sources`, {
      method: "POST",
      body: {},
    });
    state.film.episode = data.episode;
    await loadFilmEpisodes();
    renderFilm();
    toast("原文段落已回填；可在节拍卡直接查看，也可展开编辑。", "success", 5500);
  } catch (error) {
    toast(error.message, "error", 7000);
  } finally {
    state.film.busy = false;
    state.film.busyLabel = "";
    renderFilm();
  }
}

async function directFilmBeats() {
  const episode = state.film.episode;
  if (!episode || state.film.busy) return;
  if (!filmTextReady()) {
    const provider = state.settings?.textProvider === "ark" ? "火山方舟文本模型" : "DeepSeek API";
    openSettings({ hint: `导演计划需要先配置 ${provider} 的 Key。` });
    return;
  }
  const beats = (episode.beats || []).filter((beat) => !beat.director);
  if (!beats.length) {
    toast("所有节拍都已经有导演计划。", "info");
    return;
  }
  const confirmed = await confirmDialog({
    kicker: "DIRECTOR / COVERAGE",
    title: "先生成导演计划",
    message: `将依次为 ${beats.length} 个节拍生成导演 coverage：purpose、信息顺序、mustNotDo、镜头功能和音效/转场。只调用文本模型，不生成镜头或视频。继续？`,
    confirmLabel: "生成导演计划",
  });
  if (!confirmed) return;
  state.film.busy = true;
  state.film.busyLabel = "正在生成导演 coverage…";
  renderFilm();
  try {
    for (const beat of beats) {
      state.film.busyLabel = `正在导演 B.${pad(beat.index, 2)}「${beat.title || "节拍"}」…`;
      renderFilm();
      const data = await api(`/api/episodes/${encodeURIComponent(episode.id)}/beats/${beat.index}/direct`, {
        method: "POST",
        body: {},
      });
      state.film.episode = data.episode;
      renderFilm();
    }
    await loadFilmEpisodes();
    renderFilm();
    toast("导演计划完成。先检查第一镜和 mustNotDo，再按 coverage 拆镜头。", "success", 6000);
  } catch (error) {
    toast(error.message, "error", 7500);
  } finally {
    state.film.busy = false;
    state.film.busyLabel = "";
    renderFilm();
  }
}

async function redirectAllFilmBeats() {
  const episode = state.film.episode;
  if (!episode || state.film.busy) return;
  if (!filmTextReady()) {
    const provider = state.settings?.textProvider === "ark" ? "火山方舟文本模型" : "DeepSeek API";
    openSettings({ hint: `重做导演计划需要先配置 ${provider} 的 Key。` });
    return;
  }
  const beats = (episode.beats || []).slice().sort((a, b) => Number(a.index) - Number(b.index));
  if (!beats.length) {
    toast("还没有节拍，先拆节拍。", "info", 4000);
    return;
  }
  const withShots = beats.filter((beat) => (beat.sceneIds || []).length).length;
  const confirmed = await confirmDialog({
    kicker: "DIRECTOR / REDO ALL",
    title: `重做全部 ${beats.length} 拍的导演计划`,
    message: `已有的导演计划会被覆盖，逐拍串行重跑；只调用文本模型，不出图、不出视频。${
      withShots
        ? `其中有 ${withShots} 拍已经拆过镜头，这些镜头仍按旧 coverage 拆的，跑完要逐拍点「重拆」才会更新。`
        : ""
    }继续？`,
    confirmLabel: "全部重做",
  });
  if (!confirmed) return;
  state.film.busy = true;
  let done = 0;
  const failed = [];
  try {
    for (const beat of beats) {
      state.film.busyLabel = `导演 ${done + 1}/${beats.length} · B.${pad(beat.index, 2)}「${beat.title || "节拍"}」`;
      renderFilm();
      try {
        const data = await api(
          `/api/episodes/${encodeURIComponent(episode.id)}/beats/${beat.index}/direct`,
          { method: "POST", body: { force: true } },
        );
        if (data.episode) state.film.episode = data.episode;
      } catch (error) {
        failed.push(`B.${pad(beat.index, 2)}：${error.message}`);
      }
      done += 1;
      renderFilm();
    }
    await loadFilmEpisodes();
    if (failed.length) {
      toast(
        `导演计划完成 ${done - failed.length}/${beats.length}；失败：${failed.slice(0, 3).join("；")}`,
        "error",
        12000,
      );
    } else {
      toast(
        `全部 ${done} 拍导演计划已重做。先看第一镜和 mustNotDo，再按 coverage 重拆镜头。`,
        "success",
        8000,
      );
    }
  } finally {
    state.film.busy = false;
    state.film.busyLabel = "";
    renderFilm();
  }
}

/** 叙述分诊：把每一拍的原文句子分到 画面 / 台词 / 画面文字 / 旁白 / 可删。 */
async function triageFilmBeats() {
  const episode = state.film.episode;
  if (!episode || state.film.busy) return;
  if (!filmTextReady()) {
    const provider = state.settings?.textProvider === "ark" ? "火山方舟文本模型" : "DeepSeek API";
    openSettings({ hint: `叙述分诊需要先配置 ${provider} 的 Key。` });
    return;
  }
  const beats = (episode.beats || []).filter(
    (beat) => !(beat.narration && (beat.narration.lines || []).length)
  );
  if (!beats.length) {
    toast("所有节拍都做过叙述分诊。", "info");
    return;
  }
  const confirmed = await confirmDialog({
    kicker: "NARRATION / TRIAGE",
    title: "先分诊，再决定谁来说、谁来拍",
    message: `将逐拍判断 ${beats.length} 个节拍里的原文句子该用哪种载体：画面、角色台词、画面内文字、旁白（每拍最多一句）、还是直接删。结果会写进节拍，生成导演计划和拆镜头时自动当硬约束。只调用文本模型，不出图。继续？`,
    confirmLabel: "开始分诊",
  });
  if (!confirmed) return;
  state.film.busy = true;
  state.film.busyLabel = "正在分诊原文句子…";
  renderFilm();
  try {
    for (const beat of beats) {
      state.film.busyLabel = `正在分诊 B.${pad(beat.index, 2)}「${beat.title || "节拍"}」…`;
      renderFilm();
      const data = await api(`/api/episodes/${encodeURIComponent(episode.id)}/beats/${beat.index}/triage`, {
        method: "POST",
        body: {},
      });
      state.film.episode = data.episode;
      renderFilm();
    }
    await loadFilmEpisodes();
    renderFilm();
    const voiceover = (state.film.episode?.beats || []).reduce(
      (total, beat) => total + (Number(beat.narration?.counts?.voiceover) || 0),
      0
    );
    toast(
      voiceover
        ? `叙述分诊完成：全片标记了 ${voiceover} 句旁白。建议压到每拍最多一句、20 字以内。`
        : "叙述分诊完成：没有句子需要旁白，全部走画面/台词/画面文字。",
      voiceover > 2 ? "error" : "success",
      7000
    );
  } catch (error) {
    toast(error.message, "error", 7500);
  } finally {
    state.film.busy = false;
    state.film.busyLabel = "";
    renderFilm();
  }
}

/** 只重做一拍的叙述分诊。 */
async function retriageFilmBeat(beatIndex) {
  const episode = state.film.episode;
  if (!episode || state.film.busy) return;
  if (!filmTextReady()) {
    const provider = state.settings?.textProvider === "ark" ? "火山方舟文本模型" : "DeepSeek API";
    openSettings({ hint: `叙述分诊需要先配置 ${provider} 的 Key。` });
    return;
  }
  const beat = (episode.beats || []).find((item) => Number(item.index) === Number(beatIndex));
  if (!beat) return;
  const confirmed = await confirmDialog({
    kicker: "NARRATION / ONE BEAT",
    title: `重做 B.${pad(beat.index, 2)} 的叙述分诊`,
    message: "会用这一拍的原文重新判断每句话该用画面、角色台词、画面内文字、旁白还是删掉。已经拆出的镜头和导演计划不会变，但之后的生成会按新分诊走。继续？",
    confirmLabel: "重做这一拍",
  });
  if (!confirmed) return;
  state.film.busy = true;
  state.film.busyLabel = `正在分诊 B.${pad(beat.index, 2)}「${beat.title || "节拍"}」…`;
  renderFilm();
  try {
    const data = await api(`/api/episodes/${encodeURIComponent(episode.id)}/beats/${beat.index}/triage`, {
      method: "POST",
      body: { force: true },
    });
    state.film.episode = data.episode;
    await loadFilmEpisodes();
    renderFilm();
    toast(`B.${pad(beat.index, 2)} 的叙述分诊已重做。`, "success", 5000);
  } catch (error) {
    toast(error.message, "error", 7000);
  } finally {
    state.film.busy = false;
    state.film.busyLabel = "";
    renderFilm();
  }
}

/** 只重做一拍导演计划：只调用文本模型；已拆出的镜头保留，但仍是按旧 coverage 拆的。 */
async function redirectFilmBeat(beatIndex) {
  const episode = state.film.episode;
  if (!episode || state.film.busy) return;
  if (!filmTextReady()) {
    const provider = state.settings?.textProvider === "ark" ? "火山方舟文本模型" : "DeepSeek API";
    openSettings({ hint: `重做导演计划需要先配置 ${provider} 的 Key。` });
    return;
  }
  const beat = (episode.beats || []).find((item) => Number(item.index) === Number(beatIndex));
  if (!beat) return;
  const sceneCount = (beat.sceneIds || []).length;
  const confirmed = await confirmDialog({
    kicker: "DIRECTOR / ONE BEAT",
    title: `重做 B.${pad(beat.index, 2)} 的导演计划`,
    message: `会用当前节拍重新生成这一拍的导演 coverage：purpose、观众收获、信息顺序、mustNotDo 和镜头功能。只调用文本模型，不生成图片或视频。${sceneCount ? `这一拍已经拆出 ${sceneCount} 镜，它们仍按旧的 coverage 拆的；检查完新计划后建议用「重拆」更新镜头。` : ""}继续？`,
    confirmLabel: "重做这一拍",
  });
  if (!confirmed) return;
  state.film.busy = true;
  state.film.busyLabel = `正在重做 B.${pad(beat.index, 2)} 的导演计划…`;
  renderFilm();
  try {
    const data = await api(`/api/episodes/${encodeURIComponent(episode.id)}/beats/${beat.index}/direct`, {
      method: "POST",
      body: { force: true },
    });
    state.film.episode = data.episode;
    await loadFilmEpisodes();
    renderFilm();
    toast(`B.${pad(beat.index, 2)} 的导演计划已重做。`, "success", 5000);
  } catch (error) {
    toast(error.message, "error", 7000);
  } finally {
    state.film.busy = false;
    state.film.busyLabel = "";
    renderFilm();
  }
}

/** 视频卡上手动查一次生成状态，不刷新整页。 */
async function pollFilmScenesNow() {
  const episode = state.film.episode;
  if (!episode || state.film.busy || state.film.polling) return;
  if (!filmPendingScenes(episode).length) {
    toast("当前没有在生成中的镜头。", "info", 3000);
    return;
  }
  stopFilmPolling();
  await pollFilmSceneTasks();
}

/** 视频行的预览：点开才挂 <video>，避免几十条一起加载。 */
function toggleFilmVideoPreview(button) {
  if (!button) return;
  const url = button.dataset.filmVideoUrl;
  if (!url) return;
  const existing = button.querySelector("video");
  if (existing) {
    existing.pause();
    existing.remove();
    button.classList.remove("is-playing");
    return;
  }
  button.classList.add("is-playing");
  const video = document.createElement("video");
  video.controls = true;
  video.autoplay = true;
  video.playsInline = true;
  video.preload = "metadata";
  video.src = url;
  button.appendChild(video);
}

async function rebreakFilmBeat(beatIndex) {
  const episode = state.film.episode;
  if (!episode || state.film.busy) return;
  if (!filmTextReady()) {
    const provider = state.settings?.textProvider === "ark" ? "火山方舟文本模型" : "DeepSeek API";
    openSettings({ hint: `重拆镜头需要先配置 ${provider} 的 Key。` });
    return;
  }
  const beat = (episode.beats || []).find((item) => Number(item.index) === Number(beatIndex));
  if (!beat) return;
  const confirmed = await confirmDialog({
    kicker: "REBUILD / ONE BEAT",
    title: `重拆 B.${pad(beat.index, 2)}`,
    message: `将按当前导演 coverage 重写这一拍的镜头语言；原有镜头卡及其成片会进入废片回收站，文件保留。只调用文本模型，不生成视频。继续？`,
    confirmLabel: "重拆这一拍",
  });
  if (!confirmed) return;
  state.film.busy = true;
  state.film.busyLabel = `正在按导演计划重拆 B.${pad(beat.index, 2)}…`;
  renderFilm();
  try {
    const data = await api(`/api/episodes/${encodeURIComponent(episode.id)}/beats/${beat.index}/breakdown`, {
      method: "POST",
      body: { force: true },
    });
    state.film.episode = data.episode;
    state.film.page = 0;
    noteFilmStage("shots");
    await loadFilmEpisodes();
    renderFilm();
    toast("这一拍已按当前导演计划重拆；旧镜头和成片在废片回收站。", "success", 6000);
  } catch (error) {
    toast(error.message, "error", 7000);
  } finally {
    state.film.busy = false;
    state.film.busyLabel = "";
    renderFilm();
  }
}

async function rebreakAllFilmBeats() {
  const episode = state.film.episode;
  if (!episode || state.film.busy) return;
  if (!filmTextReady()) {
    const provider = state.settings?.textProvider === "ark" ? "火山方舟文本模型" : "DeepSeek API";
    openSettings({ hint: `重拆镜头需要先配置 ${provider} 的 Key。` });
    return;
  }
  const beats = (episode.beats || []).filter(
    (beat) => (beat.sceneIds || []).length || beat.status === "expanded",
  );
  if (!beats.length) {
    toast("还没有拆过镜头的节拍。", "info", 4000);
    return;
  }
  if (beats.some((beat) => !beat.director)) {
    toast("还有节拍没有导演计划，先生成导演计划再重拆。", "error", 6000);
    return;
  }
  const shots = beats.reduce((total, beat) => total + (beat.sceneIds || []).length, 0);
  const ok = await confirmDialog({
    kicker: "REBUILD / ALL",
    title: `重拆全部 ${beats.length} 拍`,
    message: `按每拍当前的导演计划重写镜头语言：约 ${shots} 个旧镜头会进废片回收站（文件保留），再按新 coverage 拆出镜头。只调文本模型，不生成视频；逐拍串行，可能要几分钟。继续？`,
    confirmLabel: "全部重拆",
  });
  if (!ok) return;
  state.film.busy = true;
  let done = 0;
  const failed = [];
  try {
    for (const beat of beats) {
      state.film.busyLabel = `重拆 ${done + 1}/${beats.length} · B.${pad(beat.index, 2)}「${beat.title || "节拍"}」`;
      renderFilm();
      try {
        const data = await api(
          `/api/episodes/${encodeURIComponent(episode.id)}/beats/${beat.index}/breakdown`,
          { method: "POST", body: { force: true } },
        );
        if (data.episode) state.film.episode = data.episode;
      } catch (error) {
        failed.push(`B.${pad(beat.index, 2)}：${error.message}`);
      }
      done += 1;
      renderFilm();
    }
    state.film.page = 0;
    noteFilmStage("shots");
    await loadFilmEpisodes();
    if (failed.length) {
      toast(
        `重拆完成 ${done - failed.length}/${beats.length}；失败：${failed.slice(0, 3).join("；")}`,
        "error",
        12000,
      );
    } else {
      toast(`全部 ${done} 拍已按当前导演计划重拆，旧镜头在废片回收站。`, "success", 8000);
    }
  } finally {
    state.film.busy = false;
    state.film.busyLabel = "";
    renderFilm();
  }
}

async function breakdownFilmBeats() {
  const episode = state.film.episode;
  if (!episode || state.film.busy) return;
  if (!filmTextReady()) {
    const provider = state.settings?.textProvider === "ark" ? "火山方舟文本模型" : "DeepSeek API";
    openSettings({ hint: `拆镜头需要先配置 ${provider} 的 Key。` });
    return;
  }
  const beats = (episode.beats || []).filter((beat) => !(beat.sceneIds || []).length && beat.status !== "expanded");
  if (beats.some((beat) => !beat.director)) {
    toast("还有节拍没有导演计划。先生成导演计划，再按 coverage 拆镜头。", "error", 6000);
    return;
  }
  if (!beats.length) {
    toast("所有节拍都已经拆成镜头。", "info");
    return;
  }
  const estimated = beats.reduce((total, beat) => total + (Number(beat.estimatedShots) || 1), 0);
  const confirmed = await confirmDialog({
    kicker: "BEATS → SHOTS",
    title: "逐节拍拆镜头",
    message: `将对 ${beats.length} 个节拍依次调用文本模型，预计拆出约 ${estimated} 个镜头。这一步只生成镜头语言，不生成视频、不产生 Seedance 费用。继续？`,
    confirmLabel: "开始拆镜头",
  });
  if (!confirmed) return;
  state.film.busy = true;
  state.film.busyLabel = "正在逐节拍拆镜头…";
  renderFilm();
  try {
    for (const beat of beats) {
      state.film.busyLabel = `正在拆 B.${pad(beat.index, 2)}「${beat.title || "节拍"}」…`;
      renderFilm();
      const data = await api(`/api/episodes/${encodeURIComponent(episode.id)}/beats/${beat.index}/breakdown`, {
        method: "POST",
        body: {},
      });
      state.film.episode = data.episode;
      renderFilm();
    }
    state.film.page = 0;
    noteFilmStage("shots");
    await loadFilmEpisodes();
    renderFilm();
    toast(`镜头拆分完成：现在共 ${state.film.episode.scenes?.length || 0} 个镜头，按每页 6 个逐页生成。`, "success", 6000);
  } catch (error) {
    toast(error.message, "error", 7500);
  } finally {
    state.film.busy = false;
    state.film.busyLabel = "";
    renderFilm();
  }
}

async function setFilmScenesSelected(selected) {
  const episode = state.film.episode;
  if (!episode) return;
  if (state.film.busy || state.film.polling) {
    toast("当前正在生成/轮询，先等这一轮结束再改选择。", "info", 4500);
    return;
  }
  const scenes = (episode.scenes || []).filter((scene) => !scene.trashed);
  if (!scenes.length) return;
  syncFilmStoryboardFromDom();
  for (const scene of scenes) scene.selected = Boolean(selected);
  state.film.episode = episode;
  renderFilm();
  markFilmDirty();
  const saved = await saveFilmStoryboard(true);
  if (saved) {
    toast(
      selected ? `已全选 ${scenes.length} 个镜头。` : "已取消全部镜头选择。",
      "success",
      3500,
    );
  }
}

async function generateFilmScenes(scope = "all") {
  const episode = state.film.episode;
  if (!episode || state.film.busy) return;
  const saved = await saveFilmStoryboard(true);
  if (!saved) return;
  const allScenes = (state.film.episode?.scenes || []).filter((scene) => !scene.trashed);
  const pageStart = state.film.page * state.film.pageSize;
  const pageScenes = allScenes.slice(pageStart, pageStart + state.film.pageSize);
  const pool = scope === "page" ? pageScenes : allScenes;
  const selectedScenes = pool.filter((scene) => scene.selected && !["succeeded", "queued", "running"].includes(scene.status));
  if (!selectedScenes.length) {
    toast(scope === "page" ? "当前页没有待生成的分镜。先勾选本页镜头或翻到下一页。" : "没有待生成的镜头：勾选一些未完成的镜头再来。", "info");
    return;
  }
  const cast = state.film.episode.cast || [];
  const missing = selectedScenes.flatMap((scene) => (scene.characters || []).filter((name) => {
    const member = cast.find((item) => item.name === name);
    return !member || !member.referenceImageId || member.styleStale;
  })).filter((name, index, list) => list.indexOf(name) === index);
  if (missing.length) {
    const styleKey = state.film.episode.settings?.styleKey || "";
    toast(`先按「${styleLabel(styleKey)}」准备这些角色的参考图：${missing.join("、")}`, "error", 7000);
    return;
  }
  let costHint = "";
  let warningHint = "";
  try {
    const report = await api(`/api/episodes/${encodeURIComponent(episode.id)}/scenes/validate`, {
      method: "POST",
      body: { sceneIds: selectedScenes.map((scene) => scene.id) },
    });
    if (!report.ok) {
      const errors = (report.issues || [])
        .filter((item) => item.level === "error")
        .map((item) => item.message)
        .filter((message, index, list) => list.indexOf(message) === index);
      toast(`生成前检查未通过：${errors.slice(0, 3).join("；")}`, "error", 9000);
      return;
    }
    const warnings = (report.issues || [])
      .filter((item) => item.level === "warning")
      .map((item) => item.message)
      .filter((message, index, list) => list.indexOf(message) === index);
    if (warnings.length) warningHint = ` 体检提示：${warnings.slice(0, 3).join("；")}`;
    const totalSeconds = Number(report.totalDuration || 0);
    const cost = Number(report.estimatedCostYuan || 0);
    if (totalSeconds > 0 && cost > 0) {
      costHint = ` 合计约 ${totalSeconds} 秒，按 720p 标准价估算约 ¥${cost.toFixed(2)}（实际以账单为准）。`;
    }
  } catch (error) {
    // 校验接口不可用时，服务端在生成前还会再拦一次。
  }
  const confirmed = await confirmDialog({
    kicker: "SEEDANCE / COST GATE",
    title: "生成分镜视频",
    message: `将用 ${escapeHtml(state.settings.videoModel)} 生成 ${selectedScenes.length} 条 ${selectedScenes[0]?.duration || 5} 秒、${episode.ratio || "16:9"} 的角色参考视频。${costHint}${warningHint}每一条都会产生 Seedance 调用费用；生成后先下载到本地，不会自动合成。继续？`,
    confirmLabel: `生成 ${selectedScenes.length} 条`,
  });
  if (!confirmed) return;
  state.film.busy = true;
  state.film.busyLabel = `正在创建 ${selectedScenes.length} 条 Seedance 任务…`;
  renderFilm();
  try {
    const data = await api(`/api/episodes/${encodeURIComponent(episode.id)}/scenes/generate`, {
      method: "POST",
      body: { sceneIds: selectedScenes.map((scene) => scene.id) },
    });
    state.film.episode = data.episode;
    state.film.dirty = false;
    toast("分镜任务已创建，正在轮询生成状态。", "success", 5000);
  } catch (error) {
    toast(error.message, "error", 7000);
  } finally {
    state.film.busy = false;
    state.film.busyLabel = "";
    renderFilm();
    if (filmPendingScenes().length) scheduleFilmPoll(1800);
  }
}

function stopFilmPolling() {
  if (state.film.pollTimer) {
    window.clearTimeout(state.film.pollTimer);
    state.film.pollTimer = null;
  }
}

function scheduleFilmPoll(delay = 6000) {
  if (state.view !== "film" || !state.film.episode || !filmPendingScenes().length) return;
  if (state.film.pollTimer) return;
  state.film.pollTimer = window.setTimeout(pollFilmSceneTasks, delay);
}

async function pollFilmSceneTasks() {
  state.film.pollTimer = null;
  if (!state.film.episode || !filmPendingScenes().length) return;
  if (state.view !== "film") return;
  state.film.polling = true;
  renderFilm();
  try {
    const data = await api(`/api/episodes/${encodeURIComponent(state.film.episode.id)}/scenes/poll`, { method: "POST", body: {} });
    state.film.episode = data.episode;
    const stillPending = filmPendingScenes().length;
    if (!stillPending) {
      await loadFilmEpisodes();
      toast("分镜任务处理完毕。检查每一场，再合成漫剧。", "success", 5500);
    }
    renderFilm();
    if (stillPending) scheduleFilmPoll(6000);
  } catch (error) {
    toast(error.message, "error", 6000);
    renderFilm();
    if (filmPendingScenes().length) scheduleFilmPoll(9000);
  } finally {
    state.film.polling = false;
    renderFilm();
  }
}

async function scriptifyFilmScenes() {
  const episode = state.film.episode;
  if (!episode || state.film.busy) return;
  if (!filmTextReady()) {
    const provider = state.settings?.textProvider === "ark" ? "火山方舟文本模型" : "DeepSeek API";
    openSettings({ hint: `剧本化需要先配置 ${provider} 的 Key。` });
    return;
  }
  const scenes = (episode.scenes || []).filter((scene) => scene.selected);
  if (!scenes.length) {
    toast("至少勾选一场分镜。", "error");
    return;
  }
  const confirmed = await confirmDialog({
    kicker: "SCREENPLAY / LLM",
    title: "用语言模型做剧本化",
    message: `将把 ${scenes.length} 场分镜改写成"剧本 + 视频提示词"两层，按节拍分批调用（几个镜头一批，通常十几秒一批，失败只影响那一批）。这一步只调用文本模型，不会生成或替换已有视频；原分镜提示词会保留。继续？`,
    confirmLabel: "开始剧本化",
  });
  if (!confirmed) return;
  const saved = await saveFilmStoryboard(true);
  if (!saved) return;
  state.film.busy = true;
  state.film.busyLabel = "文本模型正在把分镜改写成剧本与视频提示词…";
  renderFilm();
  try {
    const data = await api(`/api/episodes/${encodeURIComponent(episode.id)}/scriptify`, {
      method: "POST",
      body: { sceneIds: scenes.map((scene) => scene.id) },
    });
    state.film.episode = data.episode;
    state.film.dirty = false;
    await loadFilmEpisodes();
    renderFilm();
    const wanted = new Set(scenes.map((scene) => scene.id));
    const scripted = (data.episode.scenes || []).filter((scene) => wanted.has(scene.id) && scene.script).length;
    const report = data.episode.scriptifyReport || null;
    if (scripted < wanted.size) {
      toast(`剧本化部分完成：${scripted}/${wanted.size} 场。按节拍分批调用，失败的那批再点一次就会补上。`, "error", 9000);
    } else if (report && report.narrationHits) {
      toast(`剧本化完成：${scripted} 场；检测到 ${report.narrationHits} 处旁白段，建议改成画面或画面文字。`, "error", 9000);
    } else if (report && report.narrationLines) {
      toast(`剧本化完成：${scripted} 场，其中 ${report.narrationLines} 场带旁白（会进字幕/后期配音），建议再压一压。`, "info", 8000);
    } else if (report && report.noDialogue) {
      toast(`剧本化完成：${scripted} 场，其中 ${report.noDialogue} 场没有台词（${Math.round((report.noDialogueRatio || 0) * 100)}%）；确认是靠画面讲故事再进下一步。`, "info", 8000);
    } else {
      toast(`剧本化完成：${scripted} 场都已生成剧本与视频提示词。`, "success", 5500);
    }
  } catch (error) {
    toast(error.message, "error", 7500);
  } finally {
    state.film.busy = false;
    state.film.busyLabel = "";
    renderFilm();
  }
}

async function retryFilmScene(sceneId, force = false) {
  const episode = state.film.episode;
  if (!episode || state.film.busy) return;
  const saved = await saveFilmStoryboard(true);
  if (!saved) return;
  const scene = (state.film.episode?.scenes || []).find((item) => item.id === sceneId);
  if (!scene) return;
  const confirmed = await confirmDialog({
    kicker: "SEEDANCE / RETRY ONE SHOT",
    title: force ? "重生成本场" : "重试这一场",
    message: `${force ? "会替换这一场已有的视频，并" : "将为这一场"}新建 1 条 ${scene.duration || 5} 秒 Seedance 任务（有费用）。如果开关了声音，新任务会请求环境声音；已有视频不会被保留。${force ? "" : "如果是版权/内容审核拦截，请先改写提示词；同样的提示词重复提交通常还会被拦。"}继续？`,
    confirmLabel: force ? "重新生成" : "生成这一场",
  });
  if (!confirmed) return;
  state.film.busy = true;
  state.film.busyLabel = `正在为「${scene.title || "分镜"}」创建新任务…`;
  renderFilm();
  try {
    const data = await api(`/api/episodes/${encodeURIComponent(episode.id)}/scenes/generate`, {
      method: "POST",
      body: { sceneIds: [scene.id], force },
    });
    state.film.episode = data.episode;
    state.film.dirty = false;
    toast("这一场的重试任务已创建。", "success", 4500);
  } catch (error) {
    toast(error.message, "error", 7000);
  } finally {
    state.film.busy = false;
    state.film.busyLabel = "";
    renderFilm();
    if (filmPendingScenes().length) scheduleFilmPoll(1800);
  }
}

async function composeFilm() {
  if (!state.film.episode || state.film.busy) return;
  const saved = await saveFilmStoryboard(true);
  if (!saved) return;
  const episode = state.film.episode;
  const selectedScenes = (episode.scenes || []).filter((scene) => scene.selected && !scene.trashed);
  const readyScenes = selectedScenes.filter((scene) => scene.status === "succeeded" && scene.videoFile);
  const pendingScenes = selectedScenes.filter((scene) => scene.status !== "succeeded" || !scene.videoFile);
  if (!readyScenes.length) {
    toast("当前选中镜头里还没有生成完成的片子可合成。", "error");
    return;
  }
  const onlyReady = pendingScenes.length > 0;
  const withSubtitles = Boolean($("#film-subtitles-toggle")?.checked);
  const dialogueCount = selectedScenes.reduce((sum, scene) => sum + ((scene.dialogue || []).length), 0);
  const subtitleNote = !withSubtitles
    ? "不烧录字幕。"
    : dialogueCount
      ? `会按分镜台词烧录 ${dialogueCount} 句字幕。`
      : "当前分镜没有台词，不会生成字幕。";
  const confirmed = await confirmDialog({
    kicker: "FINAL CUT / LOCAL",
    title: onlyReady ? "先合成已完成部分" : "合成漫剧",
    message: onlyReady
      ? `还有 ${pendingScenes.length} 条选中镜头未生成完成。现在将只把已完成的 ${readyScenes.length} 条按 ${episode.ratio || "16:9"} 拼成一支成片；未完成镜头保持原样，之后仍可继续生成并重新合成。不调用云端模型，不产生 API 费用。${subtitleNote}继续？`
      : `将用本机 ffmpeg 把 ${readyScenes.length} 条分镜按 ${episode.ratio || "16:9"} 画幅统一规格并拼接成一支成片。这一步不调用云端模型，也不产生 API 费用。${subtitleNote}继续？`,
    confirmLabel: onlyReady ? `只合成 ${readyScenes.length} 镜` : "开始合成",
  });
  if (!confirmed) return;
  state.film.busy = true;
  state.film.busyLabel = withSubtitles ? "ffmpeg 正在拼接并烧录字幕…" : "ffmpeg 正在统一画幅并拼接分镜…";
  renderFilm();
  try {
    const data = await api(`/api/episodes/${encodeURIComponent(episode.id)}/compose`, {
      method: "POST",
      body: { onlyReady, subtitles: withSubtitles },
    });
    state.film.episode = data.episode;
    state.film.stage = "final";
    await loadFilmEpisodes();
    renderFilm();
    const subtitleIssue = data.episode.subtitleError
      ? ` 字幕未烧录：${data.episode.subtitleError}`
      : data.episode.subtitled ? " 已带字幕。" : "";
    toast(
      onlyReady
        ? `已合成已完成部分（${readyScenes.length} 镜）；其余镜头未改动。${subtitleIssue}`
        : `漫剧成片已合成。${subtitleIssue}`,
      data.episode.subtitleError ? "info" : "success",
      6500
    );
    setTimeout(() => {
      setFlowCardOpen("final", true);
      document.querySelector('[data-flow-card="final"]')?.scrollIntoView({ behavior: "smooth", block: "start" });
    }, 250);
  } catch (error) {
    toast(error.message, "error", 8000);
  } finally {
    state.film.busy = false;
    state.film.busyLabel = "";
    renderFilm();
  }
}

async function openFilmCharacter(characterId) {
  if (!characterId) return;
  await setView("cast");
  await selectCharacter(characterId);
}

/* --------------------------------------------------------------------------
   14b. 漫剧流水线里直接换参考图（浮层，背景仍是流水线）
   -------------------------------------------------------------------------- */

let filmLookLayer = null;

function closeFilmCastLook() {
  if (filmLookLayer) {
    filmLookLayer.remove();
    filmLookLayer = null;
  }
}

async function openFilmCastLook(index) {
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

/* --------------------------------------------------------------------------
   15b. settings
   -------------------------------------------------------------------------- */

async function openStyleBibleModal() {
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

async function openRegistryModal() {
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

function voiceLocalVerdictLabel(verdict) {
  if (verdict === "ok") return "硬件够";
  if (verdict === "tight") return "勉强";
  return "不适合";
}

function voiceLocalRunLabel(item) {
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

function voiceLocalSummary(data) {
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

async function loadVoiceLocalEngines(layer) {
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

async function startLocalProbe(layer, name) {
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

async function startLocalEngineInstall(layer, name) {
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

function voiceEngineOptionLabel(item) {
  if (!item.available) return "（未安装）";
  const last = item.lastRun || {};
  if (last.ok === false) return "（上次跑不动）";
  if (last.ok === true) return "（可用）";
  if (item.name === "doubao-api" || item.name === "fake") return "（可用）";
  return "（未试跑）";
}

function voiceLibraryRowHtml(entry, index) {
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

function collectVoiceLibraryRows(layer) {
  return $$("[data-voice-lib-index]", layer).map((row) => ({
    id: $('[data-voice-lib="id"]', row)?.value.trim() || "",
    gender: $('[data-voice-lib="gender"]', row)?.value || "",
    ageBand: $('[data-voice-lib="ageBand"]', row)?.value || "",
    label: $('[data-voice-lib="label"]', row)?.value.trim() || "",
  })).filter((entry) => entry.id);
}

function openSettings(options = {}) {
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
      <label class="form-field"><span class="field-label">DEEPSEEK MODEL</span><input id="setting-deepseek-model" value="${escapeAttr(settings.deepseekModel || "")}" spellcheck="false" list="deepseek-model-list"><datalist id="deepseek-model-list">${(settings.models?.deepseek || []).map((model) => `<option value="${escapeAttr(model)}">`).join("")}</datalist></label>
      <label class="form-field full"><span class="field-label">DEEPSEEK BASE URL</span><input id="setting-deepseek-base-url" value="${escapeAttr(settings.deepseekBaseUrl || "")}" spellcheck="false"><span class="field-hint">默认 https://api.deepseek.com，服务端会请求 /chat/completions。</span></label>
      <label class="form-field"><span class="field-label">ARK TEXT MODEL / 可选</span><input id="setting-text-model" value="${escapeAttr(settings.textModel || "")}" spellcheck="false" list="text-model-list"><datalist id="text-model-list">${(settings.models?.arkText || []).map((model) => `<option value="${escapeAttr(model)}">`).join("")}</datalist><span class="field-hint">方舟文本模型需要先在控制台开通；DeepSeek 通道不受影响。</span></label>
      <label class="form-field"><span class="field-label">DEFAULT CANVAS</span><select id="setting-default-size"><option value="2048x2048"${settings.defaultImageSize === "2048x2048" ? " selected" : ""}>1:1 · 2048</option><option value="1728x2304"${settings.defaultImageSize === "1728x2304" ? " selected" : ""}>3:4 · 1728×2304</option><option value="2304x1728"${settings.defaultImageSize === "2304x1728" ? " selected" : ""}>4:3 · 2304×1728</option><option value="2560x1440"${settings.defaultImageSize === "2560x1440" ? " selected" : ""}>16:9 · 2560×1440</option><option value="1440x2560"${settings.defaultImageSize === "1440x2560" ? " selected" : ""}>9:16 · 1440×2560</option></select></label>
      <label class="form-field"><span class="field-label">REQUEST TIMEOUT / 秒</span><input id="setting-timeout" type="number" min="30" max="900" value="${Number(settings.requestTimeout || 300)}"></label>
      <label class="form-field"><span class="field-label">网络代理 / NETWORK PROXY</span><input id="setting-network-proxy" value="${escapeAttr(settings.networkProxy || "")}" spellcheck="false" placeholder="留空 = 直连" autocomplete="off"><span class="field-hint">留空时直连，不继承 Windows 系统代理。方舟和 DeepSeek 都是国内接口，开着 Clash 之类的代理但代理没运行时，请求会被本机拒绝（表现为「无法连接火山方舟接口」）。确实要经代理时填 <code>http://127.0.0.1:7890</code>。</span></label>
      <label class="form-field full"><span class="field-label">原文仓库 / CHAPTER SOURCE FOLDER</span><input id="setting-source-dir" value="${escapeAttr(settings.chapterSourceDir || "")}" spellcheck="false" placeholder="留空 = ${escapeAttr(settings.defaultChapterSourceDir || "vault/chapters")}"><span class="field-hint">点击「拖入章节文件解析」时先打开这个文件夹；路径保存在数据目录（vault）里，不随软件安装位置变化。也可以填绝对路径，如 <code>G:\\小说\\原文</code>。</span></label>
      <div class="form-separator"></div>
      <div class="form-field full">
        <span class="field-label">声音模型 / VOICE</span>
        <span class="field-hint">默认走 <b>doubao-api</b>（方舟 Seed-Audio，和出图共用 Key，不用在本机加载模型）。本地三套（IndexTTS / CosyVoice3 / GPT-SoVITS）各自一个 venv，能不能在这台机器跑，下面「本地音频模型」会记结论；装好不等于跑得动，点「试跑」实测一次。fake 只是正弦波占位，用来验证流程，不是配音。</span>
      </div>
      <label class="form-field"><span class="field-label">默认引擎 / ENGINE</span><select id="setting-voice-engine">${voiceEngineOptions}</select></label>
      <label class="form-field"><span class="field-label">句内语速 / SEGMENT MODE</span><select id="setting-voice-segment-mode">
        <option value="prompt"${(settings.voiceSegmentMode || "prompt") !== "split" ? " selected" : ""}>提示词（1 次请求，模型不一定听）</option>
        <option value="split"${settings.voiceSegmentMode === "split" ? " selected" : ""}>分段合成（每段 1 次请求，时长可控）</option>
      </select><span class="field-hint">2026-12-11 实测：seed-audio 对「分句放慢」的提示词基本不服从（第一段占比 14.5%→14.6%），而 speech_rate 的时长响应也不单调（0.75/1.0/1.25× = 3.24/3.00/3.40s）。要精确控制句内轻重缓急，用「分段合成」：每段单独合成后按倍率 atempo 再拼接。代价是请求数 × 段数、单句可能要 1–2 分钟，而且段间连读会弱一点——建议只对关键句用，别整集开。</span></label>
      <label class="form-field full checkbox-field"><input type="checkbox" id="setting-auto-voice-casting" ${settings.autoVoiceCasting !== false ? "checked" : ""}> <span>缺性别 / 缺声线的角色，自动让文本模型推断（生成计划、定稿前各跑一次；已推断过的角色直接跳过）</span></label>
      <label class="form-field full"><span class="field-label">VOICE ROOT / 语音根目录</span><input id="setting-voice-root" value="${escapeAttr(settings.voiceRoot || "")}" spellcheck="false" placeholder="例如 G:\\harness\\大肥鱼数字形象\\voice" autocomplete="off"></label>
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
            textModel: $("#setting-text-model", layer).value.trim(),
            deepseekBaseUrl: $("#setting-deepseek-base-url", layer).value.trim(),
            deepseekModel: $("#setting-deepseek-model", layer).value.trim(),
            defaultImageSize: $("#setting-default-size", layer).value,
            requestTimeout: Number($("#setting-timeout", layer).value) || 300,
            networkProxy: $("#setting-network-proxy", layer).value.trim(),
            chapterSourceDir: $("#setting-source-dir", layer).value.trim(),
            voiceEngine: $("#setting-voice-engine", layer).value,
            voiceSegmentMode: $("#setting-voice-segment-mode", layer)?.value || "prompt",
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

/* --------------------------------------------------------------------------
   16. taxonomy
   -------------------------------------------------------------------------- */

async function refreshTaxonomy(force = false) {
  try {
    const data = await api("/api/taxonomy");
    state.taxonomy = data.dimensions || [];
  } catch (error) {
    if (force) toast(error.message, "error");
  }
}

function renderTaxonomy() {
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

async function addTaxonomyValue(dimension, value) {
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

function openAddDimensionModal() {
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

async function rebuildIndex() {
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

/* --------------------------------------------------------------------------
   16b. compressed character packs (人物素材)
   -------------------------------------------------------------------------- */

const packState = {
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

function activePackMeta() {
  return packState.list.find((pack) => pack.id === packState.current) || null;
}

function formatPackSize(bytes) {
  if (!bytes) return "—";
  return bytes >= 1e9 ? `${(bytes / 1e9).toFixed(2)} GB` : `${(bytes / 1e6).toFixed(0)} MB`;
}

function packEmptyMarkup(title, copy) {
  return `<div class="char-empty" style="grid-column:1/-1"><span class="empty-glyph">◫</span><h3>${escapeHtml(title)}</h3><p>${escapeHtml(copy)}</p></div>`;
}

async function loadPacks({ force = false } = {}) {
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

function renderPackChips() {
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

async function loadPackItems({ reset = false } = {}) {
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

function packCard(item, index) {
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

function renderPackGrid({ append = false } = {}) {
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

async function fetchPackPrompt(item) {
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

async function openPackItem(itemId) {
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

function bindPackEvents() {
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

/* --------------------------------------------------------------------------
   17. event binding
   -------------------------------------------------------------------------- */

const debouncedPromptSearch = debounce(() => loadPrompts(), 230);
const debouncedImageSearch = debounce(() => loadImages(), 230);
const debouncedCastSearch = debounce(() => loadCharacters(), 250);

function bindEvents() {
  $$(".view-tab").forEach((tab) => tab.addEventListener("click", () => setView(tab.dataset.view)));
  $$(".library-tab").forEach((tab) => tab.addEventListener("click", () => setView(tab.dataset.libraryTab)));
  $$("[data-go-view]").forEach((button) => button.addEventListener("click", () => setView(button.dataset.goView)));

  $("#settings-btn").addEventListener("click", () => openSettings());
  $("#registry-btn")?.addEventListener("click", openRegistryModal);
  $("#style-bible-btn")?.addEventListener("click", openStyleBibleModal);
  $("#settings-from-taxonomy")?.addEventListener("click", () => openSettings());
  $("#open-settings-inline")?.addEventListener("click", () => openSettings());
  $("#new-prompt-btn").addEventListener("click", createPrompt);
  $("#empty-new-btn").addEventListener("click", createPrompt);

  // prompt search
  $("#desk-search").addEventListener("input", (event) => {
    state.prompts.q = event.target.value;
    updateQuickFilters("prompts");
    $("#desk-search-clear").hidden = !event.target.value;
    debouncedPromptSearch();
  });
  const librarySearchInput = $("#library-search");
  if (librarySearchInput) {
    let librarySearchTimer = null;
    librarySearchInput.addEventListener("input", () => {
      const q = librarySearchInput.value.trim();
      if (librarySearchTimer) window.clearTimeout(librarySearchTimer);
      if (!q) {
        clearLibrarySearch();
        return;
      }
      librarySearchTimer = window.setTimeout(() => searchLibraryAssets(q), 260);
    });
    librarySearchInput.addEventListener("keydown", (event) => {
      if (event.key === "Escape") {
        librarySearchInput.value = "";
        clearLibrarySearch();
      }
    });
  }
  $("#library-results")?.addEventListener("click", (event) => {
    const item = event.target.closest("[data-library-target]");
    if (!item) return;
    const target = item.dataset.libraryTarget;
    const id = item.dataset.libraryId;
    if (target === "cast") setView("cast").then(() => selectCharacter(id));
    else if (target === "assets") setView("assets").then(() => openAsset(id));
    else if (target === "source") setView("source").then(() => openSourceSeason(id));
    else if (target === "archive") setView("archive").then(() => selectImage(id));
    else if (target === "videos") setView("videos");
    else if (target === "desk") setView("desk").then(() => selectPrompt(id));
  });
  $("#desk-search-clear").addEventListener("click", () => {
    state.prompts.q = "";
    $("#desk-search").value = "";
    $("#desk-search-clear").hidden = true;
    loadPrompts();
  });
  $("#desk-sort").addEventListener("change", (event) => {
    state.prompts.sort = event.target.value;
    loadPrompts();
  });
  $("#desk-results").addEventListener("click", (event) => {
    const resultButton = event.target.closest("[data-prompt-id]");
    if (resultButton) {
      selectPrompt(resultButton.dataset.promptId);
      return;
    }
    const emptyAction = event.target.closest("[data-empty-action]");
    if (emptyAction) {
      if (emptyAction.dataset.emptyAction === "retry") loadPrompts();
      if (emptyAction.dataset.emptyAction === "reset") resetPromptSearch();
      if (emptyAction.dataset.emptyAction === "create") createPrompt();
    }
  });
  $("#desk-results").addEventListener("keydown", (event) => {
    if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
    const cards = $$("#desk-results .result-card");
    if (!cards.length) return;
    const currentIndex = cards.findIndex((card) => card === document.activeElement);
    const nextIndex = clamp(currentIndex + (event.key === "ArrowDown" ? 1 : -1), 0, cards.length - 1);
    event.preventDefault();
    cards[nextIndex].focus();
  });

  // quick filters + facets
  document.addEventListener("click", (event) => {
    const quick = event.target.closest(".quick-filter");
    if (quick) {
      const scope = quick.closest("[data-filter-scope]")?.dataset.filterScope;
      if (scope) handleQuickFilter(scope, quick.dataset.quick);
      return;
    }
    const goView = event.target.closest("[data-go-view]");
    if (goView) setView(goView.dataset.goView);
  });

  $("#desk-facet-groups").addEventListener("click", (event) => handleFacetClick(event, "prompts"));
  $("#archive-facet-groups").addEventListener("click", (event) => handleFacetClick(event, "archive"));
  $("#desk-active-filters").addEventListener("click", (event) => handleActiveFilterClick(event, "prompts"));
  $("#archive-active-filters").addEventListener("click", (event) => handleActiveFilterClick(event, "archive"));

  $("#desk-facets-open").addEventListener("click", () => openFilterDrawer("desk", true));
  $("#desk-facets-close").addEventListener("click", () => closeFilterDrawer("desk"));
  $("#archive-facets-open").addEventListener("click", () => openFilterDrawer("archive", true));
  $("#archive-facets-close").addEventListener("click", () => closeFilterDrawer("archive"));
  $$("[data-close-facets]").forEach((backdrop) => backdrop.addEventListener("click", () => closeFilterDrawer(backdrop.dataset.closeFacets)));

  // editor
  $("#ed-title").addEventListener("input", () => { markDirty(); });
  $("#ed-title").addEventListener("blur", () => {
    if (state.prompts.current && !$("#ed-title").value.trim()) {
      $("#ed-title").value = state.prompts.current.title || "未命名提示词";
    }
  });
  $("#ed-prompt").addEventListener("input", () => {
    if (!state.prompts.current) return;
    state.prompts.current.prompt = $("#ed-prompt").value;
    updatePromptCounts();
    autoGrowPrompt();
    markDirty();
  });
  $("#ed-negative").addEventListener("input", () => {
    if (state.prompts.current) state.prompts.current.negative = $("#ed-negative").value;
    markDirty();
  });
  $("#ed-notes").addEventListener("input", () => {
    if (state.prompts.current) state.prompts.current.notes = $("#ed-notes").value;
    markDirty();
  });
  $("#btn-save").addEventListener("click", async () => {
    state.prompts.dirty = true;
    await saveCurrentPrompt(false);
  });
  $("#btn-fav").addEventListener("click", togglePromptFavorite);
  $("#btn-copy").addEventListener("click", async () => {
    if (!state.prompts.current) return;
    try {
      await copyText($("#ed-prompt").value);
      toast("提示词已复制。", "success");
    } catch (error) {
      toast(error.message, "error");
    }
  });
  $("#btn-delete").addEventListener("click", deleteCurrentPrompt);
  $("#btn-add-category").addEventListener("click", (event) => {
    event.stopPropagation();
    openCategoryPopover(event.currentTarget);
  });
  $("#ed-categories").addEventListener("click", (event) => {
    const remove = event.target.closest("[data-cat-remove]");
    if (remove) removeCategory(remove.dataset.dimension, remove.dataset.value);
  });
  $("#ed-characters").addEventListener("click", (event) => {
    const chip = event.target.closest("[data-editor-character]");
    if (chip) openCharacterFromPrompt(chip.dataset.editorCharacter);
  });
  $("#ed-tag-input").addEventListener("keydown", (event) => {
    if (event.isComposing) return;
    if (event.key === "Enter" || event.key === "," || event.key === "，") {
      event.preventDefault();
      addTags(event.currentTarget.value);
      event.currentTarget.value = "";
    } else if (event.key === "Backspace" && !event.currentTarget.value) {
      const tags = state.prompts.current?.tags || [];
      if (tags.length) removeTag(tags[tags.length - 1]);
    }
  });
  $("#ed-tag-input").addEventListener("blur", (event) => {
    if (event.currentTarget.value.trim()) {
      addTags(event.currentTarget.value);
      event.currentTarget.value = "";
    }
  });
  $("#ed-tags").addEventListener("click", (event) => {
    const button = event.target.closest("[data-tag-remove]");
    if (button) removeTag(button.dataset.tagRemove);
  });
  $("#btn-rag").addEventListener("click", toggleRag);
  $("#rag-close").addEventListener("click", () => { $("#rag-drawer").hidden = true; });
  $("#rag-list").addEventListener("click", (event) => {
    const card = event.target.closest("[data-rag-id]");
    if (card) selectPrompt(card.dataset.ragId);
  });

  // category popover
  $("#category-popover").addEventListener("click", (event) => {
    const toggle = event.target.closest("[data-cat-dimension]");
    if (toggle) {
      toggleCategory(toggle.dataset.catDimension, toggle.dataset.catValue);
      return;
    }
    if (event.target.closest("[data-cat-close]") || event.target.closest("[data-cat-done]")) {
      closeCategoryPopover();
      return;
    }
    if (event.target.closest("[data-cat-manage]")) {
      closeCategoryPopover();
      setView("taxonomy");
    }
  });
  document.addEventListener("pointerdown", (event) => {
    if (!state.categoryPopoverOpen) return;
    if (event.target.closest("#category-popover") || event.target.closest("#btn-add-category")) return;
    closeCategoryPopover();
  });

  // exposure
  $("#linked-images").addEventListener("click", (event) => {
    const button = event.target.closest("[data-ref-image]");
    if (!button) return;
    state.refImageId = button.dataset.refImage;
    renderExposure();
  });
  $("#btn-generate").addEventListener("click", generateImage);
  $("#btn-upload-image").addEventListener("click", () => openFilePicker(state.prompts.current?.id || null));
  $("#btn-seedance").addEventListener("click", () => openSeedanceModal(currentReferenceImage()));
  $("#exposure-media").addEventListener("click", () => {
    const ref = currentReferenceImage();
    if (!ref) return;
    setView("archive").then(() => selectImage(ref.id));
  });
  $("#file-input").addEventListener("change", handleFileSelected);

  // archive
  $("#archive-search").addEventListener("input", (event) => {
    state.archive.q = event.target.value;
    updateQuickFilters("archive");
    $("#archive-search-clear").hidden = !event.target.value;
    debouncedImageSearch();
  });
  $("#archive-search-clear").addEventListener("click", () => {
    state.archive.q = "";
    $("#archive-search").value = "";
    $("#archive-search-clear").hidden = true;
    loadImages();
  });
  $("#archive-sort").addEventListener("change", (event) => {
    state.archive.sort = event.target.value;
    loadImages();
  });
  $("#archive-grid").addEventListener("click", (event) => {
    const card = event.target.closest("[data-image-id]");
    if (card) {
      selectImage(card.dataset.imageId);
      return;
    }
    const retry = event.target.closest("[data-archive-retry]");
    if (retry) loadImages();
    const empty = event.target.closest("[data-archive-empty]");
    if (empty) {
      if (empty.dataset.archiveEmpty === "reset") resetArchiveSearch();
      else openFilePicker(state.archive.detail?.prompt?.id || null);
    }
  });
  $("#btn-upload-archive").addEventListener("click", () => openFilePicker(state.archive.detail?.prompt?.id || null));
  $("#archive-detail").addEventListener("input", (event) => {
    if (event.target.id === "archive-prompt-text") markArchivePromptDirty();
  });
  $("#archive-detail").addEventListener("click", handleArchiveDetailClick);

  // character cards
  $("#cast-new").addEventListener("click", createCharacter);
  $("#cast-new-img2img")?.addEventListener("click", createCharacterWithReference);
  $("#cast-template")?.addEventListener("click", () => openCharacterLab(null, { template: true }));
  $("#cast-search").addEventListener("input", (event) => {
    state.cast.q = event.target.value;
    $("#cast-search-clear").hidden = !event.target.value;
    debouncedCastSearch();
  });
  $("#cast-search-clear").addEventListener("click", () => {
    state.cast.q = "";
    $("#cast-search").value = "";
    $("#cast-search-clear").hidden = true;
    loadCharacters();
  });
  $("#cast-people-filter").addEventListener("click", (event) => {
    const button = event.target.closest("[data-cast-person]");
    if (!button) return;
    const value = button.dataset.castPerson;
    if (!value) {
      state.cast.peopleFilter.clear();
    } else if (state.cast.peopleFilter.has(value)) {
      state.cast.peopleFilter.delete(value);
    } else {
      state.cast.peopleFilter.add(value);
    }
    renderCastPeopleFilters();
    loadCharacters();
  });
  $("#cast-grid").addEventListener("click", (event) => {
    const card = event.target.closest("[data-character-id]");
    if (card) {
      selectCharacter(card.dataset.characterId);
      return;
    }
    if (event.target.closest("[data-cast-retry]")) loadCharacters();
    const emptyAction = event.target.closest("[data-cast-empty-action]");
    if (emptyAction) {
      if (emptyAction.dataset.castEmptyAction === "new") createCharacter();
      else {
        state.cast.q = "";
        state.cast.peopleFilter.clear();
        $("#cast-search").value = "";
        $("#cast-search-clear").hidden = true;
        loadCharacters();
      }
    }
  });
  $("#cast-detail").addEventListener("input", (event) => {
    if (event.target.id === "cast-lora-strength") {
      const value = $("#cast-lora-strength-value");
      if (value) value.textContent = loraStrength(event.target.value);
      return;
    }
    if (event.target.id === "cast-tag-input") return;
    const field = CAST_FIELD_MAP[event.target.id];
    if (!field || !state.cast.detail) return;
    state.cast.detail[field] = event.target.value;
    markCastDirty();
  });
  $("#cast-detail").addEventListener("change", (event) => {
    if (event.target.id !== "cast-lora-strength") return;
    const card = state.cast.detail;
    const lora = card?.lora;
    if (!card || !lora) return;
    bindLora(card.id, lora.id, Number(event.target.value))
      .then(() => toast(`强度 ${loraStrength(event.target.value)}`, "success", 2500))
      .catch((error) => toast(error.message, "error", 5000));
  });
  $("#cast-detail").addEventListener("keydown", (event) => {
    if (event.target.id !== "cast-tag-input" || event.isComposing) return;
    if (event.key === "Enter" || event.key === "," || event.key === "，") {
      event.preventDefault();
      addCharacterTags(event.target.value);
      event.target.value = "";
    } else if (event.key === "Backspace" && !event.target.value) {
      const tags = state.cast.detail?.tags || [];
      if (tags.length) removeCharacterTag(tags[tags.length - 1]);
    }
  });
  $("#cast-detail").addEventListener("blur", (event) => {
    if (event.target.id === "cast-tag-input" && event.target.value.trim()) {
      addCharacterTags(event.target.value);
      event.target.value = "";
    }
  }, true);
  $("#cast-detail").addEventListener("click", handleCastDetailClick);

  // poses
  $("#pose-search")?.addEventListener("input", debounce((event) => {
    state.poses.q = event.target.value || "";
    state.poses.loaded = false;
    loadPoses(true);
  }, 260));
  $("#pose-refresh")?.addEventListener("click", () => {
    state.poses.loaded = false;
    loadPoses(true);
  });
  $("#pose-grid")?.addEventListener("click", (event) => {
    const card = event.target.closest("[data-pose-id]");
    if (card) openPoseGenerate(card.dataset.poseId);
  });

  // taxonomy
  $("#btn-add-dimension").addEventListener("click", openAddDimensionModal);
  $("#btn-reindex").addEventListener("click", rebuildIndex);
  $("#btn-copy-path").addEventListener("click", async () => {
    try {
      await copyText(state.settings?.vaultPath || "");
      toast("数据路径已复制。", "success");
    } catch (error) {
      toast(error.message, "error");
    }
  });
  $("#taxonomy-grid").addEventListener("submit", async (event) => {
    const form = event.target.closest("[data-tax-add]");
    if (!form) return;
    event.preventDefault();
    const input = form.querySelector("input[name=value]");
    if (!input || !input.value.trim()) return;
    const value = input.value.trim();
    input.value = "";
    await addTaxonomyValue(form.dataset.taxAdd, value);
  });

  // episode pipeline
  bindFilmFileDrop();
  $("#film-chapter").addEventListener("input", () => {
    updateFilmChapterCount();
    // 手改正文后，导入时的章界不再可信。
    if (!state.film.importing) {
      state.film.chapters = [];
      state.film.chapterText = "";
    }
  });
  $("#film-analyze").addEventListener("click", analyzeFilmChapter);
  $("#film-tone-btn")?.addEventListener("click", openFilmTone);
  $("#film-voice-btn")?.addEventListener("click", openFilmVoice);
  $("#film-voice-open")?.addEventListener("click", openFilmVoice);
  $("#film-voice-plan")?.addEventListener("click", planFilmVoice);
  $("#film-style-key")?.addEventListener("change", (event) => updateFilmStyle(event.target.value));
  $("#film-director-key")?.addEventListener("change", (event) => updateFilmDirectorStyle(event.target.value));
  $("#film-gag-option")?.addEventListener("change", (event) => updateFilmGag(event.target.checked));
  $("#film-new").addEventListener("click", newFilmProject);
  $("#film-save").addEventListener("click", () => saveFilmStoryboard(false));
  $("#flow-reset-layout")?.addEventListener("click", resetFlowSlots);
  $("#film-history").addEventListener("click", (event) => {
    const view = event.target.closest("[data-film-chapter-view]");
    if (view) {
      viewFilmChapter(view.dataset.filmChapterView);
      return;
    }
    const create = event.target.closest("[data-film-chapter-new]");
    if (create) {
      newFilmProjectFromChapter(create.dataset.filmChapterNew);
      return;
    }
    const item = event.target.closest("[data-film-episode]");
    if (item) openFilmEpisode(item.dataset.filmEpisode);
  });
  $("#film-history").addEventListener("keydown", (event) => {
    if (event.key !== "Enter" && event.key !== " ") return;
    if (event.target.closest("[data-film-chapter-view], [data-film-chapter-new]")) return;
    const item = event.target.closest("[data-film-episode]");
    if (!item) return;
    event.preventDefault();
    openFilmEpisode(item.dataset.filmEpisode);
  });
  $("#film-cast").addEventListener("click", (event) => {
    const look = event.target.closest("[data-film-cast-look]");
    if (look) {
      openFilmCastLook(Number(look.dataset.filmCastLook));
      return;
    }
    const remove = event.target.closest("[data-film-cast-remove]");
    if (remove) {
      removeFilmCastMember(Number(remove.dataset.filmCastRemove));
      return;
    }
    const redo = event.target.closest("[data-film-cast-redo]");
    if (redo) {
      redoFilmCastMember(Number(redo.dataset.filmCastRedo));
      return;
    }
    const button = event.target.closest("[data-film-character]");
    if (button) openFilmCharacter(button.dataset.filmCharacter);
  });
  $("#film-cast-add-open")?.addEventListener("click", openFilmCastAdd);
  $("#film-cast-pick")?.addEventListener("click", openFilmCastPicker);
  $("#film-cast-add-cancel")?.addEventListener("click", closeFilmCastAdd);
  $("#film-cast-add-save")?.addEventListener("click", submitFilmCastAdd);
  const onFilmWorldClick = (event) => {
    const shotButton = event.target.closest("[data-film-location-shot]");
    if (shotButton) {
      generateLocationScene(Number(shotButton.dataset.filmLocationShot));
      return;
    }
    const button = event.target.closest("[data-film-world-edit]");
    if (!button) return;
    const [kind, index] = String(button.dataset.filmWorldEdit || "").split(":");
    if (kind && index !== undefined) openFilmWorldEditor(kind, Number(index));
  };
  $("#film-locations")?.addEventListener("click", onFilmWorldClick);
  $("#film-props")?.addEventListener("click", onFilmWorldClick);
  $("#film-world-batch")?.addEventListener("click", generateMissingWorldAssets);
  $("#film-scenes").addEventListener("input", () => {
    syncFilmStoryboardFromDom();
    markFilmDirty();
  });
  $("#film-scenes").addEventListener("change", () => {
    syncFilmStoryboardFromDom();
    markFilmDirty();
    renderFilmStagebar(state.film.episode);
    if (state.film.episode) renderFlowCards(state.film.episode);
  });
  $("#film-select-all")?.addEventListener("click", () => setFilmScenesSelected(true));
  $("#film-select-none")?.addEventListener("click", () => setFilmScenesSelected(false));
  const sceneList = $("#film-scenes");
  sceneList.addEventListener("click", (event) => {
    const poseBtn = event.target.closest("[data-film-scene-pose]");
    if (poseBtn) {
      openScenePosePicker(poseBtn.dataset.filmScenePose);
      return;
    }
    const inspect = event.target.closest("[data-film-shot-inspect]");
    if (inspect) {
      openFilmShotInspector(inspect.dataset.filmShotInspect);
      return;
    }
    const graphicOn = event.target.closest("[data-film-scene-graphic]");
    if (graphicOn) {
      attachFilmGraphicLayer(graphicOn.dataset.filmSceneGraphic);
      return;
    }
    const graphicOff = event.target.closest("[data-film-graphic-off]");
    if (graphicOff) {
      detachFilmGraphicLayer(graphicOff.dataset.filmGraphicOff);
      return;
    }
    const keyframes = event.target.closest("[data-film-keyframes]");
    if (keyframes) {
      openKeyframeModal(keyframes.dataset.filmKeyframes);
      return;
    }
    const retry = event.target.closest("[data-film-retry-scene]");
    if (retry) {
      retryFilmScene(retry.dataset.filmRetryScene, retry.dataset.filmForce === "1");
      return;
    }
    const take = event.target.closest("[data-film-take]");
    if (take) primaryTake(take.dataset.filmTake);
  });
  sceneList.addEventListener("dragstart", (event) => {
    const take = event.target.closest("[data-film-take]");
    const handle = event.target.closest("[data-film-scene-drag]");
    if (take) {
      event.dataTransfer.setData("application/x-darkroom-take", take.dataset.filmTake);
      event.dataTransfer.effectAllowed = "move";
      take.classList.add("is-dragging");
      return;
    }
    if (handle) {
      event.dataTransfer.setData("application/x-darkroom-scene", handle.dataset.filmSceneDrag);
      event.dataTransfer.effectAllowed = "move";
      handle.classList.add("is-dragging");
      return;
    }
    event.preventDefault();
  });
  sceneList.addEventListener("dragover", (event) => {
    const card = event.target.closest("[data-film-scene-drop]");
    if (!card) return;
    event.preventDefault();
    event.dataTransfer.dropEffect = "move";
    card.classList.add("is-drop-target");
  });
  sceneList.addEventListener("dragleave", (event) => {
    event.target.closest("[data-film-scene-drop]")?.classList.remove("is-drop-target");
  });
  sceneList.addEventListener("drop", (event) => {
    const card = event.target.closest("[data-film-scene-drop]");
    if (!card) return;
    event.preventDefault();
    card.classList.remove("is-drop-target");
    const takeId = event.dataTransfer.getData("application/x-darkroom-take");
    const sceneId = event.dataTransfer.getData("application/x-darkroom-scene");
    if (takeId) mapTake(takeId, card.dataset.filmSceneDrop);
    else if (sceneId) reorderScenes(sceneId, card.dataset.filmSceneDrop);
  });
  sceneList.addEventListener("dragend", () => {
    for (const node of $$(".is-dragging, .is-drop-target", sceneList)) node.classList.remove("is-dragging", "is-drop-target");
  });
  const trash = $("#film-trash");
  if (trash) {
    trash.addEventListener("dragover", (event) => {
      event.preventDefault();
      trash.classList.add("is-drop-target");
    });
    trash.addEventListener("dragleave", () => trash.classList.remove("is-drop-target"));
    trash.addEventListener("drop", (event) => {
      event.preventDefault();
      trash.classList.remove("is-drop-target");
      const takeId = event.dataTransfer.getData("application/x-darkroom-take");
      const sceneId = event.dataTransfer.getData("application/x-darkroom-scene");
      if (takeId) trashTake(takeId);
      else if (sceneId) trashScene(sceneId);
    });
    trash.addEventListener("click", (event) => {
      const take = event.target.closest("[data-film-restore-take]");
      const scene = event.target.closest("[data-film-restore-scene]");
      if (take) restoreTrash("take", take.dataset.filmRestoreTake);
      else if (scene) restoreTrash("scene", scene.dataset.filmRestoreScene);
    });
  }
  const flowDesktopNode = $("#film-workspace");
  flowDesktopNode?.addEventListener("click", (event) => {
    const face = event.target.closest("[data-flow-open]");
    if (face) openFlowWindow(face.dataset.flowOpen);
  });

  const flowLayerNode = $("#film-window-layer");
  flowLayerNode?.addEventListener("click", (event) => {
    const close = event.target.closest("[data-flow-window-close]");
    if (close) {
      closeFlowWindow(close.dataset.flowWindowClose);
      return;
    }
    const snap = event.target.closest("[data-flow-snap-win]");
    if (snap) {
      snapFlowWindowTo(snap.dataset.win, snap.dataset.flowSnapWin);
      return;
    }
    const max = event.target.closest("[data-flow-window-max]");
    if (max) toggleFlowWindowMax(max.dataset.flowWindowMax);
  });
  flowLayerNode?.addEventListener("pointerdown", (event) => {
    const win = event.target.closest("[data-flow-window]");
    if (!win) return;
    const bar = event.target.closest("[data-flow-window-drag]");
    if (!bar) {
      bringFlowWindowToFront(win.dataset.flowWindow);
      return;
    }
    startFlowWindowDrag(event, bar.dataset.flowWindowDrag);
  });
  window.addEventListener("resize", scheduleFlowLayoutSync);
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape" || event.defaultPrevented) return;
    if (document.querySelector("#modal-root .modal-layer")) return;
    const wins = flowLayerNode ? [...flowLayerNode.querySelectorAll(".flow-window")] : [];
    const top = wins.sort((a, b) => Number(a.style.zIndex || 0) - Number(b.style.zIndex || 0)).pop();
    if (top) closeFlowWindow(top.dataset.flowWindow);
  });
  $("#film-directors")?.addEventListener("click", (event) => {
    const redo = event.target.closest("[data-film-direct-retry]");
    if (redo) {
      redirectFilmBeat(Number(redo.dataset.filmDirectRetry));
      return;
    }
    const edit = event.target.closest("[data-film-direct-edit]");
    if (edit) {
      openFilmDirectorEditor(Number(edit.dataset.filmDirectEdit));
      return;
    }
    const jump = event.target.closest("[data-film-beat-jump]");
    if (jump) jumpToBeatShots(jump.dataset.filmBeatJump);
  });
  $("#film-video-board")?.addEventListener("click", (event) => {
    const play = event.target.closest("[data-film-video-play]");
    if (play) {
      toggleFilmVideoPreview(play);
      return;
    }
    const retry = event.target.closest("[data-film-retry-scene]");
    if (retry) {
      retryFilmScene(retry.dataset.filmRetryScene, retry.dataset.filmForce === "1");
      return;
    }
    const take = event.target.closest("[data-film-take]");
    if (take) {
      primaryTake(take.dataset.filmTake);
      return;
    }
    const keyframes = event.target.closest("[data-film-keyframes]");
    if (keyframes) openKeyframeModal(keyframes.dataset.filmKeyframes);
  });
  $("#film-video-refresh")?.addEventListener("click", pollFilmScenesNow);
  $("#film-beats").addEventListener("click", (event) => {
    const triage = event.target.closest("[data-film-beat-triage]");
    if (triage) {
      retriageFilmBeat(triage.dataset.filmBeatTriage);
      return;
    }
    const rebreak = event.target.closest("[data-film-beat-rebreak]");
    if (rebreak) {
      rebreakFilmBeat(rebreak.dataset.filmBeatRebreak);
      return;
    }
    const jump = event.target.closest("[data-film-beat-jump]");
    if (jump) {
      jumpToBeatShots(jump.dataset.filmBeatJump);
      return;
    }
    const edit = event.target.closest("[data-film-beat-edit]");
    if (edit) openFilmBeatEditor(edit.dataset.filmBeatEdit);
  });
  $("#film-prepare").addEventListener("click", prepareFilmCast);
  $("#film-view-chapter")?.addEventListener("click", viewFilmChapter);
  $("#film-copy-chapter")?.addEventListener("click", () => copyFilmChapter());
  $("#film-board-chapter")?.addEventListener("click", () => viewFilmChapter());
  $("#film-replan")?.addEventListener("click", replanFilmFromChapter);
  $("#film-style-replan")?.addEventListener("click", replanFilmInPlace);
  $("#film-split")?.addEventListener("click", splitFilmEpisode);
  $("#film-beats")?.addEventListener("click", (event) => {
    const chainButton = event.target.closest("[data-film-chain]");
    if (chainButton) generateFilmChain(chainButton.dataset.filmChain);
  });
  $("#film-scan-sources").addEventListener("click", scanFilmSources);
  $("#film-triage")?.addEventListener("click", triageFilmBeats);
  $("#film-direct").addEventListener("click", directFilmBeats);
  $("#film-direct-all")?.addEventListener("click", redirectAllFilmBeats);
  $("#film-breakdown").addEventListener("click", breakdownFilmBeats);
  $("#film-rebreak-all")?.addEventListener("click", rebreakAllFilmBeats);
  $("#film-scriptify").addEventListener("click", scriptifyFilmScenes);
  $("#film-page-prev").addEventListener("click", () => {
    if (state.film.page > 0) {
      syncFilmStoryboardFromDom();
      state.film.page -= 1;
      renderFilm();
    }
  });
  $("#film-page-next").addEventListener("click", () => {
    syncFilmStoryboardFromDom();
    state.film.page += 1;
    renderFilm();
  });
  $("#film-audio-toggle").addEventListener("change", (event) => setFilmAudio(event.target.checked));
  $("#film-resolution")?.addEventListener("change", (event) => setFilmResolution(event.target.value));
  $("#film-generate").addEventListener("click", () => generateFilmScenes("all"));
  $("#film-compose").addEventListener("click", composeFilm);
  $("#film-quality")?.addEventListener("click", openQualityModal);
  $("#film-director-kb")?.addEventListener("click", openDirectorKb);
  $("#film-narrative")?.addEventListener("click", openNarrativeModal);
  $("#film-auto")?.addEventListener("click", runFilmAutomation);

  // assets
  startAssetSearch();
  $("#asset-cats")?.addEventListener("click", (event) => {
    const button = event.target.closest("[data-asset-cat]");
    if (!button) return;
    state.assets.category = button.dataset.assetCat || "";
    renderAssets();
  });
  $("#asset-list")?.addEventListener("click", (event) => {
    const item = event.target.closest("[data-asset-id]");
    if (item) openAsset(item.dataset.assetId);
  });
  $("#asset-list")?.addEventListener("dragstart", (event) => {
    const item = event.target.closest("[data-asset-id]");
    if (!item) return;
    state.assets.dragging = item.dataset.assetId;
    event.dataTransfer?.setData("text/plain", item.dataset.assetId);
    if (event.dataTransfer) event.dataTransfer.effectAllowed = "copy";
  });
  $("#asset-detail")?.addEventListener("dragover", (event) => {
    const card = event.target.closest("[data-asset-drop-char]");
    if (!card || !state.assets.dragging) return;
    event.preventDefault();
    card.classList.add("is-drop-target");
    if (event.dataTransfer) event.dataTransfer.dropEffect = "copy";
  });
  $("#asset-detail")?.addEventListener("dragleave", (event) => {
    const card = event.target.closest("[data-asset-drop-char]");
    if (card) card.classList.remove("is-drop-target");
  });
  $("#asset-detail")?.addEventListener("drop", (event) => {
    const card = event.target.closest("[data-asset-drop-char]");
    if (!card) return;
    event.preventDefault();
    card.classList.remove("is-drop-target");
    const assetId = event.dataTransfer?.getData("text/plain") || state.assets.dragging;
    state.assets.dragging = null;
    if (assetId) applyAssetToCharacter(card.dataset.assetDropChar, assetId);
  });
  $("#asset-mode-edit")?.addEventListener("click", () => {
    state.assets.mode = "edit";
    renderAssetDetail();
  });
  $("#asset-mode-work")?.addEventListener("click", () => {
    state.assets.mode = "work";
    renderAssetDetail();
    ensureWorkbench(true);
  });
  $("#asset-detail")?.addEventListener("click", (event) => {
    const action = event.target.closest("[data-wb]");
    if (!action) return;
    runWorkbenchAction(action.dataset.wb, action.dataset.id || "", action);
  });
  $("#asset-list")?.addEventListener("keydown", (event) => {
    if (event.key !== "Enter" && event.key !== " ") return;
    const item = event.target.closest("[data-asset-id]");
    if (!item) return;
    event.preventDefault();
    openAsset(item.dataset.assetId);
  });
  $("#asset-new")?.addEventListener("click", newAsset);
  $("#asset-copy")?.addEventListener("click", async () => {
    const code = state.assets.current?.id;
    if (!code) return;
    try {
      await navigator.clipboard.writeText(code);
      toast(`已复制 ${code}`, "success", 2500);
    } catch {
      toast(code, "info", 4000);
    }
  });
  $("#asset-delete")?.addEventListener("click", deleteAsset);
  $("#asset-detail")?.addEventListener("click", (event) => {
    if (event.target.closest("[data-asset-save]")) {
      saveAsset();
      return;
    }
    if (event.target.closest("[data-asset-pick-image]")) {
      openAssetImagePicker();
      return;
    }
    if (event.target.closest("[data-asset-clear-image]")) {
      if (state.assets.current) {
        state.assets.current.imageIds = [];
        state.assets.current.coverUrl = null;
        renderAssetDetail();
      }
    }
  });

  // source scan
  const sourceZone = $("#source-dropzone");
  const sourceInput = $("#source-file-input");
  if (sourceZone && sourceInput) {
    const pick = () => {
      if (!state.source.importing && !state.source.busy) sourceInput.click();
    };
    sourceZone.addEventListener("click", pick);
    sourceZone.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        pick();
      }
    });
    sourceInput.addEventListener("change", () => {
      importSourceFiles(sourceInput.files);
      sourceInput.value = "";
    });
    sourceZone.addEventListener("dragover", (event) => {
      if (event.dataTransfer?.types?.includes("Files")) {
        event.preventDefault();
        sourceZone.classList.add("is-dragging");
      }
    });
    sourceZone.addEventListener("dragleave", () => sourceZone.classList.remove("is-dragging"));
    sourceZone.addEventListener("drop", (event) => {
      if (!event.dataTransfer?.files?.length) return;
      event.preventDefault();
      sourceZone.classList.remove("is-dragging");
      importSourceFiles(event.dataTransfer.files);
    });
  }
  $("#source-scan")?.addEventListener("click", startSeasonScan);
  $("#source-cancel")?.addEventListener("click", cancelSeason);
  $("#source-build")?.addEventListener("click", () => buildSeason(null));
  $("#source-files")?.addEventListener("click", (event) => {
    const clear = event.target.closest("[data-source-clear]");
    if (clear) {
      state.source.files = [];
      renderSourceFiles();
      const status = $("#source-drop-status");
      if (status) status.textContent = "";
      return;
    }
    const remove = event.target.closest("[data-source-remove]");
    if (remove) {
      state.source.files.splice(Number(remove.dataset.sourceRemove), 1);
      renderSourceFiles();
    }
  });
  $("#source-seasons")?.addEventListener("click", (event) => {
    const item = event.target.closest("[data-source-season]");
    if (item) openSourceSeason(item.dataset.sourceSeason);
  });
  $("#source-episodes")?.addEventListener("click", (event) => {
    const item = event.target.closest("[data-source-episode]");
    if (item) openEpisodeChapter(item.dataset.sourceEpisode);
  });
  $("#source-episodes")?.addEventListener("keydown", (event) => {
    if (event.key !== "Enter" && event.key !== " ") return;
    const item = event.target.closest("[data-source-episode]");
    if (!item) return;
    event.preventDefault();
    openEpisodeChapter(item.dataset.sourceEpisode);
  });
  $("#source-detail")?.addEventListener("click", (event) => {
    const mode = event.target.closest("[data-source-mode]");
    if (mode) {
      state.source.mode = mode.dataset.sourceMode === "text" ? "text" : "bible";
      renderSource();
      return;
    }
    const chapter = event.target.closest("[data-source-chapter]");
    if (chapter) {
      openSourceChapter(chapter.dataset.sourceChapter);
      return;
    }
    if (event.target.closest("[data-source-chapter-list]")) {
      state.source.chapter = null;
      renderSource();
      return;
    }
    const copySource = event.target.closest("[data-source-copy-text]");
    if (copySource) {
      copySourceText(copySource.dataset.sourceCopyText);
      return;
    }
    if (event.target.closest("[data-source-episode-list]")) {
      state.source.episodeChapter = null;
      renderSource();
      return;
    }
    const buildOne = event.target.closest("[data-source-build-episode]");
    if (buildOne) {
      buildSeason([Number(buildOne.dataset.sourceBuildEpisode)]);
      return;
    }
    const open = event.target.closest("[data-source-open-episode]");
    if (open) openSeasonEpisode(open.dataset.sourceOpenEpisode);
  });

  // modal / keyboard
  $("#modal-root").addEventListener("click", (event) => {
    if (event.target.closest("[data-modal-close]") || event.target.matches("[data-modal-backdrop]")) closeModal();
  });
  document.addEventListener("keydown", handleGlobalKeydown);
  window.addEventListener("resize", closeCategoryPopover);
  window.addEventListener("hashchange", () => {
    const raw = location.hash.replace(/^#\/?/, "");
    if (raw.startsWith("library")) {
      const tab = raw.split("/")[1] || "desk";
      if (isLibraryView(tab) && tab !== state.view) setView(tab);
      return;
    }
    if (["desk", "archive", "videos", "cast", "taxonomy", "source", "assets", "poses"].includes(raw)) {
      if (raw !== state.view) setView(raw);
      return;
    }
    if (raw === "film" && state.view !== "film") setView("film");
    if (!raw && state.view !== "desk") setView("desk");
  });
  window.addEventListener("beforeunload", (event) => {
    if (state.prompts.dirty || state.archive.promptDirty || state.cast.dirty || state.film.dirty) {
      event.preventDefault();
      event.returnValue = "";
    }
  });

  bindPackEvents();
}

function handleQuickFilter(scope, quick) {
  const s = stateFor(scope);
  if (quick === "all") {
    if (scope === "archive") resetArchiveSearch();
    else resetPromptSearch();
    return;
  }
  if (quick === "favorite") s.favorite = !s.favorite;
  if (quick === "image") s.imageOnly = !s.imageOnly;
  if (quick === "video") s.videoOnly = !s.videoOnly;
  renderFacetGroups(scope);
  if (scope === "archive") loadImages();
  else loadPrompts();
}

function handleFacetClick(event, scope) {
  const button = event.target.closest("[data-facet-action]");
  if (!button) return;
  const action = button.dataset.facetAction;
  const dimension = button.dataset.dimension;
  if (action === "toggle") toggleFacet(scope, dimension, button.dataset.value);
  if (action === "more") toggleFacetExpanded(scope, dimension);
  if (action === "clear-dimension") {
    const s = stateFor(scope);
    for (const key of Array.from(s.filters)) {
      if (splitFilterKey(key)[0] === dimension) s.filters.delete(key);
    }
    renderFacetGroups(scope);
    if (scope === "archive") loadImages();
    else loadPrompts();
  }
}

function handleActiveFilterClick(event, scope) {
  const remove = event.target.closest("[data-remove-filter]");
  if (remove) {
    removeFilter(scope, remove.dataset.removeFilter);
    return;
  }
  const flag = event.target.closest("[data-remove-flag]");
  if (flag) {
    removeFlag(scope, flag.dataset.removeFlag);
    return;
  }
  if (event.target.closest("[data-clear-all]")) clearAllFilters(scope);
}

function resetPromptSearch() {
  const s = state.prompts;
  s.q = "";
  s.filters.clear();
  s.favorite = false;
  s.imageOnly = false;
  $("#desk-search").value = "";
  $("#desk-search-clear").hidden = true;
  renderFacetGroups("prompts");
  loadPrompts();
}

function resetArchiveSearch() {
  const s = state.archive;
  s.q = "";
  s.filters.clear();
  s.favorite = false;
  s.videoOnly = false;
  $("#archive-search").value = "";
  $("#archive-search-clear").hidden = true;
  renderFacetGroups("archive");
  loadImages();
}

function handleCastDetailClick(event) {
  if (event.target.closest('[data-cast-action="open-assets"]')) {
    setView("assets");
    return;
  }
  const tagRemove = event.target.closest("[data-cast-tag-remove]");
  if (tagRemove) {
    removeCharacterTag(tagRemove.dataset.castTagRemove);
    return;
  }
  const person = event.target.closest("[data-cast-person-value]");
  if (person) {
    toggleCharacterPeople(person.dataset.castPersonValue);
    return;
  }
  const openImage = event.target.closest("[data-cast-open-image]");
  if (openImage) {
    const imageId = openImage.dataset.castOpenImage;
    const image = state.cast.detail?.images?.find((item) => item.id === imageId);
    if (image) openImageLightbox(image, { characterName: state.cast.detail?.name || "" });
    else openCharacterById(imageId);
    return;
  }
  const variant = event.target.closest("[data-cast-variant-code]");
  if (variant) {
    const card = state.cast.detail;
    const item = (card?.variants || []).find((entry) => entry.code === variant.dataset.castVariantCode);
    if (item?.imageUrl) {
      openImageLightbox(
        {
          id: item.imageId,
          imageUrl: item.imageUrl,
          thumbUrl: item.thumbUrl,
          title: item.name || item.code,
          seq: 0,
          categories: {},
          tags: [],
        },
        { characterName: card?.name || "" },
      );
    }
    return;
  }
  const openPrompt = event.target.closest("[data-cast-open-prompt]");
  if (openPrompt) {
    openPromptFromCharacter(openPrompt.dataset.castOpenPrompt);
    return;
  }
  if (event.target.closest("#cast-fav")) {
    toggleCharacterFavorite();
    return;
  }
  if (event.target.closest("#cast-delete")) {
    deleteCharacter();
    return;
  }
  if (event.target.closest("#cast-save")) {
    state.cast.dirty = true;
    saveCurrentCharacter(false);
    return;
  }
  const action = event.target.closest("[data-cast-action]");
  if (!action) return;
  if (action.dataset.castAction === "pick-images") openCharacterImagePicker();
  if (action.dataset.castAction === "pick-prompts") openCharacterPromptPicker();
  if (action.dataset.castAction === "copy") copyCharacterDescription();
  if (action.dataset.castAction === "copy-identity") {
    const code = state.cast.detail?.identityCode || "";
    copyText(code).then(() => toast(`身份码已复制：${code}`, "success")).catch((error) => toast(error.message, "error"));
  }
  if (action.dataset.castAction === "new-look") openCharacterLookGenerator();
  if (action.dataset.castAction === "clean-style-words") cleanCharacterStyleWords();
  if (action.dataset.castAction === "split-legacy-look") splitLegacyLook();
  if (action.dataset.castAction === "scene-look") fillCastBaseLook(Number(action.dataset.sceneOption) || 0);
  if (action.dataset.castAction === "open-lab") openCharacterLab();
  if (action.dataset.castAction === "open-bible") openCharacterBible();
  if (action.dataset.castAction === "new-prompt") createPromptFromCharacter();
  if (action.dataset.castAction === "character-video") openCharacterVideoGenerator();
  if (action.dataset.castAction === "seedream") openCharacterImageGenerator();
  if (action.dataset.castAction === "pick-lora") openLoraPicker();
  if (action.dataset.castAction === "unmount-lora") unmountLora();
}

function handleArchiveDetailClick(event) {
  const actionButton = event.target.closest("[data-detail-action]");
  if (actionButton) {
    const action = actionButton.dataset.detailAction;
    if (action === "favorite") toggleArchiveFavorite();
    if (action === "delete") deleteArchiveImage();
    if (action === "seedance") openSeedanceModal(state.archive.detail);
    if (action === "lightbox") openImageLightbox(state.archive.detail, { showArchive: false });
    if (action === "open-prompt") {
      const promptId = state.archive.detail?.prompt?.id;
      if (promptId) selectPrompt(promptId);
    }
    if (action === "find-prompt") {
      const image = state.archive.detail;
      state.prompts.q = image ? image.title : "";
      $("#desk-search").value = state.prompts.q;
      setView("desk").then(() => loadPrompts());
    }
    return;
  }
  if (event.target.closest("#archive-prompt-save")) saveArchivePrompt(false);
}

function handleGlobalKeydown(event) {
  const target = event.target;
  const typing = target instanceof HTMLElement && (
    target.matches("input, textarea, select") || target.isContentEditable
  );
  if (event.key === "Escape") {
    if ($("#modal-root")?.firstElementChild) {
      closeModal();
      return;
    }
    if (state.categoryPopoverOpen) {
      closeCategoryPopover();
      return;
    }
    if ($("#desk-facets")?.classList.contains("is-open")) closeFilterDrawer("desk");
    if ($("#archive-facets")?.classList.contains("is-open")) closeFilterDrawer("archive");
    return;
  }
  if (event.key.toLowerCase() === "s" && (event.metaKey || event.ctrlKey)) {
    event.preventDefault();
    if (state.view === "desk" && state.prompts.current) {
      state.prompts.dirty = true;
      saveCurrentPrompt(false);
    }
    if (state.view === "archive" && state.archive.promptDirty) saveArchivePrompt(false);
    if (state.view === "cast" && state.cast.detail) saveCurrentCharacter(false);
    return;
  }
  if (typing || $("#modal-root")?.firstElementChild) return;
  if (event.key === "/") {
    event.preventDefault();
    if (state.view === "archive") $("#archive-search").focus();
    else if (state.view === "cast") $("#cast-search").focus();
    else $("#desk-search").focus();
    return;
  }
  if (event.key.toLowerCase() === "n") {
    event.preventDefault();
    if (state.view === "cast") createCharacter();
    else createPrompt();
  }
}

/* --------------------------------------------------------------------------
   17b. LoRA · 数据集 · 工作台
   -------------------------------------------------------------------------- */

function loraStrength(value) {
  return Number(value || 0).toFixed(2);
}

function castLoraBlock(card) {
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

async function loadLoras(force = false) {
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

function syncLoraToCards(characterId, lora) {
  const item = state.cast.items.find((entry) => entry.id === characterId);
  if (item) item.lora = lora;
  if (state.cast.detail && state.cast.detail.id === characterId) state.cast.detail.lora = lora;
  const board = state.loras.workbench;
  const row = board?.cast?.find((entry) => entry.id === characterId);
  if (row) row.lora = lora;
}

async function bindLora(characterId, loraId, strength) {
  const data = await api(`/api/characters/${encodeURIComponent(characterId)}/lora`, {
    method: "POST",
    body: { loraId, strength },
  });
  syncLoraToCards(characterId, data.lora);
  return data.lora;
}

async function unmountLora() {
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

async function openLoraPicker() {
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
        <label class="char-field"><span>导入路径</span><input id="lora-import-path" placeholder="G:\\models\\lora\\xingxia_v1.safetensors" autocomplete="off"></label>
        <div class="lora-import-row">
          <button type="button" class="button button-accent" id="lora-import-run">导入并挂上</button>
          <button type="button" class="button button-ghost" id="lora-rescan">重新扫描数据目录</button>
        </div>
        <p class="char-hint">数据目录：<code>${escapeHtml(state.loras.dir || "")}</code></p>
      </div>
    </div>`,
  });
}

/* ------------------------------- 工作台 ------------------------------- */

function ensureWorkbench(force = false) {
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

function wbChip(on, text) {
  return `<span class="wb-chip${on ? " is-on" : ""}">${escapeHtml(text)}</span>`;
}

function renderWorkbenchCast(board) {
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

function renderWorkbenchAssets(items, label, emptyText, action) {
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

function renderAssetWorkbench() {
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

async function openDatasetPicker(characterId) {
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

async function runWorkbenchAction(action, id, button) {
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

function openLoraImportModal() {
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
    body: `<label class="char-field"><span>文件路径</span><input id="wb-import-path" placeholder="G:\\models\\lora\\xingxia_v1.safetensors" autocomplete="off"></label>`,
  });
}

function openLoraSettingsModal() {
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

/* --------------------------- 流水线按特征选人 --------------------------- */

async function openFilmCastPicker() {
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

async function addCharacterToFilmCast(characterId) {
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



/* --------------------------------------------------------------------------
   17c. 姿势库
   -------------------------------------------------------------------------- */

async function loadPoses(force = false) {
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

function renderPoses() {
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

async function openScenePosePicker(sceneId) {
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

function openPoseGenerate(poseId) {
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
async function init() {
  bindEvents();
  ensureFlowTileGrips();
  installFlowTileClickSuppressor();
  restoreFlowSlots();
  try {
    await refreshBootstrap();
    hideBoot();
    await loadPrompts({ initial: true });
    const rawInitial = location.hash.replace(/^#\/?/, "");
    const initialView = rawInitial.startsWith("library")
      ? (rawInitial.split("/")[1] || "desk")
      : rawInitial;
    if (isLibraryView(initialView)) {
      state.libraryTab = initialView;
      await setView(initialView, { skipHash: true });
    } else if (initialView === "film") {
      await setView("film", { skipHash: true });
    } else {
      state.libraryTab = "desk";
    }
    const library = isLibraryView(state.view);
    const libraryNav = $("#library-nav");
    if (libraryNav) libraryNav.hidden = !library;
    $$(".library-tab").forEach((tab) => {
      const current = state.view === "taxonomy" ? "desk" : state.view;
      tab.classList.toggle("is-active", tab.dataset.libraryTab === current);
    });
    $$(".view-tab").forEach((tab) => {
      tab.classList.toggle("is-active", tab.dataset.view === (library ? "library" : "film"));
    });
    if (!state.prompts.current) {
      // Keep the editor's welcome state, but still expose the empty index.
      renderExposure();
    }
  } catch (error) {
    console.error(error);
    showBootError(error);
  }
}

document.addEventListener("DOMContentLoaded", init);










