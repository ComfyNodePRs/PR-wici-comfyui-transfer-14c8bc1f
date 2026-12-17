import {app} from "../../scripts/app.js";
import {api} from "../../scripts/api.js";
import {trackPreview} from "./preview.js";

const local = "http://127.0.0.1:18189/workflows";
const active = new WeakMap();
let proof;
const errors = {
  exists: "同名文件已存在，请换个名称。",
  name: "请输入有效文件名，无需 .json 后缀。",
  changed: "文件已被修改，请刷新后重新打开或另存为。",
  missing: "工作流已移动，请刷新列表。",
  graph: "请选择可编辑的 ComfyUI 工作流。",
  size: "工作流超过 16 MiB。",
  io: "无法写入 Windows，请检查文件权限和磁盘空间。",
};
async function localFetch(options) {
  return fetch(local, {redirect: "error", cache: "no-store", credentials: "omit",
    signal: AbortSignal.timeout(10000), ...options});
}
async function access() {
  const challenge = await localFetch();
  if (!challenge.ok) throw Error("Windows 工作流服务未就绪。");
  const {nonce, signature} = await challenge.json();
  if (![nonce, signature].every(v => /^[a-f0-9]{64}$/.test(v))) throw Error("本地服务身份异常。");
  const r = await fetch("/api/wici/transfer/workflow-proof", {method: "POST", mode: "same-origin",
    redirect: "error", headers: {"X-WiCi-Upload": "1"}, body: nonce + ":" + signature, signal: AbortSignal.timeout(8000)});
  if (!r.ok) throw Error("无法验证 WiCi 配对，请检查 Box 连接。");
  return (await r.json()).proof;
}
async function files(op, args = {}, retry = true) {
  if (!proof || op === "save") proof = await access();
  const r = await localFetch({method: "POST", headers: {"Content-Type": "application/json", "X-WiCi-Proof": proof},
    body: JSON.stringify({op, ...args})});
  if (r.status === 403 && retry) {
    proof = null;
    return files(op, args, false);
  }
  const result = await r.json();
  if (!r.ok) throw Error(r.status === 403 ? "Windows 配对不匹配。" : errors[result.error] || errors.io);
  return result;
}

let renderPreview;
const snapshot = trackPreview(api, state => renderPreview?.(state));
const current = () => app.extensionManager.workflow.activeWorkflow;
const el = (tag, cls, label) => {
  const element = document.createElement(tag);
  if (cls) element.className = cls;
  if (label) element.textContent = label;
  return element;
};
let release;
function render(container) {
  release?.();
  const root = el("section", "wici-library");
  container.replaceChildren(root);
  const title = el("header", "", "WiCi");
  const status = el("span", "device", "Windows");
  title.append(status);
  const preview = el("div", "preview");
  const picture = el("img");
  picture.alt = "采样预览";
  const empty = el("span", "", "等待采样");
  const step = el("div", "step");
  step.setAttribute("role", "status");
  const bar = el("progress");
  const caption = el("div", "caption");
  const kind = el("span", "", "采样预览");
  caption.append(kind, step);
  preview.append(picture, empty);
  const method = el("button", "text-btn", "启用预览");
  method.onclick = async () => {
    await app.extensionManager.setting.set("Comfy.Execution.PreviewMethod", "latent2rgb");
    method.hidden = true;
  };
  let src, last, pending;
  function drawFrame(blob) {
    if (src) URL.revokeObjectURL(src);
    src = blob ? URL.createObjectURL(blob) : null;
    if (src) picture.src = src;
    else picture.removeAttribute("src");
    picture.hidden = !blob;
    empty.hidden = !!blob;
  }
  async function showResult(id, signal) {
    // execution_success can arrive just before the server records job history.
    for (let attempt = 0; attempt < 3; attempt++) {
      if (signal.aborted) return;
      const response = await fetch("/api/wici/transfer/thumbnail/" + encodeURIComponent(id),
        {signal, mode: "same-origin", redirect: "error"});
      if (response.status === 404) {
        await new Promise(resolve => setTimeout(resolve, 250));
        continue;
      }
      if (response.status !== 200 || response.headers.get("Content-Type") !== "image/webp") return;
      const frame = await response.blob();
      if (signal.aborted || snapshot().id !== id) return;
      kind.textContent = picture.alt = "成品预览";
      drawFrame(frame);
      return;
    }
  }
  renderPreview = state => {
    pending?.abort();
    kind.textContent = picture.alt = "采样预览";
    const disabled = app.extensionManager.setting.get("Comfy.Execution.PreviewMethod") === "none";
    method.hidden = !disabled;
    const phase = {idle: "空闲", running: "生成中", done: "已完成", stopped: "已停止",
      error: "运行失败", disconnected: "连接中断"}[state.phase];
    step.textContent = (state.total ? state.step + " / " + state.total + " · " : "") + phase;
    empty.textContent = disabled ? "预览已关闭" : state.phase === "running" ? "等待第一帧" :
      state.phase === "done" ? "本次任务没有预览帧" : "运行工作流后显示";
    if (state.frame !== last || !state.frame) {
      last = state.frame;
      drawFrame(last);
    }
    if (state.phase === "done" && state.id && !disabled) {
      pending = new AbortController();
      void showResult(state.id, pending.signal).catch(() => {});
    }
    bar.max = state.total || 1;
    bar.value = state.step || 0;
    bar.hidden = !state.total;
  };
  release = () => { renderPreview = null; pending?.abort(); if (src) URL.revokeObjectURL(src); };
  renderPreview(snapshot());

  let archived = false, rows = [], busy = false;
  const tabs = el("div", "tabs");
  const search = el("input");
  search.type = "search";
  search.placeholder = "搜索本地工作流";
  search.setAttribute("aria-label", search.placeholder);
  const notice = el("div", "notice");
  notice.setAttribute("role", "status");
  const list = el("div", "files");
  const actions = el("div", "actions");
  const notify = (message, warning = false) => {
    notice.textContent = message;
    notice.classList.toggle("error", warning);
  };
  async function perform(fn) {
    if (busy) return;
    busy = true;
    root.setAttribute("aria-busy", "true");
    try {
      await fn();
    } catch (error) {
      notify(error instanceof TypeError || error.name === "TimeoutError" ?
        "无法连接 Windows，请检查 WiCi 自动保存任务。" : error.message, true);
    } finally {
      busy = false;
      root.removeAttribute("aria-busy");
    }
  }
  function button(label, fn, cls = "") {
    const b = el("button", cls, label);
    b.onclick = () => perform(fn);
    return b;
  }
  async function reload(message) {
    rows = await files("list", {archived});
    draw();
    notify(message || (archived ? "打开旧版后，可另存为新工作流。" : "使用上方按钮保存到 Windows。Ctrl+S 仍由 ComfyUI 管理。"));
  }
  function selectTab(history) {
    archived = history;
    search.value = "";
    rows = [];
    draw();
    return reload();
  }
  function askName(initial) {
    const input = window.prompt("本地工作流名称", initial || "未命名");
    if (input == null) return;
    const name = input.trim().replace(/\.json$/i, "");
    if (!name) throw Error(errors.name);
    return name;
  }
  async function save(copy) {
    const tab = current();
    const origin = active.get(tab);
    const name = copy || !origin ? askName(origin ? origin.name + " 副本" : tab?.filename) : origin.name;
    if (!name) return;
    const workflow = structuredClone((app.rootGraph ?? app.graph).serialize());
    const item = await files("save", {name, workflow, revision: !copy && origin ? origin.revision : undefined});
    if (tab) active.set(tab, item);
    archived = false;
    search.value = "";
    await reload("已保存到 Windows · " + item.name);
  }
  async function open(item) {
    const result = await files("open", {name: item.name, archived});
    await app.loadGraphData(result.workflow, true, true, item.name);
    if (current()) {
      if (archived) active.delete(current());
      else active.set(current(), {name: item.name, revision: result.revision});
    }
    notify(archived ? "旧版已打开，请另存为。" : "已打开 · " + item.name);
  }
  function draw() {
    normal.setAttribute("aria-pressed", String(!archived));
    history.setAttribute("aria-pressed", String(archived));
    list.replaceChildren();
    const query = search.value.trim().toLowerCase();
    for (const item of rows) {
      if (!item.name.toLowerCase().includes(query)) continue;
      const row = el("div", "file");
      const label = button(item.name, () => open(item), "name");
      label.title = item.name;
      const detail = el("div", "metadata");
      detail.append(el("time", "", new Date(item.modified).toLocaleString("zh-CN", {hour12: false})));
      if (!archived) {
        detail.append(button("重命名", async () => {
          const to = askName(item.name);
          if (!to || to === item.name) return;
          const result = await files("rename", {...item, to});
          if (active.get(current())?.name === item.name) active.set(current(), result);
          await reload("已重命名 · " + to);
        }, "text-btn"), button("归档", async () => {
          if (!window.confirm("将「" + item.name + "」移入历史版本？")) return;
          await files("archive", item);
          if (active.get(current())?.name === item.name) active.delete(current());
          await reload("已移入历史版本。");
        }, "text-btn"));
      }
      row.append(label, detail);
      list.append(row);
    }
    if (!list.children.length) list.append(el("div", "notice", query ? "没有匹配的工作流" : "暂无记录"));
  }
  const normal = button("本地工作流", () => selectTab(false));
  const history = button("历史版本", () => selectTab(true));
  tabs.append(normal, history, button("刷新", () => reload(), "text-btn"));
  actions.append(button("保存到本机", () => save(false), "primary"), button("另存为", () => save(true)));
  search.oninput = draw;
  root.append(title, caption, preview, bar, method, tabs, actions, search, notice, list);
  void perform(() => selectTab(false));
}
app.registerExtension({
  name: "WiCi.Transfer.Workflows",
  setup() {
    const style = el("link");
    style.rel = "stylesheet";
    style.href = new URL("./library.css", import.meta.url).href;
    document.head.append(style);
    app.extensionManager.registerSidebarTab({
      id: "wici-local", icon: "pi pi-desktop", title: "WiCi", tooltip: "WiCi · 本地工作流与采样预览",
      type: "custom", render, destroy() { release?.(); },
    });
  },
});
