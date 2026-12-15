/* shorts-store — split from the former shorts.js. */
export const $ = (selector, root = document) => root.querySelector(selector);

export const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));

export const STATUS_LABELS = {
  draft: "待写脚本",
  scripted: "脚本已生成",
  frames: "画面制作中",
  videos: "视频制作中",
  composed: "已合成",
  ready: "发布包就绪",
  published: "已发布",
};

export const SHOT_LABELS = {
  pending: "未生成",
  image: "已有首帧",
  queued: "排队中",
  running: "生成中",
  succeeded: "已完成",
  failed: "失败",
};

export const state = {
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

export const PENDING_STATUS = new Set(["queued", "running"]);

export const STAGE_BY_TAB = { script: "script", shots: "generation", final: "delivery", publish: "delivery" };

export function escapeHtml(value) {
  return String(value == null ? "" : value)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

export function escapeAttr(value) {
  return escapeHtml(value);
}

export function text(value) {
  return String(value == null ? "" : value);
}

export function fmtTime(value) {
  if (!value) return "—";
  const raw = String(value);
  return raw.length >= 16 ? `${raw.slice(5, 10)} ${raw.slice(11, 16)}` : raw;
}

export function shotStatusLabel(status) {
  return SHOT_LABELS[status] || status || "未生成";
}

export function projectStatusLabel(status) {
  return STATUS_LABELS[status] || status || "草稿";
}

export function statusClass(status) {
  if (status === "succeeded") return "is-succeeded";
  if (status === "failed") return "is-failed";
  if (PENDING_STATUS.has(status)) return "is-running";
  return "";
}

export function toast(message, kind = "info") {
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

export async function api(path, options = {}) {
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

export async function copyText(value, label = "文案") {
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

export function projectById(id) {
  return state.projects.find((item) => String(item.id) === String(id)) || null;
}
