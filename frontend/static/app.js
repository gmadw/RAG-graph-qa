
const $ = (s) => document.querySelector(s);
const $$ = (s) => document.querySelectorAll(s);

let PRINCIPAL = null;
let AUTH_MODE = "single";
let _booted = false;

function onUnauthorized() {
  PRINCIPAL = null;
  _booted = false;
  const ov = $("#auth-overlay");
  if (ov) ov.hidden = false;
  const err = $("#auth-err");
  if (err) err.hidden = true;
}

async function api(path, opts = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...opts,
  });
  if (res.status === 401 && !opts.skipAuthRedirect) onUnauthorized();
  if (!res.ok) {
    let msg = res.statusText;
    try {
      const j = await res.json();
      msg = j.detail || j.error || msg;
    } catch (e) {}
    throw new Error(msg);
  }
  return res.json();
}

function toast(msg, ok = true) {
  const el = document.createElement("div");
  el.className = "toast" + (ok ? "" : " err");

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


function clampInt(raw, min, max, fallback) {
  const v = parseInt(raw, 10);
  if (!Number.isFinite(v)) return fallback;
  return Math.min(max, Math.max(min, v));
}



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


let KBS = [];
let currentKbId = null;

function kbNameOf(id) {
  const k = KBS.find((x) => x.id === id);
  return k ? k.name : "未选择";
}


function renderKbSource() {
  const kb = KBS.find((k) => k.id === currentKbId);
  const dir = (kb && kb.source_dir) || "";
  const box = $("#kb-source");
  const btn = $("#btn-rescan-kb");
  const badge = $("#kb-sync-badge");
  const text = $("#kb-sync-text");
  const path = $("#kb-source-path");
  if (!box || !btn) return;
  box.style.display = "";
  btn.style.display = dir ? "" : "none";
  path.style.display = dir ? "" : "none";
  if (dir) {
    path.textContent = dir;
    badge.textContent = "";
    badge.className = "sync-badge";
    text.textContent = "原地索引，不复制文件；目录内容变化后点「重扫目录」";
  } else {
    badge.textContent = "非同步库";
    badge.className = "sync-badge muted";
    text.textContent = "手动上传型知识库，无上游目录可自动同步";
  }
  const sens = Number((kb && kb.default_sensitivity) || 1);
  const sb = $("#kb-sens-badge");
  if (sb) {
    sb.textContent = sens === 3 ? "L3 绝密" : sens === 2 ? "L2 机密" : "L1 普通";
    sb.className = "sens-badge" + (sens >= 2 ? " confidential" : "");
    sb.title = sens >= 2 ? "仅允许本地模型且禁止联网搜索；点「设置密级」可调整" : "密级 1：允许云端模型与联网";
  }
  const sbBtn = $("#btn-kb-sensitivity");
  if (sbBtn) sbBtn.style.display = isAdminUser() ? "" : "none";
}

function isAdminUser() {
  return AUTH_MODE === "single" || (PRINCIPAL && PRINCIPAL.role === "admin");
}
function canWriteCurrentKb() {
  return isAdminUser() || (PRINCIPAL && ["editor", "admin"].includes(PRINCIPAL.role));
}
function sensitivityLabel(v) {
  const n = Number(v || 1);
  return n === 3 ? "L3 绝密" : n === 2 ? "L2 机密" : "L1 普通";
}

async function changeKbSensitivity(kb) {
  if (!kb) return;
  const cur = Number(kb.default_sensitivity || 1);
  const choice = prompt(
    `设置知识库「${kb.name}」的默认密级：\n1 = L1 普通\n2 = L2 机密（仅本地模型、禁止联网、默认严格脱敏）\n3 = L3 绝密（同 L2）\n\n当前：${cur}`,
    String(cur)
  );
  if (choice === null) return;
  const level = Number(choice);
  if (![1, 2, 3].includes(level)) return toast("密级须为 1/2/3", false);
  try {
    const r = await api(`/api/kbs/${kb.id}`, {
      method: "PUT",
      body: JSON.stringify({ name: kb.name, description: kb.description || "", default_sensitivity: level }),
    });
    toast(`已设为 ${sensitivityLabel(level)}` + (r.upgraded_docs ? `，同步提升 ${r.upgraded_docs} 篇存量文档` : ""));
    await loadKbs();
    renderKbSource();
    loadHealthBanner();
    loadDocs();
  } catch (e) { toast(e.message, false); }
}

async function loadSyncStatus(kbId = currentKbId) {
  if (kbId == null) return;
  try {
    const st = await api(`/api/kbs/${kbId}/sync-status`);
    if (kbId !== currentKbId || !st) return;
    const badge = $("#kb-sync-badge");
    const text = $("#kb-sync-text");
    if (!badge || !text) return;
    if (st.sync_type === "none") {
      badge.textContent = "非同步库";
      badge.className = "sync-badge muted";
      text.textContent = "手动上传型知识库，无上游目录可自动同步";
      return;
    }
    badge.className = "sync-badge" + (st.breached ? " breach" : "");
    badge.textContent = st.breached ? "同步落后" : "已同步";
    const lag = st.lag_minutes == null ? "尚未完成首次同步" : `上次同步：${st.lag_minutes} 分钟前`;
    const s = st.stats || {};
    const delta = (s.added || s.updated || s.removed)
      ? `（最近：+${s.added || 0} / ~${s.updated || 0} / -${s.removed || 0}）` : "";
    text.textContent = lag + delta + (st.last_error ? ` · 错误：${st.last_error}` : "");
    text.title = st.last_error || "";
  } catch (e) {}
}

async function loadHealthBanner() {
  try {
    const st = await api("/api/health");
    const banner = $("#index-banner");
    if (!banner) return;
    const lines = [];
    const n = (st.index && st.index.pending_reembed) || 0;
    if (n > 0) {
      lines.push(`有 ${n} 篇文档待重新嵌入；检索暂用旧索引，完成后自动切换。`);
    }
    const eg = st.egress || {};
    if (eg.local_ready === false) {
      if ((eg.confidential_kbs || 0) > 0) {
        lines.push(`检测到 ${eg.confidential_kbs} 个机密/绝密知识库；当前存在云端模型端点，已按出域策略禁止使用，请先切换本地预设。`);
      } else {
        lines.push("当前使用云端模型端点（L1 普通知识库可用）；若需索引机密/绝密资料，请在「文档库 → 设置密级」将知识库设为 L2/L3 并切换本地预设。");
      }
    }
    const unack = eg.unacknowledged_cloud || [];
    if (unack.length) {
      lines.push("未复核数据政策的云端预设：" + unack.map(escapeHtml).join("、") + "（详见 SECURITY.md）。");
    }
    if (st.monitor && st.monitor.degraded) {
      lines.push("检索质量监测告警：" + escapeHtml(st.monitor.reason || "指标出现漂移"));
    }
    if (lines.length) {
      banner.hidden = false;
      banner.innerHTML = lines.map((x) => `<div>${x}</div>`).join("");
    } else {
      banner.hidden = true;
    }
    const box = $("#egress-status");
    if (box && eg.sections) {
      box.innerHTML = Object.entries(eg.sections).map(([sec, v]) => {
        const label = sec === "llm" ? "对话模型" : sec === "embedding" ? "向量模型" :
          sec === "rerank" ? "重排序" : "OCR";
        const cls = v.class === "local" ? "本地" : "云端";
        return `<div>${escapeHtml(label)}：${cls}${v.host ? "（" + escapeHtml(v.host) + "）" : ""}` +
          (v.class === "cloud" ? " — 机密库不可用" : "") + "</div>";
      }).join("");
    }
  } catch (e) {}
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
  loadSyncStatus();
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
  loadSyncStatus();
  if ($("#view-docs").classList.contains("active")) loadDocs();
  if ($("#view-graph").classList.contains("active")) refreshGraph($("#graph-search").value.trim());
  loadKbStatus();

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
    const policyEl = $("#kb-redaction-policy");
    if (policyEl) body.redaction_policy = policyEl.value;
    const sensEl = $("#kb-sensitivity");
    if (sensEl) body.default_sensitivity = Number(sensEl.value);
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


    if (currentChatId != null && !sending && lastBotIncomplete()) ensureChatFresh();
    scrollChat(true);
  }
  if (view === "docs") loadDocs();
  if (view === "graph") initGraph();
  if (view === "settings") loadSettings();
  if (view === "admin") loadAdminView();
});


document.addEventListener("visibilitychange", () => {
  if (document.visibilityState !== "visible") return;
  if (!$("#view-chat").classList.contains("active")) return;
  if (currentChatId != null && !sending && lastBotIncomplete()) ensureChatFresh();
});


const CHAT_ID_KEY = "chat_id";
let currentChatId = null;
let sending = false;
let sendSeq = 0;
let restoring = false;


function rememberChat(chatId) {
  currentChatId = chatId;
  if (chatId == null) localStorage.removeItem(CHAT_ID_KEY);
  else localStorage.setItem(CHAT_ID_KEY, String(chatId));
}
function forgetChat() { rememberChat(null); }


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


  return String(s ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}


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



function estimateTokens(text) {
  if (!text) return 0;
  let cjk = 0;
  for (const ch of text) if (ch >= "\u3400" && ch <= "\u9fff") cjk++;
  return Math.max(1, Math.round(cjk + (text.length - cjk) / 4));
}
const fmtInt = (n) => (n || 0).toLocaleString("en-US");

function fmtCtx(n) {
  n = +n || 0;
  if (n >= 1000000) return (n / 1000000).toFixed(n % 1000000 ? 1 : 0) + "M";
  if (n >= 1000) return (n / 1000).toFixed(n % 1000 ? 1 : 0) + "K";
  return String(n);
}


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

  const nearBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 90;
  if (force || nearBottom) box.scrollTop = box.scrollHeight;
}

function showCitationStatus(msgEl, report) {
  if (!report || report.mode === "off") return;
  let el = msgEl.querySelector(".citation-status");
  if (!el) {
    el = document.createElement("div");
    el.className = "citation-status";
    (msgEl.querySelector(".refs-panel") || msgEl).appendChild(el);
  }
  const total = report.total_claims || 0;
  const cited = report.cited_claims || 0;
  if (report.passed) {
    el.className = "citation-status";
    el.textContent = `引用校验：${cited}/${total} 通过`;
  } else if (report.replaced) {
    el.className = "citation-status warn";
    el.textContent = "引用校验未通过，已替换为原文摘录";
  } else {
    el.className = "citation-status err";
    el.textContent = `引用校验：${(report.invalid_refs || []).length + (report.uncited_sentences || []).length + (report.unsupported || []).length} 处未通过`;
  }
}

async function openSourceModal(ref) {
  const modal = $("#source-modal");
  if (!modal || !ref || ref.chunk_id == null) return;
  $("#sm-title").textContent = `定位原文 · ${ref.doc || ""}`;
  $("#sm-sub").textContent = ref.page_no != null
    ? `第 ${ref.page_no} 页 · 偏移 ${ref.char_start}–${ref.char_end}`
    : (ref.char_start >= 0 ? `偏移 ${ref.char_start}–${ref.char_end}` : "偏移待回填");
  $("#sm-body").textContent = "正在加载原文片段…";
  modal.hidden = false;
  try {
    const d = await api(`/api/chunks/${encodeURIComponent(ref.chunk_id)}/source`);
    const esc = (s) => escapeHtml(s || "");
    $("#sm-title").textContent = `定位原文 · ${d.filename || ref.doc || ""}`;
    $("#sm-body").innerHTML =
      `<div class="sm-before">${esc((d.snippet_before || "").slice(-500))}</div>` +
      `<div class="sm-quote">${esc(d.snippet_text)}</div>` +
      `<div class="sm-after">${esc((d.snippet_after || "").slice(0, 500))}</div>`;
  } catch (e) {
    $("#sm-body").textContent = "加载失败：" + e.message;
  }
}

function showRefs(msgEl, refs, triples = [], entities = [], searchQuery = null, web = null, extra = null) {
  msgEl.__REFS__ = refs || [];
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
          ${r.page_no != null ? `<span class="ref-page">第 ${r.page_no} 页</span>` : ""}
          ${r.char_start >= 0 ? `<span class="ref-page">偏移 ${r.char_start}–${r.char_end}</span>` : ""}
          ${r.chunk_id != null && r.source !== "web" ? `<button class="ref-locate" data-chunk="${r.chunk_id}" type="button">定位原文</button>` : ""}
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

  let renderQueued = false;
  function flushRender() {
    renderQueued = false;
    if (seq !== sendSeq) return;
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

        reasoning: $("#chat-reasoning") ? $("#chat-reasoning").value : "",
      }),
    });
    if (!res.ok) {
      if (res.status === 401) onUnauthorized();
      let msg = "HTTP " + res.status;
      try { const j = await res.json(); if (j && j.detail) msg = j.detail; } catch (e) {}
      throw new Error(msg);
    }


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
        } else if (ev === "citation_report") {
          showCitationStatus(botEl, data);
        } else if (ev === "replace") {
          acc = data.text || "";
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
          if (!statsData) hideUsage(botEl);
        }
      }
    }
    if (seq !== sendSeq) return;
    if (!acc) contentEl.innerHTML = '<span style="color:var(--muted)">（未收到回答正文。可在「模型设置」调大「最大生成 token 数 / 自动续写轮数」，或调小引用条数后重试。）</span>';
  } catch (e) {
    if (seq !== sendSeq) return;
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


$("#msg-wrap").addEventListener("click", async (e) => {

  const copyBtn = e.target.closest(".copy-btn");
  if (copyBtn) {
    e.stopPropagation();
    copyMessageText(copyBtn);
    return;
  }

  const sug = e.target.closest(".sug");
  if (sug) {
    const inp = $("#chat-input");
    inp.value = sug.dataset.q || "";
    inp.dispatchEvent(new Event("input"));
    inp.focus();
    return;
  }

  const cite = e.target.closest("sup.cite");
  if (cite) {
    const n = cite.dataset.n;

    const msgEl = cite.closest(".msg");
    const ref = msgEl && msgEl.querySelector(`.refs-panel .ref-item[data-n="${n}"]`);
    if (ref) {
      ref.scrollIntoView({ behavior: "smooth", block: "nearest" });
      ref.classList.remove("flash");
      void ref.offsetWidth;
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


function renderChatMessages(msgs) {
  $("#msg-wrap").innerHTML = "";
  if (!msgs || !msgs.length) {
    showEmptyChat();
    return;
  }
  for (const m of msgs) {
    const el = appendMsg(m.role === "user" ? "user" : "bot", m.content, m.refs, m.id, m.created_at);
    if (m.role !== "user" && m.refs && m.refs.length) showRefs(el, m.refs);
    if (m.role !== "user" && m.verification) showCitationStatus(el, m.verification);
    if (m.role !== "user" && m.stats) showUsage(el, m.stats);
  }
}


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

    const sig = msgs.map((m) => `${m.id}:${(m.content || "").length}`).join("|");
    if (sig !== refreshSig) {
      refreshSig = sig;
      renderChatMessages(msgs);
      scrollChat(true);
    }
    const last = msgs.length ? msgs[msgs.length - 1] : null;



    if (last && last.created_at) {
      const ts = last.created_at > 1e12 ? last.created_at / 1000 : last.created_at;
      if (Date.now() / 1000 - ts > 900) return;
    }
    const done = last && last.role === "assistant" && !isIncompleteAnswer(last.content);
    refreshTries++;

    if (done || refreshTries >= 300) return;
    refreshTimer = setTimeout(tick, 1500);
  };
  await tick();
}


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
  stopActiveStream();
  rememberChat(chatId);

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


let docsTimer = null;
let docsSeq = 0;
let DOCS = [];

async function loadDocs() {
  const seq = ++docsSeq;
  const q = currentKbId != null ? `?kb_id=${currentKbId}` : "";
  const docs = await api("/api/documents" + q);
  if (seq !== docsSeq) return;
  DOCS = docs;
  const tbody = $("#docs-tbody");
  tbody.innerHTML = "";
  $("#docs-empty").style.display = docs.length ? "none" : "block";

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
      <td>${canWriteCurrentKb()
        ? `<select class="sens-select l${Number(d.sensitivity || 1)}" data-sens-doc="${d.id}" title="修改单篇密级（L2/L3 受出域策略保护）">
            <option value="1" ${Number(d.sensitivity || 1) === 1 ? "selected" : ""}>L1</option>
            <option value="2" ${Number(d.sensitivity || 1) === 2 ? "selected" : ""}>L2</option>
            <option value="3" ${Number(d.sensitivity || 1) === 3 ? "selected" : ""}>L3</option>
          </select>`
        : sensitivityLabel(d.sensitivity)}</td>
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

const kbSensBtn = $("#btn-kb-sensitivity");
if (kbSensBtn) kbSensBtn.addEventListener("click", () => {
  changeKbSensitivity(KBS.find((k) => k.id === currentKbId));
});

$("#docs-tbody").addEventListener("change", async (e) => {
  const sel = e.target.closest("select[data-sens-doc]");
  if (!sel) return;
  const id = sel.dataset.sensDoc;
  const level = Number(sel.value);
  const doc = DOCS.find((x) => String(x.id) === id);
  const body = { sensitivity: level };
  if (AUTH_MODE === "team") {
    if (level >= 2) {
      const pw = prompt(`将「${doc ? doc.filename : "文档 " + id}」设为 ${sensitivityLabel(level)} 需复认证。\n请输入本人口令（确认串：${doc ? doc.filename : id}）：`);
      if (pw === null) { loadDocs(); return; }
      body.reauth_password = pw;
      body.confirm_text = doc ? doc.filename : id;
    }
  }
  try {
    await api(`/api/documents/${id}`, { method: "PATCH", body: JSON.stringify(body) });
    toast("密级已更新：" + sensitivityLabel(level));
    loadHealthBanner();
  } catch (err) {
    toast(err.message, false);
    loadDocs();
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
    if (res.status === 401) onUnauthorized();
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


let graphInited = false;
let graphData = null;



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


let echartsPromise = null;
function loadECharts() {
  if (window.echarts) return Promise.resolve();
  if (!echartsPromise) {
    echartsPromise = new Promise((resolve, reject) => {
      const s = document.createElement("script");
      s.src = "/static/echarts.min.js";
      s.onload = () => resolve();
      s.onerror = () => {
        echartsPromise = null;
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
  if (!graphChart) return;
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


let PRESETS = {};
let SAVED_KEY_PROVIDERS = {};
let DATA_MODELS = { llm: [], emb: [], rr: [], ocr: [] };
const PREFIX_SECTION = { llm: "llm", emb: "embedding", rr: "rerank", ocr: "ocr" };

function modelCapability(pfx, modelId) {
  const id = (modelId || "").trim();
  if (!id) return null;
  return (DATA_MODELS[pfx] || []).find((m) => m.id === id) || null;
}


function renderModelHint(pfx) {
  const hint = document.getElementById(pfx + "-model-hint");
  if (!hint) return;
  const input = document.getElementById(pfx + "-model");
  const m = modelCapability(pfx, input ? input.value : "");
  const bits = [];
  if (pfx === "llm") {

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


function applyModelCapability(pfx, modelId) {
  const m = modelCapability(pfx, modelId);
  if (!m || pfx !== "llm") return;
  if (m.context_length) $("#llm-context-length").value = m.context_length;
  else $("#llm-context-length").value = 0;
  if (m.max_output_tokens) $("#llm-max-output").value = m.max_output_tokens;
  syncMaxTokensUI();
}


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


let AUTO_PROBED = {};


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

  const llmCfg = cfg.llm || {};
  $("#llm-context-length").value = llmCfg.context_length || 0;
  $("#llm-max-output").value = llmCfg.max_output_tokens || 0;
  renderModelHint("llm");
  $("#cfg-max-tokens-auto").checked = !!llmCfg.max_tokens_auto && !llmCfg.max_tokens;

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
  const syncCfg = cfg.sync || {};
  $("#sync-enabled").checked = syncCfg.enabled !== false && !(cfg.scheduler && cfg.scheduler.enabled === false);
  $("#sync-interval").value = syncCfg.interval_minutes || 15;
  $("#sync-sla").value = syncCfg.freshness_sla_minutes || 60;
  $("#redaction-enabled").checked = !!(cfg.redaction && cfg.redaction.enabled);

  syncToggleFields();

  ["llm", "emb", "rr", "ocr"].forEach((pfx) => {
    AUTO_PROBED[pfx] = ($("#" + pfx + "-base-url").value.trim() + "|"
      + $("#" + pfx + "-api-key").value).trim();
  });
}

function applyPreset(pfx, providerKey, clearKey = true) {
  const p = PRESETS[providerKey];
  if (!p) return;



  if (clearKey) $("#" + pfx + "-base-url").value = p.base_url || "";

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


["llm", "emb", "rr", "ocr"].forEach((pfx) => {
  $("#" + pfx + "-provider").addEventListener("change", (e) => {
    const prov = e.target.value;
    applyPreset(pfx, prov, true);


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


  ["base-url", "api-key"].forEach((suffix) => {
    const el = document.getElementById(pfx + "-" + suffix);
    if (!el) return;
    el.addEventListener("change", () => {
      const base = $("#" + pfx + "-base-url").value.trim();
      const key = $("#" + pfx + "-api-key").value;
      if (!/^https?:\/\//i.test(base)) return;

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
    sync: {
      enabled: $("#sync-enabled").checked,
      interval_minutes: clampInt($("#sync-interval").value, 1, 1440, 15),
      freshness_sla_minutes: clampInt($("#sync-sla").value, 1, 10080, 60),
    },
    scheduler: { enabled: $("#sync-enabled").checked },
    redaction: { enabled: $("#redaction-enabled").checked },
  };
  await api("/api/settings", { method: "PUT", body: JSON.stringify(body) });
  if (showToast) {
    toast("设置已保存");
    loadSettings();
    loadKbStatus();
  }
}
$("#btn-save-settings").addEventListener("click", () => saveSettings(true));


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


$("#onto-help").addEventListener("click", () => {
  $("#onto-help-modal").classList.add("show");
});
$("#onto-help-close").addEventListener("click", () => $("#onto-help-modal").classList.remove("show"));
$("#onto-help-modal").addEventListener("click", (e) => {
  if (e.target === e.currentTarget) $("#onto-help-modal").classList.remove("show");
});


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


async function loadKbStatus() {
  try {
    const kbId = currentKbId;
    const kbq = kbId != null ? "?kb_id=" + kbId : "";
    const docs = await api("/api/documents" + kbq);
    const stats = await api("/api/graph/stats" + kbq);
    if (kbId !== currentKbId) return;
    const ready = docs.filter((d) => d.status === "done").length;
    $("#kb-status").textContent = `知识库「${kbNameOf(kbId)}」：${ready}/${docs.length} 份文档就绪 · 图谱 ${stats.entities} 实体/${stats.relations} 关系` +
      (stats.notes ? ` · ${stats.notes} 篇笔记/${stats.links} 条双链` : "");
  } catch (e) {}
}



const webSearchEl = $("#web-search");
webSearchEl.checked = localStorage.getItem("web_search") === "1";
webSearchEl.addEventListener("change", () => {
  localStorage.setItem("web_search", webSearchEl.checked ? "1" : "0");
});

$("#chat-input").addEventListener("input", function () {
  this.style.height = "auto";
  this.style.height = Math.min(this.scrollHeight, 160) + "px";
});
function applyPermissions(me) {
  AUTH_MODE = me.auth_mode || "single";
  PRINCIPAL = me.principal || null;
  const chip = $("#auth-chip");
  if (chip) chip.hidden = AUTH_MODE !== "team";
  if (AUTH_MODE === "team" && PRINCIPAL) {
    $("#auth-user").textContent = PRINCIPAL.username;
    $("#auth-role").textContent = `${PRINCIPAL.role} · 密级 ${PRINCIPAL.clearance}`;
  }
  const isAdmin = isAdminUser();
  const settingsNav = $('#nav [data-view="settings"]');
  if (settingsNav) settingsNav.style.display = isAdmin ? "" : "none";
  const adminNav = $("#nav-admin");
  if (adminNav) adminNav.style.display = isAdmin ? "" : "none";
  const delKb = $("#btn-del-kb");
  if (delKb) delKb.style.display = isAdmin ? "" : "none";
  renderKbSource();
}

function showAuthOverlay(setupRequired) {
  const ov = $("#auth-overlay");
  if (!ov) return;
  ov.hidden = false;
  $("#auth-sub").textContent = setupRequired
    ? "尚未创建管理员，请使用启动日志中的一次性初始化令牌完成设置"
    : "请使用账号登录以访问知识库";
  $("#auth-setup-form").hidden = !setupRequired;
  $("#auth-login-form").hidden = setupRequired;
  $("#auth-err").hidden = true;
  if (setupRequired) $("#setup-token").focus();
  else $("#login-username").focus();
}

function showAuthError(msg) {
  const el = $("#auth-err");
  if (el) { el.textContent = msg; el.hidden = false; }
}

async function submitAuth(path, body) {
  try {
    await api(path, {
      method: "POST",
      body: JSON.stringify(body),
      skipAuthRedirect: true,
    });
    $("#auth-overlay").hidden = true;
    await boot(true);
  } catch (e) {
    showAuthError(e.message);
  }
}

(function bindAuthForms() {
  const loginForm = $("#auth-login-form");
  if (loginForm) loginForm.addEventListener("submit", (e) => {
    e.preventDefault();
    submitAuth("/api/auth/login", {
      username: $("#login-username").value.trim(),
      password: $("#login-password").value,
    });
  });
  const setupForm = $("#auth-setup-form");
  if (setupForm) setupForm.addEventListener("submit", (e) => {
    e.preventDefault();
    submitAuth("/api/auth/setup", {
      setup_token: $("#setup-token").value.trim(),
      username: $("#setup-username").value.trim(),
      password: $("#setup-password").value,
    });
  });
  const logout = $("#btn-logout");
  if (logout) logout.addEventListener("click", async () => {
    try { await api("/api/auth/logout", { method: "POST", skipAuthRedirect: true }); } catch (e) {}
    showAuthOverlay(false);
  });
  const smClose = $("#sm-close");
  if (smClose) smClose.addEventListener("click", () => { $("#source-modal").hidden = true; });
  const sourceModal = $("#source-modal");
  if (sourceModal) sourceModal.addEventListener("click", (e) => {
    if (e.target === sourceModal) sourceModal.hidden = true;
  });
  document.addEventListener("click", (e) => {
    const btn = e.target.closest(".ref-locate");
    if (!btn) return;
    const item = btn.closest(".ref-item");
    const n = item && Number(item.dataset.n);
    const refs = (btn.closest(".msg") && btn.closest(".msg").__REFS__) || [];
    const ref = refs.find((r) => Number(r.n) === n);
    if (ref) openSourceModal(ref);
  });
})();

async function boot(force = false) {
  if (_booted && !force) return;
  let me;
  try {
    me = await api("/api/auth/me", { skipAuthRedirect: true });
  } catch (e) {
    showAuthOverlay(false);
    return;
  }
  applyPermissions(me);
  if (me.setup_required) { showAuthOverlay(true); return; }
  $("#auth-overlay").hidden = true;
  _booted = true;

  try {
    await loadKbs();
  } catch (e) {
    toast("加载知识库失败：" + e.message, false);
  }
  loadKbStatus();
  loadHealthBanner();


  const savedChatId = parseInt(localStorage.getItem(CHAT_ID_KEY) || "", 10);
  if (Number.isFinite(savedChatId) && savedChatId > 0) await restoreLastChat(savedChatId);

  if (currentChatId != null && lastBotIncomplete()) ensureChatFresh();


  const idle = window.requestIdleCallback || ((fn) => setTimeout(fn, 120));
  idle(() => {
    loadChatList();
    loadOcrTip();
  });
  setInterval(loadKbStatus, 8000);
  setInterval(loadHealthBanner, 15000);
  setInterval(() => loadSyncStatus(), 60000);
}
/* ==================== 管理与审计（admin 专用） ==================== */
let ADMIN_TAB = "acl";

function adminKbOptions() {
  const sel = $("#admin-acl-kb");
  if (!sel) return;
  const prev = sel.value;
  sel.innerHTML = KBS.map((k) => `<option value="${k.id}">${escapeHtml(k.name)}（${sensitivityLabel(k.default_sensitivity)}）</option>`).join("");
  if (prev && KBS.some((k) => String(k.id) === prev)) sel.value = prev;
  else if (currentKbId != null) sel.value = String(currentKbId);
}
function adminSyncKbFields() {
  const id = Number($("#admin-acl-kb")?.value);
  const kb = KBS.find((k) => k.id === id);
  if (!kb) return;
  $("#admin-acl-sensitivity").value = String(Number(kb.default_sensitivity || 1));
  $("#admin-acl-redaction").value = kb.redaction_policy || "off";
  $("#admin-acl-hint").textContent = Number(kb.default_sensitivity || 1) >= 2
    ? "该库为机密/绝密级：云端模型端点与联网搜索将被强制拦截（egress.denied 审计）。"
    : "L1 普通库；设为 L2/L3 后即刻启用出域限制。";
  loadAclEntries(id);
}
async function loadAclEntries(kbId) {
  const box = $("#admin-acl-list");
  if (!box) return;
  try {
    const rows = await api(`/api/kbs/${kbId}/acl`);
    box.innerHTML = rows.length ? rows.map((r) => `
      <div class="admin-row"><span>${r.principal_type === "user" ? "用户 #" : "角色"} ${escapeHtml(r.principal_id)}</span>
      <code>${escapeHtml(r.permission)}</code><span class="grow"></span>
      <button class="small danger" data-acl-del="${escapeHtml(r.principal_type)}|${escapeHtml(r.principal_id)}|${escapeHtml(r.permission)}">移除</button></div>`).join("")
      : `<div class="admin-row">暂无单独 ACL 条目（admin 全局可访问所有知识库）</div>`;
  } catch (e) { box.innerHTML = `<div class="admin-row" style="color:var(--red)">${escapeHtml(e.message)}</div>`; }
}
async function loadAdminTab(tab) {
  ADMIN_TAB = tab || "acl";
  $$("#admin-tabs .small").forEach((b) => b.classList.toggle("active", b.dataset.adminTab === ADMIN_TAB));
  $$(".admin-panel").forEach((p) => { p.hidden = p.id !== "admin-" + ADMIN_TAB; });
  if (ADMIN_TAB === "acl") { adminKbOptions(); adminSyncKbFields(); }
  if (ADMIN_TAB === "users") await loadUsersPanel();
  if (ADMIN_TAB === "evals") await loadEvalsPanel();
  if (ADMIN_TAB === "audit") await loadAuditPanel();
  if (ADMIN_TAB === "health") await loadHealthPanel();
}
async function loadAdminView() { await loadAdminTab(ADMIN_TAB); }

async function loadUsersPanel() {
  const box = $("#admin-user-list");
  try {
    const users = await api("/api/users");
    box.innerHTML = users.map((u) => `
      <div class="admin-row"><b>${escapeHtml(u.username)}</b><span class="grow"></span>
      <code>#${u.id} · 密级 ${u.clearance} · ${u.disabled ? "已禁用" : "启用"}</code>
      <select class="sens-select" data-user-role="${u.id}">
        ${["viewer", "editor", "admin"].map((r) => `<option value="${r}" ${u.role === r ? "selected" : ""}>${r}</option>`).join("")}
      </select>
      <button class="small" data-user-toggle="${u.id}" data-disabled="${u.disabled ? "1" : "0"}">${u.disabled ? "启用" : "禁用"}</button></div>`).join("");
  } catch (e) { box.innerHTML = `<div class="admin-row" style="color:var(--red)">${escapeHtml(e.message)}</div>`; }
}
async function loadEvalsPanel() {
  const box = $("#admin-eval-list");
  try {
    const runs = await api("/api/evals");
    box.innerHTML = runs.length ? runs.map((r) => {
      const m = r.metrics || {};
      const gate = r.gate_passed === 1 ? "通过" : r.gate_passed === 0 ? "未通过" : "未判定";
      return `<div class="admin-row"><b>#${r.id}</b>
        <span class="grow">recall@6 ${fmt(m["recall@6"])} · doc_recall ${fmt(m["doc_recall@6"])} · mrr@10 ${fmt(m["mrr@10"])} · p95 ${Math.round(m.p95_latency_ms || 0)}ms</span>
        <code>闸门：${gate} · ${escapeHtml((r.model_sig || "").split("::")[1] || "-")}</code></div>`;
    }).join("") : `<div class="admin-row">暂无评测记录，请点上方「运行评测」</div>`;
  } catch (e) { box.innerHTML = `<div class="admin-row" style="color:var(--red)">${escapeHtml(e.message)}</div>`; }
}
function fmt(v) {
  const n = Number(v);
  return Number.isFinite(n) ? n.toFixed(3) : "-";
}
async function loadAuditPanel() {
  const box = $("#admin-audit-list");
  const q = new URLSearchParams();
  const action = ($("#admin-audit-action")?.value || "").trim();
  const actor = ($("#admin-audit-actor")?.value || "").trim();
  const trace = ($("#admin-audit-trace")?.value || "").trim();
  if (action) q.set("action", action);
  if (actor) q.set("actor", actor);
  if (trace) q.set("trace_id", trace);
  q.set("page_size", "30");
  try {
    const r = await api("/api/audit?" + q.toString());
    box.innerHTML = `<div class="admin-row"><code>共 ${r.total} 条，显示最近 ${(r.events || []).length} 条</code></div>` +
      (r.events || []).map((e) => `<div class="admin-row">
        <code>#${e.id} · ${escapeHtml(e.action)}</code>
        <span class="grow">${escapeHtml(e.actor_name || "")} · ${escapeHtml(e.decision)}/${escapeHtml(e.result)}</span>
        <code>${escapeHtml(String(e.trace_id || "").slice(0, 12))}</code></div>`).join("");
  } catch (e) { box.innerHTML = `<div class="admin-row" style="color:var(--red)">${escapeHtml(e.message)}</div>`; }
}
async function loadHealthPanel() {
  const box = $("#admin-health-box");
  try {
    const st = await api("/api/health");
    const rows = [
      ["版本 / 认证模式", `${st.version} · ${st.auth_mode}`],
      ["数据库", `user_version ${st.db?.user_version} · ${st.db?.wal}`],
      ["审计链", st.audit?.chain_ok ? `连续（${st.audit?.checked} 条）` : "校验失败"],
      ["任务", `${st.jobs?.mode} · 待处理 ${st.jobs?.pending} · 失败 ${st.jobs?.failed}`],
      ["同步", `超时 ${(st.sync_breaches || []).length} 库`],
      ["出域", `本地就绪 ${st.egress?.local_ready ? "是" : "否"} · 机密库 ${st.egress?.confidential_kbs || 0}`],
      ["引用校验", st.citations?.mode || "-"],
      ["L3 托管", st.authority?.managed ? "启用" : `已降级（${st.authority?.reason || "-"})`],
      ["检索漂移", st.monitor?.degraded ? `告警：${st.monitor?.reason || ""}` : "正常"],
      ["FTS5 / BM25", `${st.degraded?.fts5_available ? "可用" : "不可用"} / ${st.degraded?.bm25_enabled ? "启用" : "已降级"}`],
    ];
    box.innerHTML = rows.map(([k, v]) => `<div class="admin-row"><b>${escapeHtml(k)}</b><span class="grow"></span><code>${escapeHtml(v)}</code></div>`).join("");
  } catch (e) { box.innerHTML = escapeHtml(e.message); }
}

$("#admin-tabs").addEventListener("click", (e) => {
  const btn = e.target.closest("[data-admin-tab]");
  if (btn) loadAdminTab(btn.dataset.adminTab);
});
$("#admin-acl-kb").addEventListener("change", adminSyncKbFields);
$("#btn-save-kb-sens").addEventListener("click", async () => {
  const kb = KBS.find((k) => String(k.id) === $("#admin-acl-kb").value);
  if (!kb) return;
  const level = Number($("#admin-acl-sensitivity").value);
  const policy = $("#admin-acl-redaction").value;
  try {
    const r = await api(`/api/kbs/${kb.id}`, {
      method: "PUT",
      body: JSON.stringify({ name: kb.name, description: kb.description || "",
        default_sensitivity: level, redaction_policy: policy }),
    });
    toast("知识库密级与脱敏策略已保存" + (r.upgraded_docs ? `，同步提升 ${r.upgraded_docs} 篇文档` : ""));
    await loadKbs(); renderKbSource(); loadHealthBanner(); adminSyncKbFields(); loadDocs();
  } catch (e) { toast(e.message, false); }
});
$("#btn-add-acl").addEventListener("click", async () => {
  const kbId = Number($("#admin-acl-kb").value);
  const body = { entries: [{
    principal_type: $("#admin-acl-ptype").value,
    principal_id: $("#admin-acl-pid").value.trim(),
    permission: $("#admin-acl-perm").value,
  }] };
  try {
    await api(`/api/kbs/${kbId}/acl`, { method: "PUT", body: JSON.stringify(body) });
    toast("ACL 已更新"); adminSyncKbFields();
  } catch (e) { toast(e.message, false); }
});
$("#admin-acl-list").addEventListener("click", async (e) => {
  const btn = e.target.closest("[data-acl-del]");
  if (!btn) return;
  const [ptype, pid, perm] = btn.dataset.aclDel.split("|");
  const kbId = Number($("#admin-acl-kb").value);
  const rows = await api(`/api/kbs/${kbId}/acl`);
  const entries = rows.filter((r) => !(r.principal_type === ptype && r.principal_id === pid && r.permission === perm))
    .map((r) => ({ principal_type: r.principal_type, principal_id: r.principal_id, permission: r.permission }));
  try {
    await api(`/api/kbs/${kbId}/acl`, { method: "PUT", body: JSON.stringify({ entries }) });
    toast("已移除该权限"); adminSyncKbFields();
  } catch (e) { toast(e.message, false); }
});
$("#btn-create-user").addEventListener("click", async () => {
  const body = {
    username: $("#admin-user-name").value.trim(),
    password: $("#admin-user-pass").value,
    role: $("#admin-user-role").value,
    clearance: Number($("#admin-user-clearance").value),
  };
  try {
    await api("/api/users", { method: "POST", body: JSON.stringify(body) });
    toast("用户已创建"); $("#admin-user-name").value = ""; $("#admin-user-pass").value = "";
    loadUsersPanel();
  } catch (e) { toast(e.message, false); }
});
$("#admin-user-list").addEventListener("change", async (e) => {
  const sel = e.target.closest("[data-user-role]");
  if (!sel) return;
  try {
    await api(`/api/users/${sel.dataset.userRole}`, { method: "PATCH", body: JSON.stringify({ role: sel.value }) });
    toast("角色已更新");
  } catch (err) { toast(err.message, false); loadUsersPanel(); }
});
$("#admin-user-list").addEventListener("click", async (e) => {
  const btn = e.target.closest("[data-user-toggle]");
  if (!btn) return;
  const disabled = btn.dataset.disabled !== "1";
  try {
    await api(`/api/users/${btn.dataset.userToggle}`, { method: "PATCH", body: JSON.stringify({ disabled }) });
    toast(disabled ? "用户已禁用" : "用户已启用"); loadUsersPanel();
  } catch (err) { toast(err.message, false); }
});
$("#btn-run-eval").addEventListener("click", async (e) => {
  const btn = e.currentTarget;
  btn.disabled = true; btn.textContent = "运行中…";
  try {
    const body = {
      mode: $("#admin-eval-mode").value,
      limit: Number($("#admin-eval-limit").value) || 20,
      no_generate: !$("#admin-eval-generate").checked,
    };
    const r = await api("/api/evals/run", { method: "POST", body: JSON.stringify(body) });
    $("#admin-eval-result").textContent = r.gate
      ? `评测 #${r.run_id} 完成：闸门${r.gate.passed ? "通过" : "未通过"}（${r.gate.failures.join("；") || "无失败项"}）`
      : `评测 #${r.run_id} 完成；当前无人工确认基线，未执行闸门判定`;
    loadEvalsPanel();
  } catch (err) { toast(err.message, false); }
  finally { btn.disabled = false; btn.textContent = "运行评测"; }
});
$("#btn-audit-query").addEventListener("click", loadAuditPanel);
$("#btn-audit-verify").addEventListener("click", async () => {
  try {
    const r = await api("/api/audit/verify");
    $("#admin-audit-verify-result").textContent = r.ok
      ? `校验通过：链连续 ${r.chain?.checked} 条，必记事件 ${r.covered}/${r.required}`
      : `校验失败：${r.missing?.join("、") || "哈希链或字段异常"}`;
  } catch (e) { $("#admin-audit-verify-result").textContent = e.message; }
});
$("#btn-audit-export").addEventListener("click", async () => {
  const month = ($("#admin-audit-month").value || "").trim();
  if (!/^\d{4}-(0[1-9]|1[0-2])$/.test(month)) return toast("月份格式须为 YYYY-MM", false);
  const q = new URLSearchParams({ month });
  const pw = $("#admin-audit-reauth").value;
  if (pw) q.set("reauth_password", pw);
  try {
    const res = await fetch("/api/audit/export?" + q.toString(), { credentials: "same-origin" });
    if (!res.ok) { const j = await res.json().catch(() => ({})); throw new Error(j.detail || "导出失败"); }
    const blob = await res.blob();
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob); a.download = `audit-${month}.jsonl`; a.click();
    URL.revokeObjectURL(a.href);
    toast("审计 JSONL 已导出");
  } catch (e) { toast(e.message, false); }
});

boot();
