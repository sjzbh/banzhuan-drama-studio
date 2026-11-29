// Minimal CDP harness for visual smoke tests (uses installed Edge, no deps).
import fs from "node:fs";

const base = process.env.CDP_BASE || "http://127.0.0.1:9222";
const appUrl = process.env.APP_URL || "http://127.0.0.1:8765/";
const outDir = process.env.OUT_DIR || "ui-shots";
fs.mkdirSync(outDir, { recursive: true });

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const targets = await (await fetch(`${base}/json`)).json();
const pageTarget = targets.find((target) => target.type === "page");
if (!pageTarget) throw new Error("No page target");
const ws = new WebSocket(pageTarget.webSocketDebuggerUrl);
await new Promise((resolve, reject) => {
  ws.addEventListener("open", resolve, { once: true });
  ws.addEventListener("error", reject, { once: true });
});
let id = 0;
const pending = new Map();
const events = [];
ws.addEventListener("message", (event) => {
  const message = JSON.parse(event.data);
  if (message.id && pending.has(message.id)) {
    const { resolve, reject } = pending.get(message.id);
    pending.delete(message.id);
    if (message.error) reject(new Error(JSON.stringify(message.error)));
    else resolve(message.result);
  } else if (message.method) {
    events.push(message);
  }
});
function send(method, params = {}) {
  const messageId = ++id;
  return new Promise((resolve, reject) => {
    pending.set(messageId, { resolve, reject });
    ws.send(JSON.stringify({ id: messageId, method, params }));
  });
}
async function evaluate(expression, awaitPromise = true) {
  const result = await send("Runtime.evaluate", {
    expression,
    awaitPromise,
    returnByValue: true,
    userGesture: true,
  });
  if (result.exceptionDetails) {
    throw new Error(result.exceptionDetails.text || "Evaluation failed");
  }
  return result.result?.value;
}
async function screenshot(name) {
  const result = await send("Page.captureScreenshot", { format: "png", captureBeyondViewport: false });
  fs.writeFileSync(`${outDir}/${name}.png`, Buffer.from(result.data, "base64"));
}
async function wait(ms = 800) { await sleep(ms); }

await send("Page.enable");
await send("Runtime.enable");
await send("Log.enable");
await send("Network.enable");
await send("Emulation.setDeviceMetricsOverride", {
  width: 1920, height: 1080, deviceScaleFactor: 1, mobile: false,
});
await send("Page.navigate", { url: appUrl });
await sleep(3500);
await screenshot("01-desk");
await evaluate(`document.querySelector('.view-tab[data-view="archive"]').click()`);
await wait(1800);
await screenshot("02-archive");
await evaluate(`document.querySelector('.view-tab[data-view="taxonomy"]').click()`);
await wait(1600);
await screenshot("03-taxonomy");
await evaluate(`document.querySelector('.view-tab[data-view="desk"]').click()`);
await wait(1200);
await evaluate(`(() => { const input = document.querySelector('#desk-search'); input.value = '雨夜 霓虹 女性青年'; input.dispatchEvent(new Event('input', {bubbles:true})); })()`);
await wait(1600);
await screenshot("04-search");
await evaluate(`document.querySelector('#btn-add-category').click()`);
await wait(500);
await screenshot("05-categories");
await evaluate(`document.querySelector('[data-cat-close]').click()`);
await evaluate(`document.querySelector('#settings-btn').click()`);
await wait(600);
await screenshot("06-settings");
await evaluate(`document.querySelector('[data-modal-close]').click()`);
await wait(400);
await evaluate(`document.querySelector('.view-tab[data-view="archive"]').click()`);
await wait(1500);
await evaluate(`document.querySelector('.contact-card')?.click()`);
await wait(1000);
await screenshot("07-archive-detail");
await evaluate(`document.querySelector('[data-detail-action="seedance"]')?.click()`);
await wait(600);
await screenshot("08-seedance-settings");

const errors = events.filter((event) =>
  event.method === "Runtime.exceptionThrown" ||
  (event.method === "Log.entryAdded" && event.params?.entry?.level === "error") ||
  (event.method === "Network.responseReceived" && event.params?.response?.status >= 400)
).map((event) => ({
  method: event.method,
  params: event.params?.entry || event.params?.exceptionDetails || event.params?.response?.url || null,
}));
const pageState = await evaluate(`({
  title: document.title,
  booted: !document.querySelector('#boot-screen'),
  editorVisible: !document.querySelector('#editor-content')?.hidden,
  emptyVisible: !document.querySelector('#editor-empty')?.hidden,
  resultCount: document.querySelectorAll('.result-card').length,
  archiveCount: document.querySelectorAll('.contact-card').length,
  taxonomyCards: document.querySelectorAll('.tax-card').length,
  settingModal: !!document.querySelector('#setting-base-url'),
  scrollWidth: document.documentElement.scrollWidth,
  innerWidth: window.innerWidth
})`);
console.log(JSON.stringify({ pageState, errors }, null, 2));
ws.close();
