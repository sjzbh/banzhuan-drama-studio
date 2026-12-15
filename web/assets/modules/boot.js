/* boot module — split from the former app.js. Maintain this file directly. */
import { $, $$ } from "./utils.js";
import { refreshJobs, startJobWatch, state } from "./store.js";
import { hideBoot, refreshBootstrap, showBootError } from "./ui.js";
import { isLibraryView, loadPrompts, renderExposure, setView } from "./library.js";
import { ensureFlowTileGrips, installFlowTileClickSuppressor, restoreFlowSlots } from "./film.js";
import { bindEvents } from "./events.js";

export async function init() {
  bindEvents();
  document.getElementById("job-indicator")?.addEventListener("click", () => {
    void refreshJobs();
  });
  startJobWatch();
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
