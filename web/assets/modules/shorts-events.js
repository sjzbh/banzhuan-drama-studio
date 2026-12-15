/* shorts-events — split from the former shorts.js. */
import { $, PENDING_STATUS, api, copyText, escapeAttr, escapeHtml, projectById, state, text, toast } from "./shorts-store.js";
import { currentPreflight, invalidatePreflight, loadPreflight, openProject, preflightCounts, preflightPill, refreshCosts, renderChannelChip, renderIssueList, renderProjectList, renderWork, showEmpty, stageForTab } from "./shorts-ui.js";

export function bindEvents() {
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

export function onFieldInput(event) {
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

export async function handleAction(action, element, event) {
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

export async function createProject() {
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

export async function deleteProject(id) {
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

export async function refreshProjects() {
  const data = await api("/api/shorts");
  state.projects = Array.isArray(data.items) ? data.items : [];
  renderProjectList();
}

export function projectPayload() {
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

export function markDirty() {
  state.dirty = true;
  state.editVersion += 1;
  invalidatePreflight();
  clearTimeout(state.saveTimer);
  state.saveTimer = setTimeout(() => saveProject(true), 950);
}

export async function saveProject(silent = true) {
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

export async function flushSave() {
  if (!state.project) return;
  clearTimeout(state.saveTimer);
  if (!state.dirty) return;
  await saveProject(true);
  if (state.dirty) await saveProject(true);
}

export function setBusy(flag) {
  state.busy = flag;
  document.body.classList.toggle("is-busy", flag);
}

export async function generateScript() {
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

export async function openShortsCharacterPicker() {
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

export async function openShortsCastReferencePicker(castId) {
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

export async function addCast() {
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

export async function gachaCast(castId) {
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

export async function selectCast(castId, imageId) {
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

export async function deleteCast(castId) {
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

export async function generateShotImage(shotId, count = 1) {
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

export async function reviewShotImage(shotId) {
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

export async function approveShotReview(shotId) {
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

export function openImageOptions(shotId) {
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

export async function selectShotImage(shotId, imageId) {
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

export async function changeTake(action, shotId, takeId) {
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

export async function openCheckModal() {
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

export async function generateShotVideo(shotId) {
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

export async function generateAllImages() {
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

export async function generateAllVideos() {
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

export function setBatchStatus(message) {
  const el = $("#batch-status");
  if (el) el.textContent = message;
}

export async function pollNow(manual = false) {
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

export function schedulePoll(delay = 3500) {
  clearTimeout(state.pollTimer);
  if (!state.project) return;
  const pending = (state.project.shots || []).some((shot) => PENDING_STATUS.has(shot.status));
  if (!pending) return;
  state.pollTimer = setTimeout(() => pollNow(false), delay);
}

export async function composeProject() {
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

export async function preparePackage(showToast = false) {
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

export async function refreshPublishStatus() {
  const data = await api("/api/publish/status");
  state.publishStatus = data;
  return data;
}

export async function startBilibiliLogin() {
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

export function renderQr(url) {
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

export function pollBilibiliLogin(key) {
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

export function updateLoginState(kind, title, detail) {
  const box = $("#login-state");
  if (!box) return;
  box.className = `shorts-qr-state${kind === "ok" ? " is-ok" : kind === "error" || kind === "expired" ? " is-error" : ""}`;
  box.innerHTML = `<b>${escapeHtml(title)}</b><span>${escapeHtml(detail)}</span>`;
}

export async function publishBilibili() {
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

export async function douyinOpenFlow() {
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

export async function saveDouyinToken() {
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

export async function publishDouyinApi() {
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

export function openModal({ kicker = "ACTION", title = "操作", body = "", foot = "" }) {
  const layer = $("#modal-layer");
  if (!layer) return;
  $("#modal-kicker").textContent = kicker;
  $("#modal-title").textContent = title;
  $("#modal-body").innerHTML = body;
  $("#modal-foot").innerHTML = foot;
  layer.hidden = false;
  document.body.classList.add("shorts-modal-open");
}

export function closeModal() {
  const layer = $("#modal-layer");
  if (!layer) return;
  layer.hidden = true;
  document.body.classList.remove("shorts-modal-open");
  clearInterval(state.loginTimer);
  state.loginTimer = null;
}

export function showWorkingModal(title, detail) {
  openModal({
    kicker: "WORKING",
    title,
    body: `<div class="shorts-working"><span class="shorts-spinner"></span><span>${escapeHtml(detail)}</span></div>`,
    foot: '<span class="spacer"></span><button class="button button-ghost" type="button" data-close-modal="1">收起</button>',
  });
}
