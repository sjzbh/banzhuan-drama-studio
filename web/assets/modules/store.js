/* store module — split from the former app.js. Maintain this file directly. */
export async function api(path, options = {}) {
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

export const state = {
  view: "desk",
  libraryTab: "desk",
  jobs: {
    items: [],
    summary: null,
    loading: false,
    timer: null,
    lastError: "",
  },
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
    animatic: null,
    animaticBusy: false,
    previs: null,
    previsBusy: false,
    previsControl: { sceneId: "", busy: false, signature: "" },
    worldVideo: null,
    worldVideoBusy: false,
    worldVideoTimer: null,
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

// ---------------------------------------------------------------------------
// persistent job status (registry.sqlite -> /api/jobs)
// ---------------------------------------------------------------------------
const JOB_STATUS_LABELS = {
  queued: "排队",
  running: "收片中",
  succeeded: "完成",
  failed: "失败",
  cancelled: "已取消",
};

export function jobStatusLabel(status) {
  return JOB_STATUS_LABELS[String(status || "").toLowerCase()] || String(status || "未知");
}

export function renderJobIndicator() {
  const node = typeof document === "undefined" ? null : document.getElementById("job-indicator");
  if (!node) return;
  const summary = state.jobs.summary || {};
  const counts = summary.counts || {};
  const pending = Number(summary.pending || 0);
  const failed = Number(counts.failed || 0);
  const running = Number(counts.running || 0);
  const queued = Number(counts.queued || 0);
  let text = "任务 空闲";
  if (state.jobs.loading && !state.jobs.summary) text = "任务 …";
  else if (pending) text = `任务 收片中 ${pending}`;
  else if (failed) text = `任务 失败 ${failed}`;
  else if (state.jobs.lastError) text = "任务 离线";
  node.textContent = text;
  node.classList.toggle("has-pending", pending > 0);
  node.classList.toggle("has-error", failed > 0 && pending === 0);
  node.classList.toggle("is-offline", !pending && !failed && Boolean(state.jobs.lastError));
  const lines = [
    `持久任务：排队 ${queued} · 收片中 ${running} · 失败 ${failed}` +
      (state.jobs.lastError ? ` · 状态读取失败：${state.jobs.lastError}` : ""),
  ];
  for (const job of (state.jobs.items || []).slice(0, 8)) {
    const kind = String(job.kind || "").replace("library_video", "库视频")
      .replace("episode_scene", "分镜视频")
      .replace("short_video", "短视频");
    lines.push(
      `${job.job_id || ""} · ${kind} · ${jobStatusLabel(job.status)}` +
        (job.error ? ` · ${String(job.error).slice(0, 120)}` : ""),
    );
  }
  node.title = lines.join("\n");
}

export async function refreshJobs({ limit = 20 } = {}) {
  if (state.jobs.loading) return state.jobs;
  state.jobs.loading = true;
  try {
    const data = await api(`/api/jobs?limit=${Math.max(1, Math.min(50, Number(limit) || 20))}`);
    state.jobs.items = Array.isArray(data.jobs) ? data.jobs : [];
    state.jobs.summary = data.summary || null;
    state.jobs.lastError = "";
    window.dispatchEvent(new CustomEvent("banzhuan:jobs", { detail: data }));
  } catch (error) {
    state.jobs.lastError = String(error?.message || error || "unknown");
  } finally {
    state.jobs.loading = false;
    renderJobIndicator();
  }
  return state.jobs;
}

export function startJobWatch(intervalMs = 5000) {
  if (typeof window === "undefined") return null;
  if (state.jobs.timer) window.clearInterval(state.jobs.timer);
  renderJobIndicator();
  void refreshJobs();
  state.jobs.timer = window.setInterval(() => {
    if (!document.hidden) void refreshJobs();
  }, Math.max(2000, Number(intervalMs) || 5000));
  return state.jobs.timer;
}

export const ASPECT_TO_SIZE = {
  "1:1": "2048x2048",
  "3:4": "1728x2304",
  "4:3": "2304x1728",
  "16:9": "2560x1440",
  "9:16": "1440x2560",
};

export const SEEDREAM_55_MODEL = "doubao-seedream-5-5-261028";

export const IMG2IMG_STYLE = { key: "original", label: "原图画风" };

export const IMG2IMG_STYLE_NOTE = "只用于图生图：不追加预设画风，线条、上色、材质、光影全部跟随参考图。";

export const TONE_AXES = [
  { key: "bright", label: "明暗", low: "阴郁", high: "明亮" },
  { key: "energy", label: "能量", low: "静", high: "动" },
  { key: "control", label: "控制", low: "退让", high: "压迫" },
  { key: "warmth", label: "温度", low: "冷", high: "暖" },
  { key: "weight", label: "重量", low: "轻", high: "重" },
  { key: "stylization", label: "表演", low: "收着", high: "夸张" },
];

export const TONE_FUNCTIONS = ["建立", "升级", "揭示", "爆发", "喘息", "收束", "钩子"];

export const SOURCE_LABEL = {
  seedream: "SEEDREAM",
  upload: "UPLOAD",
  placeholder: "SAMPLE / 占位",
  seedance: "SEEDANCE",
};

export const STATUS_LABEL = {
  queued: "排队中",
  running: "生成中",
  succeeded: "已完成",
  failed: "生成失败",
  expired: "任务过期",
};
