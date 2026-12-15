// Link/evaluate the browser ES module graph without a browser.
// Run: node --experimental-vm-modules tools/check_frontend_modules.mjs
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";

const root = path.resolve("web/assets");
const entries = ["app.js", "shorts.js"];
const files = [
  ...entries,
  ...fs.readdirSync(path.join(root, "modules"))
    .filter((name) => name.endsWith(".js"))
    .map((name) => `modules/${name}`),
];
const noop = () => {};
const makeEl = () => ({
  style: { setProperty: noop },
  classList: { add: noop, remove: noop, toggle: noop, contains: () => false },
  appendChild: noop,
  addEventListener: noop,
  remove: noop,
  querySelector: () => null,
  querySelectorAll: () => [],
  setAttribute: noop,
  getAttribute: () => null,
  focus: noop,
  click: noop,
  insertAdjacentHTML: noop,
  removeAttribute: noop,
});
const context = {
  console,
  setTimeout,
  clearTimeout,
  setInterval: () => 0,
  clearInterval: noop,
  requestAnimationFrame: () => 1,
  URL,
  TextEncoder,
  TextDecoder,
  structuredClone,
  FormData: class {},
  FileReader: class {},
  fetch: async () => ({ ok: true, json: async () => ({}) }),
  navigator: { clipboard: null },
  qrcode: () => ({
    addData: noop,
    make: noop,
    getModuleCount: () => 0,
    isDark: () => false,
    createImgTag: () => "",
  }),
  location: { hash: "", href: "http://127.0.0.1:8765/", reload: noop },
  localStorage: { getItem: () => null, setItem: noop, removeItem: noop },
  Element: class {},
  HTMLElement: class {},
  Event: class {},
  CustomEvent: class {},
  document: {
    addEventListener: noop,
    querySelector: () => null,
    querySelectorAll: () => [],
    getElementById: () => null,
    createElement: () => makeEl(),
    createDocumentFragment: () => makeEl(),
    body: makeEl(),
    documentElement: makeEl(),
    title: "",
  },
  confirm: () => true,
  alert: noop,
  prompt: () => null,
};
context.window = Object.assign(context, {
  innerWidth: 1600,
  innerHeight: 1000,
  addEventListener: noop,
  removeEventListener: noop,
  dispatchEvent: noop,
  isSecureContext: true,
  localStorage: context.localStorage,
  location: context.location,
  clearTimeout,
  setTimeout,
  requestAnimationFrame: () => 1,
  open: noop,
  confirm: () => true,
  alert: noop,
});
vm.createContext(context);
const sources = new Map(
  files.map((file) => [path.resolve(root, file), fs.readFileSync(path.resolve(root, file), "utf8")]),
);
const modules = new Map();
function getModule(abs) {
  if (!modules.has(abs)) {
    modules.set(abs, new vm.SourceTextModule(sources.get(abs), { identifier: abs, context }));
  }
  return modules.get(abs);
}
for (const entry of entries) {
  const rootModule = getModule(path.resolve(root, entry));
  await rootModule.link(async (specifier, referencing) => {
    const target = path.resolve(path.dirname(referencing.identifier), specifier);
    if (!sources.has(target)) throw new Error(`Missing frontend module: ${target}`);
    return getModule(target);
  });
  await rootModule.evaluate();
}
// Verify the persistent-job indicator reads /api/jobs instead of relying on page polling alone.
const storeModule = modules.get(path.resolve(root, "modules/store.js"));
const jobNode = {
  textContent: "",
  title: "",
  classList: { toggle: noop },
};
context.document.getElementById = (id) => (id === "job-indicator" ? jobNode : null);
context.fetch = async () => ({
  ok: true,
  json: async () => ({
    jobs: [
      {
        job_id: "job-check",
        kind: "library_video",
        status: "running",
        error: "",
      },
    ],
    summary: {
      counts: { queued: 0, running: 1, succeeded: 0, failed: 0, cancelled: 0 },
      pending: 1,
    },
  }),
});
await storeModule.namespace.refreshJobs();
if (!jobNode.textContent.includes("收片中 1") || !jobNode.title.includes("持久任务")) {
  throw new Error(`job indicator did not update: ${jobNode.textContent} / ${jobNode.title}`);
}
console.log(`frontend modules OK: ${modules.size} modules linked, evaluated, job indicator checked`);
process.exit(0);
