/* events module — split from the former app.js. Maintain this file directly. */
import { $, $$, clamp, copyText, debounce } from "./utils.js";
import { state } from "./store.js";
import { closeModal, toast } from "./ui.js";
import { CAST_FIELD_MAP, addCharacterTags, addTags, addTaxonomyValue, autoGrowPrompt, bindPackEvents, cleanCharacterStyleWords, clearAllFilters, clearLibrarySearch, closeCategoryPopover, closeFilterDrawer, copyCharacterDescription, createCharacter, createCharacterWithReference, createPrompt, createPromptFromCharacter, currentReferenceImage, deleteArchiveImage, deleteCharacter, deleteCurrentPrompt, fillCastBaseLook, generateImage, handleFileSelected, isLibraryView, loadCharacters, loadImages, loadPrompts, markArchivePromptDirty, markCastDirty, markDirty, openAddDimensionModal, openCategoryPopover, openCharacterBible, openCharacterById, openCharacterFromPrompt, openCharacterImageGenerator, openCharacterImagePicker, openCharacterLab, openCharacterLookGenerator, openCharacterPromptPicker, openCharacterVideoGenerator, openFilePicker, openFilterDrawer, openImageLightbox, openPromptFromCharacter, openRegistryModal, openSeedanceModal, openSettings, openStyleBibleModal, rebuildIndex, removeCategory, removeCharacterTag, removeFilter, removeFlag, removeTag, renderCastPeopleFilters, renderExposure, renderFacetGroups, saveArchivePrompt, saveCurrentCharacter, saveCurrentPrompt, searchLibraryAssets, selectCharacter, selectImage, selectPrompt, setView, splitFilterKey, splitLegacyLook, stateFor, toggleArchiveFavorite, toggleCategory, toggleCharacterFavorite, toggleCharacterPeople, toggleFacet, toggleFacetExpanded, togglePromptFavorite, toggleRag, updatePromptCounts, updateQuickFilters } from "./library.js";
import { addFilmAnimaticComment, addFilmPrevisControlRow, applyAssetToCharacter, attachFilmGraphicLayer, bindFilmFileDrop, bringFlowWindowToFront, buildSeason, cancelSeason, clearFilmAnimaticConfirm, clearFilmScenePrevis, closeFilmCastAdd, deleteFilmAnimaticComment, closeFlowWindow, confirmFilmAnimatic, copyFilmChapter, copySourceText, deleteAsset, detachFilmGraphicLayer, exportFilmAnimatic, generateFilmAnimatic, generateFilmWorldVideo, generateLocationScene, generateMissingWorldAssets, importSourceFiles, mapTake, newAsset, openAsset, openAssetImagePicker, openEpisodeChapter, openFilmCastAdd, openFilmCastLook, openFilmEpisode, openFilmPrevis, openFilmWorldEditor, openFilmWorldPrevis, openFlowWindow, openSeasonEpisode, openSourceChapter, openSourceSeason, primaryTake, removeFilmCastMember, renderAssetDetail, renderAssets, renderFilm, renderFilmStagebar, renderFlowCards, renderSource, renderSourceFiles, reorderScenes, resetFlowSlots, restoreTrash, reviewFilmAnimatic, saveAsset, saveFilmAnimaticTimeline, saveFilmScenePrevis, scheduleFlowLayoutSync, setFilmAnimaticRequire, setFilmAudio, setFilmResolution, snapFlowWindowTo, startAssetSearch, startFlowWindowDrag, startSeasonScan, stopFilmPrevis, stopFilmWorldPrevis, stopFilmWorldVideo, submitFilmCastAdd, toggleFlowWindowMax, trashScene, trashTake, updateFilmChapterCount } from "./film.js";
import { analyzeFilmChapter, breakdownFilmBeats, composeFilm, directFilmBeats, generateFilmChain, generateFilmScenes, jumpToBeatShots, markFilmDirty, newFilmProject, newFilmProjectFromChapter, openDirectorKb, openFilmBeatEditor, openFilmCharacter, openFilmDirectorEditor, openFilmShotInspector, openFilmTone, openFilmVoice, openKeyframeModal, openNarrativeModal, openQualityModal, planFilmVoice, pollFilmScenesNow, prepareFilmCast, rebreakAllFilmBeats, rebreakFilmBeat, redirectAllFilmBeats, redirectFilmBeat, redoFilmCastMember, replanFilmFromChapter, replanFilmInPlace, retriageFilmBeat, retryFilmScene, runFilmAutomation, saveFilmStoryboard, scanFilmSources, scriptifyFilmScenes, setFilmScenesSelected, splitFilmEpisode, syncFilmStoryboardFromDom, toggleFilmVideoPreview, triageFilmBeats, updateFilmDirectorStyle, updateFilmGag, updateFilmStyle, viewFilmChapter } from "./voice.js";
import { bindLora, ensureWorkbench, loadPoses, loraStrength, openFilmCastPicker, openLoraPicker, openPoseGenerate, openScenePosePicker, runWorkbenchAction, unmountLora } from "./workbench.js";

export const debouncedPromptSearch = debounce(() => loadPrompts(), 230);

export const debouncedImageSearch = debounce(() => loadImages(), 230);

export const debouncedCastSearch = debounce(() => loadCharacters(), 250);

export function bindEvents() {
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
  $("#film-animatic-generate")?.addEventListener("click", generateFilmAnimatic);
  $("#film-previs-open")?.addEventListener("click", () => openFilmPrevis(false));
  $("#film-previs-rebuild")?.addEventListener("click", () => openFilmPrevis(true));
  $("#film-previs-stop")?.addEventListener("click", stopFilmPrevis);
  $("#film-previs-world-open")?.addEventListener("click", () => openFilmWorldPrevis(false));
  $("#film-previs-world-rebuild")?.addEventListener("click", () => openFilmWorldPrevis(true));
  $("#film-previs-world-stop")?.addEventListener("click", stopFilmWorldPrevis);
  $("#film-previs-control-scene")?.addEventListener("change", (event) => {
    const value = String(event.target.value || "");
    if (!state.film.previsControl) state.film.previsControl = { sceneId: "", busy: false, signature: "" };
    state.film.previsControl.sceneId = value;
    state.film.previsControl.signature = "";
    renderFlowCards(state.film.episode);
  });
  $("#film-previs-control-save")?.addEventListener("click", saveFilmScenePrevis);
  $("#film-previs-control-clear")?.addEventListener("click", clearFilmScenePrevis);
  $("#film-previs-control-fields")?.addEventListener("click", (event) => {
    const removeBtn = event.target.closest("[data-previs-remove]");
    if (removeBtn) {
      removeBtn.closest(".film-previs-row")?.remove();
      return;
    }
    const addBtn = event.target.closest("[data-previs-add]");
    if (addBtn) addFilmPrevisControlRow(addBtn.dataset.previsAdd || "");
  });
  $("#film-world-video-generate")?.addEventListener("click", generateFilmWorldVideo);
  $("#film-world-video-stop")?.addEventListener("click", stopFilmWorldVideo);
  $("#film-animatic-confirm")?.addEventListener("click", confirmFilmAnimatic);
  $("#film-animatic-unconfirm")?.addEventListener("click", clearFilmAnimaticConfirm);
  $("#film-animatic-require")?.addEventListener("change", (event) => setFilmAnimaticRequire(event.target.checked));
  $("#film-animatic-comment-add")?.addEventListener("click", addFilmAnimaticComment);
  $("#film-animatic-export")?.addEventListener("click", exportFilmAnimatic);
  $("#film-animatic-timeline")?.addEventListener("change", (event) => {
    const input = event.target.closest(".film-animatic-duration, .film-animatic-motion, .film-animatic-transition");
    if (!input) return;
    const sceneId = input.dataset.sceneId || "";
    if (!sceneId) return;
    if (input.classList.contains("film-animatic-duration")) {
      const raw = String(input.value || "").trim();
      if (!raw) {
        saveFilmAnimaticTimeline({ durations: { [sceneId]: null } });
        return;
      }
      const seconds = Number(raw);
      if (!Number.isFinite(seconds) || seconds < 0.1 || seconds > 600) {
        toast("镜头时长必须在 0.1–600 秒之间。", "error", 4500);
        input.value = input.defaultValue;
        return;
      }
      saveFilmAnimaticTimeline({ durations: { [sceneId]: Math.round(seconds * 1000) / 1000 } });
      return;
    }
    if (input.classList.contains("film-animatic-motion")) {
      saveFilmAnimaticTimeline({ moves: { [sceneId]: input.value || null } });
      return;
    }
    saveFilmAnimaticTimeline({ transitions: { [sceneId]: input.value || null } });
  });
  $("#film-animatic-comments")?.addEventListener("click", (event) => {
    const button = event.target.closest("[data-animatic-comment-delete]");
    if (button) deleteFilmAnimaticComment(button.dataset.animaticCommentDelete || "");
  });
  $("#film-animatic-review-actions")?.addEventListener("click", (event) => {
    const button = event.target.closest("[data-animatic-review]");
    if (button) reviewFilmAnimatic(button.dataset.animaticReview || "");
  });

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

export function handleQuickFilter(scope, quick) {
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

export function handleFacetClick(event, scope) {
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

export function handleActiveFilterClick(event, scope) {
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

export function resetPromptSearch() {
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

export function resetArchiveSearch() {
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

export function handleCastDetailClick(event) {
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

export function handleArchiveDetailClick(event) {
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

export function handleGlobalKeydown(event) {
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
