// Full UI flow against an isolated app + fake Ark provider.
import fs from "node:fs";

const cdpBase = process.env.CDP_BASE || "http://127.0.0.1:9222";
const app = process.env.APP_URL || "http://127.0.0.1:8766/";
const outDir = process.env.OUT_DIR || "ui-flow-shots";
fs.mkdirSync(outDir, { recursive: true });

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const targets = await (await fetch(`${cdpBase}/json`)).json();
const target = targets.find((item) => item.type === "page");
const ws = new WebSocket(target.webSocketDebuggerUrl);
await new Promise((resolve, reject) => {
  ws.addEventListener("open", resolve, { once: true });
  ws.addEventListener("error", reject, { once: true });
});
let counter = 0;
const pending = new Map();
const errors = [];
ws.addEventListener("message", (event) => {
  const message = JSON.parse(event.data);
  if (message.id && pending.has(message.id)) {
    const { resolve, reject } = pending.get(message.id);
    pending.delete(message.id);
    if (message.error) reject(new Error(JSON.stringify(message.error)));
    else resolve(message.result);
  } else if (message.method === "Runtime.exceptionThrown") {
    errors.push(message.params.exceptionDetails?.text || "exception");
  } else if (message.method === "Log.entryAdded" && message.params?.entry?.level === "error") {
    errors.push(message.params.entry.text);
  }
});
function send(method, params = {}) {
  const id = ++counter;
  return new Promise((resolve, reject) => {
    pending.set(id, { resolve, reject });
    ws.send(JSON.stringify({ id, method, params }));
  });
}
async function evaluate(expression) {
  const result = await send("Runtime.evaluate", { expression, awaitPromise: true, returnByValue: true, userGesture: true });
  if (result.exceptionDetails) throw new Error(result.exceptionDetails.text || "eval failed");
  return result.result?.value;
}
async function shot(name) {
  const result = await send("Page.captureScreenshot", { format: "png", captureBeyondViewport: false });
  fs.writeFileSync(`${outDir}/${name}.png`, Buffer.from(result.data, "base64"));
}
async function waitFor(expression, timeout = 15000, interval = 200) {
  const start = Date.now();
  while (Date.now() - start < timeout) {
    if (await evaluate(expression)) return true;
    await sleep(interval);
  }
  throw new Error(`Timed out: ${expression}`);
}
async function type(selector, value) {
  await evaluate(`(() => {
    const el = document.querySelector(${JSON.stringify(selector)});
    if (!el) throw new Error('missing ' + ${JSON.stringify(selector)});
    const proto = el instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    const setter = Object.getOwnPropertyDescriptor(proto, 'value').set;
    setter.call(el, ${JSON.stringify(value)});
    el.dispatchEvent(new Event('input', { bubbles: true }));
  })()`);
}
async function click(selector) {
  await evaluate(`(() => {
    const el = document.querySelector(${JSON.stringify(selector)});
    if (!el) throw new Error('missing click target ' + ${JSON.stringify(selector)});
    el.click();
  })()`);
}

await send("Page.enable");
await send("Runtime.enable");
await send("Log.enable");
await send("Emulation.setDeviceMetricsOverride", { width: 1920, height: 1080, deviceScaleFactor: 1, mobile: false });
await send("Page.navigate", { url: app });
await sleep(3500);
await shot("flow-01-desk");

// Search; auto-selection should follow the first hit.
await type("#desk-search", "雨夜 霓虹 女性青年");
await waitFor(`document.querySelectorAll('.result-card').length > 0 && document.querySelector('.result-card.is-active')`, 10000);
await sleep(600);
const searchState = await evaluate(`({
  total: document.querySelector('#desk-result-count').textContent,
  title: document.querySelector('#ed-title').value,
  activeId: document.querySelector('.result-card.is-active')?.dataset.promptId
})`);
await shot("flow-02-search");

// Add a facet filter.
await click('[data-facet-action="toggle"][data-dimension="情绪"][data-value="孤独"]');
await sleep(1000);
const filterState = await evaluate(`({
  total: document.querySelector('#desk-result-count').textContent,
  activeFilters: [...document.querySelectorAll('#desk-active-filters .active-filter')].map((el) => el.textContent.trim()),
  title: document.querySelector('#ed-title').value
})`);
await shot("flow-03-filter");

// Edit and let autosave run.
const originalText = await evaluate(`document.querySelector('#ed-prompt').value`);
await type("#ed-prompt", originalText + "\n\n自动化测试追加：雨后灯光落在湿漉漉的柏油路上。");
await sleep(2400);
const saveText = await evaluate(`document.querySelector('#save-state').textContent.trim()`);
await shot("flow-04-autosave");

// Toggle one category via the picker.
await click('#btn-add-category');
await sleep(400);
await click('[data-cat-dimension="年代"][data-cat-value="复古"]');
await sleep(250);
await click('[data-cat-close]');
await sleep(2300);
const promptId = await evaluate(`document.querySelector('.result-card.is-active')?.dataset.promptId`);
const detailAfterEdit = await (await fetch(`${app}api/prompts/${promptId}`)).json();
const edited = detailAfterEdit.prompt;

// New prompt flow.
await click("#new-prompt-btn");
await waitFor(`document.querySelector('#ed-title') && document.querySelector('#ed-title').value === '未命名提示词'`, 12000);
await type("#ed-title", "UI 自动化测试 · 温室来信");
await type("#ed-prompt", "水彩绘本风格，玻璃温室里一位女性青年在整理苔藓，晨雾从窗缝进入，画面留白，安静温柔。");
await sleep(2200);
await click("#btn-add-category");
await sleep(300);
await click('[data-cat-dimension="人群"][data-cat-value="女性青年"]');
await click('[data-cat-dimension="画风"][data-cat-value="水彩绘本"]');
await click('[data-cat-close]');
await sleep(2200);
const newPromptState = await evaluate(`({ title: document.querySelector('#ed-title').value, save: document.querySelector('#save-state').textContent.trim() })`);
await shot("flow-05-new-prompt");

// Generate an image. Fake Ark returns a solid local PNG.
await click("#btn-generate");
await waitFor(`document.querySelector('#gen-status')?.textContent.includes('已归档') || document.querySelector('#gen-status')?.classList.contains('is-error')`, 30000);
await sleep(1000);
const imageState = await evaluate(`({
  status: document.querySelector('#gen-status').textContent.trim(),
  images: document.querySelectorAll('#linked-images .mini-frame').length,
  source: document.querySelector('#exposure-caption')?.textContent.trim()
})`);
await shot("flow-06-generated-image");

// Generate a video from the first frame.
await click("#btn-seedance");
await waitFor(`!!document.querySelector('#seedance-start')`, 8000);
await sleep(300);
await click("#seedance-start");
await waitFor(`!!document.querySelector('#seedance-task .task-status')`, 8000);
await shot("flow-07-video-running");
await waitFor(`document.querySelector('#seedance-task')?.textContent.includes('已完成')`, 30000);
await sleep(800);
const videoState = await evaluate(`({
  text: document.querySelector('#seedance-task')?.textContent.trim().slice(0, 180),
  hasVideo: !!document.querySelector('#seedance-task video')
})`);
await shot("flow-08-video-done");

// Close and delete the test prompt.
await click('[data-modal-close]');
await sleep(500);
await click("#btn-delete");
await waitFor(`!!document.querySelector('#confirm-yes')`, 4000);
await click("#confirm-yes");
await sleep(1600);
const deleteState = await evaluate(`({
  title: document.querySelector('#ed-title')?.value,
  activeCards: document.querySelectorAll('.result-card').length,
  toast: document.querySelector('.toast')?.textContent || ''
})`);

const listState = await evaluate(`({
  resultTotal: document.querySelector('#desk-result-count').textContent,
  facets: document.querySelectorAll('.facet-group').length,
  editorTitle: document.querySelector('#ed-title')?.value,
  saveText: document.querySelector('#save-state').textContent.trim(),
  scrollWidth: document.documentElement.scrollWidth
})`);

// Archive → open linked prompt → must land on the same prompt in the desk.
await click('.view-tab[data-view="archive"]');
await waitFor(`document.querySelectorAll('.contact-card').length > 0`, 10000);
await sleep(600);
await click('[data-image-id="i0001"]');
await waitFor(`!!document.querySelector('[data-detail-action="open-prompt"]')`, 8000);
await sleep(500);
await shot("flow-09-archive-detail");
const archivePromptTitle = await evaluate(`document.querySelector('.detail-heading h2')?.textContent || ''`);
await click('[data-detail-action="open-prompt"]');
await sleep(1200);
const crossViewState = await evaluate(`({
  deskActive: document.querySelector('#view-desk').classList.contains('is-active'),
  title: document.querySelector('#ed-title')?.value,
  archiveTitle: ${JSON.stringify(archivePromptTitle)}
})`);
await shot("flow-10-cross-view");

console.log(JSON.stringify({
  searchState,
  filterState,
  saveText,
  editedApi: {
    appended: edited.prompt.includes("自动化测试追加"),
    categories: edited.prompt ? detailAfterEdit.prompt.categories : null,
    updated: detailAfterEdit.prompt.updated,
  },
  newPromptState,
  imageState,
  videoState,
  deleteState,
  listState,
  crossViewState,
  errors,
}, null, 2));
ws.close();
