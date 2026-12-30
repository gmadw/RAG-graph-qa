# ADR 0002：Fail-Closed AccessScope 单一收口

> 状态：Accepted（G0，2026-12-30）｜决策范围：所有检索与列表读路径的过滤契约

## 背景

既有实现把 `kb_id` 作为参数在各查询里逐个传递，漏传即越界（典型例子：`db.search_entities` 不带任何库过滤，可跨库暴露实体名）。实体表全局共享，图谱、笔记反链与统计也仅按 `kb_id` 粗粒度过滤。这种「应用层各自判断」的模式无法证明无越权片段进入模型上下文。

## 决策

引入唯一收口对象 `authz.AccessScope`（不可变 dataclass）：

```python
@dataclass(frozen=True)
class AccessScope:
    kb_ids: frozenset[int]   # 可读知识库集合
    clearance: int           # 0..3
    is_admin: bool
    acl_epoch: int           # 缓存代次
    signature: str           # sha256(sorted(kb_ids)|clearance|is_admin|acl_epoch)
```

### 铁律

1. **空集合 = 空结果**。`AccessScope.kb_ids` 为空时，所有检索函数立即返回 `[]`；绝不把空集合解释为「不过滤 / 全量」。
2. **SQL 前置过滤**。`authz.doc_filter_sql(scope, alias)` 统一生成 `(d.kb_id IN (...) AND d.sensitivity <= ?)`，在 `LIMIT` / Top-K / RRF 之前执行；不做 post-filter。空权限生成 `1=0`。
3. **单次解析、全程快照**。`Principal → AccessScope` 在请求入口解析一次并作为不可变快照传入后台检索/生成任务；不在后台重新展开权限，避免请求中途撤权产生半截结果；下一次请求立即看到撤权结果。
4. **无身份即拒绝**。team 模式下缺少有效凭证的 `/api/*` 返回 401，不回落为 `single` 管理员；MCP HTTP 模式缺少/错误 Bearer 直接拒绝。
5. **非回环监听强制鉴权**。`--host 0.0.0.0` 等非回环监听且 `auth.mode=single` 时拒绝启动（除非显式 `RAG_ALLOW_INSECURE=1`）。
6. **缓存隔离**。向量/查询缓存键包含 `scope.signature`；`kb_acl`、密级、角色或库归属变更时递增 `security.acl_epoch` 并调用 `db.invalidate_search_cache()`。
7. **全局实体按可见证据过滤**。`entities` 无 `kb_id`，所有返回实体/统计/笔记反链的接口必须先经 `doc_id → documents.kb_id/sensitivity`（即 `doc_filter_sql`）过滤关系再聚合；无任何可见关系的实体不得返回。

### 适用范围（WP1 逐项落地）

`db.all_vectors` / `vectorstore.vector_search` / `rag.retrieve` / `answer_stream_events` / `/api/retrieve-preview` / `db.search_entities` / `db.graph_data` / `graph_stats` / `entity_detail` / `top_entity_ids` / `entity_evidence` / `graph.graph_search` / `graph_insights` / `graph_context.read_graph` / `render_subgraph_brief` / `notes.*` / `db.note_*` / `/api/documents` / `/api/chats` / `/api/graph*` / `/api/notes*` / MCP 读工具。

## 备选方案与否决理由

| 方案 | 否决理由 |
|---|---|
| 检索后过滤（post-filter） | Top-K 在过滤前截取，越权片段挤占名额导致合法结果减少；且无法保证用于生成 prompt 的文本零越权 |
| 在前端或路由层过滤 | 无法覆盖 MCP、后台任务、图谱聚合与实体统计；绕开一处即泄露 |
| 每查询函数各自接收 `kb_id` 与 `clearance` | 参数组合易漏传、易错序；缺少统一缓存签名与「空集返空」保证 |
| 多租户行级安全（RLS）中间件 | SQLite 无原生 RLS；以显式 SQL 片段下推可测试、可审计、零依赖 |

## 后果

- G0 落地 `AccessScope`、`scope_for`、`doc_filter_sql`、`invalidate_acl`，以及 team 模式入口认证与 setup/login。
- G1 将全部读路径签名改为接收 `scope`，并以越权哨兵串测试集证明 0 泄露。
- 既有 `single` 模式 `AccessScope` 取当前全部库、`clearance=3`，行为与 182 条基线测试一致。
