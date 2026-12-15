/* utils module — split from the former app.js. Maintain this file directly. */
export const $ = (selector, root = document) => root.querySelector(selector);

export const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));

export function pad(value, length = 2) {
  return String(value ?? 0).padStart(length, "0");
}

export function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

export function escapeAttr(value) {
  return escapeHtml(value);
}

export function debounce(fn, wait = 200) {
  let timer = null;
  return (...args) => {
    window.clearTimeout(timer);
    timer = window.setTimeout(() => fn(...args), wait);
  };
}

export function formatDate(value, withTime = true) {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value);
  const base = `${date.getFullYear()}.${pad(date.getMonth() + 1)}.${pad(date.getDate())}`;
  return withTime ? `${base} ${pad(date.getHours())}:${pad(date.getMinutes())}` : base;
}

export function formatClock() {
  const now = new Date();
  return `${pad(now.getHours())}:${pad(now.getMinutes())}`;
}

export function relativeTime(value) {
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

export function clamp(value, min, max) {
  return Math.min(max, Math.max(min, value));
}

export function firstCategory(item, dimension) {
  return item?.categories?.[dimension]?.[0] || "";
}

export function categoryLine(item, dimensions = ["画风", "人群", "镜头"]) {
  const values = dimensions.map((dimension) => firstCategory(item, dimension)).filter(Boolean);
  return values.join(" · ");
}

export function categoryChips(categories, limit = 99) {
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

export function copyText(text) {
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

export function tokenEstimate(text) {
  const chinese = (text.match(/[\u3400-\u4dbf\u4e00-\u9fff]/g) || []).length;
  const english = (text.match(/[A-Za-z]+/g) || []).length;
  const punctuation = (text.match(/[^\sA-Za-z0-9\u3400-\u4dbf\u4e00-\u9fff]/g) || []).length;
  return Math.round(chinese * 0.78 + english * 1.3 + punctuation * 0.25);
}

export function setBusy(button, busy, label) {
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
