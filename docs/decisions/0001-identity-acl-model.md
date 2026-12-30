# ADR 0001：身份与 ACL 模型

> 状态：Accepted（G0，2026-12-30）｜决策范围：身份、会话、令牌、授权数据模型

## 背景

主线基线为单用户本机应用，无登录、无用户、无 ACL；仅以 `kb_id` 做逻辑隔离，存在跨库实体泄露、MCP HTTP 无鉴权、CORS 被误当权限等问题。升级目标是在不引入外部数据库、不新增第三方依赖、保持 `single` 默认体验不变的前提下，支撑小团队内网受控检索。

## 决策

1. **账号体系落在本地 SQLite**，不引入 JWT 库、OAuth 组件或外部 IdP：
   - 密码使用 `hashlib.scrypt(n=16384, r=8, p=1, dklen=32)`，格式 `scrypt$16384$8$1$<salt_b64>$<dk_b64>`，校验用 `hmac.compare_digest`；每个密码独立随机盐。
   - 会话令牌为 `secrets.token_urlsafe(32)`，数据库仅保存 `sha256(token)`；Cookie 名 `rgq_session`，`HttpOnly; SameSite=Lax; Path=/`，仅 HTTPS 下加 `Secure`，默认 7 天有效期，登出写 `revoked_at`。
   - API Token 格式 `rgq_<id>_<secret>`，数据库仅保存 `sha256(secret)` 与 `token_prefix`，创建时一次性展示明文；`scopes` 为显式 JSON，包含必填 `kb_ids`、`tools`、`write`。
2. **双模式**：`auth.mode=single`（默认）= 本机管理员，完全兼容既有单机体验与测试；`auth.mode=team` 启用账号/会话/令牌/ACL，无有效凭证的 `/api/*` 返回 401。
3. **初始化**：team 模式且 `users` 表为空时，启动生成一次性 setup token（30 分钟有效，库中仅存哈希），经 `POST /api/auth/setup` 创建首个 `admin`（`clearance=3`）；另提供 `backend/scripts/auth_admin.py` 供无浏览器环境使用。首个管理员建立后 setup 通道立即关闭。
4. **非回环监听保护**：监听地址不是 `127.0.0.1` / `localhost` / `::1` 且 `auth.mode=single` 时默认拒绝启动，必须切换 team 模式或显式设置 `RAG_ALLOW_INSECURE=1`（仅限隔离测试）。
5. **授权数据**：`kb_acl(kb_id, principal_type, principal_id, permission)` 同时支持按用户与按角色授权；权限取并集，权限回收即时生效（不缓存用户权限集）。

## 备选方案与否决理由

| 方案 | 否决理由 |
|---|---|
| JWT / 自签令牌 | 需要密钥管理与吊销列表；本地单进程 SQLite 会话表已满足需求且可即时撤销 |
| 接入 LDAP / OIDC | 引入外部依赖与网络可用性要求，违背零外部数据库与离线可用约束 |
| HTTP Basic / 静态共享口令 | 无法表达角色、密级、委派链与 API Token 作用域，审计身份不可追溯 |
| 多租户集群（每租户独立账号体系） | 单机 SQLite 单文件定位，本期无多租户需求；若未来需要，以每租户独立 DB 文件硬隔离，不在此期实现 |

## 后果

- `single` 模式下所有既有接口无需登录即可使用，原有 182 条测试保持不变。
- team 模式下所有写接口与读接口均需经过 `Principal → AccessScope` 转换，禁止在路由层绕过。
- 审计的 `actor_user_id`、`actor_name`、`agent_id`、`delegation_chain` 由本模型提供，人类会话与 Agent 令牌可区分追溯。
