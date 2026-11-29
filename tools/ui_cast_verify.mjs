// Read-only verification + final screenshots for the character cards on main app.
import fs from "node:fs";
const cdp = "http://127.0.0.1:9222";
const app = "http://127.0.0.1:8765/";
const outDir = process.env.OUT_DIR || "ui-cast-final";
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
const evaluate = async (expression) => (await send("Runtime.evaluate", { expression, awaitPromise: true, returnByValue: true, userGesture: true })).result?.value;
const shot = async (name) => {
  const result = await send("Page.captureScreenshot", { format: "png", captureBeyondViewport: false });
  fs.writeFileSync(`${outDir}/${name}.png`, Buffer.from(result.data, "base64"));
};
async function waitFor(expression, timeout = 15000) {
  const start = Date.now();
  while (Date.now() - start < timeout) {
    if (await evaluate(expression)) return true;
    await sleep(180);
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
await waitFor(`document.querySelectorAll('.result-card').length > 0`, 15000);
// Prompt -> linked character chip.
await click('[data-prompt-id="p0001"]');
await waitFor(`!document.querySelector('#ed-characters').hidden`, 10000);
await sleep(500);
const promptLink = await evaluate(`({
  promptTitle: document.querySelector('#ed-title').value,
  characterChips: [...document.querySelectorAll('#ed-characters .editor-character-chip')].map((el) => el.textContent.trim())
})`);
await shot("cast-verify-prompt-link");
// Cast tab.
await click('.view-tab[data-view="cast"]');
await waitFor(`document.querySelectorAll('.cast-card').length >= 5`, 12000);
await sleep(700);
await shot("cast-final-grid");
const cast = await evaluate(`({
  cards: document.querySelectorAll('.cast-card').length,
  count: document.querySelector('#cast-count').textContent,
  first: document.querySelector('.cast-card h3')?.textContent,
  editor: document.querySelector('#cast-name')?.value,
  nav: [...document.querySelectorAll('.view-tab')].map((el) => el.textContent.trim())
})`);
// Open first card and screenshot read-only editor state.
await click('.cast-card[data-character-id="c0001"]');
await waitFor(`document.querySelector('#cast-name')?.value === '林见夏'`, 8000);
await sleep(500);
await shot("cast-final-editor");
console.log(JSON.stringify({ promptLink, cast, errors }, null, 2));
ws.close();
