# Security Policy

## 项目定位

这是一个**自托管（self-hosted）个人/小团队**的本地知识库问答系统，默认仅监听
`127.0.0.1`，按"个人内网工具"的威胁模型设计，**不包含内置的用户认证与授权**。

## 支持的版本

| 版本 | 支持状态 |
| ---- | -------- |
| main 分支 | ✅ 接受漏洞报告 |
| 其余分支 | 仅做尽力维护，请先合入 main 再发 PR |

## 已知风险（Important）

请在部署前逐条阅读。下面这些不是 bug，是设计取舍，但**误用即可造成安全事故**：

### 1. 默认监听本机，但 `--host 0.0.0.0` 后完全无认证
`python backend/run.py --host 0.0.0.0` 一旦启用，后端所有 API
（上传、删除、读取所有聊天记录、读取图谱、用你配置的 LLM 提问）将暴露在
该网段上。**任何能访问到端口的人 = 完全控制权**。
- 缓解方案：套反向代理（nginx / Caddy）并在前面加 BasicAuth 或 OIDC；
  或使用 VPN / Tailscale / SSH 隧道限定访问来源。

### 2. CORS 全开
后端使用 `CORSMiddleware(allow_origins=["*"])`，无任何来源校验。
默认 `127.0.0.1` 时无实际风险；公网部署会被任意网站跨域调用，叠加 #1 影响严重。

### 3. 上传文件名
`POST /api/documents/upload` 现在只取客户端文件名的 basename 并做扩展名白名单，
应用层已阻断路径穿越；对外部署仍建议在反向代理层限制请求体大小与异常路径。

### 4. 上传大小无限制
单文件可无限大，会撑爆磁盘。在 nginx 层加 `client_max_body_size`，
或在 FastAPI 层加中间件限制 `Content-Length`。

### 5. Provider base_url 由用户配置，无 SSRF 防护
在「设置」页可以填任意 URL，后端会直接发起请求。
理论上可探测内网（127.0.0.1 / 192.168.x.x / 169.254.169.254）。
若你被诱导填入恶意 URL 即可被 SSRF。**默认仅本人使用，风险可控**；
若对外开放请加白名单或代理。

### 6. API Key 以明文存入本地 SQLite
`backend/data/app.db` → `settings` 表。
本机部署默认安全；但若该目录被泄露或备份到公网，Key 会一并泄露。

### 7. 错误信息可能暴露内部细节
LLM 调用失败时，错误文本会被截断后写入文档 `error` 字段并暴露在
`/api/documents` 接口。下游调用者可借此推断你用的 base_url / 模型名。
属于低危信息泄露。

### 8. SQLite 拼接 SQL 字符串
多处使用 `f"... WHERE id IN ({marks})"` + 参数化占位符，**当前没有 SQL 注入**，
但模式高风险。修改时务必保留参数化写法。

### 9. 联网搜索会主动访问公网，并可能引入不可信网页内容
聊天页开启「联网搜索」后，后端会把问题发送给 Bing，并抓取搜索结果网页。
已做以下限制：仅允许公网 HTTP/HTTPS、拒绝回环/内网/保留地址、逐跳校验重定向、
限制响应体积（2MB）与超时。但**网页正文属于不可信输入**，可能包含诱导模型的
prompt injection 内容。对来源不明的资料请关闭联网搜索，或只在可信网络中使用。

## 出域分级路由与机密库保护

`app/policy.py` 将每个模型端点分类为 `local` / `cloud`：环回地址、空 base_url 与
`security.local_endpoints` 白名单（精确 host、host:port、CIDR）判为本地；**未申报的局域网地址默认从严判为云端**。
知识库默认密级或文档密级 ≥ 2 时，LLM / Embedding / Rerank / OCR 任一启用云端端点、或开启联网搜索，
均在 `documents.process_document`、`rag.retrieve`、`rag.answer_stream_events`、`vectorstore.vector_search`
与 `/api/retrieve-preview` 被代码强制拒绝（SSE 发送 `error` 事件），写 `egress.denied` 审计且 provider 零调用。
`security.egress_enforce=false` 仅供排障，关闭时写 `egress.disabled` 审计。

云端供应商的四件合同事（是否用于训练、留存/ZDR、处理地域、子处理方与审计权）见
`docs/security/vendor-data-policy.md`，为**待官方原文复核线索**；未复核预设可被 L0/L1 使用但设置页黄色提醒，
`/api/providers/acks` 记录复核人/日期。去标识化与向量同级保护要求见 `docs/security/data-classification.md`。

## 审批与分级放权

四级模型（L0 辅助 / L1 建议 / L2 执行 / L3 托管）及准入/退出条件见 `docs/security/authority-levels.md`。
`team` 模式下，删除知识库、批量删除（>10 篇或清空库）、ACL 提权至 admin、文档提升 L2/L3、
导出审计日志均需复认证（口令 + 服务端推导确认串）；双管理员部署要求两个不同 admin 批准，
单管理员以「复认证 + 证据包 + 审计（标注 `degraded:true`）」降级。审批 30 分钟有效，
执行时一次性原子消费 `approval_id` 并校验 `payload_hash` 防止重放与参数调包；过期/拒绝/自审均写审计。
L3 托管动作按 24h 任务失败率与最近评测结果自动降级，状态见 `/api/health.authority`。

## 去标识化、审计留存与合规边界

`redaction.enabled` 默认启用，知识库级 `redaction_policy`（`off|basic|strict`）默认 `off`，因此存量语料不被改写；
新建机密库建议 `strict`。识别中国大陆手机号、18 位身份证（校验位）、16–19 位银行卡（Luhn）、邮箱、IPv4，
按文本内序号稳定替换为 `[手机号_1]` 等占位符，**不保存反查映射表**；在入库/embedding 前、送外部 API 前、
日志与审计落盘前三处强制接入。

**去标识化 ≠ 匿名化**（《个人信息保护法》第 4 条）：处理后数据仍属个人信息，稠密向量可被部分反演，
向量库文件须与源文档同级保护。本方案不做应用层静态加密，部署要求操作系统磁盘加密
（BitLocker / FileVault）并限制 `backend/data/` 的文件权限。审计表 append-only + 哈希链，
留存默认 1095 天（下限 180），默认只归档不删除（`audit.auto_prune=false`）；
用 `backend/scripts/verify_audit.py` 校验链与必记事件覆盖。

> 上述 G5 机制已缓解上文 #1（非回环监听强制 team）、#2（CORS 限制回环来源）与 #4（单文件大小上限）；
> #5 的 SSRF 风险仍需部署侧在网络层限制出站目标。

## 报告漏洞

- 通过 GitHub Issues 公开报告（适合已修复或低危问题）
- 通过 GitHub Security Advisories 私下报告（适合敏感 / 未修复漏洞）

报告内容请包含：
1. 复现步骤（命令 / 请求 / 响应）
2. 影响面（谁能利用、能做什么）
3. 你的环境（commit、Python 版本、OS）

修复与响应时间不构成任何承诺，作者保留自行决定是否处理、修复优先级与处理方式的权利。

## 安全部署建议（最低门槛）

```bash
# 1. 默认仅监听本机
python backend/run.py --host 127.0.0.1 --port 8730

# 2. 若要局域网访问，加 nginx 反向代理 + BasicAuth：
# /etc/nginx/conf.d/rag.conf
#   auth_basic "RAG";
#   auth_basic_user_file /etc/nginx/.htpasswd;

# 3. 备份前排除：
#   - 不要把 backend/data/ 目录上传到任何云端
#   - 若必须备份，加密后再上传

# 5. 定期清理 uploads/ 中不再需要的原始文件
```