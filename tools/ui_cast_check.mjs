// Character card UI flow against an isolated app on :8767.
import fs from "node:fs";
const cdp = "http://127.0.0.1:9222";
const app = process.env.APP_URL || "http://127.0.0.1:8767/";
const outDir = process.env.OUT_DIR || "ui-cast-shots";
fs.mkdirSync(outDir, { recursive: true });
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const targets = await (await fetch(`${cdp}/json`)).json();
const target = targets.find((t) => t.type === "page");
const ws = new WebSocket(target.webSocketDebuggerUrl);
await new Promise((resolve, reject) => { ws.addEventListener("open", resolve, { once: true }); ws.addEventListener("error", reject, { once: true }); });
let id = 0;
const pending = new Map();
const errors = [];
ws.addEventListener("message", (event) => {
  const msg = JSON.parse(event.data);
  if (msg.id && pending.has(msg.id)) {
    const { resolve, reject } = pending.get(msg.id);
    pending.delete(msg.id);
    msg.error ? reject(new Error(JSON.stringify(msg.error))) : resolve(msg.result);
  } else if (msg.method === "Runtime.exceptionThrown") {
    errors.push(msg.params.exceptionDetails?.text || "runtime exception");
  } else if (msg.method === "Log.entryAdded" && msg.params?.entry?.level === "error") {
    errors.push(msg.params.entry.text);
  }
});
const send = (method, params = {}) => new Promise((resolve, reject) => {
  const mid = ++id;
  pending.set(mid, { resolve, reject });
  ws.send(JSON.stringify({ id: mid, method, params }));
});
async function evaluate(expression) {
  const result = await send("Runtime.evaluate", { expression, awaitPromise: true, returnByValue: true, userGesture: true });
  if (result.exceptionDetails) throw new Error(result.exceptionDetails.text || "eval failed");
  return result.result?.value;
}
async function shot(name) {
  const result = await send("Page.captureScreenshot", { format: "png", captureBeyondViewport: false });
  fs.writeFileSync(`${outDir}/${name}.png`, Buffer.from(result.data, "base64"));
}
async function waitFor(expression, timeout = 12000) {
  const started = Date.now();
  while (Date.now() - started < timeout) {
    if (await evaluate(expression)) return true;
    await sleep(180);
  }
  throw new Error(`Timed out: ${expression}`);
}
async function click(selector) {
  await evaluate(`(() => { const el = document.querySelector(${JSON.stringify(selector)}); if (!el) throw new Error('missing ' + ${JSON.stringify(selector)}); el.click(); })()`);
}
async function type(selector, value) {
  await evaluate(`(() => {
    const el = document.querySelector(${JSON.stringify(selector)});
    if (!el) throw new Error('missing ' + ${JSON.stringify(selector)});
    const proto = el instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, ${JSON.stringify(value)});
    el.dispatchEvent(new Event('input', { bubbles: true }));
  })()`);
}

await send("Page.enable");
await send("Runtime.enable");
await send("Log.enable");
await send("Emulation.setDeviceMetricsOverride", { width: 1920, height: 1080, deviceScaleFactor: 1, mobile: false });
await send("Page.navigate", { url: app });
await sleep(3200);
await shot("cast-00-desk");
await click('.view-tab[data-view="cast"]');
await waitFor(`document.querySelectorAll('.cast-card').length >= 5`, 12000);
await sleep(800);
await shot("cast-01-grid");
const initial = await evaluate(`({
  cards: document.querySelectorAll('.cast-card').length,
  count: document.querySelector('#cast-count').textContent,
  selected: document.querySelector('.cast-card.is-active h3')?.textContent,
  editorName: document.querySelector('#cast-name')?.value,
  people: [...document.querySelectorAll('#cast-people-options .is-active')].map((el) => el.textContent),
  hasImagePicker: !!document.querySelector('[data-cast-action="pick-images"]')
})`);

// Search by name.
await type("#cast-search", "阿婆");
await sleep(900);
const search = await evaluate(`({ count: document.querySelector('#cast-count').textContent, cards: [...document.querySelectorAll('.cast-card h3')].map((el) => el.textContent) })`);
await click("#cast-search-clear");
await sleep(900);

// Select first card and edit appearance; auto-save should persist.
await click('.cast-card[data-character-id="c0001"]');
await waitFor(`document.querySelector('#cast-name')?.value === '林见夏'`, 8000);
await sleep(400);
await type("#cast-appearance", (await evaluate(`document.querySelector('#cast-appearance').value`)) + "\n自动化测试追加：左耳后有一颗很小的痣。");
await sleep(2300);
await shot("cast-02-editor");
const apiDetail = await (await fetch(`${app}api/characters/c0001`)).json();
const saveState = await evaluate(`document.querySelector('#cast-save-state')?.textContent.trim()`);

// Pick a second reference image.
await click('[data-cast-action="pick-images"]');
await waitFor(`document.querySelectorAll('.cast-picker-card').length > 1`, 8000);
await sleep(300);
await shot("cast-03-image-picker");
await evaluate(`document.querySelectorAll('.cast-picker-card')[1]?.click()`);
await click("#cast-picker-confirm");
await sleep(900);
const afterPick = await (await fetch(`${app}api/characters/c0001`)).json();

// Toggle people.
await click('[data-cast-person-value="女性青年"]');
await sleep(2100);
const afterPeople = await (await fetch(`${app}api/characters/c0001`)).json();

// Create a role prompt from the card.
await click('[data-cast-action="new-prompt"]');
await waitFor(`document.querySelector('#view-desk').classList.contains('is-active') && document.querySelector('#ed-title')?.value.includes('林见夏')`, 15000);
await sleep(800);
await shot("cast-04-role-prompt");
const created = await evaluate(`({
  deskActive: document.querySelector('#view-desk').classList.contains('is-active'),
  title: document.querySelector('#ed-title')?.value,
  promptText: document.querySelector('#ed-prompt')?.value.slice(0, 120),
  categoryText: document.querySelector('#ed-categories')?.textContent.slice(0, 160)
})`);

// Return to cast and open Seedance without a key: settings should open.
await click('.view-tab[data-view="cast"]');
await waitFor(`document.querySelectorAll('.cast-card').length > 0`, 12000);
await sleep(500);
await click('.cast-card[data-character-id="c0001"]');
await waitFor(`!!document.querySelector('[data-cast-action="seedance"]')`, 8000);
await click('[data-cast-action="seedance"]');
await sleep(700);
await shot("cast-05-seedance-needs-key");
const keyModal = await evaluate(`({ settingsOpen: !!document.querySelector('#setting-api-key'), view: document.querySelector('.view.is-active')?.dataset.viewPanel })`);

console.log(JSON.stringify({
  initial,
  search,
  saveState,
  apiSaved: {
    appearanceHasTest: apiDetail.character?.appearance?.includes("自动化测试追加"),
    categoriesImages: apiDetail.character?.imageCount,
  },
  afterPick: { imageCount: afterPick.character?.imageCount, images: afterPick.character?.images?.length },
  afterPeople: { people: afterPeople.character?.people },
  created,
  keyModal,
  errors,
}, null, 2));
ws.close();
