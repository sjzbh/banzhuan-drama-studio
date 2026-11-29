// Verify character reference-to-video UI: identity refs, no first-frame semantics.
import fs from "node:fs";
const cdp = "http://127.0.0.1:9222";
const app = "http://127.0.0.1:8767/";
const outDir = process.env.OUT_DIR || "ui-refvideo";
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
  const start = Date.now();
  while (Date.now() - start < timeout) {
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
await waitFor(`document.querySelector('[data-cast-action="character-video"]')`, 8000);
await click('[data-cast-action="character-video"]');
await waitFor(`!!document.querySelector('#cast-video-start')`, 8000);
await sleep(500);
const modal = await evaluate(`({
  selectedRefs: document.querySelectorAll('.cast-video-ref.is-selected').length,
  totalRefs: document.querySelectorAll('.cast-video-ref').length,
  hasFirstFrameText: document.querySelector('#modal-root')?.textContent.includes('首帧'),
  title: document.querySelector('#modal-title')?.textContent.trim(),
  model: document.querySelector('#cast-video-model')?.value,
  ratio: document.querySelector('#cast-video-ratio')?.value,
  promptPlaceholder: document.querySelector('#cast-video-prompt')?.placeholder
})`);
await shot("refvideo-01-modal");
await evaluate(`(() => {
  const el = document.querySelector('#cast-video-prompt');
  el.value = '傍晚的旧教学楼走廊，她抱着书包向前走，听见身后有人叫她，脚步慢下来，回头看向镜头。镜头从侧后方缓慢跟拍，最后停在中近景。';
  el.dispatchEvent(new Event('input', { bubbles: true }));
})()`);
await click("#cast-video-start");
await waitFor(`!!document.querySelector('#cast-video-task .task-status')`, 8000);
await shot("refvideo-02-running");
await waitFor(`document.querySelector('#cast-video-task')?.textContent.includes('已保存到人物卡的场景视频')`, 45000);
await sleep(600);
await shot("refvideo-03-done");
const taskPanel = await evaluate(`({
  status: document.querySelector('#cast-video-task .task-status')?.textContent.trim(),
  hasVideo: !!document.querySelector('#cast-video-task video'),
  label: '#cast-video-start',
  promptHasFirstFrame: document.querySelector('#cast-video-task .task-prompt')?.textContent.includes('以首帧'),
  promptHasReference: document.querySelector('#cast-video-task .task-prompt')?.textContent.includes('图片1')
})`);
await click("[data-modal-close]");
await sleep(700);
await evaluate(`(() => { const el = document.querySelector('#cast-detail'); el.scrollTop = el.scrollHeight; })()`);
await sleep(400);
await shot("refvideo-04-character-videos");
const apiCharacter = await (await fetch(`${app}api/characters/c0001`)).json();
const apiVideos = await (await fetch(`${app}api/videos`)).json();
const video = apiVideos.videos.find((item) => item.characterId === "c0001");
console.log(JSON.stringify({
  modal,
  taskPanel,
  character: {
    videoCount: apiCharacter.character?.videoCount,
    videos: apiCharacter.character?.videos?.map((item) => ({ id: item.id, mode: item.mode, characterId: item.characterId, imageId: item.imageId })),
  },
  video: video ? { id: video.id, mode: video.mode, characterId: video.characterId, imageId: video.imageId, referenceImageIds: video.referenceImageIds, url: video.videoUrl } : null,
  errors,
}, null, 2));
ws.close();
