/* voice module — split from the former app.js. Maintain this file directly. */
import { $, $$, copyText, escapeAttr, escapeHtml, pad } from "./utils.js";
import { TONE_AXES, TONE_FUNCTIONS, api, state } from "./store.js";
import { closeModal, confirmDialog, directorStyleLabel, filmTextReady, openModal, refreshStats, styleLabel, toast, tonePreset } from "./ui.js";
import { openSettings, selectCharacter, setView } from "./library.js";
import { filmPendingScenes, loadFilmEpisodes, noteFilmStage, renderFilm, setFlowCardOpen, syncFilmAnimaticState, syncFilmPrevisState, updateFilmChapterCount } from "./film.js";

export const VOICE_ENGINE_LABELS = {
  "doubao-api": "豆包音频",
  fake: "fake 占位",
  "index-tts": "IndexTTS",
  cosyvoice: "CosyVoice",
  "gpt-sovits": "GPT-SoVITS",
};

export const VOICE_CARD_HINTS = {
  "doubao-api": "有官方 speaker ID 就填 ID；没有就点「设计音色」，生成一段参考音频存成自建音色——两种都能用。",
  fake: "fake 出的是正弦波，只适合冒烟测试，不是配音。",
  "index-tts": "零样本克隆：参考音频要 vault 内 3–10 秒干声，转写可留空。",
  cosyvoice: "零样本克隆：参考音频要 vault 内 3–10 秒干声。",
  "gpt-sovits": "需要参考音频 + 它的逐字转写，两样都填才能用。",
};

export const VOICE_LINE_STATES = {
  ready: { label: "已配", tone: "ok" },
  draft: { label: "未配", tone: "idle" },
  stale: { label: "需重配", tone: "warn" },
  failed: { label: "失败", tone: "bad" },
  missing_voice: { label: "缺声音", tone: "bad" },
};

export const VOICE_PANEL_TABS = [
  { id: "lines", label: "逐句试听" },
  { id: "cards", label: "角色声音卡" },
  { id: "lock", label: "定稿" },
  { id: "qc", label: "质检与适配" },
];

export const VOICE_GAP_SECONDS = 0.12;

export function voiceEngineLabel(name) {
  return VOICE_ENGINE_LABELS[name] || name || "—";
}

export function voiceSeconds(value, digits = 1) {
  const number = Number(value || 0);
  return number > 0 ? `${number.toFixed(digits)}s` : "";
}

export function voiceClock(value) {
  if (!value) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  const pad = (number) => String(number).padStart(2, "0");
  return `${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

export function voicePlanLines(episode) {
  return Array.isArray(episode?.voicePlan?.lines) ? episode.voicePlan.lines : [];
}

export function voiceSceneMap(episode) {
  const map = new Map();
  for (const scene of episode?.scenes || []) {
    if (scene && !scene.trashed && scene.id !== undefined) map.set(String(scene.id), scene);
  }
  return map;
}

export function voiceStateOf(line) {
  return VOICE_LINE_STATES[line?.status] || { label: line?.status || "未知", tone: "idle" };
}

export function voiceLineSeconds(line, fitted = true) {
  const value = fitted
    ? (Number(line?.fitDuration) || Number(line?.duration) || 0)
    : (Number(line?.duration) || 0);
  return value > 0 ? value : 0;
}

export function voiceSceneNeed(lines, fitted = false) {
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

export function voiceCounts(lines) {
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

export function voiceJobLabel(job) {
  const done = Number(job?.done || 0);
  const total = Number(job?.total || 0);
  const speaker = job?.speaker ? ` · ${job.speaker}` : "";
  const eta = voiceEta(job);
  return `配音中 ${done}/${total}${speaker}${eta ? ` · ${eta}` : ""}${job?.stop ? " · 当前句完成后停止" : ""}`;
}

export function voiceEta(job) {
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

export const VOICE_GENDER_LABELS = { male: "男", female: "女", neutral: "中性", unknown: "未知", "": "" };

export const VOICE_AGE_LABELS = { child: "儿童", teen: "青少年", adult: "青年", middle: "中年", elder: "老年", "": "" };

export function voiceGenderLabel(value) {
  return VOICE_GENDER_LABELS[value] || value || "";
}

export function voiceLibraryEntries() {
  const list = state.settings?.voiceLibrary;
  return Array.isArray(list) ? list : [];
}

export function voiceRecommendVoice(card, character) {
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

export function voiceGenderFromPeople(people) {
  const text = (Array.isArray(people) ? people : []).join(" ");
  const male = /男性|男生|男童|少年|哥哥|弟弟|父亲|爸爸|老爷|少爷|男主/.test(text);
  const female = /女性|女生|女童|少女|姐姐|妹妹|母亲|妈妈|小姐|夫人|女主/.test(text);
  if (male && !female) return "male";
  if (female && !male) return "female";
  return "";
}

export function voicePanelCharacters(ctx) {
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

export function voiceEngineBadge(name, ctx) {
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

export function voiceLineUrl(ctx, lineId, options = {}) {
  const params = new URLSearchParams({ line: String(lineId || ""), t: String(Date.now()) });
  if (options.take) params.set("take", String(options.take));
  if (options.raw) params.set("raw", "1");
  return `/api/episodes/${encodeURIComponent(ctx.episode.id)}/voice/audio?${params.toString()}`;
}

export function voiceStopPlayback(ctx) {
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

export function voicePlayUrl(ctx, url, lineId) {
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

export function voicePlayQueue(ctx, items) {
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

export function voiceStatusBarHtml(ctx) {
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

export function voiceGroupStats(groupLines, sceneMap) {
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

export function voiceLineRowHtml(line, ctx, options = {}) {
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
        ${Array.isArray(line.segments) && line.segments.length > 1 ? `<button type="button" class="text-link" data-vp-action="refine" data-line="${escapeAttr(line.id)}" title="单句精修：按分段逐段合成再变速拼接，请求数 × 段数，只对这一句生效">精修</button>` : ""}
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

export function voiceGroups(ctx) {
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

export function voiceGroupLines(ctx, key) {
  return voiceGroups(ctx).find((group) => group.key === key)?.lines || [];
}

export function voiceLinesPaneHtml(ctx) {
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

export function voiceCardsPaneHtml(ctx) {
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

export function voiceQcPaneHtml(ctx) {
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

export function voicePlanChecks(episode) {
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

export function voiceLockPaneHtml(ctx) {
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

export function voiceActionsHtml(ctx) {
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

export function renderVoicePanel(layer, ctx) {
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

export function collectVoiceEdits(layer, ctx) {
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

export function collectCardRow(row, ctx) {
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

export function refreshVoiceDirty(layer, ctx) {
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

export function markVoiceDirty(event, layer, ctx) {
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

export async function voiceSaveCard(ctx, characterId) {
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

export async function voiceSavePerformance(ctx) {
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

export function voiceApplyEpisode(ctx, episode) {
  if (!episode) return;
  ctx.episode = episode;
  state.film.episode = episode;
}

export async function voiceFlushDirty(layer, ctx) {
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

export async function voicePreviewLine(layer, ctx, lineId, node, split = false) {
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
      body: { lineId, split: Boolean(split) },
    });
    voiceApplyEpisode(ctx, data.episode);
    renderVoicePanel(layer, ctx);
    voicePlayUrl(ctx, `${data.audioUrl}&t=${Date.now()}`, lineId);
    toast(split ? "单句精修完成，正在播放。" : "试配完成，正在播放（只合成了这一句）。", "success", 4000);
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

export async function voicePollJob(layer, ctx) {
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

export async function voiceAction(action, node, layer, ctx) {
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
      case "refine": {
        await voicePreviewLine(layer, ctx, node.dataset.line, node, true);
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

export function bindVoicePanel(layer, ctx) {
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

export function voicePresetSummary(ctx, label) {
  const row = (ctx.presets || []).find((preset) => preset.label === label);
  return row?.summary || "";
}

export function voiceVariantText(card) {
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

export function openVoiceCastModal(data) {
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

export async function openFilmVoice() {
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

export async function planFilmVoice() {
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

export function newFilmProject() {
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

export function filmToneValue() {
  const episode = state.film.episode;
  if (!episode) return null;
  const preset = tonePreset(episode.settings?.toneKey || "");
  return episode.tone || preset || null;
}

export function toneCurveSvg(rows) {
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

export function openFilmTone() {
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

export function syncFilmStoryboardFromDom() {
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

export function markFilmDirty() {
  if (!state.film.episode) return;
  state.film.dirty = true;
  const button = $("#film-save");
  if (button && !button.disabled) button.textContent = "保存分镜 *";
}

export async function saveFilmStoryboard(silent = false) {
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
    state.film.animatic = null;
    await syncFilmAnimaticState(episode.id);
    await syncFilmPrevisState(episode.id);
    state.film.dirty = false;
    renderFilm();
    if (!silent) toast("分镜已保存。", "success");
    return true;
  } catch (error) {
    toast(error.message, "error", 5000);
    return false;
  }
}

export async function updateFilmStyle(styleKey) {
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

export async function applyFilmStyle(episodeId, styleKey, label) {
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

export async function applyFilmStyleCascade(episodeId, styleKey, label) {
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

export async function replanFilmInPlace() {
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

export async function updateFilmDirectorStyle(directorStyle) {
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

export async function updateFilmGag(enabled) {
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

export async function analyzeFilmChapter() {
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

export async function viewFilmChapter(episodeId) {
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

export async function newFilmProjectFromChapter(episodeId) {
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

export async function splitFilmEpisode() {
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

export async function runFilmSplit(episodeId, episodes, seriesTitle) {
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

export async function replanFilmFromChapter() {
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

export async function runRestyleReplan(episode, styleKey, label, full) {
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

export async function generateFilmChain(chainId) {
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

export function pendingFilmCast() {
  const cast = state.film.episode?.cast || [];
  return cast
    .map((member, index) => ({ member, index }))
    .filter((item) => item.member.status !== "ready" || item.member.styleStale);
}

export async function prepareFilmCastMember(index, force = false) {
  const episode = state.film.episode;
  if (!episode) return;
  const data = await api(`/api/episodes/${encodeURIComponent(episode.id)}/cast/${index}/prepare`, {
    method: "POST",
    body: { force },
  });
  state.film.episode = data.episode;
}

export async function redoFilmCastMember(index) {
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

export function filmCastUndesigned(member) {
  if (String(member?.designStatus || "") === "placeholder") return true;
  const appearance = String(member?.appearance || "");
  return /原文未描写|原文尚未描写|待补/.test(appearance);
}

export async function prepareFilmCast() {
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

export function jumpToBeatShots(beatIndex) {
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

export async function runFilmAutomation() {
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

export async function openNarrativeModal() {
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

export async function openDirectorKb() {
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

export async function openQualityModal() {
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
    const spend = costs.spend || {};
    const videoCost = costs.video || {};
    const money = (value) => (value == null ? "—" : `¥${Number(value).toFixed(2)}`);
    const costLine = costs.events
      ? `<span>估算花费 <b>${money(spend.totalYuan)}</b></span><span>生成 <b>${Number(costs.generatedSeconds || 0).toFixed(1)}s</b></span><span>可用 <b>${Number(costs.usableSeconds || 0).toFixed(1)}s</b></span><span>元/可用秒 <b>${money(costs.yuanPerUsableSecond)}</b></span><span>每分钟 <b>${money(costs.yuanPerMinute)}</b></span><span>重抽 <b>${Number(videoCost.rerolls || 0)}</b> 次</span>`
      : "<span>还没有付费调用记录</span>";
    root.innerHTML = `
      <div class="quality-head">
        <div><span class="mini-label">EPISODE ${escapeHtml(episode.id || "")}</span><b>${escapeHtml(episode.title || "")}</b><small>${report ? `ERROR ${report.errors} · WARN ${report.warnings}` : "正在体检…"}</small></div>
        <div class="quality-actions"><select id="quality-mode"><option value="preflight"${mode === "preflight" ? " selected" : ""}>生成前 / PREFLIGHT</option><option value="delivery"${mode === "delivery" ? " selected" : ""}>交付 / DELIVERY</option></select><button type="button" class="button button-outline" id="quality-run">重新体检</button></div>
      </div>
      <div class="quality-gate-list">${gates.map((gate) => `<article class="quality-gate is-${gate.status}"><div><b>${escapeHtml(gate.label)}</b><small>${gate.errors ? `${gate.errors} 个错误` : gate.warnings ? `${gate.warnings} 个警告` : "通过"}</small></div><span>${gate.status === "pass" ? "PASS" : gate.status === "warn" ? "WARN" : "FAIL"}</span>${gate.issues.length ? `<ul>${gate.issues.slice(0, 8).map((issue) => `<li class="is-${issue.level}">${escapeHtml(issue.message)}</li>`).join("")}</ul>` : ""}</article>`).join("")}</div>
      <div class="quality-costs"><span class="mini-label">COST LEDGER / 成本报告</span><div>${Object.entries(totals).length ? Object.entries(totals).map(([kind, value]) => `<span><b>${value}</b> ${escapeHtml(kind)}</span>`).join("") : ""}${costLine}</div><small>金额按账本单价估算，可在设置 costPrices 覆盖；重抽=同一镜/段第 2 次起的生成。</small></div>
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
      const costs = await api(`/api/episodes/${encodeURIComponent(episode.id)}/costs`);
      state.qualityCosts = costs;
      render(layer);
    } catch (error) {
      toast(error.message || "门禁检查失败", "error", 6500);
    }
  };
  openModal({
    kicker: "QUALITY / P5",
    title: `质量门禁 · ${episode.title || episode.id}`,
    lede: "身份、项目、资产、画风、镜头契约、许可、连续性、时长、预演、表情、交付十一道门。错误阻断，警告可见但不拦。",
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

export function openKeyframeModal(sceneId) {
  const episode = state.film.episode;
  let scene = (episode?.scenes || []).find((item) => item.id === sceneId);
  if (!episode || !scene) return;
  const packState = { first: null, last: null };
  const refreshPackInfo = async (role, layer, { render = true } = {}) => {
    try {
      const info = await api(
        `/api/episodes/${encodeURIComponent(episode.id)}/scenes/${encodeURIComponent(scene.id)}/reference-pack?role=${encodeURIComponent(role)}`
      );
      packState[role] = info;
      if (info?.episode) {
        state.film.episode = info.episode;
        scene = (info.episode.scenes || []).find((item) => item.id === scene.id) || scene;
      }
      if (render) renderRoot(layer);
      return info;
    } catch (error) {
      return null;
    }
  };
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
    const refPackBlock = (role) => {
      const info = packState[role];
      const roleName = role === "last" ? "尾帧" : "首帧";
      if (!info) {
        return `<div class="keyframe-refpack"><div class="keyframe-refpack-head"><span class="mini-label">REFERENCE PACK / 参考包</span><small>${roleName}参考包读取中…</small></div></div>`;
      }
      const pack = info.pack || {};
      const slots = pack.slots || {};
      const budget = info.budget || {};
      const usage = budget.usage || {};
      const limits = budget.limits || {};
      const review = info.review || null;
      const stale = info.stale
        ? `<span class="mini-tag is-stale" title="${escapeAttr((info.changes || []).map((c) => `${c.slot}:${c.name || c.key || ""} ${c.change}`).join("；"))}">已漂移 ${(info.changes || []).length} 项</span>`
        : (info.stored ? `<span class="mini-tag is-ready">绑定一致</span>` : `<span class="mini-tag">未刷新保存</span>`);
      const identity = (slots.identity || []).map((item) => item.name).filter(Boolean).join("、") || "—";
      const outfit = (slots.outfit || []).map((item) => `${item.name}:${item.outfit || "缺服装锁定"}`).join("；") || "—";
      const loc = slots.location || {};
      const props = (slots.prop || []).map((item) => item.name).join("、") || "—";
      const style = slots.style || {};
      const negative = String(pack.negative || "").slice(0, 48);
      const notes = [...(pack.missing || []), ...(pack.warnings || [])]
        .map((item) => item?.message)
        .filter(Boolean)
        .slice(0, 3);
      const changes = info.stale && (info.changes || []).length
        ? `<small class="keyframe-refpack-warn">漂移：${escapeHtml((info.changes || []).slice(0, 4).map((c) => `${c.slot}·${c.name || c.key || ""} ${c.change}`).join("；"))}</small>`
        : "";
      const budgetText = `预算：图 ${usage.images || 0}/${limits.maxImages ?? "∞"} · 重抽 ${usage.rerolls || 0}/${limits.maxRerolls ?? 0} · ¥${Number(usage.costYuan || 0).toFixed(2)}${limits.limitYuan ? ` / ¥${Number(limits.limitYuan).toFixed(2)}` : ""}${budget.canReroll ? "" : " · 已用尽"}`;
      const reviewText = review
        ? `候选评审：${review.counts?.total || 0} 张 · A${review.counts?.A || 0}/B${review.counts?.B || 0}/C${review.counts?.C || 0}/F${review.counts?.F || 0} · VLM 过${review.vlm?.passed || 0}/警${review.vlm?.warned || 0}/否${review.vlm?.failed || 0} · 建议 ${review.recommendation?.action || "?"}${review.best ? `（${review.best.grade || "?"} ${review.best.imageId}）` : ""}`
        : "候选评审：尚未评审（复用 scoring 评分 + 可选 VLM 复查）";
      const recReasons = review?.recommendation?.reasons?.length
        ? `<small>${escapeHtml((review.recommendation.reasons || []).slice(0, 2).join("；"))}</small>`
        : "";
      const reviewProblems = review?.summary?.problems?.length
        ? `<small class="keyframe-refpack-warn">问题：${escapeHtml((review.summary.problems || []).slice(0, 3).join("；"))}</small>`
        : "";
      const disabled = budget.canReroll === false ? " disabled" : "";
      return `<div class="keyframe-refpack" data-refpack-role="${role}">
        <div class="keyframe-refpack-head">
          <span class="mini-label">REFERENCE PACK / 参考包 ${escapeHtml(pack.id || "")}</span>
          ${stale}<span class="mini-tag">${roleName}</span>
          <div class="keyframe-actions">
            <button type="button" class="text-link" data-refpack-refresh="${role}">刷新绑定</button>
            <button type="button" class="text-link" data-refpack-review="${role}">评审候选</button>
            <button type="button" class="text-link" data-refpack-reroll="${role}"${disabled}>按评审定向重抽</button>
          </div>
        </div>
        <div class="keyframe-refpack-slots">
          <small>身份：${escapeHtml(identity)}</small>
          <small>服装：${escapeHtml(outfit)}</small>
          <small>场景：${escapeHtml(loc.name || "—")}${loc.imageId ? "（有场景卡）" : "（缺场景图）"}</small>
          <small>道具：${escapeHtml(props)}</small>
          <small>画风：${escapeHtml(style.label || style.styleKey || "—")} v${escapeHtml(String(style.revision ?? ""))}</small>
          <small>反向：${escapeHtml(negative)}${negative.length >= 48 ? "…" : ""}</small>
        </div>
        ${notes.length ? `<small class="keyframe-refpack-warn">${escapeHtml(notes.join("；"))}</small>` : ""}
        ${changes}
        <small>${escapeHtml(budgetText)}</small>
        <small>${escapeHtml(reviewText)}</small>
        ${recReasons}${reviewProblems}
      </div>`;
    };
    const selectionTrace = (role) => {
      const rows = (scene.selectionHistory || []).filter((item) => item.role === role).slice(-3).reverse();
      if (!rows.length) return "";
      const text = rows.map((item) => `${item.source || "human"}${item.grade ? `·${item.grade}` : ""}${item.reviewVerdict ? `·VLM ${item.reviewVerdict}` : ""} ${item.imageId}${item.override ? "（改选）" : ""}`).join(" / ");
      return `<p class="field-hint">最近选择：${escapeHtml(text)}</p>`;
    };
    const grid = (list, role, selectedId) => list.length
      ? `<div class="keyframe-grid">${list.map((candidate) => {
          const review = candidate.review && typeof candidate.review === "object" ? candidate.review : {};
          const vision = review.vision && typeof review.vision === "object" ? review.vision : {};
          const sourceNote = candidate.source === "reroll"
            ? `重抽#${candidate.rerollRound || "?"}`
            : candidate.retryRound ? `自动重试#${candidate.retryRound}` : "";
          const badges = [
            review.grade ? `G${review.grade}` : "",
            vision.status === "ok" && vision.verdict ? `VLM ${vision.verdict}` : "",
            sourceNote,
          ].filter(Boolean).join(" · ");
          const problems = Array.isArray(review.problems) ? review.problems : [];
          const problemLine = problems.length
            ? `<small class="kf-problem" title="${escapeAttr(problems.join("；"))}">${escapeHtml(problems[0])}</small>`
            : "";
          return `<article class="keyframe-card${selectedId === candidate.imageId ? " is-selected" : ""}"><img src="${escapeAttr(candidate.thumbUrl || candidate.imageUrl || "")}" alt="${role === "last" ? "尾帧候选" : "首帧候选"}" loading="lazy"><div class="keyframe-meta"><span>SCORE ${Math.round(Number(candidate.score || 0) * 100)}%</span><small>${escapeHtml(candidate.scoreNote || "")}</small>${role === "last" && candidate.similarity != null ? `<small>与首帧 ${Math.round(Number(candidate.similarity) * 100)}%</small>` : ""}</div>${badges ? `<small class="kf-grade">${escapeHtml(badges)}</small>` : ""}${problemLine}<div class="keyframe-actions"><button type="button" class="text-link" data-keyframe-set="${escapeAttr(candidate.imageId)}" data-keyframe-role="${role}">${role === "last" ? "设为尾帧" : "设为首帧"}</button><button type="button" class="text-link" data-frame-candidate-delete="${escapeAttr(candidate.imageId)}" data-frame-candidate-role="${role}">删除</button></div></article>`;
        }).join("")}</div>`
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
        ${refPackBlock("first")}
        ${grid(firstCandidates, "first", scene.keyframeImageId)}
        ${selectionTrace("first")}
        <details><summary class="text-link">首帧提示词</summary><p class="field-hint">${escapeHtml(scene.keyframePrompt || "还没有生成过首帧提示词")}</p></details>
      </div>
      <div class="keyframe-frame-block">
        <div class="keyframe-toolbar"><div><span class="mini-label">LAST FRAME / 尾帧 · 落幅</span><small>画这一镜结束的一瞬（exitState）：动作已经完成、人物停在落幅位置</small></div>${lockedThumb(scene.lastFrameImageId, "尾帧")}${scene.needsLastFrame ? `<span class="mini-tag">这一镜起落幅跨度大，建议出尾帧</span>` : ""}</div>
        ${frameModeHint ? `<p class="field-hint">${escapeHtml(frameModeHint)}</p>` : ""}
        ${refPackBlock("last")}
        ${grid(lastCandidates, "last", scene.lastFrameImageId)}
        ${selectionTrace("last")}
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
      refreshPackInfo("first", layer, { render: false }).then(() => refreshPackInfo("last", layer, { render: true }));
      root.addEventListener("click", async (event) => {
        const packRefresh = event.target.closest("[data-refpack-refresh]");
        if (packRefresh) {
          const role = packRefresh.dataset.refpackRefresh || "first";
          packRefresh.disabled = true;
          try {
            const data = await api(
              `/api/episodes/${encodeURIComponent(episode.id)}/scenes/${encodeURIComponent(scene.id)}/reference-pack`,
              { method: "PUT", body: { role } }
            );
            packState[role] = data;
            if (data?.episode) {
              state.film.episode = data.episode;
              scene = (data.episode.scenes || []).find((item) => item.id === scene.id) || scene;
              renderFilm();
            }
            renderRoot(layer);
            toast("参考包绑定已刷新保存。", "success", 3500);
          } catch (error) {
            toast(error.message, "error", 6000);
            packRefresh.disabled = false;
          }
          return;
        }
        const packReview = event.target.closest("[data-refpack-review]");
        if (packReview) {
          const role = packReview.dataset.refpackReview || "first";
          const original = packReview.textContent;
          packReview.disabled = true;
          packReview.textContent = "评审中…";
          try {
            const data = await api(
              `/api/episodes/${encodeURIComponent(episode.id)}/scenes/${encodeURIComponent(scene.id)}/reference-pack/review`,
              { method: "POST", body: { role, runVlm: true, force: false } }
            );
            if (data?.episode) {
              state.film.episode = data.episode;
              scene = (data.episode.scenes || []).find((item) => item.id === scene.id) || scene;
            }
            packState[role] = {
              ...(packState[role] || {}),
              pack: data?.pack || packState[role]?.pack || null,
              stored: data?.pack || packState[role]?.stored || null,
              stale: false,
              changes: [],
              budget: data?.budget || packState[role]?.budget || null,
              review: data?.review || null,
            };
            renderFilm();
            renderRoot(layer);
            const review = data?.review || {};
            const best = review.best;
            const action = review.recommendation?.action || "";
            toast(
              best
                ? `评审完成：最优 ${best.grade || "?"}（${best.imageId}），建议 ${action}。`
                : `评审完成：${review.summary?.hasUsable ? "有可用候选" : "没有合格候选"}，建议 ${action}。`,
              best ? "success" : "info",
              6000
            );
          } catch (error) {
            toast(error.message, "error", 7000);
            packReview.disabled = false;
            packReview.textContent = original;
          }
          return;
        }
        const packReroll = event.target.closest("[data-refpack-reroll]");
        if (packReroll) {
          const role = packReroll.dataset.refpackReroll || "first";
          const budget = packState[role]?.budget || {};
          if (budget.canReroll === false) {
            toast("重抽预算或次数已用尽，请人工改选或调整设置。", "info", 6000);
            return;
          }
          const ok = window.confirm(
            `按评审问题对「${scene.title || scene.id}」的${role === "last" ? "尾帧" : "首帧"}定向重抽 2 张候选？\n` +
            "会消耗 Seedream 额度；只追加候选与修正记录，不覆盖已锁定的帧。"
          );
          if (!ok) return;
          const original = packReroll.textContent;
          packReroll.disabled = true;
          packReroll.textContent = "重抽中…";
          try {
            const data = await api(
              `/api/episodes/${encodeURIComponent(episode.id)}/scenes/${encodeURIComponent(scene.id)}/reference-pack/reroll`,
              { method: "POST", body: { role, count: 2, runVlm: true, force: false } }
            );
            if (data?.episode) {
              state.film.episode = data.episode;
              scene = (data.episode.scenes || []).find((item) => item.id === scene.id) || scene;
            }
            await refreshPackInfo(role, layer, { render: false });
            renderFilm();
            renderRoot(layer);
            if (data?.skipped === "review_passed") {
              toast("评审已通过，没有重抽（未消耗额度）。", "info", 5000);
            } else {
              toast(`已定向重抽 ${data?.generated || 0} 张候选（第 ${data?.round || "?"} 轮）。`, "success", 5500);
            }
          } catch (error) {
            toast(error.message, "error", 7000);
            packReroll.disabled = false;
            packReroll.textContent = original;
          }
          return;
        }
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
              body: { imageId: setButton.dataset.keyframeSet, role: setButton.dataset.keyframeRole || "first", source: "human" },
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

export function openFilmShotInspector(sceneId) {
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

export function openFilmDirectorEditor(beatIndex) {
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

export function openFilmBeatEditor(beatIndex) {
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

export async function scanFilmSources() {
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

export async function directFilmBeats() {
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

export async function redirectAllFilmBeats() {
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

export async function triageFilmBeats() {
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

export async function retriageFilmBeat(beatIndex) {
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

export async function redirectFilmBeat(beatIndex) {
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

export async function pollFilmScenesNow() {
  const episode = state.film.episode;
  if (!episode || state.film.busy || state.film.polling) return;
  if (!filmPendingScenes(episode).length) {
    toast("当前没有在生成中的镜头。", "info", 3000);
    return;
  }
  stopFilmPolling();
  await pollFilmSceneTasks();
}

export function toggleFilmVideoPreview(button) {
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

export async function rebreakFilmBeat(beatIndex) {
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

export async function rebreakAllFilmBeats() {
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

export async function breakdownFilmBeats() {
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

export async function setFilmScenesSelected(selected) {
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

export async function generateFilmScenes(scope = "all") {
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

export function stopFilmPolling() {
  if (state.film.pollTimer) {
    window.clearTimeout(state.film.pollTimer);
    state.film.pollTimer = null;
  }
}

export function scheduleFilmPoll(delay = 6000) {
  if (state.view !== "film" || !state.film.episode || !filmPendingScenes().length) return;
  if (state.film.pollTimer) return;
  state.film.pollTimer = window.setTimeout(pollFilmSceneTasks, delay);
}

export async function pollFilmSceneTasks() {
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

export async function scriptifyFilmScenes() {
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

export async function retryFilmScene(sceneId, force = false) {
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

export async function composeFilm() {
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

export async function openFilmCharacter(characterId) {
  if (!characterId) return;
  await setView("cast");
  await selectCharacter(characterId);
}
