/* ================= 工具 ================= */
const $ = (s) => document.querySelector(s);
const $$ = (s) => document.querySelectorAll(s);

async function api(path, opts = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...opts,
  });
  if (!res.ok) {
    let msg = res.statusText;
    try {
      const j = await res.json();
      msg = j.detail || j.error || msg;  // 业务错误（如检索 502 返回 {error}）也要透出真实原因
    } catch (e) {}
    throw new Error(msg);
  }
  return res.json();
}

function toast(msg, ok = true) {
  const el = document.createElement("div");
  el.className = "toast" + (ok ? "" : " err");
  // 多条通知纵向堆叠，避免互相遮挡
  el.style.top = 18 + document.querySelectorAll(".toast").length * 48 + "px";
  el.setAttribute("role", "status");
  el.textContent = msg;
  el.title = "点击关闭";
  el.addEventListener("click", () => el.remove());
  document.body.appendChild(el);
  setTimeout(() => el.remove(), 3200);
}

function fmtSize(n) {
  if (n > 1048576) return (n / 1048576).toFixed(1) + " MB";
  if (n > 1024) return (n / 1024).toFixed(1) + " KB";
  return n + " B";
}

/* 数字输入取值：允许 0（表示不限制），非法值回落到默认值 */
function clampInt(raw, min, max, fallback) {
  const v = parseInt(raw, 10);
  if (!Number.isFinite(v)) return fallback;
  return Math.min(max, Math.max(min, v));
}

/* ================= 时间 ================= */
/* 数据库 created_at 由 time.time() 写入（Unix 秒），按浏览器本地时区展示；
   同时兼容毫秒时间戳，避免外部导入数据格式不一致时出现 1970 年。 */
function toDate(ts) {
  if (ts == null || ts === "") return null;
  const n = Number(ts);
  if (!Number.isFinite(n) || n <= 0) return null;
  return new Date(n > 1e12 ? n : n * 1000);
}
const _p2 = (n) => String(n).padStart(2, "0");

function fmtDateTime(ts) {
  const d = toDate(ts);
  if (!d) return "";
  return `${d.getFullYear()}-${_p2(d.getMonth() + 1)}-${_p2(d.getDate())} ${_p2(d.getHours())}:${_p2(d.getMinutes())}`;
}
function fmtDateTimeFull(ts) {
  const d = toDate(ts);
  if (!d) return "";
  return `${fmtDateTime(ts)}:${_p2(d.getSeconds())}`;
}
function fmtChatTime(ts) {
  const d = toDate(ts);
  if (!d) return "";
  const now = new Date();
  const sameDay = d.getFullYear() === now.getFullYear()
    && d.getMonth() === now.getMonth() && d.getDate() === now.getDate();
  return sameDay
    ? `今天 ${_p2(d.getHours())}:${_p2(d.getMinutes())}`
    : `${_p2(d.getMonth() + 1)}-${_p2(d.getDate())} ${_p2(d.getHours())}:${_p2(d.getMinutes())}`;
}

/* ================= 知识库 ================= */
let KBS = [];
let currentKbId = null;

function kbNameOf(id) {
  const k = KBS.find((x) => x.id === id);
  return k ? k.name : "未选择";
}

/* 当前库若是文件夹来源：显示目录路径并露出「重扫目录」入口 */
function renderKbSource() {
  const kb = KBS.find((k) => k.id === currentKbId);
  const dir = (kb && kb.source_dir) || "";
  const box = $("#kb-source");
  const btn = $("#btn-rescan-kb");
  if (!box || !btn) return;
  box.style.display = dir ? "" : "none";
  btn.style.display = dir ? "" : "none";
  if (dir) $("#kb-source-path").textContent = dir;
}

async function loadKbs(selectId = null) {
  KBS = await api("/api/kbs");
  if (selectId == null) {
    const saved = parseInt(localStorage.getItem("kb_id") || "", 10);
    if (KBS.some((k) => k.id === saved)) currentKbId = saved;
  }
  if (!KBS.some((k) => k.id === currentKbId)) {
    currentKbId = KBS.length ? KBS[0].id : null;
  }
  if (selectId != null) currentKbId = selectId;
  if (currentKbId != null) localStorage.setItem("kb_id", currentKbId);
  renderKbSelectors();
  renderKbTabs();
  renderKbSource();
  const tip = $("#upload-kb-name");
  if (tip) tip.textContent = kbNameOf(currentKbId);
}

function kbOptions() {
  return KBS.map(
    (k) => `<option value="${k.id}">${escapeHtml(k.name)}（${k.doc_count}）</option>`
  ).join("");
}

function renderKbSelectors() {
  for (const sel of ["#chat-kb", "#graph-kb"]) {
    const el = $(sel);
    if (!el) continue;
    el.innerHTML = kbOptions();
    if (currentKbId != null) el.value = String(currentKbId);
  }
}

function renderKbTabs() {
  const box = $("#kb-tabs");
  if (!box) return;
  box.innerHTML = KBS.map(
    (k) => `<div class="kb-tab ${k.id === currentKbId ? "active" : ""}" data-id="${k.id}" title="${escapeHtml(k.name)}">
      <span class="n">${escapeHtml(k.name)}</span><span class="c">${k.doc_count}</span></div>`
  ).join("");
}

async function setKb(kbId, opts = {}) {
  if (kbId == null) return;
  const changed = kbId !== currentKbId;
  currentKbId = kbId;
  localStorage.setItem("kb_id", kbId);
  renderKbSelectors();
  renderKbTabs();
  renderKbSource();
  const tip = $("#upload-kb-name");
  if (tip) tip.textContent = kbNameOf(kbId);
  if ($("#view-docs").classList.contains("active")) loadDocs();
  if ($("#view-graph").classList.contains("active")) refreshGraph($("#graph-search").value.trim());
  loadKbStatus();
  // 知识库即问答语境：一旦切换就开启新对话，避免沿用旧库的会话绑定
  if (changed || opts.resetChat) newChat();
}

$("#chat-kb").addEventListener("change", (e) => {
  setKb(parseInt(e.target.value, 10));
});
$("#graph-kb").addEventListener("change", (e) => setKb(parseInt(e.target.value, 10)));
$("#kb-tabs").addEventListener("click", (e) => {
  const tab = e.target.closest(".kb-tab");
  if (tab) setKb(parseInt(tab.dataset.id, 10));
});

/* ---------- 新建知识库：可选本地文件夹作为数据来源 ---------- */
let kbBrowsePath = "";

function openKbModal() {
  $("#kb-name").value = "";
  $("#kb-source-input").value = "";
  $("#kb-browse-panel").style.display = "none";
  $("#kb-error").textContent = "";
  $("#kb-modal").classList.add("show");
  setTimeout(() => $("#kb-name").focus(), 30);
}

function closeKbModal() {
  $("#kb-modal").classList.remove("show");
}

function kbError(msg) {
  $("#kb-error").textContent = msg || "";
}

/* 浏览器拿不到本地绝对路径，本地后端代为列目录；只列文件夹名，不读文件内容 */
async function browseDirs(path) {
  let data;
  try {
    data = await api("/api/fs/dirs" + (path ? "?path=" + encodeURIComponent(path) : ""));
  } catch (e) {
    kbError(e.message);
    return;
  }
  kbError("");
  kbBrowsePath = data.path;
  $("#kb-cur-path").textContent = data.path;
  $("#kb-cur-path").title = data.path;
  $("#kb-up").disabled = !data.parent;
  $("#kb-browse-panel").dataset.parent = data.parent || "";
  $("#kb-roots").innerHTML = (data.roots || [])
    .map((p) => `<button class="kb-dir" data-path="${escapeHtml(p)}" style="width:auto">${escapeHtml(p)}</button>`)
    .join("");
  $("#kb-dir-list").innerHTML = data.dirs.length
    ? data.dirs.map((d) => `<button class="kb-dir" data-path="${escapeHtml(d.path)}" title="${escapeHtml(d.path)}">${escapeHtml(d.name)}</button>`).join("")
    : '<div class="kb-dir-empty">（没有子文件夹）</div>';
}

$("#kb-cancel").addEventListener("click", closeKbModal);
$("#kb-modal").addEventListener("click", (e) => {
  if (e.target === e.currentTarget) closeKbModal();
});
$("#kb-browse").addEventListener("click", async () => {
  $("#kb-browse-panel").style.display = "";
  await browseDirs($("#kb-source-input").value.trim());
});
$("#kb-dir-list").addEventListener("click", (e) => {
  const btn = e.target.closest(".kb-dir");
  if (btn) browseDirs(btn.dataset.path);
});
$("#kb-roots").addEventListener("click", (e) => {
  const btn = e.target.closest(".kb-dir");
  if (btn) browseDirs(btn.dataset.path);
});
$("#kb-up").addEventListener("click", () => {
  const parent = $("#kb-browse-panel").dataset.parent;
  if (parent) browseDirs(parent);
});
$("#kb-use-cur").addEventListener("click", () => {
  if (kbBrowsePath) $("#kb-source-input").value = kbBrowsePath;
  $("#kb-browse-panel").style.display = "none";
});
$("#kb-create").addEventListener("click", async () => {
  const name = $("#kb-name").value.trim();
  if (!name) return kbError("名称不能为空");
  const sourceDir = $("#kb-source-input").value.trim();
  const btn = $("#kb-create");
  btn.disabled = true;
  btn.textContent = "创建中…";
  try {
    const body = { name };
    if (sourceDir) body.source_dir = sourceDir;
    const r = await api("/api/kbs", { method: "POST", body: JSON.stringify(body) });
    closeKbModal();
    await loadKbs();
    await setKb(r.id);
    if (r.scan) {
      const s = r.scan;
      toast(`知识库已创建：新增 ${s.added} 份、变更 ${s.updated} 份、移除 ${s.removed} 份` +
        (s.failed.length ? `，${s.failed.length} 份读取失败` : ""));
      loadDocs();
    } else {
      toast("知识库已创建");
    }
  } catch (e) {
    kbError(e.message);
  } finally {
    btn.disabled = false;
    btn.textContent = "创建";
  }
});

$("#btn-new-kb").addEventListener("click", async () => {
  openKbModal();
});

$("#btn-rename-kb").addEventListener("click", async () => {
  if (currentKbId == null) return;
  const cur = KBS.find((k) => k.id === currentKbId);
  const name = prompt("重命名知识库：", cur ? cur.name : "");
  if (name == null || !name.trim()) return;
  try {
    await api("/api/kbs/" + currentKbId, {
      method: "PUT",
      body: JSON.stringify({ name: name.trim() }),
    });
    await loadKbs(currentKbId);
    toast("已重命名");
  } catch (e) {
    toast(e.message, false);
  }
});

$("#btn-rescan-kb").addEventListener("click", async (e) => {
  if (currentKbId == null) return;
  const btn = e.currentTarget;
  btn.disabled = true;
  btn.textContent = "扫描中…";
  try {
    const r = await api(`/api/kbs/${currentKbId}/source/scan`, { method: "POST" });
    toast(`扫描完成：新增 ${r.added} 份、变更 ${r.updated} 份、移除 ${r.removed} 份` +
      (r.failed.length ? `，${r.failed.length} 份读取失败` : ""));
    loadDocs();
  } catch (err) {
    toast(err.message, false);
  } finally {
    btn.disabled = false;
    btn.textContent = "重扫目录";
  }
});

$("#btn-del-kb").addEventListener("click", async () => {
  if (currentKbId == null) return;
  const cur = KBS.find((k) => k.id === currentKbId);
  const extra = cur && cur.source_dir ? "\n（文件夹来源的原始文件不会被删除，只清理索引）" : "";
  if (!confirm(`确定删除知识库「${cur ? cur.name : ""}」？\n其下全部文档、分块与图谱关系将一并删除，且不可恢复。${extra}`)) return;
  try {
    const r = await api("/api/kbs/" + currentKbId, { method: "DELETE" });
    toast(`已删除知识库（含 ${r.removed_docs} 份文档）`);
    await loadKbs();
    await setKb(currentKbId, { resetChat: true });
  } catch (e) {
    toast(e.message, false);
  }
});

/* ================= 视图路由 ================= */
let graphChart = null;
$("#nav").addEventListener("click", (e) => {
  const item = e.target.closest(".nav-item");
  if (!item) return;
  $$(".nav-item").forEach((n) => n.classList.remove("active"));
  item.classList.add("active");
  const view = item.dataset.view;
  $$(".view").forEach((v) => v.classList.remove("active"));
  $("#view-" + view).classList.add("active");
  if (view === "chat") {
    // 切回问答视图：最后一条回答若仍是「生成中 / 未完成」占位，就从数据库跟踪刷新。
    // 后端生成与连接已解耦，切页期间照样跑完并落库，这里负责把结果取回来。
    if (currentChatId != null && !sending && lastBotIncomplete()) ensureChatFresh();
    scrollChat(true);
  }
  if (view === "docs") loadDocs();
  if (view === "graph") initGraph();
  if (view === "settings") loadSettings();
});

/* 浏览器标签页 / 预览面板重新可见时，也把后台已生成的回答取回来 */
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState !== "visible") return;
  if (!$("#view-chat").classList.contains("active")) return;
  if (currentChatId != null && !sending && lastBotIncomplete()) ensureChatFresh();
});

/* ================= 聊天 ================= */
const CHAT_ID_KEY = "chat_id";
let currentChatId = null;
let sending = false;
let sendSeq = 0;          // 流式请求序号：切换会话/新对话后，旧响应停止渲染
let restoring = false;    // 恢复历史消息时的防重入标志

/* 当前会话持久化到 localStorage：视图切换、页面刷新或预览面板重建后，
   前端内存状态会全部丢失，靠这个 id 才能从数据库把问答记录取回来。 */
function rememberChat(chatId) {
  currentChatId = chatId;
  if (chatId == null) localStorage.removeItem(CHAT_ID_KEY);
  else localStorage.setItem(CHAT_ID_KEY, String(chatId));
}
function forgetChat() { rememberChat(null); }

/* 切换会话 / 新对话：只让旧响应停止渲染，绝不取消 HTTP 请求。
   以前这里会 abort()，服务端 SSE 生成器随即被取消，回答半途而废只留下
   「本轮回答未完成」占位。现在生成已与连接解耦，保持请求读完，
   后台才能把完整回答写进原会话，切回来就能看到。 */
function stopActiveStream() {
  sendSeq++;
  stopChatRefresh();
  sending = false;
  $("#btn-send").disabled = false;
}

function showEmptyChat() {
  $("#msg-wrap").innerHTML = `
    <div class="empty" id="chat-empty">
      <div class="eicon"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg></div>
      <div class="etitle">向知识库提问吧</div>
      <div class="ehint">当前知识库：<b>${escapeHtml(kbNameOf(currentKbId))}</b> · 回答基于该库已上传文档</div>
      <div class="sugs">
        <button class="sug" data-q="这份资料的核心内容是什么？">这份资料的核心内容是什么？</button>
        <button class="sug" data-q="总结文档里的关键实体和它们的关系">总结关键实体和关系</button>
        <button class="sug" data-q="用知识图谱梳理一下主要脉络">用知识图谱梳理主要脉络</button>
        <button class="sug" data-q="文档中提到了哪些流程或方法？">文档中提到哪些流程或方法？</button>
      </div>
    </div>`;
}

function newChat() {
  stopActiveStream();
  forgetChat();
  showEmptyChat();
  loadChatList();
}
$("#btn-new-chat").addEventListener("click", newChat);

$("#chat-input").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) {
    e.preventDefault();
    sendQuery();
  }
});
$("#btn-send").addEventListener("click", sendQuery);

function escapeHtml(s) {
  // 引号也必须转义：知识库名/文件名/错误信息会被拼进 title="..." 这类属性里，
  // 只转义 &<> 时一个双引号就能闭合属性并注入事件处理器。
  return String(s ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

/* Markdown 渲染 + [n] 引用转上标。
   marked / DOMPurify 均随项目本地打包，离线可用；模型输出先清洗再插入 DOM，
   避免回答中的原始 HTML、事件属性或危险 URL 注入页面。 */
function renderMd(text) {
  const parsed = window.marked.parse(String(text || ""), {
    gfm: true,
    breaks: true,
  });
  const clean = window.DOMPurify.sanitize(parsed, {
    FORBID_TAGS: ["img", "style", "script", "iframe", "object", "embed", "form"],
    FORBID_ATTR: ["style", "srcset"],
  });
  const template = document.createElement("template");
  template.innerHTML = clean;

  /* 只改写正文文本节点：代码、链接地址和已有标签属性里的 [1] 保持原样。 */
  const walker = document.createTreeWalker(template.content, NodeFilter.SHOW_TEXT);
  const textNodes = [];
  while (walker.nextNode()) {
    const node = walker.currentNode;
    const parent = node.parentElement;
    if (!parent || !parent.closest("pre, code")) textNodes.push(node);
  }
  for (const node of textNodes) {
    if (!/\[\d{1,2}\]/.test(node.nodeValue)) continue;
    const fragment = document.createDocumentFragment();
    let last = 0;
    const re = /\[(\d{1,2})\]/g;
    let match;
    while ((match = re.exec(node.nodeValue))) {
      fragment.append(document.createTextNode(node.nodeValue.slice(last, match.index)));
      const sup = document.createElement("sup");
      sup.className = "cite";
      sup.dataset.n = match[1];
      sup.textContent = `[${match[1]}]`;
      fragment.appendChild(sup);
      last = re.lastIndex;
    }
    fragment.append(document.createTextNode(node.nodeValue.slice(last)));
    node.replaceWith(fragment);
  }

  /* 表格在窄屏可横向滚动；外链新标签打开，避免模型回答带走当前工作台。 */
  template.content.querySelectorAll("table").forEach((table) => {
    const wrapper = document.createElement("div");
    wrapper.className = "markdown-table-scroll";
    table.parentNode.insertBefore(wrapper, table);
    wrapper.appendChild(table);
  });
  template.content.querySelectorAll("a[href]").forEach((link) => {
    link.target = "_blank";
    link.rel = "noopener noreferrer";
  });
  return template.innerHTML;
}

/* ===== 模型速率与 token 用量 ===== */
/* 与后端 providers.estimate_tokens 同口径：CJK ≈1 token/字，其余 ≈1/4 token/字符 */
function estimateTokens(text) {
  if (!text) return 0;
  let cjk = 0;
  for (const ch of text) if (ch >= "\u3400" && ch <= "\u9fff") cjk++;
  return Math.max(1, Math.round(cjk + (text.length - cjk) / 4));
}
const fmtInt = (n) => (n || 0).toLocaleString("en-US");
/* 上下文窗口/引用条数这类大数字：12345 → 12.3K，1000000 → 1M */
function fmtCtx(n) {
  n = +n || 0;
  if (n >= 1000000) return (n / 1000000).toFixed(n % 1000000 ? 1 : 0) + "M";
  if (n >= 1000) return (n / 1000).toFixed(n % 1000 ? 1 : 0) + "K";
  return String(n);
}

/* 流式过程中的实时速率（按字符估算，最终被 stats 事件的精确值替换） */
function updateLiveUsage(msgEl, acc, firstDeltaAt) {
  const el = msgEl.querySelector(".usage-line");
  if (!el) return;
  const toks = estimateTokens(acc);
  const secs = Math.max((performance.now() - firstDeltaAt) / 1000, 0.05);
  el.style.display = "block";
  el.textContent = `正在生成… 约 ${fmtInt(toks)} tok · ${(toks / secs).toFixed(1)} tok/s（实时估算）`;
}

function hideUsage(msgEl) {
  const el = msgEl && msgEl.querySelector(".usage-line");
  if (el) el.style.display = "none";
}

function showUsage(msgEl, s) {
  if (!msgEl || !s) return;
  const el = msgEl.querySelector(".usage-line");
  if (!el) return;
  const parts = [];
  if (s.model) parts.push("⚡ " + s.model);
  if (s.ttft_ms != null) parts.push("首字 " + (s.ttft_ms / 1000).toFixed(2) + "s");
  if (s.tps) parts.push((+s.tps).toFixed(1) + " tok/s");
  parts.push("↑" + fmtInt(s.prompt_tokens) + " ↓" + fmtInt(s.completion_tokens));
  if (s.reasoning_tokens) parts.push("💭 含思考 " + fmtInt(s.reasoning_tokens));
  const total = s.total_tokens || (s.prompt_tokens || 0) + (s.completion_tokens || 0);
  let line = parts.join(" · ") + " · 共 " + fmtInt(total) + " tokens";
  // 模型原生上下文窗口（探测得到时才显示）：直观看本轮的输入+输出占了多少
  if (s.context_window) {
    const pct = total ? Math.min(100, (total / s.context_window) * 100) : 0;
    const pctText = pct > 0 && pct < 1 ? pct.toFixed(1) : String(Math.round(pct));
    line += " · 上下文 " + fmtCtx(total) + "/" + fmtCtx(s.context_window) + "（" + pctText + "%）";
  }
  if (s.aux_tokens) line += "（另检索辅助 " + fmtInt(s.aux_tokens) + "）";
  if (s.estimated) line += " · 估算值";
  if (s.latency_ms) line += " · 总耗时 " + (s.latency_ms / 1000).toFixed(1) + "s";
  el.textContent = line;
  el.title = "↑ 提示 tokens · ↓ 生成 tokens（含 💭 思考 tokens）· tok/s 只按正文输出计算；「估算值」表示模型服务未返回精确用量，按字符数粗略折算";
  el.style.display = "block";
}

function appendMsg(role, content = "", refs = null, msgId = null, createdAt = null) {
  const empty = $("#chat-empty");
  if (empty) empty.remove();
  // 数据库中已有 created_at 的历史消息用库里的时间；新发出的消息用客户端当前时间
  const ts = createdAt == null ? Date.now() / 1000 : createdAt;
  const d = toDate(ts);
  const timeHtml = d
    ? `<time class="msg-time" datetime="${d.toISOString()}" title="${escapeHtml(fmtDateTimeFull(ts))}">${escapeHtml(fmtDateTime(ts))}</time>`
    : "";
  const wrap = document.createElement("div");
  wrap.className = "msg " + (role === "user" ? "user" : "bot");
  const avatar = role === "user" ? "我" : "AI";
  wrap.innerHTML = `
    <div class="avatar">${avatar}</div>
    <div class="bubble">
      <div class="who"><span class="who-name">${role === "user" ? "你" : "知识库助手"}</span>${timeHtml}<button class="copy-btn" type="button" title="复制这段文本" aria-label="复制这段文本"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg></button></div>
      <div class="content${role === "bot" ? " markdown-body" : ""}"></div>
      <div class="refs-panel" style="display:none"></div>
      <div class="usage-line" style="display:none"></div>
    </div>`;
  if (role === "bot") {
    wrap.dataset.msgId = msgId || "";
    const bar = document.createElement("div");
    bar.className = "vote-bar";
    bar.innerHTML = `
      <button class="vote-btn" data-vote="1" title="回答有帮助">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M7 10v12"/><path d="M15 5.88 14 10h5.83a2 2 0 0 1 1.92 2.56l-2.33 8A2 2 0 0 1 17.5 22H4a2 2 0 0 1-2-2v-8a2 2 0 0 1 2-2h2.76a2 2 0 0 0 1.79-1.11L12 2a3.13 3.13 0 0 1 3 3.88Z"/></svg>
        有用</button>
      <button class="vote-btn" data-vote="-1" title="回答有待改进">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M17 14V2"/><path d="M9 18.12 10 14H4.17a2 2 0 0 1-1.92-2.56l2.33-8A2 2 0 0 1 6.5 2H20a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2h-2.76a2 2 0 0 0-1.79 1.11L12 22a3.13 3.13 0 0 1-3-3.88Z"/></svg>
        待改进</button>
      <span class="vote-done" style="display:none">✓ 已反馈</span>`;
    wrap.querySelector(".bubble").appendChild(bar);
  }
  const contentEl = wrap.querySelector(".content");
  if (role === "user") contentEl.textContent = content;
  else contentEl.innerHTML = renderMd(content);
  $("#msg-wrap").appendChild(wrap);
  scrollChat(role === "user");
  return wrap;
}

function scrollChat(force = false) {
  const box = $("#chat-messages");
  // 用户上翻阅读历史时不强行拉回底部：仅贴近底部或新消息入列时才滚动
  const nearBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 90;
  if (force || nearBottom) box.scrollTop = box.scrollHeight;
}

function showRefs(msgEl, refs, triples = [], entities = [], searchQuery = null, web = null, extra = null) {
  const panel = msgEl.querySelector(".refs-panel");
  const webInfo = !!(web && web.enabled);
  const narrative = (extra && extra.narrative) || "";
  const noteCtx = (extra && extra.notes) || "";
  if ((!refs || !refs.length) && !triples.length && !webInfo && !narrative && !noteCtx) return;
  let html = "";
  if (webInfo) {
    html += web.error
      ? `<div class="rp-line rp-web err">联网搜索失败：${escapeHtml(web.error)}（已回退到知识库）</div>`
      : `<div class="rp-line rp-web">联网搜索：获取 ${web.count || 0} 条网页结果</div>`;
  }
  if (webInfo && web.query) {
    html += `<div class="rp-line">联网检索词：<b>${escapeHtml(web.query)}</b></div>`;
  }
  if (searchQuery) {
    html += `<div class="rp-line">检索词（已做多轮指代消解）：<b>${escapeHtml(searchQuery)}</b></div>`;
  }
  if (narrative) {
    html += `<details class="graph-read"><summary class="rp-title">图谱解读（AI 读到的结构）</summary>` +
      `<div style="white-space:pre-wrap;font-size:12px;line-height:1.75;color:var(--text-2);margin-top:6px">${escapeHtml(narrative)}</div></details>`;
  }
  if (noteCtx) {
    html += `<details class="graph-read"><summary class="rp-title">笔记链接（反链接与知识网络）</summary>` +
      `<div style="white-space:pre-wrap;font-size:12px;line-height:1.75;color:var(--text-2);margin-top:6px">${escapeHtml(noteCtx)}</div></details>`;
  }
  if (refs && refs.length) {
    html += `<div class="rp-title">引用来源（${refs.length}）</div>`;
    html += refs
      .map((r) => {
        const badge = r.source === "web" ? '<span class="ref-badge">网页</span>' : "";
        const doc = r.url
          ? `<a class="ref-doc ref-link" href="${escapeHtml(r.url)}" target="_blank" rel="noopener noreferrer" title="${escapeHtml(r.url)}">${escapeHtml(r.doc)}</a>`
          : `<span class="ref-doc">${escapeHtml(r.doc)}</span>`;
        return `<div class="ref-item" data-n="${r.n}"><span class="ref-n">${r.n}</span>
          <div>${doc}${badge}
          <span class="ref-score">${r.score}</span>
          <div class="ref-text">${escapeHtml(r.text)}</div></div></div>`;
      })
      .join("");
  }
  if (triples && triples.length) {
    html += `<div class="triples"><span class="rp-title">图谱三元组（${triples.length}）</span>` +
      triples.map((t) => `<span class="tag">${escapeHtml(t)}</span>`).join("") + "</div>";
  }
  if (entities && entities.length) {
    html += `<div class="rp-line" style="margin-top:8px"><span class="rp-title">命中实体</span>` + entities.map((e) => `<span class="tag">${escapeHtml(e)}</span>`).join("") + `</div>`;
  }
  if (html) {
    panel.innerHTML = html;
    panel.style.display = "block";
  }
}

async function sendQuery() {
  const input = $("#chat-input");
  const query = input.value.trim();
  if (!query || sending) return;
  sending = true;
  $("#btn-send").disabled = true;
  input.value = "";
  input.style.height = "auto";
  const nowSec = Date.now() / 1000;
  appendMsg("user", query, null, null, nowSec);
  const botEl = appendMsg("bot", "", null, null, nowSec);
  const contentEl = botEl.querySelector(".content");
  contentEl.innerHTML = '<span class="pending-note">正在检索并生成回答…</span>';

  let acc = "";
  let statsData = null;
  let firstDeltaAt = null;
  /* 流式渲染合并：SSE 每 token 一次 delta，直接 innerHTML 全量重渲是 O(n²) 成本，
     长回答会越写越卡。用 rAF 把同一帧内的多个 delta 合并成一次渲染。 */
  let renderQueued = false;
  function flushRender() {
    renderQueued = false;
    if (seq !== sendSeq) return;  // 已切到其他会话：丢弃积压渲染，防止旧内容闪回
    contentEl.innerHTML = renderMd(acc);
    updateLiveUsage(botEl, acc, firstDeltaAt);
    scrollChat();
  }
  function queueRender() {
    if (renderQueued) return;
    renderQueued = true;
    requestAnimationFrame(flushRender);
  }
  const seq = ++sendSeq;
  try {
    const res = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        chat_id: currentChatId,
        query,
        mode: $("#chat-mode").value,
        kb_id: currentKbId,
        web: $("#web-search").checked,
        // 空串 = 跟随「模型设置」里的默认思考深度；其它值只影响本次请求
        reasoning: $("#chat-reasoning") ? $("#chat-reasoning").value : "",
      }),
    });
    if (!res.ok) {
      let msg = "HTTP " + res.status;
      try { const j = await res.json(); if (j && j.detail) msg = j.detail; } catch (e) {}
      throw new Error(msg);
    }
    // 响应头里的会话 id 在流开始之前就可用：此刻就落盘，
    // 即便马上切页 / 刷新导致 SSE 中断，也知道该去哪个会话恢复记录。
    const hdrChatId = parseInt(res.headers.get("X-Chat-Id") || "", 10);
    if (Number.isFinite(hdrChatId) && hdrChatId > 0 && hdrChatId !== currentChatId) {
      rememberChat(hdrChatId);
      loadChatList();
    }
    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buf = "";
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      // 已切到新对话/其他会话：继续把响应读完但不渲染，保证后端这一轮
      // 生成正常跑完并落库；中途 return 会让连接悬着，反而拖累服务端。
      if (seq !== sendSeq) continue;
      buf += decoder.decode(value, { stream: true });
      const parts = buf.split("\n\n");
      buf = parts.pop();
      for (const part of parts) {
        const evMatch = part.match(/^event: (.+)$/m);
        const dataMatch = part.match(/^data: (.+)$/m);
        if (!evMatch || !dataMatch) continue;
        const ev = evMatch[1];
        let data = {};
        try { data = JSON.parse(dataMatch[1]); } catch (e) {}
        if (ev === "chat") {
          // 会话 id 在流开始时即落盘：即使随后切页 / 刷新导致连接中断，
          // 也能凭这个 id 从数据库恢复这轮问答记录。
          if (data.chat_id && data.chat_id !== currentChatId) {
            rememberChat(data.chat_id);
            loadChatList();
          }
        } else if (ev === "meta") {
          showRefs(botEl, data.refs, data.graph_triples, data.graph_entities, data.search_query, data.web,
            { narrative: data.graph_narrative, paths: data.graph_paths, notes: data.notes });
        } else if (ev === "delta") {
          if (firstDeltaAt === null) firstDeltaAt = performance.now();
          acc += data.text;
          queueRender();
        } else if (ev === "stats") {
          statsData = data;
          showUsage(botEl, data);
        } else if (ev === "error") {
          acc += (acc ? "\n\n" : "") + "**生成失败：" + (data.message || "请检查模型配置") + "**";
          contentEl.innerHTML = renderMd(acc);
        } else if (ev === "end") {
          if (data.chat_id && data.chat_id !== currentChatId) {
            rememberChat(data.chat_id);
            loadChatList();
          }
          if (data.message_id) botEl.dataset.msgId = data.message_id;
          if (!statsData) hideUsage(botEl);  // 无用量数据（如知识库为空的固定回复）时隐藏行
        }
      }
    }
    if (seq !== sendSeq) return;
    if (!acc) contentEl.innerHTML = '<span style="color:var(--muted)">（未收到回答正文。可在「模型设置」调大「最大生成 token 数 / 自动续写轮数」，或调小引用条数后重试。）</span>';
  } catch (e) {
    if (seq !== sendSeq) return;  // 已切换会话：旧响应不再渲染
    hideUsage(botEl);
    contentEl.innerHTML = `<span style="color:var(--red)">请求失败：${escapeHtml(e.message)}。请确认模型设置正确。</span>`;
  } finally {
    if (seq === sendSeq) {
      sending = false;
      $("#btn-send").disabled = false;
      input.focus();
    }
  }
}

/* 复制某条消息的正文（不含引用面板、用量行等附属信息） */
async function copyMessageText(btn) {
  const msgEl = btn.closest(".msg");
  const contentEl = msgEl && msgEl.querySelector(".content");
  if (contentEl && contentEl.querySelector(".pending-note")) {
    toast("回答还在生成中，稍后再复制", false);
    return;
  }
  const text = (contentEl ? contentEl.innerText || contentEl.textContent : "").trim();
  if (!text) {
    toast("这条消息还没有可复制的内容", false);
    return;
  }
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(text);
    } else {
      // 非安全上下文（http + 局域网 IP）没有 clipboard API，退回 execCommand
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.style.position = "fixed";
      ta.style.top = "-9999px";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      document.execCommand("copy");
      ta.remove();
    }
    btn.classList.add("copied");
    btn.title = "已复制";
    toast("已复制到剪贴板");
    setTimeout(() => { btn.classList.remove("copied"); btn.title = "复制这段文本"; }, 1200);
  } catch (e) {
    toast("复制失败：" + (e && e.message ? e.message : "浏览器不允许访问剪贴板"), false);
  }
}

/* 历史会话 / 建议问题 / 引用跳转（事件委托） */
$("#msg-wrap").addEventListener("click", async (e) => {
  // 复制按钮：用户与助手两侧都有
  const copyBtn = e.target.closest(".copy-btn");
  if (copyBtn) {
    e.stopPropagation();
    copyMessageText(copyBtn);
    return;
  }
  // 空态建议问题：点一下即填入输入框
  const sug = e.target.closest(".sug");
  if (sug) {
    const inp = $("#chat-input");
    inp.value = sug.dataset.q || "";
    inp.dispatchEvent(new Event("input"));
    inp.focus();
    return;
  }
  // 引用上标 [n] → 滚动到下方对应来源并高亮
  const cite = e.target.closest("sup.cite");
  if (cite) {
    const n = cite.dataset.n;
    // 只在当前这条回答的引用面板里找：全局查找会跳到历史消息的同号引用
    const msgEl = cite.closest(".msg");
    const ref = msgEl && msgEl.querySelector(`.refs-panel .ref-item[data-n="${n}"]`);
    if (ref) {
      ref.scrollIntoView({ behavior: "smooth", block: "nearest" });
      ref.classList.remove("flash");
      void ref.offsetWidth; // 重启动画
      ref.classList.add("flash");
    }
    return;
  }
  const btn = e.target.closest(".vote-btn");
  if (!btn) return;
  const msgEl = btn.closest(".msg");
  const msgId = msgEl && msgEl.dataset.msgId;
  if (!msgId) {
    toast("回答完成后才能评价", false);
    return;
  }
  try {
    const r = await api("/api/feedback", {
      method: "POST",
      body: JSON.stringify({ message_id: parseInt(msgId, 10), vote: parseInt(btn.dataset.vote, 10) }),
    });
    const bar = btn.closest(".vote-bar");
    bar.querySelectorAll(".vote-btn").forEach((b) => (b.style.display = "none"));
    bar.querySelector(".vote-done").style.display = "inline";
    toast(r.recorded ? "感谢反馈，将用于改进后续检索" : "已记录（该回答无引用分块）");
  } catch (err) {
    toast(err.message, false);
  }
});

async function loadChatList() {
  const chats = await api("/api/chats");
  const box = $("#chat-list");
  box.innerHTML = '<div class="label">历史会话</div>';
  if (!chats.length) {
    box.innerHTML += '<div style="font-size:12px;color:var(--muted);padding:8px 10px">暂无会话</div>';
    return;
  }
  for (const c of chats) {
    const el = document.createElement("div");
    el.className = "chat-item" + (c.id === currentChatId ? " active" : "");
    const kbMini = c.kb_name ? `<span class="kb-mini">${escapeHtml(c.kb_name)}</span>` : "";
    const when = fmtChatTime(c.created_at);
    const timeHtml = when
      ? `<span class="chat-time" title="${escapeHtml(fmtDateTimeFull(c.created_at))}">${escapeHtml(when)}</span>`
      : "";
    el.innerHTML = `<span class="t"><span class="ct">${escapeHtml(c.title || "对话")}</span>${kbMini}</span>${timeHtml}<span class="x" title="删除">✕</span>`;
    el.addEventListener("click", () => openChat(c.id, c.kb_id));
    el.querySelector(".x").addEventListener("click", async (e) => {
      e.stopPropagation();
      try {
        await api("/api/chats/" + c.id, { method: "DELETE" });
      } catch (err) {
        toast(err.message, false);
        return;
      }
      if (currentChatId === c.id) $("#btn-new-chat").click();
      else loadChatList();
    });
    box.appendChild(el);
  }
}

/* 以数据库为准重建消息区：页面刷新、视图状态丢失、打开历史会话都走这里。
   每条消息带 created_at，恢复后仍显示原始发送时间。 */
function renderChatMessages(msgs) {
  $("#msg-wrap").innerHTML = "";
  if (!msgs || !msgs.length) {
    showEmptyChat();
    return;
  }
  for (const m of msgs) {
    const el = appendMsg(m.role === "user" ? "user" : "bot", m.content, m.refs, m.id, m.created_at);
    if (m.role !== "user" && m.refs && m.refs.length) showRefs(el, m.refs);
    if (m.role !== "user" && m.stats) showUsage(el, m.stats);  // 历史回答的用量与速率
  }
}

/* ===== 后台生成跟踪 =====
   后端已把回答生成与 SSE 连接解耦：切页、切标签、预览面板重建都不会让生成
   中断，完整回答会写进数据库。前端回到问答页时轮询当前会话，直到最后一条
   助手消息变成完整回答，避免停留在「本轮回答未完成」的占位状态。 */
let refreshTimer = null;
let refreshSig = "";
let refreshTries = 0;

function stopChatRefresh() {
  if (refreshTimer) { clearTimeout(refreshTimer); refreshTimer = null; }
  refreshSig = "";
  refreshTries = 0;
}

function isIncompleteAnswer(text) {
  const t = (text || "").trim();
  return !t || t.includes("正在检索并生成回答") || t.includes("本轮回答未完成")
    || t.includes("未收到回答正文") || t.includes("（无输出");
}

function lastBotIncomplete() {
  const bots = $$("#msg-wrap .msg.bot");
  if (!bots.length) return true;
  const c = bots[bots.length - 1].querySelector(".content");
  return isIncompleteAnswer(c ? c.textContent : "");
}

async function ensureChatFresh() {
  if (refreshTimer || sending || currentChatId == null) return;
  const id = currentChatId;
  refreshTries = 0;
  refreshSig = "";

  const tick = async () => {
    refreshTimer = null;
    if (currentChatId !== id || sending) return;
    let msgs = [];
    try {
      msgs = await api(`/api/chats/${id}/messages`);
    } catch (e) {
      forgetChat();
      showEmptyChat();
      loadChatList();
      return;
    }
    if (currentChatId !== id) return;
    // 只在内容变化时重建 DOM，避免轮询期间反复闪烁
    const sig = msgs.map((m) => `${m.id}:${(m.content || "").length}`).join("|");
    if (sig !== refreshSig) {
      refreshSig = sig;
      renderChatMessages(msgs);
      scrollChat(true);
    }
    const last = msgs.length ? msgs[msgs.length - 1] : null;
    // 只跟踪「刚刚发生」的这一轮：占位若是十几分钟前的历史记录，
    // 后台任务早已结束，继续轮询只是白白打接口。
    // 阈值要覆盖多轮续写 + 单轮 120s 超时，否则生成还没结束就被判成历史记录。
    if (last && last.created_at) {
      const ts = last.created_at > 1e12 ? last.created_at / 1000 : last.created_at;
      if (Date.now() / 1000 - ts > 900) return;
    }
    const done = last && last.role === "assistant" && !isIncompleteAnswer(last.content);
    refreshTries++;
    // 约 7.5 分钟：自动续写最多 5 轮 × 单轮 120s 超时，切走期间后台仍可能在生成
    if (done || refreshTries >= 300) return;
    refreshTimer = setTimeout(tick, 1500);
  };
  await tick();
}

/* 首屏恢复上次会话：先校验会话是否仍存在（可能已被删除），并同步其绑定的知识库。
   问答消息在后端流式开始时就已落库，因此中断的生成也能恢复出已有内容。 */
async function restoreLastChat(chatId) {
  if (restoring) return;
  restoring = true;
  try {
    const chats = await api("/api/chats");
    const c = chats.find((x) => x.id === chatId);
    if (!c) { forgetChat(); return; }
    if (c.kb_id != null && KBS.some((k) => k.id === c.kb_id)) {
      currentKbId = c.kb_id;
      localStorage.setItem("kb_id", c.kb_id);
      renderKbSelectors();
      renderKbTabs();
      const tip = $("#upload-kb-name");
      if (tip) tip.textContent = kbNameOf(c.kb_id);
    }
    rememberChat(chatId);
    const msgs = await api(`/api/chats/${chatId}/messages`);
    renderChatMessages(msgs);
    scrollChat(true);
  } catch (e) {
    forgetChat();
  } finally {
    restoring = false;
  }
}

async function openChat(chatId, kbId) {
  stopActiveStream();  // 旧回答停止渲染，但请求继续，让后端把完整回答写进原会话
  rememberChat(chatId);
  // 会话绑定某个知识库：打开时同步切换当前知识库
  if (kbId != null && kbId !== currentKbId && KBS.some((k) => k.id === kbId)) {
    currentKbId = kbId;
    localStorage.setItem("kb_id", kbId);
    renderKbSelectors();
    renderKbTabs();
    const tip = $("#upload-kb-name");
    if (tip) tip.textContent = kbNameOf(kbId);
  }
  const msgs = await api(`/api/chats/${chatId}/messages`);
  renderChatMessages(msgs);
  loadChatList();
  scrollChat(true);
}

/* ================= 文档库 ================= */
let docsTimer = null;
let docsSeq = 0;   // 请求序号：切换知识库后丢弃迟到的旧响应，避免列表显示成别的库
let DOCS = [];     // 当前列表快照：删除确认需要区分「文件夹来源 / 上传副本」

async function loadDocs() {
  const seq = ++docsSeq;
  const q = currentKbId != null ? `?kb_id=${currentKbId}` : "";
  const docs = await api("/api/documents" + q);
  if (seq !== docsSeq) return;  // 期间已切换知识库或发起了新请求
  DOCS = docs;
  const tbody = $("#docs-tbody");
  tbody.innerHTML = "";
  $("#docs-empty").style.display = docs.length ? "none" : "block";
  // 空表时连表头一起隐藏，避免留下一个空壳数据区
  $("#docs-table-wrap").style.display = docs.length ? "" : "none";
  let totalChunks = 0, done = 0;
  for (const d of docs) {
    totalChunks += d.chunk_count;
    if (d.status === "done") done++;
    const tr = document.createElement("tr");
    const statusMap = {
      done: '<span class="badge done"><i class="dot"></i>已完成</span>',
      processing: `<span class="badge processing"><i class="dot"></i>处理中·${escapeHtml(d.stage || "")}</span>`,
      pending: '<span class="badge pending"><i class="dot"></i>等待中</span>',
      error: `<span class="badge error"><i class="dot"></i>失败</span>`,
    };
    const noteBadge = d.note_title
      ? `<span class="note-badge" title="Markdown 笔记标题（双链解析依据）">[[${escapeHtml(d.note_title)}]]</span>`
      : "";
    const srcBadge = d.source_path
      ? `<span class="doc-src-badge" title="来自文件夹：${escapeHtml(d.source_path)}（删除只移出索引，不会删原文件）">文件夹</span>`
      : "";
    tr.innerHTML = `
      <td class="doc-name" title="${escapeHtml(d.source_path || d.filename)}">${srcBadge}${noteBadge}${escapeHtml(d.filename)}</td>
      <td class="num">${fmtSize(d.size)}</td>
      <td>${statusMap[d.status] || d.status}${d.error ? `<div class="err-tip" title="${escapeHtml(d.error)}">${escapeHtml(d.error)}</div>` : ""}</td>
      <td class="num">${d.chunk_count || "-"}</td>
      <td class="num">${d.triple_count || "-"}</td>
      <td style="font-size:11px;color:var(--muted)">${escapeHtml((d.embed_tag || "").split("::")[1] || "-")}</td>
      <td class="actions">
        ${d.note_title ? `<button class="small" data-act="links" data-id="${d.id}" title="查看反链接与出链">双链</button>` : ""}
        <button class="small" data-act="reparse" data-id="${d.id}" title="清空分块后重新解析（启用 OCR 后可识别扫描件）">重解析</button>
        <button class="small" data-act="graph" data-id="${d.id}" ${d.status !== "done" ? "disabled" : ""} title="重新用 LLM 抽取实体关系">建图谱</button>
        <button class="small danger" data-act="del" data-id="${d.id}">删除</button>
      </td>`;
    tbody.appendChild(tr);
  }
  $("#docs-sub").textContent = docs.length
    ? `${kbNameOf(currentKbId)} · ${docs.length} 份文档 · ${done} 份就绪 · ${totalChunks} 个分块`
    : `${kbNameOf(currentKbId)} · 暂无文档`;
  const hasProcessing = docs.some((d) => d.status === "processing" || d.status === "pending");
  clearTimeout(docsTimer);
  if (hasProcessing) docsTimer = setTimeout(loadDocs, 2000);
}

/* ---------- 笔记双链：反链接面板 + 存量补解析 ---------- */
async function openNoteLinks(docId) {
  const panel = $("#note-panel");
  $("#note-panel-title").textContent = "加载中…";
  $("#note-panel-meta").textContent = "";
  $("#note-panel-body").innerHTML = "";
  panel.classList.add("show");
  let d;
  try {
    d = await api(`/api/notes/${docId}/backlinks`);
  } catch (e) {
    $("#note-panel-title").textContent = "读取失败";
    $("#note-panel-body").innerHTML = `<div class="note-empty">${escapeHtml(e.message)}</div>`;
    return;
  }
  $("#note-panel-title").textContent = `《${d.meta.title || d.meta.filename}》`;
  const meta = [];
  if (d.meta.tags && d.meta.tags.length) meta.push("标签 " + d.meta.tags.map((t) => "#" + t).join(" "));
  if (d.meta.aliases && d.meta.aliases.length) meta.push("别名 " + d.meta.aliases.join("、"));
  $("#note-panel-meta").textContent = meta.join(" · ") || "Markdown 笔记";

  let html = "";
  if (d.backlinks && d.backlinks.length) {
    html += `<div class="note-sec"><h4>反向链接（${d.backlinks.length}）：谁引用了本笔记</h4>` +
      d.backlinks.map((b) => `<div class="note-item"><span class="src">《${escapeHtml(b.title)}》</span>` +
        (b.anchor ? `（锚点：${escapeHtml(b.anchor)}）` : "") +
        (b.context ? `<div class="quote">${escapeHtml(b.context)}</div>` : "") + `</div>`).join("") +
      `</div>`;
  } else {
    html += `<div class="note-sec"><h4>反向链接</h4><div class="note-empty">暂无其他笔记引用它；上传引用本笔记的 Markdown 后会自动出现</div></div>`;
  }
  if (d.outlinks && d.outlinks.length) {
    html += `<div class="note-sec"><h4>出链（${d.outlinks.length}）：本笔记指向</h4>` +
      d.outlinks.map((o) => `<div class="note-item"><span class="src">` +
        (o.dst_doc_title ? `《${escapeHtml(o.dst_doc_title)}》` : escapeHtml(o.dst_title)) + `</span>` +
        (o.dst_doc_id ? "" : ` <span style="color:var(--yellow)">尚未创建</span>`) +
        (o.anchor ? ` <span class="quote">#${escapeHtml(o.anchor)}</span>` : "") + `</div>`).join("") +
      `</div>`;
  }
  $("#note-panel-body").innerHTML = html;
}
$("#note-panel-close").addEventListener("click", () => $("#note-panel").classList.remove("show"));

// 存量补解析：升级前上传的 .md 没有 note_title，点一次即可补齐双链（不重新向量化）
$("#btn-notes").addEventListener("click", async () => {
  const btn = $("#btn-notes");
  btn.disabled = true;
  btn.textContent = "解析中…";
  try {
    const r = await api("/api/notes/relink", {
      method: "POST",
      body: JSON.stringify({ kb_id: currentKbId }),
    });
    toast(`双链已重建：补解析 ${r.backfilled} 篇笔记，解析 ${r.resolved} 条链接，图谱边 ${r.edges} 条`);
    await loadDocs();
    loadKbStatus();
  } catch (e) {
    toast(e.message, false);
  } finally {
    btn.disabled = false;
    btn.textContent = "笔记双链";
  }
});

tbodyEvents();
function tbodyEvents() {
  $("#docs-tbody").addEventListener("click", async (e) => {
    const btn = e.target.closest("button");
    if (!btn || btn.disabled) return;
    const id = btn.dataset.id;
    if (btn.dataset.act === "links") {
      openNoteLinks(id);
      return;
    }
    if (btn.dataset.act === "del") {
      const doc = DOCS.find((x) => String(x.id) === id);
      const msg = doc && doc.source_path
        ? "从索引中移除该文档及其分块与图谱关系？\n原始文件保留在原文件夹，不会被删除。"
        : "删除该文档及其全部分块与图谱关系？";
      if (!confirm(msg)) return;
      try {
        await api("/api/documents/" + id, { method: "DELETE" });
      } catch (err) {
        toast(err.message, false);
        return;
      }
      loadDocs();
      loadKbs();
    } else if (btn.dataset.act === "reparse") {
      if (!confirm("重新解析会清空该文档现有的分块与图谱关系，再重新处理一遍。\n启用 OCR 后可用它重跑扫描件。继续？")) return;
      btn.disabled = true;
      btn.textContent = "解析中…";
      try {
        await api(`/api/documents/${id}/reprocess`, { method: "POST" });
        toast("已开始重新解析（后台运行）");
      } catch (err) {
        toast(err.message, false);
      }
      setTimeout(loadDocs, 800);
    } else if (btn.dataset.act === "graph") {
      btn.disabled = true;
      btn.textContent = "构建中…";
      try {
        await api(`/api/documents/${id}/graph`, { method: "POST" });
        toast("已开始构建知识图谱（后台运行）");
      } catch (err) {
        toast(err.message, false);
        btn.disabled = false;
        btn.textContent = "建图谱";
        return;
      }
      setTimeout(loadDocs, 800);
    }
  });
}

/* 上传 */
const zone = $("#upload-zone");
zone.addEventListener("click", () => $("#file-input").click());
zone.addEventListener("dragover", (e) => { e.preventDefault(); zone.classList.add("drag"); });
zone.addEventListener("dragleave", () => zone.classList.remove("drag"));
zone.addEventListener("drop", (e) => {
  e.preventDefault();
  zone.classList.remove("drag");
  handleFiles(e.dataTransfer.files);
});
$("#file-input").addEventListener("change", (e) => {
  handleFiles(e.target.files);
  e.target.value = "";
});

async function handleFiles(files) {
  if (!files || !files.length) return;
  const fd = new FormData();
  for (const f of files) fd.append("files", f);
  try {
    const url = "/api/documents/upload" + (currentKbId != null ? "?kb_id=" + currentKbId : "");
    const res = await fetch(url, { method: "POST", body: fd });
    const j = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(j.detail || "上传失败");
    const skipped = j.skipped || [];
    const rejected = j.rejected || [];
    let msg = `已上传 ${(j.doc_ids || []).length} 个文件到「${kbNameOf(currentKbId)}」，后台处理中…`;
    if (skipped.length) msg += `；跳过 ${skipped.length} 个重复文档（内容已存在）`;
    if (rejected.length) msg += `；${rejected.length} 个文件类型不支持`;
    toast(msg);
    loadDocs();
    loadKbs();
  } catch (e) {
    toast(e.message, false);
  }
}

/* ================= 知识图谱 ================= */
let graphInited = false;
let graphData = null;

// 前八色保留原有视觉锚点，后续分类使用区分度更高的色相；超过色板时按黄金角
// 生成新色相，避免实体一多就重新循环几种颜色、不同分类看起来完全同色。
const GRAPH_COLORS = [
  "#4f8cff", "#3dd68c", "#e7c25f", "#f472b6", "#a78bfa", "#fb923c", "#2dd4bf", "#e879f9",
  "#f87171", "#38bdf8", "#a3e635", "#c084fc", "#fbbf24", "#34d399", "#60a5fa", "#f0abfc",
  "#d946ef", "#22d3ee", "#facc15", "#818cf8", "#4ade80", "#fb7185", "#e2e8f0", "#94a3b8",
];
function graphCategoryColor(index) {
  if (index < GRAPH_COLORS.length) return GRAPH_COLORS[index];
  const hue = Math.round((index * 137.508 + 18) % 360);
  return `hsl(${hue} 72% 68%)`;
}

function renderGraphLegend() {
  const box = $("#graph-legend");
  const categories = graphData ? graphData.categories : [];
  box.innerHTML = "";
  categories.forEach((category, index) => {
    const button = document.createElement("button");
    button.type = "button";
    button.dataset.category = category.name;
    button.setAttribute("aria-pressed", "true");
    button.title = "悬停查看该分类；点击显示/隐藏";
    const dot = document.createElement("span");
    dot.className = "legend-dot";
    dot.style.setProperty("--legend-color", graphCategoryColor(index));
    button.append(dot, document.createTextNode(category.name));
    button.addEventListener("mouseenter", () => highlightGraphCategory(category.name));
    button.addEventListener("focus", () => highlightGraphCategory(category.name));
    button.addEventListener("mouseleave", clearGraphHighlight);
    button.addEventListener("blur", clearGraphHighlight);
    button.addEventListener("click", () => {
      graphChart.dispatchAction({ type: "legendToggleSelect", name: category.name });
      const selected = graphChart.getOption().legend[0].selected || {};
      button.setAttribute("aria-pressed", selected[category.name] === false ? "false" : "true");
      highlightGraphCategory(category.name);
    });
    box.appendChild(button);
  });
}

let graphUnfocusedSeries = null;
function clearGraphHighlight() {
  if (!graphChart || !graphUnfocusedSeries) return;
  graphChart.dispatchAction({ type: "downplay", seriesIndex: 0 });
  graphChart.setOption({ series: [graphUnfocusedSeries] });
  graphUnfocusedSeries = null;
}

function highlightNodeNeighborhood(nodeName) {
  if (!graphChart || !graphData) return;
  const series = graphChart.getOption().series[0];
  const nodes = series.data || [];
  const links = series.links || [];
  const keep = new Set([nodes.findIndex((n) => n.name === nodeName)].filter((i) => i >= 0));
  const keepLinks = new Set();
  links.forEach((link, i) => {
    const source = nodes.findIndex((n) => n.name === link.source);
    const target = nodes.findIndex((n) => n.name === link.target);
    if (keep.has(source) || keep.has(target)) {
      keep.add(source); keep.add(target); keepLinks.add(i);
    }
  });
  keep.delete(-1);
  applyGraphFocus(keep, keepLinks);
}

function applyGraphFocus(keep, keepLinks) {
  const series = graphChart.getOption().series[0];
  if (!graphUnfocusedSeries) graphUnfocusedSeries = JSON.parse(JSON.stringify({ data: series.data, links: series.links }));
  const data = series.data.map((node, i) => ({
    ...node,
    itemStyle: { ...(node.itemStyle || {}), opacity: keep.has(i) ? 1 : 0.12 },
    label: { ...(node.label || {}), opacity: keep.has(i) ? 1 : 0.15 },
  }));
  const links = series.links.map((link, i) => ({
    ...link,
    lineStyle: { ...(link.lineStyle || {}), opacity: keepLinks.has(i) ? 0.75 : 0.05 },
  }));
  graphChart.setOption({ series: [{ data, links }] });
}

function highlightGraphCategory(categoryName) {
  if (!graphChart || !graphData) return;
  const series = graphChart.getOption().series[0];
  const categories = series.categories || [];
  const categoryIndex = categories.findIndex((c) => c.name === categoryName);
  if (categoryIndex < 0) return;
  const selected = (graphChart.getOption().legend[0] || {}).selected || {};
  const nodes = series.data || [];
  const links = series.links || [];
  const keep = new Set(nodes.map((n, i) => n.category === categoryIndex && selected[categoryName] !== false ? i : -1)
    .filter((i) => i >= 0));
  const keepNames = new Set(nodes.filter((_, i) => keep.has(i)).map((n) => n.name));
  const keepLinks = new Set(links.map((l, i) => keepNames.has(l.source) && keepNames.has(l.target) ? i : -1)
    .filter((i) => i >= 0));
  if (selected[categoryName] === false || !keep.size) {
    clearGraphHighlight();
    return;
  }
  applyGraphFocus(keep, keepLinks);
}

/* ECharts（约 1MB）只有图谱视图用得到，首屏不加载：
   切到图谱视图时才注入 <script>，重复调用复用同一个加载 Promise。 */
let echartsPromise = null;
function loadECharts() {
  if (window.echarts) return Promise.resolve();
  if (!echartsPromise) {
    echartsPromise = new Promise((resolve, reject) => {
      const s = document.createElement("script");
      s.src = "/static/echarts.min.js";
      s.onload = () => resolve();
      s.onerror = () => {
        echartsPromise = null;  // 允许网络恢复后重试
        reject(new Error("图表库 echarts.min.js 加载失败，请刷新重试"));
      };
      document.head.appendChild(s);
    });
  }
  return echartsPromise;
}

async function initGraph() {
  if (!graphChart) {
    try {
      await loadECharts();
    } catch (e) {
      $("#graph-stats").innerHTML = `<span style="color:var(--yellow)">${escapeHtml(e.message)}</span>`;
      return;
    }
    graphChart = echarts.init($("#graph-chart"));
    graphChart.on("click", (params) => {
      if (params.dataType === "node") openEntity(params.data.id);
    });
    graphChart.on("mouseover", (params) => {
      if (params.dataType === "node") highlightNodeNeighborhood(params.name);
    });
    graphChart.on("mouseout", clearGraphHighlight);
    // resize 高频触发，每帧合并一次；直接调会强制同步重排
    let resizeRaf = 0;
    window.addEventListener("resize", () => {
      cancelAnimationFrame(resizeRaf);
      resizeRaf = requestAnimationFrame(() => graphChart && graphChart.resize());
    });
  }
  graphChart.resize();
  await refreshGraph();
}

async function refreshGraph(q = "") {
  if (!graphChart) return;  // 图表库尚未加载成功时（如 initGraph 失败），直接跳过渲染
  clearGraphHighlight();
  const kbq = currentKbId != null ? "&kb_id=" + currentKbId : "";
  const [stats, data] = await Promise.all([
    api("/api/graph/stats" + (currentKbId != null ? "?kb_id=" + currentKbId : "")),
    api("/api/graph?limit=300" + (q ? "&q=" + encodeURIComponent(q) : "") + kbq),
  ]);
  $("#graph-stats").innerHTML = `${escapeHtml(kbNameOf(currentKbId))} · 实体 ${stats.entities} · 关系 ${stats.relations}` +
    (stats.notes ? ` · 笔记 ${stats.notes} · 双链 ${stats.links}（未解析 ${stats.unresolved}）` : "") +
    (q ? ` · 筛选"${escapeHtml(q)}"` : "");
  if (!data.nodes.length) {
    graphData = null;
    renderGraphLegend();
    graphChart.clear();
    graphChart.setOption({
      title: { text: `知识库「${kbNameOf(currentKbId)}」暂无图谱数据：请先在「文档库」上传文档（会自动构建），或点击「建图谱」`, left: "center", top: "middle", textStyle: { color: "#8f9bab", fontSize: 13 } },
    });
    return;
  }
  graphData = data;
  graphChart.setOption(
    {
      tooltip: {
        backgroundColor: "rgba(16,20,28,.94)",
        borderColor: "#2e3950",
        textStyle: { color: "#e3e9f2", fontSize: 12 },
        formatter: (p) => {
          if (p.dataType === "node") {
            return `${p.name}（度数 ${p.value || 0}）` + (p.data && p.data.desc ? `<br/>${p.data.desc}` : "");
          }
          return `${p.data.source} —${p.data.value || ""}→ ${p.data.target}`;
        },
      },
      legend: [{ show: false, data: data.categories.map((c) => c.name) }],
      series: [
        {
          type: "graph",
          layout: "force",
          roam: true,
          draggable: true,
          categories: data.categories,
          data: data.nodes,
          links: data.links,
          force: { repulsion: 220, edgeLength: [40, 120], gravity: 0.08, layoutAnimation: true },
          label: { show: true, position: "right", color: "#dbe3ef", fontSize: 11 },
          labelLayout: { hideOverlap: true },
          lineStyle: { color: "source", curveness: 0.15, opacity: 0.55 },
          emphasis: { focus: "none", lineStyle: { width: 3 } },
          itemStyle: { borderColor: "#0b0e14", borderWidth: 1 },
        },
      ],
      color: data.categories.map((_, index) => graphCategoryColor(index)),
    },
    true
  );
  renderGraphLegend();
}

$("#graph-refresh").addEventListener("click", () => refreshGraph($("#graph-search").value.trim()));
$("#graph-search").addEventListener("keydown", (e) => {
  if (e.key === "Enter") refreshGraph(e.target.value.trim());
});

// 图解读：展示「AI 实际读到的图」——实体档案、多跳路径与社群，
// 用于调参和解释「为什么回答里会提到某条间接关系」。
$("#graph-read-btn").addEventListener("click", async () => {
  const out = $("#graph-read-out");
  const q = $("#graph-read-q").value.trim();
  const kbq = currentKbId != null ? "&kb_id=" + currentKbId : "";
  out.style.display = "block";
  out.textContent = "解读中…";
  try {
    const r = await api(`/api/graph/read?q=${encodeURIComponent(q)}${kbq}`);
    out.textContent = r.narrative || "暂无图谱结构可解读（可先上传文档并构建图谱）";
  } catch (e) {
    out.textContent = "解读失败：" + e.message;
  }
});
$("#graph-read-q").addEventListener("keydown", (e) => {
  if (e.key === "Enter") $("#graph-read-btn").click();
});

// 重建双链：批量导入笔记后手动补挂反链接（上传流程已自动触发，这里给个显式入口）
$("#graph-relink").addEventListener("click", async () => {
  const r = await api("/api/notes/relink", {
    method: "POST",
    body: JSON.stringify({ kb_id: currentKbId }),
  });
  await refreshGraph($("#graph-search").value.trim());
  $("#graph-read-out").style.display = "block";
  $("#graph-read-out").textContent =
    `双链重建完成：新解析 ${r.resolved} 条，图谱边 ${r.edges} 条，` +
    `共 ${r.stats.notes} 篇笔记 / ${r.stats.links} 条链接（未解析 ${r.stats.unresolved}）`;
});

async function openEntity(entityId) {
  const d = await api("/api/graph/entity/" + entityId);
  $("#entity-name").textContent = d.entity.name;
  $("#entity-type").textContent = `${d.entity.type || "未分类"} · 提及 ${d.entity.mention_count} 次`;
  const descEl = $("#entity-desc");
  if (d.entity.description) {
    descEl.textContent = d.entity.description;
    descEl.style.display = "block";
  } else {
    descEl.style.display = "none";
  }
  const aliasEl = $("#entity-aliases");
  if (d.aliases && d.aliases.length) {
    aliasEl.innerHTML = "别名：" + d.aliases.map((a) => `<span class="tag">${escapeHtml(a)}</span>`).join("");
    aliasEl.style.display = "block";
  } else {
    aliasEl.style.display = "none";
  }
  const rels = d.relations
    .map((r) => {
      const isHead = r.hname === d.entity.name;
      const other = isHead ? r.tname : r.hname;
      const rel = r.inferred ? `${r.relation}（推断）` : r.relation;
      const arrow = isHead ? `—${rel}→` : `←${rel}—`;
      return `<div class="rel">${escapeHtml(d.entity.name)} ${escapeHtml(arrow)} <b style="color:var(--accent)">${escapeHtml(other)}</b></div>`;
    })
    .join("");
  $("#entity-rels").innerHTML = rels || '<div class="rel">暂无关联关系</div>';
  $("#entity-panel").classList.add("show");
}
$("#entity-close").addEventListener("click", () => $("#entity-panel").classList.remove("show"));

/* ================= 设置 ================= */
let PRESETS = {};
let SAVED_KEY_PROVIDERS = {};   // 后端按提供商归档的 Key 名单（只有 provider 名，无密钥）
let DATA_MODELS = { llm: [], emb: [], rr: [], ocr: [] };  // 「探测模型」拿到的模型能力
const PREFIX_SECTION = { llm: "llm", emb: "embedding", rr: "rerank", ocr: "ocr" };

function modelCapability(pfx, modelId) {
  const id = (modelId || "").trim();
  if (!id) return null;
  return (DATA_MODELS[pfx] || []).find((m) => m.id === id) || null;
}

/* 选中模型的能力说明：上下文窗口 / 输出上限，推测值会明确标注 */
function renderModelHint(pfx) {
  const hint = document.getElementById(pfx + "-model-hint");
  if (!hint) return;
  const input = document.getElementById(pfx + "-model");
  const m = modelCapability(pfx, input ? input.value : "");
  const bits = [];
  if (pfx === "llm") {
    // LLM 以设置里的数值为准（可手改，也是实际生效的值）
    const ctx = clampInt($("#llm-context-length").value, 0, 20000000, 0);
    const out = clampInt($("#llm-max-output").value, 0, 1000000, 0);
    if (ctx) {
      bits.push("上下文 <b>" + fmtInt(ctx) + "</b> tokens"
        + (m && m.context_source === "hint" ? "（按模型名推测，可手改）" : ""));
    }
    if (out) bits.push("单次输出上限 <b>" + fmtInt(out) + "</b> tokens");
    if (m && !m.context_length) bits.push("上下文 <b>未知</b>（服务商未报告，可按实际限额手填）");
  } else if (m) {
    if (m.context_length) bits.push("上下文 <b>" + fmtInt(m.context_length) + "</b> tokens");
    if (m.max_output_tokens) bits.push("单次输出上限 <b>" + fmtInt(m.max_output_tokens) + "</b>");
  }
  hint.innerHTML = bits.join(" · ");
}

/* 把探测到的原生能力写进 LLM 的设置项，生成长度与检索规模会按它自动调整 */
function applyModelCapability(pfx, modelId) {
  const m = modelCapability(pfx, modelId);
  if (!m || pfx !== "llm") return;
  if (m.context_length) $("#llm-context-length").value = m.context_length;
  else $("#llm-context-length").value = 0;  // 服务商未报告时不能沿用上一个模型的 128K 等旧值
  if (m.max_output_tokens) $("#llm-max-output").value = m.max_output_tokens;
  syncMaxTokensUI();
}

/* 「自动生成长度」：勾选时按原生上下文窗口推导，输入框只做展示 */
function syncMaxTokensUI() {
  const auto = $("#cfg-max-tokens-auto").checked;
  const el = $("#cfg-max-tokens");
  el.disabled = auto;
  if (!auto) {
    el.title = "手动值：0 = 不传该字段（交给服务端决定）；正数 = 单次生成的 token 上限";
    return;
  }
  const ctx = clampInt($("#llm-context-length").value, 0, 20000000, 0);
  const out = clampInt($("#llm-max-output").value, 0, 1000000, 0);
  const v = out
    ? Math.min(out, 131072)
    : (ctx ? Math.min(Math.max(Math.round(ctx * 0.25), 2048), 65536) : 4096);
  el.value = v;
  el.title = "自动推导 = " + fmtInt(v) + " tokens（上下文 "
    + (ctx ? fmtInt(ctx) : "未知") + " / 输出上限 " + (out ? fmtInt(out) : "未知")
    + "）。取消勾选后可手填。";
}

/* 探测模型：先保存（探测走已保存的 URL/Key，打码 Key 不必在浏览器还原），再读 /models */
let AUTO_PROBED = {};   // pfx -> 已自动探测过的 "base_url|api_key" 签名

/* 用探测结果渲染模型下拉：空列表时退回自由输入框 */
function renderModelSelect(pfx) {
  const sel = document.getElementById(pfx + "-model-select");
  const input = document.getElementById(pfx + "-model");
  if (!sel || !input) return;
  const list = DATA_MODELS[pfx] || [];
  if (!list.length) {
    sel.style.display = "none";
    sel.innerHTML = "";
    sel.onchange = null;
    input.style.display = "";
    return;
  }
  const cur = input.value.trim();
  const inList = list.some((m) => m.id === cur);
  // 当前模型不在探测结果里（手填的名字 / 列表里没有）：保留成一项，不能让输入框
  // 被隐藏后「模型名看不见了」
  const curOpt = cur && !inList
    ? `<option value="${escapeHtml(cur)}">${escapeHtml(cur)}（当前值）</option>`
    : "";
  sel.innerHTML = '<option value="">— 选择模型 —</option>' + curOpt
    + list.map((m) => {
      const cap = m.context_length
        ? " · 上下文 " + fmtCtx(m.context_length) + (m.context_source === "hint" ? "（推测）" : "")
        : " · 上下文未知";
      return `<option value="${escapeHtml(m.id)}">${escapeHtml(m.id)}${cap}</option>`;
    }).join("")
    + '<option value="__manual__">✎ 手动输入模型名…</option>';
  sel.value = inList || cur ? cur : "";
  sel.style.display = "";
  input.style.display = "none";
  sel.onchange = () => {
    if (sel.value === "__manual__") {
      sel.style.display = "none";
      input.style.display = "";
      input.focus();
      return;
    }
    input.value = sel.value;
    applyModelCapability(pfx, sel.value);
    renderModelHint(pfx);
  };
}

async function discoverModels(pfx, section) {
  const btn = $("#" + pfx + "-discover");
  const hint = $("#" + pfx + "-model-hint");
  const input = $("#" + pfx + "-model");
  const label = btn.textContent;
  btn.disabled = true;
  btn.textContent = "探测中…";
  hint.textContent = "正在读取模型列表…";
  try {
    await saveSettings(false);
    AUTO_PROBED[pfx] = ($("#" + pfx + "-base-url").value.trim() + "|" + $("#" + pfx + "-api-key").value).trim();
    const r = await api(`/api/settings/models/${section}`);
    if (!r.ok) {
      hint.textContent = "探测失败：" + (r.error || "未知原因");
      return;
    }
    DATA_MODELS[pfx] = r.models || [];
    renderModelSelect(pfx);
    const withCtx = DATA_MODELS[pfx].filter((m) => m.context_length).length;
    const total = r.discovered_count == null ? DATA_MODELS[pfx].length : r.discovered_count;
    hint.innerHTML = `已探测到 <b>${total}</b> 个模型，当前类型匹配 <b>${DATA_MODELS[pfx].length}</b> 个`
      + (total > DATA_MODELS[pfx].length ? "（已过滤其它类型）" : "")
      + (withCtx ? `，其中 ${withCtx} 个带上下文信息` : "")
      + "；选中即自动套用原生上下文窗口";
  } catch (e) {
    hint.textContent = "探测失败：" + e.message;
  } finally {
    btn.disabled = false;
    btn.textContent = label;
  }
}

function fillProviderSelect(sel, presets) {
  sel.innerHTML = Object.entries(presets)
    .map(([k, v]) => `<option value="${k}">${v.label}</option>`)
    .join("");
}

async function loadSettings() {
  PRESETS = await api("/api/presets");
  const cfg = await api("/api/settings");
  SAVED_KEY_PROVIDERS = cfg.saved_key_providers || {};
  const secs = [
    ["llm", "llm"],
    ["emb", "embedding"],
    ["rr", "rerank"],
    ["ocr", "ocr"],
  ];
  for (const [pfx, sec] of secs) {
    fillProviderSelect($("#" + pfx + "-provider"), PRESETS);
    const c = cfg[sec] || {};
    $("#" + pfx + "-provider").value = c.provider || "custom";
    $("#" + pfx + "-base-url").value = c.base_url || "";
    const keyEl = $("#" + pfx + "-api-key");
    keyEl.value = c.api_key || "";
    if (keyEl.dataset.originalPlaceholder) keyEl.placeholder = keyEl.dataset.originalPlaceholder;
    $("#" + pfx + "-model").value = c.model || "";
    applyPreset(pfx, c.provider, false);
    // 保存后重新加载时保留刚才探测到的下拉列表，不用再点一次「探测模型」
    renderModelSelect(pfx);
    renderModelHint(pfx);
  }
  $("#rr-enabled").checked = !!(cfg.rerank && cfg.rerank.enabled);
  const oc = cfg.ocr || {};
  $("#ocr-enabled").checked = !!oc.enabled;
  $("#ocr-dpi").value = oc.dpi || 150;
  $("#ocr-max-pages").value = oc.max_pages || 50;
  updateOcrTip();
  const rc = cfg.retrieval || {};
  $("#cfg-mode").value = rc.mode || "hybrid";
  $("#cfg-topk").value = rc.top_k || 6;
  $("#cfg-hops").value = rc.graph_hops || 2;
  $("#cfg-native-context").checked = rc.use_native_context !== false;
  // 老配置里存着 4096 之类的正数 → 视为手动值；只有「0 + auto」才是按原生窗口推导
  const llmCfg = cfg.llm || {};
  $("#llm-context-length").value = llmCfg.context_length || 0;
  $("#llm-max-output").value = llmCfg.max_output_tokens || 0;
  renderModelHint("llm");
  $("#cfg-max-tokens-auto").checked = !!llmCfg.max_tokens_auto && !llmCfg.max_tokens;
  // 0 是合法值（不传字段），不能用 `|| 4096` 兜底，否则用户填的 0 会被改回 4096
  $("#cfg-max-tokens").value = llmCfg.max_tokens == null ? 0 : llmCfg.max_tokens;
  syncMaxTokensUI();
  $("#cfg-max-cont").value = llmCfg.max_continuations == null ? 4 : llmCfg.max_continuations;
  $("#cfg-reasoning-level").value = llmCfg.reasoning_level || "";
  $("#cfg-reasoning-protocol").value = llmCfg.reasoning_protocol || "auto";
  $("#cfg-build-graph").checked = !(cfg.graph && cfg.graph.build_on_upload === false);
  $("#cfg-completion").checked = !!(cfg.graph && cfg.graph.completion);
  $("#upload-graph-tip").style.display = $("#cfg-build-graph").checked ? "inline" : "none";
  const onto = cfg.ontology || {};
  $("#onto-enabled").checked = !!onto.enabled;
  $("#onto-entity-types").value = onto.entity_types || "";
  $("#onto-relation-types").value = onto.relation_types || "";
  $("#onto-filter-search").checked = !!onto.filter_search;
  // 进入设置页时按开关状态折叠/展开 rr / OCR / 本体字段区
  syncToggleFields();
  // 记下当前 URL+Key：进入设置页时不该因为「字段失焦」就自动探测一遍
  ["llm", "emb", "rr", "ocr"].forEach((pfx) => {
    AUTO_PROBED[pfx] = ($("#" + pfx + "-base-url").value.trim() + "|"
      + $("#" + pfx + "-api-key").value).trim();
  });
}

function applyPreset(pfx, providerKey, clearKey = true) {
  const p = PRESETS[providerKey];
  if (!p) return;
  // 只在用户主动切换预设时覆盖 Base URL：页面加载时的 applyPreset(..., false)
  // 不能把用户手填的地址（如 Ollama 跑在别的机器上）冲回默认值
  // 切到「自定义」时预设的 base_url / model 是空串，也要清空，否则会残留上一家的值
  if (clearKey) $("#" + pfx + "-base-url").value = p.base_url || "";
  // 用户主动切换提供商：上一家的探测结果全部失效，回到自由输入
  if (clearKey) {
    DATA_MODELS[pfx] = [];
    renderModelSelect(pfx);
    const mHint = document.getElementById(pfx + "-model-hint");
    if (mHint) mHint.textContent = "";
  }
  const modelField = $("#" + pfx + "-model");
  const listId = (pfx === "rr" ? "rr" : pfx) + "-models";
  const dl = document.getElementById(listId);
  const MF = {
    llm: ["llm_models", "llm_model"],
    emb: ["embed_models", "embed_model"],
    rr: ["rerank_models", "rerank_model"],
    ocr: ["ocr_models", "ocr_model"],
  };
  const [listKey, defKey] = MF[pfx] || MF.rr;
  dl.innerHTML = (p[listKey] || []).map((m) => `<option value="${m}">`).join("");
  const defModel = p[defKey];
  if (clearKey) modelField.value = defModel || "";

  // 快速填入按钮随预设重建：原来写死硅基流动的模型名，切到 Ollama 就全点错了
  const quickBox = document.getElementById(pfx + "-quick");
  if (quickBox) {
    const label = document.getElementById(pfx + "-quick-label");
    if (label) label.textContent = p.label || "";
    quickBox.innerHTML = "";
    (p[listKey] || []).forEach((m, i) => {
      const b = document.createElement("button");
      b.type = "button";
      b.className = "small";
      b.textContent = (m.includes("/") ? m.split("/").pop() : m) + (i === 0 ? "（推荐）" : "")
        + (p.llm_model_notes && p.llm_model_notes[m] ? " " + p.llm_model_notes[m] : "");
      b.addEventListener("click", () => {
        modelField.value = m;
        modelField.focus();
      });
      quickBox.appendChild(b);
    });
  }

  const note = $("#" + pfx + "-note");
  if (note) {
    note.innerHTML = p.note || "";
    if (p.key_url) {
      note.innerHTML += `　<a href="${p.key_url}" target="_blank">获取 API Key ↗</a>`;
    }
  }
}

// ocr 曾经漏在这份名单外，导致 OCR 卡片切换提供商时 Base URL 与模型名都不跟着变
["llm", "emb", "rr", "ocr"].forEach((pfx) => {
  $("#" + pfx + "-provider").addEventListener("change", (e) => {
    const prov = e.target.value;
    applyPreset(pfx, prov, true);
    // 后端按 provider 分别记住了每家的 Key。有记录时回填打码占位，
    // 保存时服务端据此取回真实 Key，切换回来不必重新输入；没有记录才清空。
    const keyEl = $("#" + pfx + "-api-key");
    if (!keyEl.dataset.originalPlaceholder) keyEl.dataset.originalPlaceholder = keyEl.placeholder;
    const saved = (SAVED_KEY_PROVIDERS[PREFIX_SECTION[pfx]] || []).includes(prov);
    keyEl.value = saved ? "••" : "";
    keyEl.placeholder = saved
      ? "已保存该提供商的 Key，直接保存即可自动恢复"
      : keyEl.dataset.originalPlaceholder;
    if (saved) {
      const label = PRESETS[prov] ? PRESETS[prov].label : prov;
      toast(`已记住「${label}」的 Key，无需重新输入`);
    }
  });
});

/* 探测模型按钮 + 模型名手输后的能力提示 */
["llm", "emb", "rr", "ocr"].forEach((pfx) => {
  const btn = document.getElementById(pfx + "-discover");
  if (btn) btn.addEventListener("click", () => discoverModels(pfx, PREFIX_SECTION[pfx]));
  const input = document.getElementById(pfx + "-model");
  if (input) {
    input.addEventListener("change", () => {
      applyModelCapability(pfx, input.value);
      renderModelHint(pfx);
    });
  }
  // 填完 Base URL / API Key 就自动探测一次：用户不必先想到去点按钮。
  // 只在「这对 URL+Key 还没探测过」时触发，避免每次失焦都打网络请求。
  ["base-url", "api-key"].forEach((suffix) => {
    const el = document.getElementById(pfx + "-" + suffix);
    if (!el) return;
    el.addEventListener("change", () => {
      const base = $("#" + pfx + "-base-url").value.trim();
      const key = $("#" + pfx + "-api-key").value;
      if (!/^https?:\/\//i.test(base)) return;
      // 云端服务没有 Key 必然 401，不必白发一次请求；本地服务允许空 Key
      const isLocal = /\/\/(localhost|127\.0\.0\.1|\[::1\])(:|\/|$)/i.test(base);
      if (!key && !isLocal) return;
      const sig = (base + "|" + key).trim();
      if (AUTO_PROBED[pfx] === sig) return;
      discoverModels(pfx, PREFIX_SECTION[pfx]);
    });
  });
});
$("#cfg-max-tokens-auto").addEventListener("change", syncMaxTokensUI);
["llm-context-length", "llm-max-output"].forEach((id) => {
  $("#" + id).addEventListener("input", () => {
    syncMaxTokensUI();
    renderModelHint("llm");
  });
});

async function testConn(pfx, section) {
  const el = $("#" + pfx + "-test-result");
  el.textContent = "测试中…";
  el.className = "test-result";
  await saveSettings(false);
  try {
    const r = await api(`/api/settings/test/${section}`, { method: "POST" });
    el.textContent = (r.ok ? "✓ 通过：" : "✗ 失败：") + r.detail;
    el.className = "test-result " + (r.ok ? "ok" : "fail");
  } catch (e) {
    el.textContent = "✗ 失败：" + e.message;
    el.className = "test-result fail";
  }
}
$("#llm-test").addEventListener("click", () => testConn("llm", "llm"));
$("#emb-test").addEventListener("click", () => testConn("emb", "embedding"));
$("#rr-test").addEventListener("click", () => testConn("rr", "rerank"));
$("#ocr-test").addEventListener("click", () => testConn("ocr", "ocr"));

/* 模型名快捷填入按钮：由 applyPreset 按当前预设的模型列表动态生成，
   不再写死具体模型名（否则切到 Ollama / 自定义时会点到别的服务商的模型） */

/* OCR 状态影响上传提示：关闭时明确告知扫描件无法解析 */
function updateOcrTip() {
  const on = $("#ocr-enabled").checked;
  const maxPages = $("#ocr-max-pages").value || 50;
  const tip = $("#ocr-upload-tip");
  if (!tip) return;
  tip.textContent = on
    ? `已启用 OCR：扫描件 PDF 与图片会自动识别文字，单份最多 ${maxPages} 页`
    : "未启用 OCR：扫描件 PDF 与图片无文字层，无法提取文字（可在「模型设置 → 文档 OCR」开启）";
  tip.style.color = on ? "var(--muted)" : "var(--red)";
}

/* 折叠随开关：重排序 / OCR / 自定义本体关闭时整块字段不展示，
   表单密度跟随实际启用的功能，而不是摆着一屏永远用不到的配置 */
function syncToggleFields() {
  const rrOn = $("#rr-enabled").checked;
  $("#rr-fields").style.display = rrOn ? "" : "none";
  $("#rr-note").style.display = rrOn ? "" : "none";
  const ocrOn = $("#ocr-enabled").checked;
  $("#ocr-fields").style.display = ocrOn ? "" : "none";
  $("#ocr-note").style.display = ocrOn ? "" : "none";
  const ontoOn = $("#onto-enabled").checked;
  $("#onto-fields").style.display = ontoOn ? "" : "none";
  $("#onto-note").style.display = ontoOn ? "" : "none";
}
$("#rr-enabled").addEventListener("change", syncToggleFields);
$("#ocr-enabled").addEventListener("change", () => { syncToggleFields(); updateOcrTip(); });
$("#onto-enabled").addEventListener("change", syncToggleFields);

$("#ocr-max-pages").addEventListener("input", updateOcrTip);

async function loadOcrTip() {
  try {
    const s = await api("/api/settings");
    $("#ocr-enabled").checked = !!(s.ocr && s.ocr.enabled);
    $("#ocr-max-pages").value = (s.ocr && s.ocr.max_pages) || 50;
    updateOcrTip();
  } catch (e) {}
}

async function saveSettings(showToast = true) {
  const autoTokens = $("#cfg-max-tokens-auto").checked;
  const body = {
    llm: {
      provider: $("#llm-provider").value,
      base_url: $("#llm-base-url").value.trim(),
      api_key: $("#llm-api-key").value,
      model: $("#llm-model").value.trim(),
      // 自动模式存 0 + auto=true：后端按 context_length / max_output_tokens 推导
      max_tokens: autoTokens ? 0 : clampInt($("#cfg-max-tokens").value, 0, 262144, 4096),
      max_tokens_auto: autoTokens,
      max_continuations: clampInt($("#cfg-max-cont").value, 0, 10, 4),
      context_length: clampInt($("#llm-context-length").value, 0, 20000000, 0),
      max_output_tokens: clampInt($("#llm-max-output").value, 0, 1000000, 0),
      reasoning_level: $("#cfg-reasoning-level").value,
      reasoning_protocol: $("#cfg-reasoning-protocol").value,
    },
    embedding: {
      provider: $("#emb-provider").value,
      base_url: $("#emb-base-url").value.trim(),
      api_key: $("#emb-api-key").value,
      model: $("#emb-model").value.trim(),
    },
    rerank: {
      enabled: $("#rr-enabled").checked,
      provider: $("#rr-provider").value,
      base_url: $("#rr-base-url").value.trim(),
      api_key: $("#rr-api-key").value,
      model: $("#rr-model").value.trim(),
    },
    ocr: {
      enabled: $("#ocr-enabled").checked,
      provider: $("#ocr-provider").value,
      base_url: $("#ocr-base-url").value.trim(),
      api_key: $("#ocr-api-key").value,
      model: $("#ocr-model").value.trim(),
      dpi: parseInt($("#ocr-dpi").value) || 150,
      max_pages: parseInt($("#ocr-max-pages").value) || 50,
    },
    graph: {
      build_on_upload: $("#cfg-build-graph").checked,
      completion: $("#cfg-completion").checked,
    },
    ontology: {
      enabled: $("#onto-enabled").checked,
      entity_types: $("#onto-entity-types").value.trim(),
      relation_types: $("#onto-relation-types").value.trim(),
      filter_search: $("#onto-filter-search").checked,
    },
    retrieval: {
      mode: $("#cfg-mode").value,
      top_k: parseInt($("#cfg-topk").value) || 6,
      graph_hops: parseInt($("#cfg-hops").value) || 2,
      use_native_context: $("#cfg-native-context").checked,
    },
  };
  await api("/api/settings", { method: "PUT", body: JSON.stringify(body) });
  if (showToast) {
    toast("设置已保存");
    loadSettings();
    loadKbStatus();
  }
}
$("#btn-save-settings").addEventListener("click", () => saveSettings(true));

/* ================= 检索调试 ================= */
$("#btn-debug").addEventListener("click", () => {
  $("#debug-modal").classList.add("show");
  $("#debug-query").focus();
});
$("#debug-close").addEventListener("click", () => $("#debug-modal").classList.remove("show"));
$("#debug-modal").addEventListener("click", (e) => {
  if (e.target === e.currentTarget) $("#debug-modal").classList.remove("show");
});
$("#debug-run").addEventListener("click", runDebug);
$("#debug-query").addEventListener("keydown", (e) => {
  if (e.key === "Enter") runDebug();
});

/* 本体（Ontology）教程弹窗 */
$("#onto-help").addEventListener("click", () => {
  $("#onto-help-modal").classList.add("show");
});
$("#onto-help-close").addEventListener("click", () => $("#onto-help-modal").classList.remove("show"));
$("#onto-help-modal").addEventListener("click", (e) => {
  if (e.target === e.currentTarget) $("#onto-help-modal").classList.remove("show");
});

/* ESC：关闭最上层的弹窗（教程 → 调试）/ 实体面板 */
document.addEventListener("keydown", (e) => {
  if (e.key !== "Escape") return;
  const helpModal = $("#onto-help-modal");
  if (helpModal.classList.contains("show")) {
    helpModal.classList.remove("show");
    return;
  }
  const modal = $("#debug-modal");
  if (modal.classList.contains("show")) {
    modal.classList.remove("show");
    return;
  }
  $("#entity-panel").classList.remove("show");
});
async function runDebug() {
  const q = $("#debug-query").value.trim();
  if (!q) return;
  const box = $("#debug-result");
  box.innerHTML = '<div style="color:var(--muted);padding:20px;text-align:center">检索中…</div>';
  try {
    const r = await api("/api/retrieve-preview", {
      method: "POST",
      body: JSON.stringify({ query: q, mode: $("#chat-mode").value, kb_id: currentKbId, web: $("#web-search").checked }),
    });
    if (r.error) throw new Error(r.error);
    let html = "";
    if (r.graph_narrative) {
      html += `<div style="margin-bottom:10px"><span class="rp-title">图谱解读</span><div style="white-space:pre-wrap;font-size:12px;line-height:1.75;color:var(--text-2);margin-top:6px">${escapeHtml(r.graph_narrative)}</div></div>`;
    }
    if (r.notes) {
      html += `<div style="margin-bottom:10px"><span class="rp-title">笔记链接</span><div style="white-space:pre-wrap;font-size:12px;line-height:1.75;color:var(--text-2);margin-top:6px">${escapeHtml(r.notes)}</div></div>`;
    }
    if (r.graph_entities && r.graph_entities.length) {
      html += `<div style="margin-bottom:8px"><span class="rp-title">命中实体</span> ` + r.graph_entities.map((e) => `<span class="tag">${escapeHtml(e)}</span>`).join("") + `</div>`;
    }
    if (r.graph_triples && r.graph_triples.length) {
      html += `<div style="margin-bottom:10px"><span class="rp-title">图谱路径</span><br>` + r.graph_triples.map((t) => `<span class="tag">${escapeHtml(t)}</span>`).join("") + `</div>`;
    }
    if (r.web && r.web.enabled) {
      html += r.web.error
        ? `<div style="color:var(--yellow);margin-bottom:8px">联网搜索失败：${escapeHtml(r.web.error)}</div>`
        : `<div style="color:var(--muted);margin-bottom:8px">联网搜索：${r.web.count || 0} 条网页结果</div>`;
      if (r.web.query) {
        html += `<div style="color:var(--muted);margin-bottom:8px">联网检索词：${escapeHtml(r.web.query)}</div>`;
      }
    }
    if (r.chunks && r.chunks.length) {
      html += r.chunks
        .map((c) => {
          const doc = c.url
            ? `<a class="ref-link" href="${escapeHtml(c.url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(c.doc)}</a>`
            : escapeHtml(c.doc);
          return `<div class="debug-chunk">
            <div class="head"><span>[${c.n}] ${doc}${c.source === "web" ? ' <span class="ref-badge">网页</span>' : ""}</span><span class="score">score ${c.score}</span></div>
            ${escapeHtml(c.text)}
          </div>`;
        })
        .join("");
    } else {
      html += '<div class="debug-empty">未命中任何内容</div>';
    }
    box.innerHTML = html;
  } catch (e) {
    box.innerHTML = `<div class="debug-empty" style="color:var(--red)">${escapeHtml(e.message)}</div>`;
  }
}

/* ================= 状态栏 ================= */
async function loadKbStatus() {
  try {
    const kbId = currentKbId;
    const kbq = kbId != null ? "?kb_id=" + kbId : "";
    const docs = await api("/api/documents" + kbq);
    const stats = await api("/api/graph/stats" + kbq);
    if (kbId !== currentKbId) return;  // 期间切换了知识库，旧统计不再写入状态栏
    const ready = docs.filter((d) => d.status === "done").length;
    $("#kb-status").textContent = `知识库「${kbNameOf(kbId)}」：${ready}/${docs.length} 份文档就绪 · 图谱 ${stats.entities} 实体/${stats.relations} 关系` +
      (stats.notes ? ` · ${stats.notes} 篇笔记/${stats.links} 条双链` : "");
  } catch (e) {}
}

/* ================= 初始化 ================= */
/* 联网搜索开关：记住上次状态 */
const webSearchEl = $("#web-search");
webSearchEl.checked = localStorage.getItem("web_search") === "1";
webSearchEl.addEventListener("change", () => {
  localStorage.setItem("web_search", webSearchEl.checked ? "1" : "0");
});

$("#chat-input").addEventListener("input", function () {
  this.style.height = "auto";
  this.style.height = Math.min(this.scrollHeight, 160) + "px";
});
(async function boot() {
  try {
    await loadKbs();
  } catch (e) {
    toast("加载知识库失败：" + e.message, false);
  }
  loadKbStatus();
  // 恢复上次打开的会话：页面刷新 / 预览面板重建后内存状态会全部丢失，
  // 但问答消息在后端已落库，持久化了 chat_id 就能把记录取回来。
  const savedChatId = parseInt(localStorage.getItem(CHAT_ID_KEY) || "", 10);
  if (Number.isFinite(savedChatId) && savedChatId > 0) await restoreLastChat(savedChatId);
  // 页面重建时后台可能仍在生成：轮询到完整回答出现为止
  if (currentChatId != null && lastBotIncomplete()) ensureChatFresh();
  // 会话列表 / OCR 提示不是首屏必需内容，延到主线程空闲再取，
  // 避免启动阶段与首帧渲染挤在一起形成长任务
  const idle = window.requestIdleCallback || ((fn) => setTimeout(fn, 120));
  idle(() => {
    loadChatList();
    loadOcrTip();
  });
  setInterval(loadKbStatus, 8000);
})();
