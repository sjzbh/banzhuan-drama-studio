// Responsive geometry checks + screenshots.
import fs from "node:fs";
const base = "http://127.0.0.1:9222";
const outDir = process.env.OUT_DIR || "responsive-shots";
fs.mkdirSync(outDir, { recursive: true });
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const targets = await (await fetch(`${base}/json`)).json();
const page = targets.find((item) => item.type === "page");
const ws = new WebSocket(page.webSocketDebuggerUrl);
await new Promise((resolve) => ws.addEventListener("open", resolve, { once: true }));
let id = 0;
const pending = new Map();
ws.addEventListener("message", (event) => {
  const message = JSON.parse(event.data);
  if (message.id && pending.has(message.id)) {
    const { resolve, reject } = pending.get(message.id);
    pending.delete(message.id);
    if (message.error) reject(new Error(JSON.stringify(message.error)));
    else resolve(message.result);
  }
});
const send = (method, params = {}) => new Promise((resolve, reject) => {
  const messageId = ++id;
  pending.set(messageId, { resolve, reject });
  ws.send(JSON.stringify({ id: messageId, method, params }));
});
const evaluate = async (expression) => (await send("Runtime.evaluate", { expression, returnByValue: true, awaitPromise: true })).result?.value;
await send("Page.enable");
await send("Runtime.enable");
await send("Page.navigate", { url: "http://127.0.0.1:8765/" });
await sleep(3000);
const results = [];
for (const [width, height, name] of [[1440, 1000, "1440"], [1280, 900, "1280"], [1240, 900, "1240"], [1024, 900, "1024"], [900, 1000, "900"], [768, 1000, "768"]]) {
  await send("Emulation.setDeviceMetricsOverride", { width, height, deviceScaleFactor: 1, mobile: false });
  await sleep(700);
  const metrics = await evaluate(`({
    viewport: window.innerWidth,
    docScroll: document.documentElement.scrollWidth,
    bodyScroll: document.body.scrollWidth,
    deskActive: document.querySelector('#view-desk').classList.contains('is-active'),
    editorVisible: !document.querySelector('#editor-content').hidden,
    title: document.querySelector('#ed-title').value,
    topbarHeight: document.querySelector('.topbar').getBoundingClientRect().height,
    mainHeight: document.querySelector('.main-stage').getBoundingClientRect().height,
    resultsWidth: document.querySelector('.results-panel').getBoundingClientRect().width,
    editorWidth: document.querySelector('.editor-panel').getBoundingClientRect().width
  })`);
  results.push({ name, ...metrics });
  const shot = await send("Page.captureScreenshot", { format: "png", captureBeyondViewport: false });
  fs.writeFileSync(`${outDir}/width-${name}.png`, Buffer.from(shot.data, "base64"));
}
console.log(JSON.stringify(results, null, 2));
ws.close();
