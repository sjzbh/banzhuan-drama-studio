// 场景造型（Wardrobe）UI 检查：变装弹窗里的「按场景补全」。
//
// 用法（隔离实例，不碰正式库）：
//   python server.py --no-browser --port 8769 --vault "$env:TEMP\pdr-wardrobe-test"
//   chrome --headless=new --remote-debugging-port=9222 http://127.0.0.1:8769/
//   node tools/ui_wardrobe_check.mjs
//
// 需要库里有一张人物卡；用 CARD_ID 指定，默认取 /api/characters 的第一张。
import fs from "node:fs";

const cdp = process.env.CDP_URL || "http://127.0.0.1:9222";
const app = process.env.APP_URL || "http://127.0.0.1:8769/";
const outDir = process.env.OUT_DIR || ".tmp/ui-wardrobe-shots";
const cardId = process.env.CARD_ID || "";
fs.mkdirSync(outDir, { recursive: true });

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const targets = await (await fetch(`${cdp}/json`)).json();
const target = targets.find((item) => item.type === "page");
if (!target) throw new Error("没有可用的页面 target");

const ws = new WebSocket(target.webSocketDebuggerUrl);
await new Promise((resolve, reject) => {
  ws.addEventListener("open", resolve, { once: true });
  ws.addEventListener("error", reject, { once: true });
});
let id = 0;
const pending = new Map();
const errors = [];
ws.addEventListener("message", (event) => {
  const message = JSON.parse(event.data);
  if (message.id && pending.has(message.id)) {
    const { resolve, reject } = pending.get(message.id);
    pending.delete(message.id);
    message.error ? reject(new Error(JSON.stringify(message.error))) : resolve(message.result);
  } else if (message.method === "Runtime.exceptionThrown") {
    errors.push(message.params.exceptionDetails?.text || "runtime exception");
  } else if (message.method === "Log.entryAdded" && message.params?.entry?.level === "error") {
    errors.push(message.params.entry.text);
  }
});
const send = (method, params = {}) =>
  new Promise((resolve, reject) => {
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
async function waitFor(expression, timeout = 15000) {
  const started = Date.now();
  while (Date.now() - started < timeout) {
    if (await evaluate(expression)) return true;
    await sleep(180);
  }
  return false;
}

const checks = [];
function check(name, ok, detail = "") {
  checks.push({ name, ok: Boolean(ok), detail });
  console.log(`${ok ? "PASS" : "FAIL"}  ${name}${detail ? ` — ${detail}` : ""}`);
}

await send("Page.enable");
await send("Runtime.enable");
await send("Log.enable");
await send("Page.navigate", { url: app });
await sleep(1600);
await waitFor("typeof openCharacterLookGenerator === 'function'");
await waitFor("!!(state.styles && state.styles.length)");

const resolvedId = cardId || (await evaluate(`(await (await fetch('/api/characters')).json()).items?.[0]?.id || ''`));
if (!resolvedId) throw new Error("库里没有人物卡，先建一张");
console.log(`card: ${resolvedId}`);

const setup = await evaluate(`(async () => {
  hasMediaKey = () => true;
  const detail = (await (await fetch('/api/characters/${resolvedId}')).json()).character;
  detail.images = [{ id: 'i9999', seq: 1, title: 'ui-check', thumbUrl: '', imageUrl: '', styleKey: detail.styleKey || '', source: 'upload' }];
  detail.imageIds = ['i9999'];
  state.cast.detail = detail;
  state.cast.dirty = false;
  await openCharacterLookGenerator();
  return {
    hasSelect: !!document.querySelector('#cast-look-scene'),
    options: document.querySelectorAll('#cast-look-scene option').length,
    groups: document.querySelectorAll('#cast-look-scene optgroup').length,
    hasHair: !!document.querySelector('#cast-look-hair'),
    hasDesign: !!document.querySelector('#cast-look-design'),
  };
})()`);
check("变装弹窗有场景下拉", setup.hasSelect);
check("场景选项 >= 20", setup.options >= 20, `${setup.options} 个`);
check("场景按组分组", setup.groups >= 5, `${setup.groups} 组`);
check("发型字段独立", setup.hasHair);
check("有按场景补全按钮", setup.hasDesign);

const filled = await evaluate(`(async () => {
  const select = document.querySelector('#cast-look-scene');
  select.value = 'bath';
  select.dispatchEvent(new Event('change', { bubbles: true }));
  document.querySelector('#cast-look-design').click();
  for (let i = 0; i < 60; i++) {
    await new Promise((resolve) => setTimeout(resolve, 150));
    if ((document.querySelector('#cast-look-outfit')?.value || '').includes('浴巾')) break;
  }
  return {
    name: document.querySelector('#cast-look-name')?.value || '',
    outfit: document.querySelector('#cast-look-outfit')?.value || '',
    hair: document.querySelector('#cast-look-hair')?.value || '',
    accessories: document.querySelector('#cast-look-accessories')?.value || '',
    stateBox: document.querySelector('#cast-look-scene-state')?.textContent.trim() || '',
    note: document.querySelector('#cast-look-design-note')?.textContent.trim() || '',
  };
})()`);
check("造型名已填", filled.name.includes("出浴"), filled.name);
check("服装已填", filled.outfit.includes("浴巾"), filled.outfit.slice(0, 40));
check("发型已填（湿发）", filled.hair.includes("湿"), filled.hair.slice(0, 40));
check("发饰已填", filled.accessories.includes("鲨鱼夹"), filled.accessories.slice(0, 40));
check("场景状态已显示", filled.stateBox.includes("出浴"), filled.stateBox);
check("选型说明已显示", filled.note.length > 10);

const free = await evaluate(`(async () => {
  document.querySelector('#cast-look-scene').value = '';
  document.querySelector('#cast-look-scene-text').value = '他推门进来时，她刚从浴室出来';
  document.querySelector('#cast-look-design').click();
  for (let i = 0; i < 60; i++) {
    await new Promise((resolve) => setTimeout(resolve, 150));
    if ((document.querySelector('#cast-look-hair')?.value || '').includes('鲨鱼夹')) break;
  }
  return {
    name: document.querySelector('#cast-look-name')?.value || '',
    note: document.querySelector('#cast-look-design-note')?.textContent.trim() || '',
  };
})()`);
check("自由描述也能匹配", free.name.includes("出浴"), free.name);
check("自由描述显示匹配依据", free.note.includes("关键词"), free.note.slice(0, 40));

await shot("wardrobe-look-dialog");

const closeButton = await evaluate(`(() => {
  const layer = document.querySelector('.modal-layer, .modal-backdrop, [data-modal-close]')?.closest('[class*="modal"]') || document;
  const button = layer.querySelector('[data-modal-close="1"]');
  if (button) { button.click(); return true; }
  return false;
})()`);
check("弹窗可关闭", closeButton);
check("没有运行时报错", errors.length === 0, errors.join(" | ").slice(0, 200));

console.log(`\n${checks.every((item) => item.ok) ? "OK" : "FAILED"}  ${checks.length} 项检查 · 截图 ${outDir}/wardrobe-look-dialog.png`);
if (!checks.every((item) => item.ok)) process.exitCode = 1;
ws.close();
