import "./modules/utils.js";
import "./modules/store.js";
import "./modules/ui.js";
import "./modules/library.js";
import "./modules/film.js";
import "./modules/voice.js";
import "./modules/events.js";
import "./modules/workbench.js";
import { init } from "./modules/boot.js";

document.addEventListener("DOMContentLoaded", init);
