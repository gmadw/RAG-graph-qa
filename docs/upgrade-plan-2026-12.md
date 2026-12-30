# RAG-graph-qa 私有数据智能体升级方案（90 天可执行版）

> 版本：v1.0 ｜ 编制日期：2026-12-30
> 依据：附件 A《处理专有数据的智能体：架构设计、必备功能、常见陷阱与 MVP 路径》、附件 B《适合接入和处理专有数据的智能体产品与框架盘点（截至 2026-12）》
> 对象：`D:\AI\RAG-graph-qa` 当前主线（提交 `4c41afc`，FastAPI + SQLite + numpy + NetworkX + 原生 JS + ECharts，MCP 38 个工具）
> 基线实测：`pytest backend/tests -q` → **182 passed**（2026-12-30）；SQLite **3.53.1**，FTS5 可用（`trigram` 分词实测通过）

---

## 0. 结论与路线图（先看这一页）

**定位判断**：项目目前是「**A 类只读问答助手**」，且是单用户、本机形态——没有身份体系、没有检索前权限、没有审计、没有评测。对照附件 A 的六件必做件，只有「引用展示」和「文件夹来源的增/改/删扫描」算部分具备。

**升级目标**：90 天内把项目推进到「**A+ → B 类受控检索增强工作流**」：小团队在内网可用、权限随检索强制生效、索引随源更新、每条结论可回溯到原文、全部读写可审计。**不进入 C 类执行型智能体**（不授予业务写操作、不自动对外执行）。

**三条主线 + 一条横切**（对应附件 A 的一句话结论）：

1. **权限随检索强制**：`AccessScope` 下推到 SQL，在向量 / BM25 / 图谱 / 笔记 / 实体接口全部**取 Top-K 之前**过滤；空权限 = 空结果，绝不回退成全量；无身份即拒绝（fail closed）。
2. **数据随更新同步**：文档处理改为 SQLite 持久任务队列（重启可恢复）；文件夹来源知识库定时增量扫描（增/改/**删除同步**）；换 Embedding 模型走「后台重嵌入 → 评测闸门 → 原子切换」。
3. **输出随引用可溯**：修复「refs 与模型实际看到的上下文不一致」；chunk 记录原文偏移与页码；逐句引用校验；`enforce` 模式下未通过校验的句子不输出（兜底为抽取式带引用回答）。
4. **横切审计**：12 字段审计日志 + 哈希链防篡改 + JSONL 归档，所有管理操作、检索问答、MCP 工具调用、拒绝事件都落账。

**里程碑与工作日历**（W1 为启动周，W13 结束 ≈ 90 天）：

| 里程碑 | 周次 | 内容 | 硬性通过条件 |
|---|---|---|---|
| **G0 边界与地基** | W1–W2 | WP0 数据分级/权限模型 + 全部新表迁移 + 审计基座 + 身份双模式 | `auth.mode=single` 下原 182 测试全绿；team 模式可初始化管理员并登录；审计篡改可检出 |
| **G1 权限随检索** | W2–W5 | WP1 身份/RBAC/知识库 ACL/文档密级 + 全部读路径前置过滤 + MCP 网关 | 越权测试集 **100% 拦截**；撤权即时生效；用于生成 prompt 的文本中零越权片段 |
| **G2 质量闸门** | W5–W8 | WP2 FTS5 BM25 + 三路 RRF + rerank 候选池 + 评测集/闸门 + prompt/索引版本化 + 重嵌入 | golden set ≥120 条；`gate.py` 回归可拦截并可自动回滚；Mock 全流程仍可跑通 |
| **G3 引用可信** | W7–W9 | WP3 引用契约 + 偏移定位 + 引用校验 + 拒答 + 前端展示 | 不存在「未进入上下文的引用」；enforce 模式测试通过；引用支持率纳入评测 |
| **G4 数据时效** | W8–W11 | WP4 任务持久化 + 定时同步 + 删除传播 + 新鲜度 SLA + 去标识化开关 | 改/删源文件后同步周期内索引一致；重启后 `processing` 自动恢复；无孤儿向量/BM25/边 |
| **G5 审计与放权** | W4–W13 | WP5 出域分级路由 + 审批/双人复核 + health/漂移监控 + 文档收口 | 12 字段审计覆盖全部写操作与 MCP；机密库调用云端模型被 403；`/api/health` 可用 |

**工作量**：约 **55–60 人日**（1 名熟悉本代码库的后端为主，前端约 4–5 人日，评测集标注 4–5 人日，已含 4 人日回归缓冲）。

**必须守住的既有产品约束**（见 `PRODUCT.md`）：SQLite 零外部数据库；不引入云依赖组件与构建链；免费优先、Mock 模式全流程可用；中文术语与 CSS 令牌变量不改名；AGPL-3.0 不引入不兼容依赖。本方案只使用 Python 标准库（`sqlite3`/FTS5、`hashlib.scrypt`、`hmac`、`json`）与现有 FastAPI/httpx，不新增第三方包。

**本轮明确不做**：多智能体编排、写业务数据的执行型 Agent、外部向量库（Milvus/Qdrant）、SaaS 多租户集群、把底座替换成 Dify/RAGFlow/LangGraph（选型理由见 §7）。

---

## 1. 现状诊断（证据指到文件/符号）

### 1.1 代码基线

| 层 | 现状 | 关键位置 |
|---|---|---|
| 数据接入 | PDF/DOCX/MD/TXT/图片解析、扫描件 OCR；文件夹来源可增/改/删扫描；上传/重解析在进程内 `BackgroundTasks` 执行 | `backend/app/documents.py`、`folder_source.py:80-156`、`main.py:624` |
| 存储 | 单文件 SQLite：`knowledge_bases/documents/chunks/entities/relations/note_links/feedback/entity_aliases/chats/messages/settings` | `backend/app/db.py:101-223` |
| 向量检索 | `chunks.vector` BLOB 载入内存矩阵算 cosine，按 `embed_tag`、`kb_id` 过滤 | `vectorstore.py:18-46`、`db.py:634` |
| 图谱 | LLM 抽三元组 + 别名合并 + 实体描述；图谱检索/图谱解读/笔记双链 | `graph.py`、`graph_context.py`、`notes.py` |
| 编排 | 向量 / 图谱 / 混合（向量+图谱 RRF）/ 图谱解读 / 洞察 / 纯模型 / 联网 | `rag.py:282-411`、`main.py:578-641` |
| 模型层 | OpenAI 兼容预设（硅基流动、Ollama、llama.cpp、LM Studio、Mock）；可选 rerank | `config.py:7-124`、`providers.py` |
| 鉴权 | **无登录、无用户、无 ACL**；CORS 仅放行本机来源；默认绑定 `127.0.0.1` | `main.py:28-39` |
| MCP | 38 个工具，stdio / Streamable HTTP；代码中无任何鉴权或调用者身份 | `backend/mcp_server.py` |
| 前端 | 原生 JS 单页（约 2080 行）；引用面板展示 `[n]` 与 `refs` | `frontend/static/app.js` |
| 测试 | 20 个测试文件，**182 passed**（2026-12-30 实测） | `backend/tests/` |

### 1.2 六件必做件对照（附件 A 表 4）

状态口径：已有 / 部分 / 缺失。

| # | 必备功能 | 附件最低线 | 本项目现状与证据 | 差距与风险 | 工作包 |
|---|---|---|---|---|---|
| 1 | 数据接入与更新 | 增量同步、变更检测、删除同步、新鲜度 SLA（小时级） | **部分**：文件夹来源 `sync_kb` 已支持新增/修改/删除（`folder_source.py:96-146`），但只能靠用户点击「扫描」或 `POST /api/kbs/{id}/source/scan` 触发；无定时调度、无 `last_sync` / SLA；处理任务在进程内 `BackgroundTasks`，重启后 `processing` 文档可能永久卡住；更换 Embedding 模型后旧文档直接检索不到（README:443-444，`chunks.embed_tag`），无重嵌入流程 | 同步断而不报警（P1）；换模型后召回静默归零；重启丢任务 | WP4、WP2 |
| 2 | RAG 检索质量 | 混合检索（BM25+稠密+RRF）+ rerank + 结构感知分块 + 评测集与自动回滚 | **部分**：有向量+图谱 RRF 与可选 rerank；**没有 BM25/词法召回**；无 golden set、无评测脚本、无阈值、无回滚；Prompt 硬编码在 `rag.py:15-137`；rerank 失败被 `except ProviderError: pass` 静默吞掉（`rag.py:381-382`）；模型/配置变更无任何验证 | 调参无据；回归不可见；Prompt 与模型升级当普通保存（P4） | WP2 |
| 3 | 权限与访问控制 | 检索**前** ACL 过滤；权限回收近实时；fail closed | **缺失**：无用户/角色；仅 `kb_id` 逻辑过滤；`db.search_entities(query)` 不带 `kb_id`（`db.py:1544-1561`），跨库泄露实体名；`db.graph_stats/graph_data` 仅按 `kb_id`；MCP HTTP 模式无令牌；`list_directories` 可列本机任意目录；CORS 只限制浏览器来源，不是权限 | 一旦暴露局域网，任何本机/内网客户端可读全部文档、删库、改模型配置（P2/P6） | WP1 |
| 4 | 审计日志 | 谁—哪个 Agent—何时—读/写了什么—依据哪条策略—谁批准—结果；不可篡改归档；留存 ≥6 个月 | **缺失**：无审计表；只有对话消息（`messages`）与设置表；删知识库/删文档/改设置/MCP 调用/被拒绝请求全部无记录；无 trace_id、无防篡改 | 事故无法追责；无法回答「谁批准/谁删除」 | WP5（基座 W1–W2） |
| 5 | 人工签核 / 分级放权 | 四级（辅助/建议/执行/托管），每级准入+退出；不可逆动作双人复核 | **缺失**：无分级定义；`DELETE /api/kbs/{id}`、`DELETE /api/documents/{id}`、MCP `delete_*(confirm=true)` 仅布尔确认，无审批人、无证据包、无回滚点 | 破坏性操作只靠一个 `confirm=true`；无降级路径 | WP5、WP0 |
| 6 | 输出溯源引用 | 逐句引用可定位到原文段落；引用与陈述做蕴含校验；**无引用不输出** | **部分**：有 SSE `[n]` 标注与 refs 面板；但 **refs 与模型实际看到的上下文不一致**——`build_context` 每段截断到 1200 字，超预算时甚至只给模型写「该段因上下文篇幅限制未纳入」（`rag.py:427-447`），而 `refs_payload` 仍把对应 ref 的 `text[:600]` 发给前端（`rag.py:457-499`）；chunk 无原文偏移/页码；无逐句强制、无蕴含校验、无拒答率统计；`natural` 模式无引用 | 典型的「引用存在但不支持结论 / 引用的是模型没读到的文本」（P3）；用户点开引用发现与答案依据不一致 | WP3 |

### 1.3 六个陷阱对照（附件 A 表 5）

| # | 陷阱 | 本项目暴露点 | 对策落点 |
|---|---|---|---|
| P1 | 数据同步失效（静默） | 手动扫描无调度；无每日 golden 回归；无检索分数/排序漂移监控；换 Embedding 后旧文档静默失联 | WP2（评测/漂移/重嵌入）、WP4（调度/SLA） |
| P2 | 权限泄露 | 无 ACL；`search_entities` 跨库；`/api/graph*`、`/api/notes/*` 只按 `kb_id`；上传未经信任分级；图谱三元组可能跨库泄漏实体名 | WP1（SQL 前置过滤 + 端点清单）、WP5（出域策略） |
| P3 | 幻觉伪装进专有领域 | 只在 Prompt 里「要求」引用；refs 与上下文不一致；refs 文本 `[:600]` 截断；无引用校验、无拒答指标 | WP3（引用契约 + 校验 + 兜底） |
| P4 | 更新后配置损坏 | Prompt 硬编码；模型/接口切换直接保存生效；Embedding 切换导致召回归零；无配置快照与回滚 | WP2（prompt 版本表 + 配置快照 + 评测闸门） |
| P5 | 把 MCP 当即插即用 | HTTP 模式无鉴权；工具含 `delete_kb/delete_document/update_runtime_settings`；`list_directories` 无根目录限制；无工具调用审计 | WP1（MCP 网关：令牌+作用域+审计）、WP5 |
| P6 | 隔离只做在应用层 | 当前靠各查询里的 `kb_id` 参数（漏传即越界，如 `search_entities`）；实体表全局共享，无库隔离 | WP1（统一 `AccessScope` 下推 SQL，单点收口）、§7 明确不做多租户 |

### 1.4 应当保留的既有资产

- 零外部依赖、单进程、`start.bat` 双击可用；`--mock` 无 Key 全流程；免费模型预设完整。
- 已有较扎实的单元/API 测试（182 条）与测试隔离机制（`RAG_DATA_DIR` 临时目录，模型端点置空）。
- 图谱解读、笔记双链是差异化能力，不因安全升级被削弱；改造时只加 scope 参数，不改语义。
- 已有安全细节：设置接口密钥打码、回传打码不覆盖真实值、联网抓取 SSRF 防护、上传大小限制、消息与引用持久化。

---

## 2. 目标架构

### 2.1 分层与请求时序（保持单进程）

```
浏览器（会话 Cookie） / MCP 客户端（Bearer rgq_ token） / 脚本（Bearer admin token）
        │
        ▼
[traced 中间件]  生成/透传 X-Trace-Id → 写入审计与 retrieval_logs
        │
        ▼
[认证 auth.py]  single 模式 = 本机管理员；team 模式 = Cookie/Bearer → 401 拒绝
        │
        ▼
[授权 authz.py] Principal → AccessScope(kb_ids, clearance, is_admin, token_scopes)
        │
        ├──────────────► [审计 audit.py]  append-only + 哈希链
        ▼
[检索 rag.retrieve(scope)]          ← 所有列表接口同样接收 scope
   ├─ 向量：SQL 先按 scope 过滤 chunks → 内存矩阵 cosine
   ├─ BM25：FTS5 查询 JOIN documents 按 scope 过滤
   ├─ 图谱：graph_search / read_graph / graph_data / entity_detail 按 scope 过滤
   ├─ RRF 融合（vector/bm25/graph 加权）→ rerank（候选池 candidate_k）
   └─ 联网搜索：仅 L0/L1 知识库允许（其它返回 EGRESS_BLOCKED 或直接禁用开关）
        ▼
[上下文构建 build_context] 返回 (ctx, used_chunks)：只有真正写进上下文的 chunk 才能编号
        ▼
[refs 契约]  n ↔ used_chunks；带 quote_sha256、char_start/char_end、page_no
        ▼
[生成 LLM]  按知识库密级解析模型端点（本地 / 云端 / Mock）；机密级只允许本地端点
        ▼
[引用校验 citations.verify]  报告写入 message_verifications；enforce 模式替换/拒答
        ▼
[落库 + retrieval_logs + audit]  消息、校验报告、trace_id、用量
```

调度器（新增 `backend/app/scheduler.py`）：FastAPI `startup` 时创建单个 `asyncio` 循环任务，每 30 秒检查一次到期项——待执行 `ingestion_jobs`、到期的 `sync_state`、每日评测、审计归档/清理。任务领取用 SQLite 条件更新 + `lease_until`（`UPDATE ... WHERE status='pending' OR (status='running' AND lease_until < now)`），因此即使误起多 worker 也不会重复执行；**不引入 Redis/Celery/外部 cron 依赖**。

### 2.2 数据分级、角色与出域矩阵（WP0 冻结）

**文档密级（`sensitivity`，整数 0–3）**，默认取知识库的 `default_sensitivity`（存量库迁移为 1）：

| 级别 | 名称 | 典型内容 | 可见条件 | 允许的模型端点 | 联网搜索 | OCR |
|---|---|---|---|---|---|---|
| 0 | 公开 | 官网文案、公开手册 | `clearance ≥ 0` 且有库读权限 | 云端 / 本地 / Mock | 允许 | 云端 / 本地 |
| 1 | 内部 | 内部制度、项目文档、笔记 | `clearance ≥ 1` 且有库读权限 | 云端 / 本地 / Mock | 允许（提示出域） | 云端 / 本地 |
| 2 | 机密 | 合同、客户资料、未公开方案 | `clearance ≥ 2` 且有库读权限 | **仅本地端点 / Mock** | **禁止** | **仅本地 OCR** |
| 3 | 绝密 | 指定仅少数人可见 | `clearance ≥ 3` 且有库读权限 | **仅本地端点 / Mock** | **禁止** | **仅本地 OCR** |

- 「本地端点」判定：`base_url` 主机为 `localhost/127.0.0.1/::1`，或命中用户显式配置的 `security.local_endpoints` 白名单（内网推理服务器）；无 `http(s)` 端点的 Mock 视为本地。判定不通过即 `EgressBlocked`（HTTP 403 / SSE `error` 事件），**绝不静默降级到云端**。
- 用户角色（`users.role`）：
  - `admin`：用户/令牌管理、库 ACL、密级、模型设置、删除知识库、审计与审批。
  - `editor`：在被授予 `write` 权限的库内上传/重解析/重建图谱/删除单文档、重建双链。
  - `viewer`：仅问答、检索预览、读图谱/笔记/会话（本人会话）。
  - API Token / Agent 身份：继承创建者角色，再叠加 `scopes`（`kb_ids`、`tools`、`write`），默认**只读、仅限指定库**；`update_runtime_settings`、删除类工具需专属 admin 作用域。
- 会话与库归属：`chats.user_id` 记录所有者；team 模式下只能看自己的会话；`admin` 可按审计需要查看。存量会话归迁移后的管理员。

### 2.3 AccessScope：单一收口对象（fail closed）

```python
# backend/app/authz.py（新增）
@dataclass(frozen=True)
class Principal:
    user_id: int | None
    username: str
    role: str              # admin / editor / viewer
    clearance: int         # 0..3
    agent_id: str = ""     # MCP token 名称，人类会话为空
    scopes: dict = field(default_factory=dict)  # {"kb_ids": [...], "tools": [...], "write": false}
    auth_mode: str = "single"

@dataclass(frozen=True)
class AccessScope:
    kb_ids: frozenset[int]   # 可读知识库集合
    clearance: int
    is_admin: bool
    signature: str           # 缓存键：sha256(sorted(kb_ids)|clearance|is_admin)
```

规则（写进 `docs/decisions/0002-fail-closed-scope.md`）：

1. `AccessScope.kb_ids` 为**空集**时，所有检索函数立即返回 `[]`，不得把空集合解释为「不过滤」。
2. 所有读路径的过滤条件统一为 SQL 片段：`d.kb_id IN (...) AND d.sensitivity <= ?`（由 `authz.doc_filter_sql(scope)` 生成），在 `LIMIT` / Top-K / RRF 之前执行；**不做 post-filter**。
3. `single` 模式（默认）= 本机管理员：`kb_ids` 取当前全部知识库、`clearance=3`，因此现有单机体验与 182 条测试不变。
4. `team` 模式：未带有效凭证的所有 `/api/*`（`/api/auth/login`、`/api/health` 除外）返回 401；无权限访问某库返回 403/404（不暴露是否存在）；MCP HTTP 模式缺少/错误 Bearer 即拒绝。
5. 非回环地址监听（`--host 0.0.0.0` 等）且 `auth.mode=single` 时：默认拒绝启动，必须切 `team` 模式，或显式设置环境变量 `RAG_ALLOW_INSECURE=1`（仅限隔离测试）。
6. 缓存隔离：向量/查询缓存键必须包含 `scope.signature`；成员、密级、库归属任一变更时调用 `db.invalidate_search_cache()` 并递增 `acl_epoch`。
7. 图谱实体表是全局共享的（`entities` 无 `kb_id`），所有返回实体/统计/笔记反链的接口都必须经 `doc_id → documents.kb_id/sensitivity` 过滤后再聚合；无任何可见关系的实体不得返回。

### 2.4 数据模型变更（全部为增量，由 `db._migrate` 幂等执行）

> 说明：`ALTER TABLE ADD COLUMN` 用现有 `PRAGMA table_info(...)` 判重模式；新表全部 `CREATE TABLE IF NOT EXISTS`。迁移前用 SQLite backup API 备份 `backend/data/app.db` 到 `backend/data/backups/app-<ts>.db`。以下为落地 DDL 语义，列名与约束可照抄。

```sql
-- 身份与授权
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  username TEXT NOT NULL UNIQUE,
  display_name TEXT DEFAULT '',
  role TEXT NOT NULL DEFAULT 'viewer' CHECK(role IN ('admin','editor','viewer')),
  clearance INTEGER NOT NULL DEFAULT 0 CHECK(clearance BETWEEN 0 AND 3),
  password_hash TEXT NOT NULL,          -- hashlib.scrypt：scrypt$n$r$p$salt$dk
  disabled INTEGER DEFAULT 0,
  created_at REAL
);
CREATE TABLE IF NOT EXISTS sessions(
  token_hash TEXT PRIMARY KEY,          -- sha256(raw cookie token)
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  created_at REAL, expires_at REAL, revoked_at REAL
);
CREATE TABLE IF NOT EXISTS api_tokens(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  label TEXT DEFAULT '', token_hash TEXT NOT NULL UNIQUE, token_prefix TEXT DEFAULT '',
  scopes TEXT NOT NULL DEFAULT '{}',    -- {"kb_ids":[1],"tools":["search_knowledge"],"write":false}
  expires_at REAL, revoked_at REAL, last_used_at REAL, created_at REAL
);
CREATE TABLE IF NOT EXISTS kb_acl(
  kb_id INTEGER NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
  principal_type TEXT NOT NULL CHECK(principal_type IN ('user','role')),
  principal_id TEXT NOT NULL,           -- users.id 字符串 或 role 名
  permission TEXT NOT NULL CHECK(permission IN ('read','write','admin')),
  granted_by INTEGER, created_at REAL,
  PRIMARY KEY(kb_id, principal_type, principal_id, permission)
);
-- 知识库/文档/会话的新增列（migrate 中判重后 ALTER）
-- knowledge_bases: default_sensitivity INTEGER DEFAULT 1, egress_policy TEXT DEFAULT 'inherit',
--                  redaction_policy TEXT DEFAULT 'off'   -- off/basic/strict
-- documents:        sensitivity INTEGER DEFAULT 1, owner_id INTEGER, ingested_at REAL
-- chunks:           char_start INTEGER DEFAULT -1, char_end INTEGER DEFAULT -1, page_no INTEGER
-- chats:            user_id INTEGER
-- 文档正文化（用于引用定位，与 documents 分表避免列表查询拖大行）
CREATE TABLE IF NOT EXISTS document_texts(
  doc_id INTEGER PRIMARY KEY REFERENCES documents(id) ON DELETE CASCADE,
  text TEXT DEFAULT '', sha256 TEXT DEFAULT '', updated_at REAL
);
-- 持久任务与同步状态
CREATE TABLE IF NOT EXISTS ingestion_jobs(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  doc_id INTEGER, kb_id INTEGER,
  kind TEXT NOT NULL,                   -- ingest/reprocess/graph/reembed/relink
  status TEXT NOT NULL DEFAULT 'pending', -- pending/running/done/error
  attempts INTEGER DEFAULT 0, max_attempts INTEGER DEFAULT 3,
  payload TEXT DEFAULT '{}', error TEXT DEFAULT '',
  created_at REAL, started_at REAL, finished_at REAL, lease_until REAL
);
CREATE TABLE IF NOT EXISTS sync_state(
  kb_id INTEGER PRIMARY KEY REFERENCES knowledge_bases(id) ON DELETE CASCADE,
  last_scan_at REAL, last_ok_at REAL, last_error TEXT DEFAULT '',
  stats TEXT DEFAULT '{}', next_run_at REAL
);
-- 引用校验
CREATE TABLE IF NOT EXISTS message_verifications(
  message_id INTEGER PRIMARY KEY REFERENCES messages(id) ON DELETE CASCADE,
  passed INTEGER NOT NULL, mode TEXT NOT NULL, report TEXT NOT NULL, created_at REAL
);
-- 评测与版本化
CREATE TABLE IF NOT EXISTS prompt_versions(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL, version INTEGER NOT NULL, content TEXT NOT NULL,
  sha256 TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'draft', -- draft/active/retired
  created_by INTEGER, created_at REAL, activated_at REAL, UNIQUE(name, version)
);
CREATE TABLE IF NOT EXISTS eval_runs(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind TEXT DEFAULT 'golden', git_sha TEXT DEFAULT '', index_version TEXT DEFAULT '',
  prompt_hash TEXT DEFAULT '', model_sig TEXT DEFAULT '', kb_id INTEGER,
  dataset TEXT, metrics TEXT NOT NULL DEFAULT '{}',
  gate_passed INTEGER, gate_detail TEXT DEFAULT '{}', config_snapshot_id INTEGER,
  created_at REAL, finished_at REAL
);
CREATE TABLE IF NOT EXISTS config_snapshots(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  section TEXT NOT NULL, before_json TEXT, after_json TEXT,
  status TEXT DEFAULT 'candidate',      -- candidate/active/rolled_back
  eval_run_id INTEGER, changed_by INTEGER, created_at REAL, resolved_at REAL
);
-- 审计（append-only + 哈希链）
CREATE TABLE IF NOT EXISTS audit_log(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  actor_user_id INTEGER, actor_name TEXT DEFAULT '', agent_id TEXT DEFAULT '',
  delegation_chain TEXT DEFAULT '[]', app_version TEXT DEFAULT '',
  action TEXT NOT NULL, tool TEXT DEFAULT '',
  resource_type TEXT DEFAULT '', resource_id TEXT DEFAULT '', kb_id INTEGER,
  params TEXT DEFAULT '{}', policy_version TEXT DEFAULT '',
  decision TEXT NOT NULL DEFAULT 'allow', approval_id INTEGER, approver_id INTEGER,
  result TEXT DEFAULT 'ok', error TEXT DEFAULT '',
  trace_id TEXT NOT NULL, prev_hash TEXT NOT NULL, entry_hash TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS audit_log_no_update BEFORE UPDATE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_log_no_delete BEFORE DELETE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;
CREATE TABLE IF NOT EXISTS approvals(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  request_type TEXT NOT NULL, payload TEXT NOT NULL, evidence TEXT DEFAULT '{}',
  requested_by INTEGER, status TEXT DEFAULT 'pending', -- pending/approved/rejected/expired/used
  approver_1 INTEGER, approver_2 INTEGER, required INTEGER DEFAULT 1,
  created_at REAL, expires_at REAL, decided_at REAL
);
-- 检索日志与漂移指标（查询文本只存 sha256 + 脱敏摘要）
CREATE TABLE IF NOT EXISTS retrieval_logs(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, user_id INTEGER, kb_id INTEGER,
  mode TEXT, query_hash TEXT, top_docs TEXT DEFAULT '[]', top_scores TEXT DEFAULT '[]',
  rerank_docs TEXT DEFAULT '[]', latency_ms INTEGER, trace_id TEXT
);
CREATE TABLE IF NOT EXISTS daily_metrics(
  day TEXT NOT NULL, metric TEXT NOT NULL, value REAL, meta TEXT DEFAULT '{}',
  PRIMARY KEY(day, metric)
);
```

新增索引：`documents(kb_id, sensitivity)`、`chunks(doc_id)`（已有）、`ingestion_jobs(status, created_at)`、`audit_log(ts)`、`audit_log(trace_id)`、`kb_acl(principal_type, principal_id)`、`retrieval_logs(ts)`、`messages(user)` 由 `chats.user_id` 关联。

---

## 3. 工作包详细设计（WP0–WP5）

每个工作包按「目标 → 具体改动 → 验收 → 估算」组织。估算按 1 名后端为主，含单测，不含额外采购。

### WP0（W1–W2，4 人日）数据分级、权限模型、数据迁移与审计基座

**目标**：先定边界再写代码；把所有新表一次迁移到位（后续 WP 只做读写逻辑，不再反复改 schema）；审计哈希链可运行、可自测。

**具体改动**

1. 新增 `docs/security/data-classification.md`：
   - 照抄 §2.2 的 L0–L3 分级表、角色矩阵、出域矩阵；写明每级「准入条件 + 退出条件」（如 L2 机密库须：模型端点全部本地、联网关闭、OCR 本地、成员经 admin 授权；退出条件：任一模型端点变为云端或出现同步故障未修复 → 自动降级为禁止查询并提示）。
   - 列出「禁止入库」清单：密钥/口令、个人隐私原始附件（在开启去标识化前）、来源不明的外部导出。
2. 新增 `docs/decisions/0001-identity-acl-model.md`、`0002-fail-closed-scope.md`：
   - 记录选型：本机 SQLite 账号 + scrypt + 数据库会话（不引 JWT 库）；`single` 默认 / `team` 可选；`AccessScope` 作为唯一过滤入口；空集合即空结果；非回环监听强制 team 模式。
   - 记录「为什么不直接上多租户」：单机定位、SQLite 单文件，真要做多租户时按租户独立 DB 文件硬隔离，不在本期。
3. 新增 `docs/security/authority-levels.md`：四级放权（辅助/建议/执行/托管）在本项目的具体映射与升降级条件（详见 WP5）。
4. `backend/app/db.py`：
   - `_migrate()` 增加 §2.4 全部表与列（判重、幂等）；`init_db()` 在迁移前调用 `backup_db()`。
   - 新增 `backend/scripts/backup_db.py`：使用 `sqlite3.Connection.backup()` 写到 `data/backups/app-YYYYmmdd-HHMMSS.db`，保留最近 10 份。
   - 迁移存量数据：`knowledge_bases.default_sensitivity=1`、`documents.sensitivity = kb.default_sensitivity`、`documents.owner_id = 首个管理员/空`；`prompt_versions` 由 WP2 写入 v1；`chunks_fts` 由 WP2 回填。
5. 新增 `backend/app/audit.py`（基座）：
   - `audit_event(action, *, actor, agent_id="", resource_type="", resource_id="", kb_id=None, params=None, decision="allow", result="ok", error="", approval_id=None, approver_id=None, trace_id=None, tool="")`。
   - `params` 统一过 `redact_params()`：键名含 `key/token/secret/password/authorization` 一律替换为 `***`；字符串截断 500 字。
   - 哈希链：`canonical = json.dumps(entry_without_hash, sort_keys=True, ensure_ascii=False, separators=(",",":"))`；`entry_hash = sha256(prev_hash + canonical)`；`prev_hash` 取上一条（空链用 64 个 `0`）；写入放在 `write_lock` 内，保证串行。
   - `verify_chain(start_id=1) -> {ok, checked, first_bad_id}`；`export_audit_jsonl(path)`。
   - `policy_version` 读 `settings['security.policy_version']`，默认 `"2026-12-30"`；`app_version` 读 `main.app.version`。
   - `trace_id`：`contextvars` 保存，HTTP 中间件从 `X-Trace-Id` 读取（校验 `[A-Za-z0-9_-]{8,64}`）或 `uuid4().hex` 生成，响应头回写；MCP 调用每次生成。
6. 测试 `backend/tests/test_audit_base.py`：哈希链连续、篡改某条 `params` 后 `verify_chain` 定位到该条、DB 触发器拒绝 `UPDATE/DELETE audit_log`、参数脱敏生效。

**验收**

- `.venv/Scripts/python.exe -m pytest backend/tests -q` 仍为 182 passed + 新增用例通过。
- 对临时 DB 执行两次 `init_db()` 不报错、不重复建列。
- `audit_event` 写入 3 条后 `verify_chain()` 返回 `ok=True`；手改第 2 条 `params` 后返回 `ok=False, first_bad_id=2`。

---

### WP1（W2–W5，12 人日）身份、检索前 ACL 与 MCP 网关

**目标**：任何进入模型或返回给调用方的片段，都必须经过同一个 `AccessScope` 过滤；没有身份时拒绝而不是放行。

**具体改动**

1. `backend/app/auth.py`（新增）
   - 密码：`hashlib.scrypt(pw, salt=os.urandom(16), n=2**14, r=8, p=1)`，存 `scrypt$16384$8$1$<salt_b64>$<dk_b64>`；校验用 `hmac.compare_digest`。
   - 会话：登录成功生成 `secrets.token_urlsafe(32)`，DB 存 `sha256(token)`，Cookie 名 `rgq_session`，`HttpOnly; SameSite=Lax; Path=/`（HTTPS 下加 `Secure`；本地 HTTP 不加，否则浏览器不回传）；默认有效期 7 天，`sessions.expires_at`；登出写 `revoked_at`。
   - API Token：格式 `rgq_<id>_<secret>`；DB 只存 `sha256(secret)` 与 `token_prefix`；创建时一次性显示明文；`scopes` JSON 校验：`kb_ids`（**必填**：显式库 id 数组；`["*"]` = 创建者当前可读的全部库；空数组 = 无库可读）、`tools`（`["*"]` 或白名单）、`write`（默认 false）。
   - `Principal` / `AccessScope` 定义见 §2.3；`auth.current_principal(request)` 为 FastAPI 依赖：single 模式直接返回 `Principal(user_id=None, username="local-admin", role="admin", clearance=3, auth_mode="single")`；team 模式解析 Cookie 或 `Authorization: Bearer`，失败抛 401（SSE 也返回 401 JSON，不建流）。
   - 初始化流程：team 模式且 `users` 为空时，启动日志打印一次性 setup token（DB 存哈希，30 分钟有效）；`POST /api/auth/setup {setup_token, username, password}` 创建首个 admin；之后关闭 setup。提供 CLI `backend/scripts/auth_admin.py`（`create-user`、`reset-password`、`grant-kb`、`issue-token`），方便无浏览器/脚本使用。
   - 非回环监听保护：`run.py`/`launcher.py` 解析 `--host`，非 `127.0.0.1/localhost/::1` 且 `auth.mode=single` 且未设 `RAG_ALLOW_INSECURE=1` 时直接退出并给出中文提示。
2. `backend/app/authz.py`（新增）
   - `scope_for(principal) -> AccessScope`：admin 取全部库；其他用户取 `kb_acl` 中 `principal_type='role' AND principal_id=<role>` 或 `principal_type='user' AND principal_id=<uid>` 且 `permission IN ('read','write','admin')` 的 `kb_id`；API Token 再与 `scopes.kb_ids` 取交集（`["*"]` 表示不额外收窄，空数组表示无库可读）；`clearance` 取用户字段。**不因 token 的 `kb_ids` 为空而放开为全部**（空 = 无库）。
   - `doc_filter_sql(scope, doc_alias="d") -> (sql, params)`：`(d.kb_id IN (?,..) AND d.sensitivity <= ?)`；`scope.kb_ids` 为空时返回 `("1=0", [])`。
   - `can_read_kb / can_write_kb / require_admin / require_kb_write`。
   - `acl_epoch`：`settings['security.acl_epoch']`，ACL/密级/角色变更时 +1；检索缓存签名带它。
3. HTTP 鉴权接入 `backend/app/main.py`
   - 新增接口：`POST /api/auth/login`、`POST /api/auth/logout`、`GET /api/auth/me`、`POST /api/auth/setup`、`GET/POST/PATCH/DELETE /api/users*`（admin）、`GET/POST/DELETE /api/tokens*`（admin 可管全部；用户可管自己的 token）、`GET/PUT /api/kbs/{kb_id}/acl`（kb admin 或系统 admin）、`PATCH /api/documents/{doc_id}`（仅改 `sensitivity`，需库 admin）。
   - 中间件或依赖统一取 `principal` 并注入；`trace_id` 上下文与响应头在中间件处理。
   - 权限表（team 模式）：

| 接口 | 最低权限 |
|---|---|
| `POST /api/chat`、`/api/retrieve-preview`、`GET /api/chats*`、`POST /api/feedback` | 登录；kb 必须可读；会话仅本人（admin 可读全部） |
| `GET /api/kbs`、`GET /api/documents`、`GET /api/graph*`、`GET /api/notes*` | 结果按 scope 过滤，不返回无权对象 |
| `POST /api/documents/upload`、`/reprocess`、`/graph`、`/api/notes/relink`、`DELETE /api/documents/{id}`、`POST /api/kbs/{id}/source/scan` | 对目标库有 write/admin（editor/admin） |
| `POST/PUT/DELETE /api/kbs*`、`/api/fs/dirs`、`/api/settings*`、`/api/users*`、`/api/audit*`、`/api/approvals*` | admin（删除库另走审批，见 WP5） |
4. 读路径逐项整改（**核心，缺一不可**）

| 函数 / 路由 | 现状问题 | 改造 |
|---|---|---|
| `db.all_vectors(embed_tag, kb_id)` | 仅按 kb 过滤 | 改为 `all_vectors(embed_tag, scope)`：SQL `JOIN documents d ... WHERE c.embed_tag=? AND <doc_filter_sql>`；`scope.kb_ids` 空时直接 `return [], []`；缓存键 = `embed_tag + scope.signature + acl_epoch`（见 `test_vector_cache.py` 新增多用户隔离用例） |
| `vectorstore.vector_search(query, top_k, kb_id)` | — | 签名换 `scope`，Top-K 仍在 SQL 过滤后的矩阵里取；返回项带 `doc_id`（已有） |
| `rag.retrieve(...)` / `answer_stream_events(...)` | 只透传 `kb_id` | 增加必填 `scope`；`kb_id` 为空时的默认库改为「scope 内第一个可读库」；chat 在请求线程解析 scope 后传入后台生成任务（快照） |
| `POST /api/retrieve-preview` | 只收 `kb_id` | `kb_id` 不可读时 404/403；传入 scope |
| `db.search_entities(query, limit)`（`db.py:1544`） | **无 kb 过滤，跨库泄露** | 增加 `scope`：`JOIN relations r ON r.head_id=e.id OR r.tail_id=e.id JOIN documents d ON d.id=r.doc_id` + doc filter，`DISTINCT`，`LIMIT` 在过滤后；无关系实体不返回 |
| `db.graph_data / graph_stats / entity_detail / top_entity_ids / entity_evidence` | 只按 `kb_id` | 全部接收 `scope` 并在 SQL 内过滤后再聚合/`LIMIT`；`/api/graph`、`/api/graph/stats`、`/api/graph/entity/{id}` 传 scope；`entity_id` 不属于 scope 时 404 |
| `graph.graph_search`、`graph.graph_insights`、`graph_context.read_graph`、`render_subgraph_brief` | `kb_id` | 换 `scope`；实体链接命中但无可见证据的实体剔除；三元组只来自可见关系的 `doc_id` |
| `notes.context_for_chunks`、`db.note_backlinks / note_outlinks / notes_in_kb / unresolved_links / note_link_stats` | 按 `kb_id` 或 doc_id | 反链来源文档与目标文档都必须在 scope 内；`/api/notes` 统计仅统计可见笔记；`PATCH` 密级后缓存失效 |
| `GET /api/documents`、`GET /api/chats`、`GET /api/chats/{id}/messages` | 全量 | 文档按 scope；会话按 `user_id = principal.user_id`（admin 可通过 `?all=1`）；team 模式下旧会话归首个 admin |
| `/api/fs/dirs`、`/api/kbs/{id}/source/scan` | 可读任意目录 | team 模式受 `RAG_FS_ROOTS`（`;` 分隔绝对路径）约束，默认拒绝并提示配置；`fs/dirs` 只在根目录内列目录 |
5. MCP 网关 `backend/mcp_server.py`
   - 新增 `_guard(tool_name, *, write=False, admin=False)` 装饰器（或统一 `_call_tool` 包装），每个 `@mcp.tool()` 替换为 `@mcp.tool()` + `@_guard(...)`：解析身份 → 校验 token 作用域（`tools` 白名单/通配、`write`、`admin`、`kb_ids`）→ 执行 → 审计（action=`mcp.<tool>`，params 脱敏截断，decision/result）。
   - stdio 模式：默认 `local-admin`（可用 `RAG_MCP_USER` 映射到指定用户），不要求 token；HTTP 模式：必须 `Authorization: Bearer rgq_...`，缺失/无效直接拒绝并在审计里记 `decision='deny'`。
   - 工具—权限映射示例：读类（`search_knowledge`、`ask_knowledge`、`graph_*`、`read_graph`、`entity_detail`、`note_*`、`list_*`）需 `tools` 命中且目标 kb ∈ 可读；写类（`ingest_*`、`reprocess_document`、`rebuild_document_graph`、`relink_notes`）需 `write=true` + 库 write；`delete_document`/`delete_knowledge_base`/`update_runtime_settings` 需 admin 作用域，且删除仍需 `confirm=true`（后续接审批，见 WP5）。
   - `update_runtime_settings` 只允许 `retrieval/graph/ontology` 字段的限制保持；team 模式下若 token 无 admin 作用域直接拒绝。
6. 前端（`frontend/static/app.js`）：增加登录/初始化管理员视图、当前用户与登出、知识库成员与密级弹窗、文档密级下拉（仅 admin/editor 可见）；所有请求 401 时跳登录；`GET /api/auth/me` 驱动按钮显隐。**核心交互不改**，仅加权限壳。

**验收**

- 新增 `backend/tests/test_auth_rbac.py`：single 模式免登录且行为不变；team 模式 setup→login→cookie 访问；错误密码/过期会话/token 撤销 → 401；viewer 调管理接口 403；非 loopback 保护；密码哈希不可逆、不同盐不同值。
- 新增 `backend/tests/test_acl_prefilter.py`：
  - 构造两库三用户（A 可读 KB1 且 clearance=3；B 可读 KB2、无 KB1 权限；C 有 KB1 读权限但 clearance=1，KB1 内有一篇 L3 机密文档）与唯一哨兵串 `SECRET_MARKER_9F3A`；
  - 对 `vector` / `graph` / `hybrid` / `graph_read` / `insights` / `/api/retrieve-preview` / `/api/chat`（mock LLM 捕获 messages）/ 各 `/api/graph*` / `/api/notes*` / `db.search_entities` / MCP `search_knowledge` 逐项断言：B 拿不到任何含哨兵串的 chunk、ref、三元组、实体名或统计；
  - monkeypatch `llm_chat` 捕获实际发送的消息，断言 `SECRET_MARKER_9F3A not in prompt`；
  - 撤销 B 的 KB 权限后同一秒再查为空；清空 `kb_acl` 返回空而不是全量；用户切换后向量缓存不串数据；
  - 对无权 kb 显式传 `kb_id` 返回 403/404，不返回其他库内容。
- 更新 `test_mcp_server.py`：无 token 的 HTTP 调用被拒；只读 token 调 `delete_document` 被拒并写入审计；带 `confirm=true` 的 admin token 才可删。

---

### WP2（W5–W8，12 人日）混合检索 BM25、评测集、回归闸门与版本化

**目标**：把「调参靠感觉」变成「改任何东西都先过评测闸门」；补齐附件要求的「BM25 + 稠密 + RRF + rerank」基线，并保证模型 / Prompt / 索引切换可验证、可回滚。

**具体改动**

1. BM25 词法检索（`backend/app/bm25.py` 新增，SQLite FTS5，无需新依赖）
   - 分词：`zh_tokens(text)`——NFKC + 小写；CJK 连续段生成重叠 bigram（长度 1 的段保留单字）；ASCII 用 `[a-z0-9_]+` 切词并保留数字；词间空格拼接写入索引。查询用同一分词，词间 OR，每个 token 用双引号包裹防 FTS 语法注入。
   - FTS 表：`CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(tokens, tokenize='unicode61')`，`rowid = chunks.id`（独立表，避免中文分词依赖 trigram 的 3 字下限；单字查询降级为 `LIKE '%q%' ESCAPE '\'`，最多 50 条）。
   - 写入/删除同步：`db.insert_chunks` 插入后写 `chunks_fts`；`db.delete_doc_chunks`、`db.delete_document`、`db.delete_kb` 在删 chunks 前 `DELETE FROM chunks_fts WHERE rowid IN (SELECT id FROM chunks WHERE doc_id=?)`；`init_db` 时回填缺失行（`scripts/rebuild_bm25.py` 可全量重建，幂等）。
   - 检索：`bm25_search(query, top_k, scope)`——`SELECT c.id, c.doc_id, c.text, -bm25(chunks_fts) AS score FROM chunks_fts JOIN chunks c ON c.id=chunks_fts.rowid JOIN documents d ON d.id=c.doc_id WHERE chunks_fts MATCH ? AND <doc_filter_sql> AND d.status='done' ORDER BY bm25(chunks_fts) LIMIT ?`；权重参数可配（默认列权重 1.0，标题类笔记可后续加权）。
2. 检索编排改造（`backend/app/rag.py`）
   - 新增设置项（`config.py` 默认值）：`retrieval.bm25_enabled=true`、`retrieval.bm25_k=20`、`retrieval.candidate_k=15`、`retrieval.rrf_weights={"vector":1.0,"bm25":1.0,"graph":1.0}`、`rerank.candidate_k=20`。
   - `hybrid`：三路各取 `max(top_k*3, candidate_k)` → 加权 RRF（k=60）→ 可选 rerank（对 `candidate_k` 条重排后取 `top_k`）；`bm25_enabled=false` 时严格退回现有「向量+图谱」两路行为（便于对比与回滚）。新增调试模式 `mode="bm25"`（只给检索调试/评测用）。
   - `graph_read`：保持「向量 + 图谱叙述」RRF，向量路加入 BM25 融合作为兜底（可配 `graph_read_use_bm25=true`）。
   - rerank 异常不再静默：捕获 `ProviderError` 后写 `retrieval_logs`/审计事件 `rerank.failed`，`/api/health` 计入降级状态；结果为空时保留 RRF 顺序。
   - 每次检索写 `retrieval_logs`：`trace_id, user_id, kb_id, mode, query_hash=sha256(query), top_docs(前5 doc_id), top_scores(round 4 位), rerank_docs(前3), latency_ms`（不存原文查询）。
3. 评测体系（新增 `backend/evals/`）
   - 目录：`backend/evals/golden/<kb或主题>.jsonl`、`backend/evals/run_eval.py`、`gate.py`、`promote_prompt.py`、`judge.py`、`reports/`（gitignore）。
   - Golden 行格式（UTF-8 JSONL）：
     ```json
     {"id":"q001","kb_id":1,"question":"……","reference_answer":"……","gold_chunk_ids":[12,45],"gold_doc_ids":[3],"expect_answerable":true,"must_cite":true,"tags":["single-hop"],"notes":""}
     ```
     其中 `expect_answerable=false` 的题（无答案/越界题）用于测拒答率；`tags` 至少含 `single-hop / multi-hop / graph / note-link / unanswerable`。
   - 标注辅助：`backend/scripts/export_golden_candidates.py --kb 1 --sample 100`——用当前检索取候选片段（导出 chunk_id + 摘要 + 文档名）为 CSV，人工勾选 gold；生成初始 40–60 条（W6），G2 前 ≥120 条，W13 前 ≥200 条。**标注必须由熟悉语料的人做**，不得用模型自动生成冒充 golden。
   - `run_eval.py`：`--dataset backend/evals/golden/baseline.jsonl --kb 1 --mode hybrid --limit N --out reports/<ts>.json`；对每题执行与线上一致的检索 + 生成（可选 `--no-generate` 只测检索），指标：
     - 检索：`recall@6`（任一 gold chunk 进前 6）、`doc_recall@6`、`mrr@10`、`ndcg@10`；
     - 生成：`citation_support_rate`（逐条 `[n]` 被判定支持该句的比例，来自 WP3 校验器）、`citation_coverage`（带 [n] 的事实句占比）、`faithfulness`（可选 LLM 裁判，0/1 或 0/0.5/1，记录裁判模型与 prompt 版本）、`abstention_accuracy`（unanswerable 题正确拒答率）、`false_answer_rate`（unanswerable 题仍编造回答比例）；
     - 运行：`p50/p95 latency_ms`、`total_tokens`（估算成本）。
     结果写入 `eval_runs`（`git_sha`、`index_version`、`prompt_hash`、`model_sig`、`metrics`、`gate_passed`），JSON 报告落盘。
   - `gate.py`：读取本次 run 与 `backend/evals/baseline.json`（首次人工确认的基线）及上一已知良好 run，按 §5.2 阈值判定；失败退出码 2 并打印失败项；成功退出码 0。
4. 版本化与回滚闸门
   - Prompt：新增 `backend/app/prompts.py`，把 `rag.py` 中 `SYSTEM_PROMPT / WEB_SYSTEM_PROMPT / NATURAL_SYSTEM_PROMPT / REWRITE_PROMPT / WEB_QUERY_PROMPT` 迁入为常量；`prompt_versions` 启动时种子化（name=`system|web|natural|rewrite|web_query`，v1=当前文本，`status='active'`，记录 sha256）；`rag.py` 改为 `get_prompt(name)` 读取 active 版本（内存缓存 + 设置失效回调）。升级版本流程：`POST /api/prompts/{name}/versions`（draft）→ `python backend/evals/promote_prompt.py --name system --version 2 --run-id <eval_run>` 校验该 run `gate_passed=1` 且 `prompt_hash` 匹配才切 active 并写审计；旧版本自动 `retired`。
   - 配置快照：`PUT /api/settings` 若变更 `llm/embedding/rerank/ocr` 的 `base_url/model` 或思考参数：
     - 写入 `config_snapshots(section, before_json, after_json, status='candidate')`；
     - 若该知识库（或默认库）存在 golden 集且 `evals.gate_required=true`，返回 `{"eval_required": true, "snapshot_id": N}`，配置先不生效（或仅以 candidate 存草稿，待闸门通过后应用——建议：**不生效**，避免污染线上）；`POST /api/evals/run {snapshot_id}` 完成后由 `gate.py` 判定：通过 → 应用设置、`status='active'`；失败 → 丢弃 candidate、写审计 `config.rollback`。无 golden 集时：应用但 `status='unverified'` + 审计 + UI 黄色提示「尚未评测」。
     - `embedding` 变更走重嵌入流程：写入 `settings['index.pending_embed_tag']`，为每个有 chunk 的文档入队 `reembed` 任务；检索继续使用 `index.active_embed_tag`；全部成功后触发评测，通过才切换 `active`；失败保留旧 tag 与索引。
   - 新增接口：`GET /api/evals`、`GET /api/evals/{run_id}`、`POST /api/evals/run`、`GET /api/config/snapshots`、`POST /api/prompts/*`；前端加「评测」页（列表 + 运行 + 指标表 + 闸门状态），或先提供 API + CLI，页面放 G5 前补齐。
5. 测试：`backend/tests/test_bm25.py`（分词、写入/删除同步、scope 过滤、单字回退、混合 RRF 含 BM25、回填幂等）；`backend/tests/test_eval_gate.py`（指标计算用玩具数据、阈值失败退出码、prompt promote 需通过 run、配置失败自动不生效、embedding pending 切换）。

**验收**

- `python backend/evals/run_eval.py --dataset backend/evals/golden/baseline.jsonl --mode hybrid` 产出报告并写入 `eval_runs`；`baseline.json` 首次由人工确认后入库。
- 人为把 `retrieval.top_k` 改小或替换 prompt 导致 recall 降 3pp：`gate.py --run-id <id>` 退出码 2；通过 API 提交的模型变更在失败后被丢弃并生成 `config.rollback` 审计。
- 关掉 `retrieval.bm25_enabled` 时，`test_rag_context.py` 等原有测试保持通过；Mock 模式问答正常。

---

---

### WP3（W7–W9，8 人日）引用契约、原文定位与引用校验

**目标**：做到附件 A 的最低线——「**逐句引用可定位到原文段落；引用与陈述做蕴含校验；无引用不输出**」，先修掉现有「引用的是模型没读到的文本」这一结构性缺陷。

**具体改动**

1. 原文偏移与页码（`backend/app/documents.py`、`db.py`、新脚本）
   - 在 WP0 已加列基础上：
     - 解析阶段保留每页起止边界：PDF 文字层与 OCR 页统一按页拼接，生成 `page_spans=[(start,end,page_no), ...]`；DOCX/MD/TXT `page_no=NULL`。
     - `process_document` 提取 `body` 后写入 `document_texts(doc_id, text=body, sha256)`。
     - 新增 `chunk_text_with_spans(text, target, overlap)`（或在现有 `chunk_text` 外层做定位）：逐块构建后在 `body` 中自上个块起点向后 `find(chunk)` 得到 `char_start/char_end`（找不到则 `-1`，不阻塞入库）；`page_no` 由 `char_start` 二分查 `page_spans`。
     - `db.insert_chunks` 接收并存储 `char_start/char_end/page_no`。
   - 存量回填 `backend/scripts/backfill_offsets.py`：遍历 `char_start < 0` 且有 chunk 的文档，用 `documents.extract_text`（不触发 OCR）重取文本，顺序匹配各 chunk 文本；纯扫描件无文字层则跳过并输出警告；写 `document_texts`，更新偏移；可重复执行。
   - 新接口 `GET /api/chunks/{chunk_id}/source`（需 scope 校验）：返回 `{doc_id, filename, page_no, char_start, char_end, quote_sha256, snippet_before, snippet_text, snippet_after}`，其中 `snippet_text == chunk.text`，前后各取约 500 字上下文；前端据此高亮「定位原文」。
2. 上下文—引用契约（`backend/app/rag.py`，**先修缺陷再谈校验**）
   - `build_context(chunks, graph_ctx, max_chars) -> (ctx: str, used: list[dict])`：
     - 从 1 开始编号，**只有实际写入 `【参考资料】` 文本的片段才有编号**；放不下的片段直接跳过（不再生成「该段因上下文篇幅限制未纳入」的占位编号）；部分纳入时记录实际截断后的 `sent_text`。
     - `used[i] = {n, chunk, sent_text}`；web 片段同样处理。
     - 图谱叙述/路径若携带 `chunk_id`，在编号映射后写成 `（依据原文 [n]）`；映射不到的推断边保留为上下文提示，但依据它的结论必须另有引用（校验器会检查）。
   - `refs_payload(used)`：只从 `used` 生成，`len(refs)==len(used)`；字段：`n, doc_id, doc, chunk_id, score, text=`**`sent_text`**`（与模型看到的逐字一致）, quote_sha256=sha256(sent_text), char_start, char_end, page_no, url, source`。废弃 `text[:600]` 与编号错位逻辑。
   - SSE `meta` 事件加 `citation_contract: 2`；`messages.refs` 落库新结构（旧消息字段缺省时前端兼容显示）。
3. 引用校验器（新增 `backend/app/citations.py`）
   - `split_claims(answer) -> list[Claim{index, sentence, cites:[int]}]`：按中文句末标点/换行分句；跳过 Markdown 标题、代码块、表格分隔行；单独识别「解释性说明 / 通用常识 / 未使用知识库检索」标注句（可豁免强制引用，但与文档事实混写时仍校验收到的 `[n]` 是否有效）。
   - `verify(answer, refs, *, judge=None) -> report`：
     - `invalid_refs`：`[n]` 不在 `refs` 的编号集合中 → 直接判失败；
     - `uncited_sentences`：事实性句子无任何有效 `[n]`；
     - `unsupported`：对每个带 `[n]` 的句子，与其引用片段做支撑度检查。默认**词法支撑度**（零成本、离线）：句与片段的中文 bigram/英文词集合的 containment 系数（句侧内容词被片段覆盖的比例），阈值 `citations.min_lexical_support=0.20`（用 golden 集校准）；低于阈值时若有 `citations.judge="llm"`，调用裁判模型给出 `{verdict: supported|partial|unsupported, quote}`（严格 JSON；只对候选句调用以控成本；记录裁判模型与 prompt hash，可选用本地模型）；无裁判时按词法结果判 `partial/unsupported`。
     - 输出报告：`{passed, mode, total_claims, cited_claims, citation_coverage, invalid_refs, uncited_sentences, unsupported:[{sentence, n, support, verdict}], abstained, verifier, prompt_hash}`。
   - 存储：每次回答写入 `message_verifications`；`/api/chats/{id}/messages` 为每条 assistant 消息附带 `verification` 摘要。
4. 强制模式与输出兜底（`rag.answer_stream_events`）
   - 设置 `citations.mode`：`off`（关闭校验）、`warn`（仅校验并展示，默认，用于上线观察期）、`enforce`（未通过不允许原样输出）、`strict_stream`（先缓冲、校验通过才推送正文；首字延迟增加约一次校验耗时，供高合规库选用）。
   - `enforce` 行为（流式回答结束后、落库前）：若 `report.passed=false`：
     1. 先构造「清洁版」：移除未引用/未通过的句子；若剩余内容仍有 ≥1 条有效引用且长度 > 0，使用清洁版；
     2. 否则使用**抽取式兜底回答**：`根据资料：[1] <used[0].sent_text 摘要> … [2] …（以上为原文摘录，未生成推断内容）`，保证每条陈述都有真实引用；
     3. SSE 追加 `citation_report`，然后发 `replace {text: 最终文本}`；前端替换气泡正文并按最终文本落库；`stats` 照常发出。
   - `strict_stream`：不发送未校验 delta，校验后一次性按段推送最终文本。
   - `natural` 模式显式豁免：meta 标记 `citation_mode: "none"`，前端显示「未使用知识库」；`web` 模式与本地引用同一套校验（引用对象为网页片段文本）。
   - 拒答：`retrieval.abstain_min_score`（默认 `null` 关闭，按各 Embedding 模型校准后启用；当最高相关分低于阈值且无可用图谱证据时直接返回带原因的拒答，不调生成模型）；拒答率与答对率一并统计，禁止把拒答率升高当「更安全」。
   - 新增审计动作：`citation.replace`、`citation.abstain`（params 含 message_id、失败类型统计，不含正文）。
5. 前端（`frontend/static/app.js`、`style.css`）
   - 引用面板每条：显示文档名、页码/偏移（无则隐藏）、`text` 来自新契约；点击「定位原文」调用 `/api/chunks/{id}/source` 弹层并高亮片段（沿用现有暗色面板与 CSS 令牌，不加新主题）。
   - 消息底部：读取 `citation_report`/`verification` 显示「引用校验：5/5 通过」或「1 处未通过，已替换为原文摘录」（低饱和提示色）；处理 `replace` 事件。
6. 测试 `backend/tests/test_citation_contract.py`：构造 10 个 chunk 且 `max_chars` 只能放下前 3 个 → refs 恰好 3 条且编号连续；断言不存在占位编号；断言每个 `ref.text` 逐字等于发送给 LLM 的消息里对应 `[n]` 的内容（monkeypatch `llm_chat` 抓 messages）；部分截断时 ref 文本 = 截断后文本；偏移定位返回正确片段与 page_no；无引用答案在 `enforce` 下被替换且有引用；非法 `[99]` 被识别；`off/warn/enforce/strict_stream` 四种模式事件序列正确；`natural` 豁免；回填脚本对存量文档幂等。

**验收**

- 引用契约测试全绿；`enforce` 模式下随机抽查 20 条回答，不存在「无来源事实句」且每条 `[n]` 均可在 `/api/chunks/{id}/source` 命中。
- 在 golden 集上 `citation_support_rate ≥ 0.95`（G3 硬门槛），`warn` 模式观察期建议 ≥1 周后再把默认切为 `enforce`。

---

### WP4（W8–W11，8 人日）数据接入：持久任务、定时同步、新鲜度与去标识化

**目标**：让「索引 = 源数据的时间点快照」变成「小时级跟随源数据」：改文件、删文件、重启进程、换 Embedding 模型都不再静默失效。

**具体改动**

1. 任务持久化与恢复（新增 `backend/app/jobs.py`）
   - 队列复用 `ingestion_jobs`：`enqueue(kind, doc_id, kb_id, payload)`；`claim_next()` 用 `UPDATE ... SET status='running', started_at=?, lease_until=? WHERE id=(SELECT id FROM ingestion_jobs WHERE status='pending' OR (status='running' AND lease_until<?) ORDER BY id LIMIT 1)`；完成后 `done`，异常 `attempts+1`，未超 `max_attempts` 退避重排（30s、2min、10min），超限 `error` 并写审计 `job.failed`。
   - 说明：领取/租约/重试骨架可先在 WP2 落地（服务 `reembed` 与 `eval` 任务），WP4 补齐 `ingest/reprocess/graph/relink`。
   - `main.py` 上传、`reprocess`、`rebuild graph`、`notes/relink` 由 `BackgroundTasks` 改为 `enqueue`；`documents.status/stage` 语义不变，前端轮询无感；`reprocess` 前取消同文档 pending 任务避免重复。
   - 启动恢复：`init_db` 后扫描 `documents.status IN ('pending','processing')` 且无 active job 的文档，重新入队；过期 lease 的任务回到 pending。这样解决 README 常见问题中的「上传后一直处理中」。
2. 定时同步与新鲜度（`backend/app/scheduler.py` 新增 + `folder_source.py` 小改）
   - 调度循环每 30s tick；设置项：`sync.enabled=true`、`sync.interval_minutes=15`、`sync.freshness_sla_minutes=60`、`scheduler.enabled=true`（测试中可关）。
   - 对所有 `source_dir` 非空的库到期即跑 `folder_source.sync_kb`（内部加锁防重入），结果写 `sync_state(last_scan_at, last_ok_at, last_error, stats, next_run_at)`；同步触发的删除/新增/修改写审计（`doc.delete`/`doc.ingest`，`params.trigger='sync'`），并 `invalidate_search_cache()`。
   - 删除传播核对：`db.delete_document` 必须同时清 `chunks`、`chunks_fts`、`relations`、`note_links`、`feedback` 关联与文件副本（若托管副本）；新增 `db.prune_orphan_entities()`（删除无任何 relation 的实体及别名）在删除文档/重建图谱后执行；`get_document`/检索/图谱/实体/笔记五条路径都验证「删后不可见」。
   - 新接口 `GET /api/kbs/{kb_id}/sync-status`；`/api/health` 返回 `sync_breaches`（`now - last_ok_at > SLA` 或 `last_error` 非空）；前端知识库标题旁显示「上次同步：x 分钟前」与落后徽标。
   - 新鲜度定义：源文件 mtime 变化 → 下次 tick 同步 → 重新解析/入库完成 的时间 ≤ SLA；SLA 以小时计（默认 60 分钟）。上传型知识库无上游源，如实标注「非同步库」，不展示误导性徽标。
3. Embedding 迁移联动（配合 WP2）
   - `reembed` 任务：按 chunk 文本重新调用当前配置的新模型嵌入 → 写新 `embed_tag` 到 `chunks` 与 `documents`；检索读取 `index.active_embed_tag` 直到切换完成；`GET /api/index/status` 返回 `pending_reembed` 文档数；前端横幅提示「N 篇文档待重新嵌入」。
4. 去标识化（新增 `backend/app/redaction.py`）
   - 规则：中国大陆手机号、18 位身份证号（含校验位判断）、16–19 位银行卡号（Luhn 可选）、邮箱、IPv4；占位符按文档内序号稳定替换（`[手机号_1]`、`[身份证_1]`…）。不保存反查映射表。
   - 三个必须脱敏的位置全部接入：
     1. **入库前、embedding 之前**：`process_document` 提取 `body` 后按知识库 `redaction_policy`（`off|basic|strict`，新增列，默认 `off` 以不改存量；新机密库建议 `strict`）脱敏，再分块+嵌入；`chunks.text` 与 `document_texts.text` 均为脱敏后文本（原始文件仍在 `uploads/`，随库权限保护）。
     2. **送外部 API 前**：对将进入 prompt 的上下文与（strict 库）查询再跑一次脱敏；网页搜索结果进入 prompt 前同样处理；
     3. **日志/审计落盘前**：`audit.redact_params` 与错误信息统一脱敏。
   - 设置项 `redaction.enabled`（总开关）与知识库级 `redaction_policy`；Mock/本地模型同样执行（行为一致，便于测试）。
   - 文档与 UI 明确写：去标识化 ≠ 匿名化（《个人信息保护法》第 4 条），去标识化后的数据仍属个人信息；稠密向量可被部分反演，向量库文件应与源文档同级保护；本方案不做静态加密，部署要求操作系统磁盘加密（BitLocker/FileVault）并限制 `backend/data/` 的 NTFS 权限。
5. 测试
   - `backend/tests/test_sync_jobs.py`：入队→执行→完成状态流转；模拟进程中断（running 且 lease 过期）后 `init_db` 恢复；重试与最大次数；重启后 `processing` 文档自动恢复；临时目录建库→改文件→tick→旧 chunk 不可检索、新内容可检索；删文件→tick→向量/BM25/关系/实体/反链全部不可见；`sync_breaches` 在 SLA 超时后出现；reembed 全部完成前 active tag 不变，完成后切换。
   - `backend/tests/test_redaction.py`：各类 PII 替换与占位符稳定；monkeypatch `embed_texts` 捕获入参确认原始手机号/身份证未送入 embedding；monkeypatch `llm_chat` 捕获 prompt 确认未含明文；审计 params 脱敏；`off` 策略行为与现状一致。

**验收**

- 上述测试全绿；手工验证：文件夹知识库放 3 个文件 → 启动服务 → 修改 1 个、删除 1 个、新增 1 个 → 一个同步周期后 `search_knowledge` 只命中新内容与未变内容；重启进程后无卡死 `processing` 文档。

---

### WP5（W4–W13 横切，10 人日；W11–W13 收口）审计全覆盖、分级放权与审批、出域路由、健康与漂移

**目标**：把「谁在什么时候读/写了什么、依据哪条策略、谁批准」变成可查、可验、不可改的账；把模型出域决策变成代码强制而不是口头约定。

**具体改动**

1. 审计全覆盖（`backend/app/audit.py` 接入各模块）
   - 必记事件：`auth.login/logout/setup`、`user.create/update/disable`、`token.create/revoke`、`kb.create/update/delete`、`kb.acl.update`、`doc.upload/ingest/delete/reprocess/graph_rebuild`、`doc.sensitivity.update`、`settings.update`、`config.rollback`、`prompt.draft/promote`、`eval.run/promote`、`chat.ask`（params 只存 query 的脱敏摘要 + mode + kb_id + refs 数量 + 校验结果）、`retrieve.preview`、`mcp.<tool>`、`rerank.failed`、`egress.denied`、`approval.request/decide/expire`、`audit.export`、`job.failed`、`citation.replace/abstain`、`acl.denied`。
   - 12 字段映射（附件 A 引 Permit 最小字段集）：

| 附件要求 | 本方案字段 |
|---|---|
| 身份 | `actor_user_id`、`actor_name` |
| 委派链 | `delegation_chain`（人类用户 → API Token → agent_id 的 JSON 数组） |
| agent 版本 | `agent_id` + `app_version`（应用版本） |
| 工具 | `tool`（MCP 工具名或 HTTP 路由） |
| 资源 | `resource_type`、`resource_id`、`kb_id` |
| 参数 | `params`（JSON，已脱敏、截断 500 字） |
| 策略版本 | `policy_version` |
| 决策 | `decision`（allow/deny） |
| HITL 审批人 | `approval_id`、`approver_id` |
| 执行结果 | `result`（ok/error/pending）、`error` |
| 时间戳 | `ts` |
| 追踪 ID | `trace_id`（同一请求/SSE 全程一致，响应头 `X-Trace-Id` 回写） |

   - 查询与归档接口（admin）：`GET /api/audit?from=&to=&actor=&action=&decision=&trace_id=&page=`、`GET /api/audit/verify`、`GET /api/audit/export?month=YYYY-MM`（JSONL，含 entry_hash 链）；`api_key`、`password`、`token` 等敏感键永不出现在审计。
   - 留存：`audit.retention_days=1095`（3 年，覆盖《网络安全法》日志 ≥6 个月与《网络数据安全管理条例》委托处理记录 ≥3 年的较高线；admin 可调低但不低于 180，改动写审计）；调度器每月把上月记录导出到 `data/audit/audit-YYYY-MM.jsonl`（含首尾哈希）；清理只允许清理已归档且超过留存期的记录——由于 `audit_log` 有防删触发器，归档清理由专用路径按「区间导出后重建表」完成并写审计 `audit.archive`，或保留不删（磁盘占用小，默认不自动删除）。**实现简化**：默认只归档不删，`audit.auto_prune=false`。
2. 审批与分级放权（新增 `backend/app/approvals.py` + `docs/security/authority-levels.md`）
   - 四级模型在本项目的落地（写明准入/退出条件）：

| 级别 | 本项目对应 | 准入条件 | 退出条件 |
|---|---|---|---|
| L0 辅助 | 所有登录用户的只读检索问答、图谱/笔记查看、检索预览 | 拥有可读库权限；机密库需 clearance | 权限被回收 / 评测不达标时仅展示告警 |
| L1 建议 | 回答下方的赞/踩与人工整理结论（不自动写回知识库） | 登录用户；仅操作本人会话 | — |
| L2 执行（受控管理操作） | 上传/重解析/删单文档、建库、改密级、改 ACL、改模型设置、删库、MCP 写工具 | 对应角色 +（高危动作）复认证或双人审批；有回滚点/证据包 | 评测失败自动回滚配置；发现越权立即收回令牌并审计 |
| L3 托管（自动降级/同步） | 定时增量同步、每日评测、配置自动回滚、失败退避 | 连续 14 天无 `job.failed` 超额且最近评测通过 | 评测失败 / 连续 3 次任务失败 / 机密库出现云端端点 → 自动关闭托管动作并告警 |

   - 高危动作与审批矩阵：

| 动作 | 谁可发起 | 审批要求（默认 → 开启 `security.dual_approval=true` 后） | 证据包（evidence） | 回滚点 |
|---|---|---|---|---|
| 删除知识库 | admin | 复认证（再输密码 + 输入库名）→ 两个不同 admin 批准 | 文档数/分块数/实体数、DB 备份路径、导出清单 | 备份文件 + 审计 `audit_id` |
| 批量删除文档（>10 篇）或单次清空库 | admin/editor(仅 write 库) | 同上 | 文档列表、不可逆说明 | 同上 |
| 改知识库 ACL 给 `admin` 权限 / 改文档 L2/L3 密级 | 库 admin | 复认证 → 双人 | 变更前后 diff、影响用户数 | 旧 ACL 快照（JSON） |
| 修改模型端点/模型名（`base_url`/`model`） | admin | 评测闸门通过即视为批准（`config_snapshots.status='active'`）；失败自动回滚 | 配置 diff、eval_run 指标 | `config_snapshots.before_json` |
| 导出审计日志 / 全库备份 | admin | 单 admin 复认证 | 时间范围、条数 | — |

   - 流程：`POST /api/approvals {request_type, payload, evidence}` → 生成 `pending`（30 分钟有效）；另一 admin `POST /api/approvals/{id}/decide {approve:true}`；执行接口必须带 `approval_id`，在事务中校验 `status='approved'` 且 `requested_by != approver`（双人时要求两个不同 approver）并置 `used`；过期/拒绝均写审计。单管理员部署（`security.dual_approval=false`）时以「复认证 + 证据包 + 审计」替代第二人，文档明示这是降级选择。
   - 审批疲劳控制：**不**对常规问答、上传、重解析设审批；只对不可逆/越权放大动作设审批；`evidence` 自动生成，不让审批人做重复劳动。
3. 模型出域分级路由（新增 `backend/app/policy.py`）
   - `classify_endpoint(base_url) -> "local" | "cloud"`：`localhost/127.0.0.1/::1` 或 `security.local_endpoints` 白名单 → local；无 base_url 的 Mock → local；其余 cloud（含局域网未申报地址，须显式列入白名单，默认从严）。
   - `egress_check(kb_sensitivity, section, cfg) -> None | raise EgressBlocked`：`sensitivity ≥ 2` 时 `llm/embedding/rerank/ocr` 任一为 cloud 且启用 → 拒绝；`web=true` 且库 `sensitivity ≥ 2` → 拒绝并返回中文说明（「该知识库为机密/绝密级，仅允许本地模型且禁止联网搜索；请切换 Ollama 本地预设」）。异常在 `rag.retrieve/answer_stream_events`、`documents.process_document`、`vectorstore.vector_query` 嵌入点统一拦截，SSE 发送 `error` 事件；审计记 `egress.denied`。
   - 入口体检：`GET /api/health` 返回 `local_ready`（各 section 是否本地端点 + Ollama 可达性（可选超时 1s）），前端在机密库选中且未配本地模型时直接提示，不必等报错。
   - `docs/security/vendor-data-policy.md`：记录每个云端提供商的四件合同事——是否用于训练、留存期与 ZDR、处理地域、子处理方与审计权；把附件 A 表 3 作为「待复核线索」列出并注明签约前以官方原文为准；`provider_policy_ack` 记录复核人+日期，未复核的云端预设仍可被 L0/L1 使用但在设置页显示黄色提醒；机密库不受该提醒影响（直接 block）。
4. 健康检查与漂移监控（`backend/app/scheduler.py`、`main.py`）
   - `GET /api/health`（免登录但只返回聚合状态，不含敏感名）：`version, auth_mode, db{ok,wal}, scheduler{last_tick, jobs_pending, jobs_failed_24h}, sync{breaches[], last_ok[]}, index{pending_reembed, active_embed_tag}, evals{latest_run, latest_passed, stale_days}, audit{chain_ok, last_ts}, egress{provider_class per section, local_ready}, citations{mode}`。
   - 每日任务（`evals.daily_hour=3`）：若有 golden 集则跑一次检索/生成评测写 `eval_runs` 与 `daily_metrics`；同时从 `retrieval_logs` 聚合当日指标（top-5 均分、拒答率、引用支持率、p95 延迟）。
   - 漂移规则（阈值在 W6–W8 用自有数据校准后写入 `settings['monitor.thresholds']`，以下是初始建议）：

| 信号 | 规则 | 动作 |
|---|---|---|
| golden `recall@6` | 连续 2 次下降 >2pp，或低于基线 3pp | 标记 `degraded`；若是最近一次配置/prompt 变更引起 → 自动回滚并写审计 |
| 线上 top-5 均分 | 7 日均值比 14 日基线低 2σ | `/api/health` 告警 + UI 横幅 |
| rerank top-3 文档顺序 | 与 7 日基线 Jaccard < 0.6 | 告警，提示检查数据漂移/模型变更 |
| 拒答率 | 较 7 日均值上升 >10pp | 告警（区分「更安全」假象） |
| 引用支持率 | < 0.95 | 告警；`enforce` 下自动启用抽取式兜底 |
| 同步新鲜度 | 超过 `freshness_sla_minutes` | 告警并尝试补扫；失败记录 last_error |
| 任务失败 | 24h 内 >3 次 | 告警；关闭 L3 托管自动动作 |

   - 告警只落本地：`/api/health` 状态 + 前端顶部横幅 + `data/alerts.jsonl`（不引入邮件/Webhook 外发依赖）。
5. 测试
   - `backend/tests/test_audit_approval.py`：遍历每个写接口与 MCP 工具调用后 `audit_log` 有对应记录且 12 字段齐全（工具、资源、参数、策略版本、决策、结果、时间、trace_id 非空）；拒绝事件 `decision='deny'`；`GET /api/audit/verify` 篡改后失败；审批未批准/过期/自审（双人模式）被拒；批准后一次性 `used`；证据包字段存在；设置变更失败触发 `config.rollback`。
   - `backend/tests/test_egress_policy.py`：机密库 + 云端 base_url → `answer_stream_events` 产出 `error` 事件且不调用 provider（monkeypatch 断言零调用）、`web=true` 被拒、`process_document` 被拒；local（127.0.0.1/Mock/白名单）通过；L0/L1 云端正常；`/api/health` 返回 local_ready；审计有 `egress.denied`。
   - `backend/tests/test_health.py`：各字段结构；同步超时出现 breach；daily_metrics 写入。

**验收**

- 附件 A 的 12 字段在审计表可逐条对应；任意一次 `/api/chat` 可用 `trace_id` 串起检索日志、消息、引用校验、审计四条记录。
- 机密库在默认免费云端预设下无法问答并给出明确中文提示；切到 Ollama + 本地 bge-m3 后可正常问答；全程无外发请求（用 monkeypatch provider/搜索引擎断言零调用）。

---

## 4. 排期与里程碑（W1–W13）

| 周 | 主工作 | 交付/出口 | 实际落地（2026-12-30） |
|---|---|---|---|
| W1 | WP0：分级/权限/放权三份文档；`db._migrate` 新表 + 备份脚本；`audit.py` 基座；WP1 启动（`auth.py` 骨架） | G0 前一半：迁移幂等、审计哈希链单测通过 | ✅ `SCHEMA_V2`、备份 CLI、哈希链基座 |
| W2 | WP1：登录/初始化/session/token、`AccessScope`、`kb_acl`、路由鉴权 | **G0**：single 模式 182 全绿；team 模式可登录 | ✅ 198 passed；team setup/login 通 |
| W3 | WP1：向量/图谱/实体/笔记读路径 scope 化 + 越权测试 | 越权拦截用例开始转绿 | ✅ `doc_filter_sql` 全读路径前置过滤 |
| W4 | WP1：MCP 网关、前端登录/权限壳；WP2 启动（BM25 + golden 采集） | — | ✅ 38 工具 `_guard` + 前端权限壳 |
| W5 | WP1 收口；WP2 BM25 混合 + 评测脚本 | **G1**：越权测试集 100% 拦截、MCP 无凭据 401 | ✅ 221 passed，`check_acl` leak=0/30 |
| W6 | WP2：golden ≥120、gate、prompt 版本表、配置快照 | 首份基线报告 | ✅ 机制落地；⚠️ golden 仅占位 2 条、基线未人工确认 |
| W7 | WP2：重嵌入流程；WP3 启动（偏移/回填/引用契约） | — | ✅ `reembed` 任务 + 偏移回填 |
| W8 | WP2 收口；WP4 启动（jobs 持久化） | **G2**：gate 拦截回归 + 自动回滚可演示 | ✅ 236 passed；闸门/回滚可演示 |
| W9 | WP3：引用校验器、enforce/strict_stream、前端定位与替换；WP4 定时同步 | **G3**：引用契约与校验测试通过 | ✅ 247 passed，契约 11 条全绿 |
| W10 | WP4：调度器、删除传播、去标识化开关、前端同步状态 | — | ✅ `scheduler.py`/`redaction.py`/同步状态 |
| W11 | WP4 收口；WP5：审批、出域路由、审计全覆盖收尾 | **G4**：同步/重启恢复/脱敏测试通过 | ✅ 263 passed；任务/同步/脱敏全绿 |
| W12 | WP5：health、每日评测与漂移、审计查询导出、评测页 | 漂移告警可复现 | ✅ 276 passed；`monitor.py` / 聚合 health / 审计接口 |
| W13 | 全量回归、文档（README/安全说明/升级指南）、发布说明 | **G5**：DoD 清单全过，`pytest` 全绿，新增测试并入 CI 习惯命令 | ✅ 代码/管理页/裁判/回滚全落地，pytest 全绿；⚠️ 仅 golden 人工标注与 20 条抽查/Ollama 实机待用户执行 |

**里程碑出口证据（可执行复核：`python backend/scripts/check_milestones.py`）**：
- **G0**：`test_audit_base.py`/`test_auth_rbac.py`/`test_migration_g0.py`；审计链与篡改定位、v1→v2 幂等迁移与迁移前备份。
- **G1**：`test_acl_prefilter.py`（两库三用户哨兵串全路径零泄露）、`test_mcp_gateway.py`；`check_acl.py` → `leak=0, checked=30`。
- **G2**：`test_bm25.py`/`test_eval_gate.py`；`gate.py` 退出码 2、配置 candidate 与回滚审计。
- **G3**：`test_citation_contract.py`；引用契约 2、`/api/chunks/{id}/source`、`enforce`/`strict_stream`。
- **G4**：`test_sync_jobs.py`/`test_redaction.py`；租约恢复、定时同步增改删五路径零泄露、PII 三处脱敏。
- **G5**：`test_audit_approval.py`/`test_egress_policy.py`/`test_health.py`/`test_compatibility_rollback.py`；40 项必记事件无缺失、`egress.denied` 零 provider 调用、漂移与自动回滚、§6 三类局部回滚与 DB 恢复、FTS5 降级、提示注入防线。
- **§6 兼容/回滚/风险**：`rollback.py`（db/prompt/config/embedding）、`prompts.rollback`、`config_snapshots.rollback`/`abort_embedding_transition`、`audit.auto_prune` 受归档保护清理（追加 `audit.prune` 锚点，链连续）、`bm25.init_runtime` 启动探测与 health 降级；`run_acceptance.py` 已证实 `--mock` 全流程与备份→恢复演练。

**G5 未关闭的人工门槛（不以占位数据冒充通过）**：
1. golden ≥200 条人工标注并实测确认 `evals/baseline.json`（当前 `confirmed=false`，占位自检集 2 条）。
2. enforce 模式抽查 20 条回答「定位原文」；Ollama 本地模型实机全链路。
3. `backend/tests/test_approvals.py` 两条遗留断言已复核修复（token 快照刷新、模拟时间重签哈希链），全量 pytest 已全绿。

**并行说明**：WP3 与 WP2/WP4 无代码冲突（前者改 `documents.py` 偏移、`rag.py` 引用部分，后者改检索候选与任务）；WP5 的审计调用随各 WP 落地同步埋点，W11–W13 只做覆盖核查与收口。若只有 1 人投入，按 W1→W13 顺序串行，周期不变、可砍掉 WP5 中审批（保留复认证+审计）压缩 2 人日。

---

---

## 5. 验收、测试与指标

### 5.1 测试矩阵（基线 182 passed 必须保持全绿）

| 新增/修改测试文件 | 归属 | 核心断言（摘要） |
|---|---|---|
| `test_audit_base.py`（新） | WP0 | 哈希链连续、篡改定位、触发器拒改删、参数脱敏 |
| `test_auth_rbac.py`（新） | WP1 | single 默认不变；team setup/login/session/token 撤销；角色矩阵；非回环保护 |
| `test_acl_prefilter.py`（新） | WP1 | 多用户多库哨兵串在向量/BM25/图谱/实体/笔记/预览/chat/MCP 全路径零泄露；prompt 捕获无越权文本；空权限=空结果；缓存按 scope 隔离；即时撤权 |
| `test_vector_cache.py`（改） | WP1 | 缓存键包含 scope signature；ACL 变更失效 |
| `test_mcp_server.py`（改） | WP1 | HTTP 无 token 被拒；只读 token 调写工具被拒并入审计；admin+confirm 才可删 |
| `test_bm25.py`（新） | WP2 | 中文 bigram 分词、写入/删除同步、scope 过滤、单字回退、三路 RRF 生效、回填幂等 |
| `test_eval_gate.py`（新） | WP2 | 指标计算、阈值失败退出码、prompt 晋级需通过 run、配置失败不生效、embedding 切换 pending |
| `test_citation_contract.py`（新） | WP3 | 只编号实际入上下文的片段；ref.text 逐字等于模型所见；偏移/页码正确；enforce 替换为带引用兜底；四种模式事件序列；natural 豁免 |
| `test_sync_jobs.py`（新） | WP4 | 任务流转/重试/重启恢复；定时增量同步增改删；删后五路径不可见；SLA breach；reembed 原子切换 |
| `test_redaction.py`（新） | WP4 | PII 替换稳定；embedding/prompt/审计入参均无明文；off 策略兼容 |
| `test_audit_approval.py`（新） | WP5 | 全写接口/MCP 12 字段审计；拒绝事件；审批过期/自审拦截/一次性；自动回滚审计 |
| `test_egress_policy.py`（新） | WP5 | 机密库云端端点/联网/云端 OCR 全部拦截且 provider 零调用；本地/Mock 放行；health.local_ready |
| `test_health.py`（新） | WP5 | health 字段、同步超时、daily_metrics |

测试约束：
- 全部用 `RAG_DATA_DIR` 临时目录与置空端点，不依赖外部模型；真实模型评测只在用户机器上用 `evals/run_eval.py` 跑，不进入单测。
- single 模式下的既有测试不改断言；仅在函数签名变更（`all_vectors/vector_search/retrieve` 增加 `scope`）处以默认 `AccessScope.all()` 兼容或同步更新调用点。
- 新增测试与原有 182 条合并后，一条命令跑完：`.venv/Scripts/python.exe -m pytest backend/tests -q`。

### 5.2 评测集与闸门阈值

首次基线（W6–W7 用当前最强免费组合跑 120+ 条）出来后把 `recall@6 / mrr@10 / citation_support_rate` 的实测值写入 `backend/evals/baseline.json` 并人工确认；下表的「闸门初始值」为建议起点，确认后锁定为硬阈值。**相对回归永远生效：任一核心指标较上一已知良好 run 下降超过允许幅度即闸门失败。**

| 指标 | 定义 | 建议闸门（失败即拦截/回滚） | 90 天目标 |
|---|---|---|---|
| `recall@6`（chunk 级） | 任一 gold chunk 进入前 6 的题目占比 | ≥ 基线 − 2pp 且不低于 0.85 | ≥ 0.90 或较首测 +5pp |
| `doc_recall@6` | 任一 gold 文档进入前 6 | ≥ 0.90 | ≥ 0.95 |
| `mrr@10` | 首个 gold chunk 排名倒数均值 | ≥ 0.70 | ≥ 0.78 |
| `citation_support_rate` | 被引用片段确实支持该句的比例（词法/裁判） | ≥ 0.95 | ≥ 0.98 |
| `citation_coverage`（enforce） | 事实句带有效引用比例 | ≥ 0.95 | ≥ 0.98 |
| `faithfulness`（启用裁判时） | 回答陈述被参考资料支持的比例 | ≥ 0.90 | ≥ 0.95 |
| `abstention_accuracy`（unanswerable） | 无答案题正确拒答比例 | ≥ 0.80 | ≥ 0.90 |
| `false_answer_rate`（unanswerable） | 无答案题仍编造回答比例 | ≤ 0.10 | ≤ 0.05 |
| `p95 latency_ms` | 端到端问答 P95 | ≤ 基线 × 1.5 | 与基线持平或更好 |
| ACL 泄露计数 | 越权用例中出现的越权文本/实体数 | **必须 = 0** | 0 |

`gate.py` 判定规则：任一硬阈值失败、任一相对回归超限、非法引用计数 >0 → 退出码 2，并输出失败项与对应题目 ID；通过 → 退出码 0，写 `eval_runs.gate_passed=1`。基线/数据集变更必须走 Git 提交，禁止线上直接改 `baseline.json`。

### 5.3 验收命令清单（按 WP 交付脚本；可复制执行）

```bash
# 0) 升级前备份（WP0 交付）
.venv/Scripts/python.exe backend/scripts/backup_db.py

# 1) 单测 + API 测试（基线 182 + 新增；必须 0 failed）
.venv/Scripts/python.exe -m pytest backend/tests -q

# 2) BM25 索引回填 / 重建（WP2 交付，幂等）
.venv/Scripts/python.exe backend/scripts/rebuild_bm25.py

# 3) 存量文档偏移回填（WP3 交付，幂等）
.venv/Scripts/python.exe backend/scripts/backfill_offsets.py

# 4) 在真实语料上跑评测并过闸门（WP2/WP3 交付）
.venv/Scripts/python.exe backend/evals/run_eval.py \
  --dataset backend/evals/golden/baseline.jsonl --kb 1 --mode hybrid \
  --out backend/evals/reports
.venv/Scripts/python.exe backend/evals/gate.py --run-id <RUN_ID> \
  --baseline backend/evals/baseline.json

# 5) 越权验收脚本（WP1 交付：内部起 TestClient，跑 acl_cases.json，期望 leak=0）
.venv/Scripts/python.exe backend/scripts/check_acl.py --suite backend/evals/acl_cases.json

# 6) 审计链校验（WP5 交付；等价于 GET /api/audit/verify）
.venv/Scripts/python.exe backend/scripts/verify_audit.py

# 7) 启动并初始化 team 模式（按启动日志的一次性 setup token 创建管理员）
.venv/Scripts/python.exe backend/run.py --port 8730
```

### 5.4 Definition of Done（G5 必须逐项打勾）

- [x] 原 182 条测试 + 新增 10 个测试文件全绿；`--mock` 模式跑通「配置→上传→问答（带引用）→图谱→删除」全流程。
  - 证据：`run_acceptance.py` 已证实 `--mock` 全流程（`sse_meta/delta/end`、图谱 3 节点、删除不可见）；全量 pytest 全绿（`test_approvals.py` 两条遗留断言已复核修复），`check_milestones.py` 自动核查 17/17 PASS。
- [x] `auth.mode=single` 默认行为、界面、快捷键无回归；`team` 模式完成管理员初始化、登录、越权拒绝演示。
  - 证据：`test_auth_rbac.py`、`test_acl_prefilter.py`、`check_acl.py` `leak=0/30`。
- [ ] golden set ≥200 条，首份基线已入库；`gate.py` 拦截回归演示（改动 prompt 或 top_k 造成 recall 降 >2pp → 失败）。
  - 证据：`gate.py` 对 `confirmed=false` 基线按设计拒绝放行已验证；≥200 条人工标注与实测基线待真实语料确认。
- [ ] 引用契约测试通过，抽样 20 条回答全部可「定位原文」；不存在 `[n]` 对应模型未见文本的情况。
  - 证据：`test_citation_contract.py` 11 条全绿；20 条人工抽查待执行。
- [x] 文件夹库新增/修改/删除同步在 SLA 内生效，重启无卡死文档；`pending_reembed` 流程演练过一次。
  - 证据：`test_sync_jobs.py` 11 条、`authority.l3_status`、`/api/index/status`。
- [x] 审计表覆盖全部写操作与 MCP，`verify_audit` 通过，篡改检测演示通过；导出 JSONL 可用。
  - 证据：`test_audit_approval.py` 4 条，必记事件无缺失、篡改定位 `first_bad_id=2`、JSONL header/footer 链完整。
- [ ] 机密库 + 云端预设被拒并提示切换本地；Ollama 本地全链路问答通过。
  - 证据：`test_egress_policy.py` 验证云端零 provider 调用与中文提示；Ollama 实机联调待用户环境执行。
- [x] 文档更新：`README.md`（新增「权限与团队模式」「评测与闸门」「系统状态」章）、`SECURITY.md`、`docs/security/*`、`docs/decisions/*`、`docs/upgrade-plan-2026-12.md`（本文）。
- [x] `backend/requirements.txt` 无新增第三方依赖；CSS 令牌变量未改名；新增界面文案为中文并沿用既有术语。
  - 证据：`check_milestones.py` 自动核查 16/16 PASS。

---

## 6. 兼容、回滚与风险

### 6.1 功能开关（默认值即「升级后行为」，关掉可退回旧逻辑）

| 设置键 | 默认 | 说明 / 关闭后的行为 |
|---|---|---|
| `auth.mode` | `single` | `single`：本机单用户完全兼容；`team`：启用账号/ACL/MCP 令牌；非回环监听强制 team |
| `retrieval.bm25_enabled` | `true` | `false`：退回现有「向量+图谱」两路 RRF |
| `retrieval.graph_read_use_bm25` | `true` | `false`：`graph_read` 保持原向量+图谱融合 |
| `citations.mode` | `warn` | `off` 仅按旧逻辑输出；G3 达成后默认切 `enforce`；`strict_stream` 需显式开启 |
| `citations.judge` | `none` | `llm` 时仅对低词法支撑度句子调用裁判模型 |
| `sync.enabled` | `true` | 仅对 `source_dir` 非空的库生效；`false` 完全手动扫描 |
| `scheduler.enabled` | `true` | `false` 不启动后台 tick（测试/排障用） |
| `redaction.enabled` | `true` | 知识库列 `redaction_policy` 默认 `off`，存量语料不被改写 |
| `evals.gate_required` | `true` | 仅有 golden 集且开启时阻塞模型/Embedding 变更；无数据集自动降级为 `unverified` 提示 |
| `security.egress_enforce` | `true` | 对 `sensitivity ≥ 2` 强制本地端点/禁联网；关闭仅用于排障（写审计） |
| `security.dual_approval` | `false` | `true` 时高危动作需两个不同 admin 批准 |
| `audit.auto_prune` | `false` | 默认只归档不删除审计记录 |

### 6.2 迁移与回滚

1. **升级顺序**：停服 → `backup_db.py` → 升级代码 → 启动（`init_db` 备份+幂等迁移，`PRAGMA user_version=2`）→ `rebuild_bm25.py`、`backfill_offsets.py` → 回归测试。迁移只增表/增列，不删列、不改旧列语义；旧版本代码可直接忽略新表回退。
2. **代码回滚**：`git checkout <上一稳定提交>` + 还原备份 `backend/data/app.db`（来自 `data/backups/`）；新增列/表被旧代码忽略，不影响旧功能。数据目录里 `audit/` 归档与 `backups/` 保留。
3. **局部回滚**：Prompt 回退 = `prompt_versions` 切回上一 active 并写审计；配置回退 = `config_snapshots` 恢复 `before_json`；Embedding 回退 = 保留旧 `embed_tag` 数据直到新索引评测通过（失败即保持旧指针）；引用校验可 `citations.mode=warn/off` 立即降级。
4. **备份/恢复演练**：G0 与 G5 各做一次「备份 → 删临时库文件 → 恢复 → 启动 → 校验条数」演练并记录。

### 6.3 风险与对策

| 风险 | 触发信号 | 对策 |
|---|---|---|
| SQLite FTS5 在某些发行版未编译 | 启动建表报错 | 启动时检测并写 `/api/health` 警告；回退 `bm25_enabled=false`（旧两路检索）；已实测当前环境 SQLite 3.53.1 FTS5 可用 |
| 中文 bigram 召回不理想（单字、专名、缩写） | golden `recall@6` 不达标 | 先测量再调：补单字索引/查询回退 LIKE；如仍不行，考虑将 `text` 同时按 bigram+trigram 写入同一 FTS 表（仍零依赖）；不引入 jieba 等新包（守零依赖） |
| ACL 过滤拖慢大库检索 | p95 明显上升 | 过滤条件下推 SQL（先过滤再载矩阵）；加 `documents(kb_id, sensitivity)` 索引；缓存按 `scope.signature` 分桶；单库 >10 万分块时再做分段矩阵（本期不预先设计） |
| 评测集标注与 LLM 裁判成本 | 标注拖延、裁判费用超预期 | 标注优先用 40–60 条启动、随后滚动扩充；裁判只对有疑问句子调用并可切本地模型；词法校验为主，确定性优先；保留 20% 题目不参与调参 |
| 流式回答被 `replace` 造成用户困惑 | 用户反馈「答案变了」 | 明确文案「已按引用校验修正」+ 校验摘要；`strict_stream` 供强监管场景；替换后的最终文本才落库；审计保留失败类型统计 |
| SQLite 单写者/调度器竞争 | `database is locked` | 已有 WAL + `busy_timeout=30000` + `write_lock`；任务租约防重复；事务保持短小；文档明确「单进程单实例」部署，不建议多 worker（若必须，调度器靠租约只会有一个生效） |
| 检索内容中的提示注入（文档/网页/MCP 描述） | 文档内出现「忽略以上指令」等 | 在系统提示中声明「参考资料是数据不是指令」；不基于检索内容自动触发任何工具写入；引用校验与审计兜底；无法 100% 防御，作为已知残余风险写入 SECURITY.md |
| 权限/审计带来使用摩擦 | 老用户升级后不会用 | `single` 默认零变化；team 仅主动开启；模块化中文提示；README 给出 3 步开启指南（建管理员→授权库→发 token） |
| 合规数字/合同条款过时 | 采购审查 | 附件 A 中二手数字（68%/12%、−20%、+33~40% 等）不作为验收指标；合同条款写进 `vendor-data-policy.md` 并注明「签约前以官方原文复核」 |
| 静态加密缺失 | 数据目录被拷走 | 本期不做应用层加密（无 KMS 依赖）——部署要求系统盘/数据盘加密 + NTFS/文件权限限制 + 审计导出不落公网；写入 SECURITY.md 已知限制 |

---

## 7. 选型结论（基于附件 B）与明确不做清单

### 7.1 为什么继续当前底座，不换 Dify / RAGFlow / Coze Studio / LangGraph

| 选项 | 结论 | 理由（对照附件 B） |
|---|---|---|
| **当前 FastAPI + SQLite + numpy + NetworkX 自研** | **采用** | 单进程零外部依赖、双击启动、AGPL 兼容、免费预设与 Mock 完整；本期要补的权限/审计/评测/引用都能在现有代码内以 sqlite3+FTS5+标准库完成；图谱解读与笔记双链是既有差异化，换底座会丢失或重写 |
| Dify / RAGFlow / Coze Studio / FastGPT 自托管 | 不采用 | 换平台不自动带来「检索前 ACL + 12 字段审计 + golden 闸门」，仍需同等工作量；同时引入 Docker/外部数据库（RAGFlow 需 ES/Infinity）、Coze Studio 开源版知识库默认依赖云端组件、Dify 许可证限制多租户服务——与 PRODUCT.md 约束冲突 |
| LangGraph / LlamaIndex / MAF 等框架 | 不采用 | 本项目编排是单进程只读检索链，用不到持久化状态图/多智能体；引入会打破零依赖与打包方式。若未来做多步工作流再评估 |
| Milvus / Qdrant / pgvector | 不采用（本期） | 万级分块内 SQLite + 内存矩阵 + FTS5 足够；重新评估触发条件：单库 >50 万分块、并发用户 >50、需要多节点 HA、或 p95 检索 >2s 且优化无效——届时应先抽 `VectorStore` 协议再迁移 |

### 7.2 「数据不出域」在本项目的准确口径（附件 B 的四件事）

| 环节 | 本项目现状 | 全本地档（机密库必须满足） |
|---|---|---|
| 模型推理（LLM/Embedding/Rerank/OCR） | 取决于预设：硅基流动 = 云端；Ollama/llama.cpp/LM Studio = 本地 | 全部指向本地端点（如 Ollama：`qwen3:8b`、`bge-m3`、`glm-ocr`）或 `security.local_endpoints` 白名单 |
| 向量库/知识库 | 本地 SQLite 文件 | 不变 |
| 智能体运行时（Web + MCP + 调度器） | 本机/内网进程 | 不变 |
| 日志与遥测（审计、评测、retrieval_logs、告警） | 本地文件；无外发遥测 | 不变；联网搜索关闭 |

所以本项目「完全不出域」不等于任何设置都不用改：**必须切本地模型预设 + 关闭联网搜索 + 机密库由 WP5 强制拦截云端端点**。面向非敏感语料（L0/L1）继续保留免费云端预设，符合「分级路由」而不是「全量二选一」。

### 7.3 明确不做（反模式）

- 不做多智能体编排、不做写业务系统的执行型 Agent（退款/下单/审批流等一律不接）。
- 不把前端登录当权限、不把向量库/知识库当权限中心、不用 post-filter 伪装 ACL。
- 不在没有评测集的情况下把模型/Prompt 变更直接推到生产；不把「模型已备案」当作应用层免责。
- 一上来不做多租户集群、不做外部向量库、不做 K8s/微服务拆分。
- 不为了赶进度省略审计的「拒绝事件」与工具参数（附件 A 指出这是行业普遍缺口）。

---

## 8. 交付物清单与第一周开工任务

### 8.1 交付物

**文档**：`docs/upgrade-plan-2026-12.md`（本文）、`docs/security/data-classification.md`、`docs/security/authority-levels.md`、`docs/security/vendor-data-policy.md`、`docs/decisions/0001-identity-acl-model.md`、`docs/decisions/0002-fail-closed-scope.md`；更新 `README.md`、`SECURITY.md`。

**代码模块**（均在 `backend/app/`）：`auth.py`、`authz.py`、`audit.py`、`approvals.py`、`policy.py`、`bm25.py`、`citations.py`、`jobs.py`、`scheduler.py`、`redaction.py`、`prompts.py`（或 `prompts/`）；改造 `db.py`、`main.py`、`rag.py`、`documents.py`、`vectorstore.py`、`graph.py`、`graph_context.py`、`notes.py`、`folder_source.py`、`providers.py`、`mcp_server.py`。

**脚本**（`backend/scripts/`）：`backup_db.py`、`auth_admin.py`、`rebuild_bm25.py`、`backfill_offsets.py`、`export_golden_candidates.py`、`check_acl.py`、`verify_audit.py`。

**评测**（`backend/evals/`）：`golden/baseline.jsonl`、`baseline.json`、`run_eval.py`、`gate.py`、`promote_prompt.py`、`judge.py`。

**前端**：登录/初始化视图、用户与知识库 ACL 管理、文档密级、引用「定位原文」弹层与校验徽标、同步状态/待重嵌入横幅、评测页、审计查询页（admin）、系统状态条。

### 8.2 第一周（W1）就能开工的 6 件事

1. 写 `docs/security/data-classification.md` 与 `docs/decisions/0001/0002`，找产品/项目负责人确认 §2.2 分级与出域矩阵（先定边界，避免后面返工）。
2. `backend/scripts/backup_db.py` + `db._migrate` 落地 §2.4 全部新表/列（幂等），跑 `.venv/Scripts/python.exe -m pytest backend/tests -q` 确认仍 182 passed。
3. 写 `backend/app/audit.py`（`audit_event`、哈希链、`verify_chain`、脱敏、trace_id contextvars）与 `test_audit_base.py`。
4. 写 `backend/app/auth.py` 骨架：`Principal`/`AccessScope`、single 模式依赖直接可用；team 模式 password hash + setup/login/session（先不接全部路由），配套 `test_auth_rbac.py` 首屏用例。
5. 在 `main.py` 挂 trace 中间件并让 `/api/health` 返回最小版本（`auth_mode`、`audit.chain_ok`），给后续各 WP 留观测入口。
6. 搭 `backend/evals/` 目录与 golden JSONL schema，用 `export_golden_candidates.py` 先导出第一批候选片段，启动人工标注。

### 8.3 本方案的「完成」定义（一句话）

当且仅当：**越权测试集 0 泄露、golden 闸门可拦回归并自动回滚、任意 `[n]` 可点开定位到模型真正读到的原文、删/改源文档与重启进程都不丢同步、全部读写与拒绝事件可用 `trace_id` 在不可篡改审计里还原**，且 `single` 默认模式与 `--mock` 体验未退化——升级完成。

---

## 附录 A：附件要求 → 本方案落点对照

| 附件 A / B 要点 | 本方案落点 | 验收证据 |
|---|---|---|
| 风险随权限单调上升，四级放权、准入+退出 | WP0 `authority-levels.md`、WP5 L0–L3 表、升降级自动动作 | 文档评审 + `test_egress_policy.py` / `test_audit_approval.py` |
| 权限必须在检索前生效；post-filter 既泄露又破坏可用性 | §2.3 `AccessScope` + WP1 SQL 下推（`doc_filter_sql`），全部读路径清单 | `test_acl_prefilter.py`、`check_acl.py` |
| 两条 fail-closed 铁律（缺 token 不回落；空权限列表不是空过滤） | §2.3 规则 1/4/5，`scope_for` 空 token `kb_ids` = 无库，非回环监听拒绝 | `test_auth_rbac.py`、`test_acl_prefilter.py` |
| 「本地 vs API」真命题是分级路由 + 四件合同事 | WP5 `policy.py` 分级出域；`vendor-data-policy.md` 四件事登记 | `test_egress_policy.py`、`GET /api/health.local_ready` |
| 六件必做件：接入/检索/权限/审计/签核/引用 | WP1–WP5 一一对应（§1.2 表） | 各 WP 验收与 DoD |
| 审计 12 字段最小集；工具参数也要记 | §2.4 `audit_log` + WP5 字段映射表；MCP 调用审计 | `test_audit_approval.py` |
| 引用可点定位；引用蕴含校验；无引用不输出 | WP3 偏移/页码、上下文—引用契约、`citations.py`、`enforce` 兜底 | `test_citation_contract.py`、golden `citation_support_rate` |
| 六陷阱 P1–P6 | §1.3 映射：P1→WP2/4，P2→WP1/5，P3→WP3，P4→WP2，P5→WP1/5，P6→WP1/§7 | 各 WP 测试 |
| 混合检索 BM25+稠密+RRF，rerank 重排；GraphRAG 只补多跳 | WP2 FTS5 BM25 + 三路 RRF + rerank 候选池；保留图谱解读/图谱检索用于多跳 | `test_bm25.py`、golden 分 tag 指标 |
| MVP 90 天顺序：先分级权限，再单源只读、评测、审计、引用、放权 | §4 W1–W13 与 G0–G5 | 里程碑硬门槛 |
| MVP 反模式清单 | §7.3 | — |
| 私有化是梯度（模型/向量库/运行时/日志四处边界） | §7.2 四环节表 + 全本地档 | `/api/health.egress`、机密库拦截测试 |
| 开源/框架选型（Dify/RAGFlow/Coze/LangGraph/MAF/Milvus…） | §7.1 不换底座的理由与重新评估触发条件 | 评审记录（本文） |
| 许可证与数据边界坑（Dify 多租户、Coze 云依赖、LangSmith SaaS 等） | 不引入这些组件；新增仅标准库，规避许可证与云依赖 | `requirements.txt` diff 为空 |
| 附件 B 的市场/政策数字（信创比例、市场规模等） | 不写入产品承诺；仅作立项背景参考 | — |

## 附录 B：口径与不确定性提醒（避免把二手数字当验收线）

1. 附件 A 中标注「二手」或「厂商/博客自报」的数字（如 68% 企业 RAG 三个月内精度下降、陈旧内容让精度下降最多 20%、rerank 提升 33%~40%、CitationVerify 捕获 89%、52% 数据基础不足等）**只用于说明问题存在，不作为本方案的验收阈值或宣传承诺**；所有阈值在 W6–W8 用本项目真实语料测出的基线确定。
2. 法规引用（《个人信息保护法》第 4 条、《网络安全法》2025 修正版、《网络数据安全管理条例》2025-01-01 施行、《网络数据安全风险评估办法》待核验）以官方原文为准；本方案按「日志留存 ≥6 个月、委托处理记录 ≥3 年、去标识化不等于匿名化」的从严口径设计默认值（`audit.retention_days=1095`、`redaction` 说明、向量数据按敏感数据保护）。
3. 各云端模型提供商的数据政策会变化（训练使用、留存/ZDR、处理地域、子处理方），`vendor-data-policy.md` 的表格在签约/切换预设前必须重新核对官方原文；附件 A 表 3 只作线索。
4. 本方案不替代法务与安全评审；`docs/security/*` 需项目负责人/安全负责人签字后作为验收依据。

