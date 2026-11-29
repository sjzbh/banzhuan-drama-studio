// UI verification for character-card → Seedream 5.5 generation (fake provider on :8790).
import fs from "node:fs";
const cdp = "http://127.0.0.1:9222";
const app = "http://127.0.0.1:8767/";
const outDir = process.env.OUT_DIR || "ui-cast-gen";
fs.mkdirSync(outDir, { recursive: true });
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const targets = await (await fetch(`${cdp}/json`)).json();
const target = targets.find((t) => t.type === "page");
const ws = new WebSocket(target.webSocketDebuggerUrl);
await new Promise((resolve) => ws.addEventListener("open", resolve, { once: true }));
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
const evaluate = async (expression) => {
  const result = await send("Runtime.evaluate", { expression, awaitPromise: true, returnByValue: true, userGesture: true });
  if (result.exceptionDetails) throw new Error(result.exceptionDetails.text || "eval failed");
  return result.result?.value;
};
const shot = async (name) => {
  const result = await send("Page.captureScreenshot", { format: "png", captureBeyondViewport: false });
  fs.writeFileSync(`${outDir}/${name}.png`, Buffer.from(result.data, "base64"));
};
async function waitFor(expression, timeout = 30000) {
  const started = Date.now();
  while (Date.now() - started < timeout) {
    if (await evaluate(expression)) return true;
    await sleep(200);
  }
  throw new Error(`Timed out: ${expression}`);
}
async function click(selector) {
  await evaluate(`(() => { const el = document.querySelector(${JSON.stringify(selector)}); if (!el) throw new Error('missing ' + ${JSON.stringify(selector)}); el.click(); })()`);
}
await send("Page.enable");
await send("Runtime.enable");
await send("Log.enable");
await send("Emulation.setDeviceMetricsOverride", { width: 1920, height: 1080, deviceScaleFactor: 1, mobile: false });
await send("Page.navigate", { url: app });
await sleep(3200);
await click('.view-tab[data-view="cast"]');
await waitFor(`document.querySelectorAll('.cast-card').length >= 5`, 12000);
await click('.cast-card[data-character-id="c0001"]');
await waitFor(`document.querySelector('[data-cast-action="seedream"]')`, 8000);
const before = await (await fetch(`${app}api/characters/c0001`)).json();
await click('[data-cast-action="seedream"]');
await waitFor(`!!document.querySelector('#cast-gen-start')`, 8000);
await sleep(500);
const defaults = await evaluate(`({
  model: document.querySelector('#cast-gen-model')?.value,
  size: document.querySelector('#cast-gen-size')?.value,
  prompt: document.querySelector('#cast-gen-prompt')?.value.slice(0, 180),
  hasFifth: [...document.querySelectorAll('#cast-gen-model option')].some((option) => option.value === 'doubao-seedream-5-5-261028')
})`);
await shot("cast-gen-01-modal");
await click("#cast-gen-start");
await waitFor(`!!document.querySelector('#cast-gen-result .cast-gen-success') || !!document.querySelector('#cast-gen-result .cast-gen-error')`, 45000);
await sleep(800);
await shot("cast-gen-02-result");
const result = await evaluate(`({
  success: !!document.querySelector('#cast-gen-result .cast-gen-success'),
  error: document.querySelector('#cast-gen-result .cast-gen-error')?.textContent || '',
  images: document.querySelectorAll('.cast-gen-image').length,
  button: document.querySelector('#cast-gen-start')?.textContent.trim()
})`);
const after = await (await fetch(`${app}api/characters/c0001`)).json();
await click('[data-modal-close]');
await sleep(500);
await shot("cast-gen-03-detail");
console.log(JSON.stringify({
  before: { images: before.character.imageCount, cover: before.character.coverImage?.id },
  defaults,
  result,
  after: { images: after.character.imageCount, cover: after.character.coverImage?.id, lastImage: after.character.images?.at(-1)?.id },
  errors,
}, null, 2));
ws.close();
