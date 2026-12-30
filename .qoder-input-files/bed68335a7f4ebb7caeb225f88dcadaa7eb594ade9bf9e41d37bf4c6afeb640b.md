# 适合接入和处理专有数据的智能体产品与框架盘点（截至 2026-12）

> 执行：并行搜索员A ｜ 日期：2026-12-30 ｜ 口径：以官方文档/官方博客为一手来源，第三方对比文章仅作补充并标注立场
> 信息截至 2026-12-30，价格为公开页面口径，实际以厂商报价为准

---

## 0. 一页结论

1. **"私有化部署"是个梯度，不是开关。** 真正决定数据边界的是四件事各自在哪里跑：**模型推理、向量库/知识库、智能体运行时、日志与遥测**。任何一个环节留在云端，都不能叫"数据不出域"。选型时逐项核对，比看厂商"支持私有化"的宣传语可靠得多。
2. **三条路径各有清晰边界**：
   - **企业级 SaaS/云平台**（Claude Enterprise、Copilot Studio、Gemini Enterprise、扣子企业版、百炼公有云）：靠"不回流训练承诺 + 数据驻留 + 私网端点 + 合规认证"保证**合同与逻辑边界**，数据物理上仍出企业机房。
   - **可自托管开源平台**（Dify、RAGFlow、Coze Studio、FastGPT、MaxKB、Onyx）：可做到**模型 + 向量库 + 运行时全部在内网**，是"数据不出域"的性价比最高解，但要自己承担运维和许可证合规。
   - **开源开发框架**（LangGraph、Microsoft Agent Framework、LlamaIndex、CrewAI 等）：给有研发能力的团队做深度二次开发，数据边界完全自控，代价是所有企业级功能（权限/审计/观测）都得自己拼。
3. **两个 2026 年的关键变化**：① 海外头部模型开始"下探"到本地——AWS 与 Anthropic 于 2026-12-02 宣布 Claude 可通过 AWS AI Factories 在企业自有机房运行；Azure Foundry Agent Service 于 2026-12-04 开放托管智能体跑在客户自己的 AKS 集群。② 国内信创从"加分项"变成"准入线"——2026 年起党政核心系统信创采购比例不低于 85%、国企不低于 65%，2027 年底国央企要完成 100% 信创替代。
4. **选型决策树**见第 4 节；分人群建议：**个人开发者** → Ollama + Open WebUI/AnythingLLM 或 LangGraph/LlamaIndex + Chroma；**小团队** → Dify/RAGFlow/Coze Studio 自托管（一台 GPU 机）；**中大型企业** → 按已有云栈选 Foundry Agent Service / Copilot Studio，按信创要求选千帆/百炼私有化 + 国产模型，按自主要求选 LangGraph/MAF + Milvus + vLLM。

---

## 1. 盘点框架：数据边界三级分类

| 等级 | 名称 | 含义 | 数据物理位置 | 典型代表 |
|---|---|---|---|---|
| **A** | 完全本地 / 离线 | 模型、向量库、运行时、日志全部在内网，可不联外网 | 企业机房 / 终端 | 信创一体机、Dify/RAGFlow 自托管 + 本地模型、讯飞星火私有化、AiPy |
| **B** | 私有云 / 专属网络 | 运行在云厂商或厂商云上，但通过 VPC、私有端点、数据驻留、KMS 等实现逻辑隔离 | 云厂商数据中心（专属区域/专属网络） | Azure Foundry Agent Service（BYO VNet）、扣子企业旗舰版（VPC）、百炼/方舟私有化、钉钉专属版 |
| **C** | SaaS（多租户） | 公共云服务，靠合同承诺（不训练、保留期）+ 合规认证 + 区域驻留 | 厂商公有云 | Claude Team/Enterprise、Copilot Studio、Gemini Enterprise、Agentforce、扣子团队版 |

> 注意：B 级里有些产品（如百炼、方舟）同时提供"公有云"和"私有化"两种形态，部署形态以商务合同为准；本报告在表格里分别标注。

---

## 2. 企业级 / 私有化部署产品

### 2.1 海外产品

#### ① Anthropic Claude Team / Claude Enterprise
- **定位**：面向企业的前沿模型 + Cowork 智能体工作环境（Chat 与 Cowork 于 2026 年底在 Enterprise 版统一）。
- **部署形态**：**SaaS（C 级）**。无本地部署版本；可通过 AWS Bedrock / GCP Vertex / Microsoft Foundry 使用。**2026-12-02 起**，AWS 与 Anthropic 宣布 Claude 首次可通过 **AWS AI Factories** 在客户自有机房运行（Amazon Bedrock 托管），属于"厂商托管私有云"形态。
- **数据边界保障**：
  - Team 与 Enterprise 默认均**不使用客户内容训练模型**，删除会话的处理方式一致（strategized.ai，2026-12 核对）。
  - Enterprise 版额外提供：SCIM、审计日志、自定义数据保留期、Compliance API、**客户自管加密密钥（CMK）**；Team 版面向 2–150 人，含 SSO、域捕获、JIT 开通、连接器、支出上限（bearly.ai，2026-12-04 核对官方页面）。
  - **区域数据驻留**：欧洲、美国、加拿大、亚太（日本、韩国、新加坡、印度、澳大利亚）可选区域端点，保证存储与处理留在指定区域（claude.com/regional-compliance）。
  - **关键提示**：Cowork 的智能体任务"在 Anthropic 管理的云环境中运行"（claude.com 官方文章）——这意味着文件型智能体工作的数据边界在 Anthropic 云侧，不在客户侧。
- **适合**：中大型企业、研究型/知识工作型团队，可接受云上处理但需要强治理与审计；**不适合**"数据必须物理不出域"的场景。

#### ② Microsoft Azure AI Foundry Agent Service
- **定位**：面向工程团队的代码优先、模型无关的托管智能体服务（PaaS）。
- **部署形态**：**私有云（B 级）**。"Standard Setup with private networking"提供隔离网络环境：**无公网出口**、子网集成（智能体计算接入客户 VNet）；建议 Storage、Azure AI Search、Cosmos DB 全部用"自带资源"以实现端到端网络隔离（Microsoft Learn / Foundry 博客 2026-05）。**2026-12-04 起**，托管智能体可运行在客户自己的 AKS 集群（公开预览），解决内部证书、出口控制、长任务中断恢复等问题（Foundry 博客，Ignite 2026）。
- **数据边界保障**：私有端点 + VNet；RAG 检索链路（Azure AI Search）可走私有端点；MCP 工具、Azure AI Search、OpenAPI、Azure Functions、A2A 可走 VNET 路径（部分工具尚不支持隔离环境，需核对）。
- **适合**：已深度使用 Azure 的中大型企业、有工程团队要"构建而非配置"；需要真实工程投入。

#### ③ Microsoft Copilot Studio（含 M365 Copilot 智能体）
- **定位**：Microsoft 365 原生的低代码智能体平台，Grounding 在 Graph/SharePoint/Dataverse。
- **部署形态**：SaaS（C 级；主权云另有形态）。
- **数据边界保障**：Purview DLP for Copilot（提示词含敏感数据即阻断）、Entra Agent ID（**2026-05-01 GA**，给智能体独立身份与条件访问）、Agent 365 治理面、审计/eDiscovery/保留；Claude 模型在 Copilot 内的处理承诺 **2026 年底前纳入 EU Data Boundary**（微软 Copilot 博客，2026-11-05）。
- **适合**：已运行 M365 的企业；深度绑定微软生态，生态外价值下降。

#### ④ Google Gemini Enterprise（原 Agentspace）
- **定位**：Workspace 原生的企业搜索 + 智能体平台。
- **部署形态**：SaaS（C 级）。
- **数据边界保障**：100+ 连接器、MCP 服务器作为数据源（2026-08 GA，默认关闭需组织策略开启）、Agent Registry/Gateway 治理；ISO 27001/27017/27018、SOC 1/2/3、PCI DSS、HIPAA 覆盖、FedRAMP High（sim.ai 对比页，2026）。
- **适合**：Workspace 企业、应用分散需要权限感知搜索的组织。

#### ⑤ AWS Bedrock Agents / AgentCore
- **定位**：AWS 原生、面向工程的智能体托管服务。
- **部署形态**：公有云（B/C 级，可 VPC 内）。
- **数据边界保障**：与客户其他工作负载同 VPC/IAM；模型选择广；SOC 2 Type II、ISO 27001、HIPAA（BAA）、FedRAMP High（GovCloud）（rework.com，2026-08 更新）。
- **适合**：AWS 原生工程团队；无可视化构建器，工程主导。

#### ⑥ 其他
- **IBM watsonx Orchestrate**：SaaS + 分层套餐（约 500 美元/月起），预置 HR/采购/销售智能体目录；2026-02 版本增加多区域主动部署、PII 脱敏、流程检查器（IBM 文档，2026-02）。
- **Salesforce Agentforce / SAP Joule / ServiceNow AI Agents / Workday Illuminate**：各自绑定 CRM/ERP/ITSM/HCM 系统记录，SaaS 形态，适合"系统记录在哪就选谁"的逻辑（rework.com，2026-08）。
- **Glean**：跨应用权限感知搜索，SaaS，约 100 席起订（rework.com，2026-08）。

### 2.2 国内产品

#### ⑦ 扣子 Coze 企业版（字节 / 火山引擎）
- **定位**：原生智能体搭建平台 + 企业 Skill 中心 + 模型/设备统一供给。
- **部署形态**：**B/C 级**。官方提供个人版 / 团队版 / 企业版三档；企业旗舰版提供 **SSO、VPC 私网连接、自定义内容安全策略**，并支持 **火山引擎 KMS 密钥加密会话数据**（扣子官方文档，2026-12）。**官方未提供完全本地部署版本**；第三方对比文章亦指出"扣子主要部署在字节云上，不支持私有化部署"（搜狐/奥哲相关文章，注意为竞品立场）。
- **数据边界保障**：VPC 私网连接（企业旗舰版）、KMS 加密、分级权限、审计日志；支持接入企业自有模型。
- **适合**：可接受火山引擎云端、需要快速搭建与丰富插件生态的中大型团队；**需要完全私有化**的，转向开源版 Coze Studio（见 3.1）。

#### ⑧ 阿里云百炼
- **定位**：通用型大模型 MaaS 底座 + 智能体编排（中国 LLM MaaS 份额 46.6%，IDC 口径）。
- **部署形态**：公有云 + **私有化部署选项**（enet 2026-12-10 盘点；搜狐对比文章）。
- **数据边界保障**：依托阿里云安全合规体系；私有化形态下数据在阿里云体系/客户专有环境内流转。
- **适合**：已在阿里云体系内的企业；互联网/零售/内容行业。

#### ⑨ 百度智能云千帆 ModelBuilder
- **定位**：知识增强型 AI 开发与服务平台，政务/教育/医疗知识密集行业经验丰富。
- **部署形态**：公有云 + **私有化部署（行业第一梯队）+ 一体机**（enet 2026-12-10；admin5 2026-12-03）。
- **适合**：有信创与政务服务需求的企业；希望"整机交付、快速上线"的组织。

#### ⑩ 火山引擎火山方舟 / HiAgent
- **定位**：多模态与智能体场景化平台，企业级一站式智能体工作站。
- **部署形态**：支持私有化部署（enet 2026-12-10；IT之家 2026）。
- **适合**：内容创作、用户运营、智能客服、多模态业务。

#### ⑪ 华为云盘古大模型平台
- **定位**：昇腾全栈国产算力的实体行业 AI 底座。
- **部署形态**：私有化（全栈信创）。
- **适合**：制造、矿山、气象、能源、政务；信创合规要求最高的场景。

#### ⑫ 科大讯飞星火 / 星帆 WinWork
- **定位**：全国产算力大模型 + 企业数字员工平台（已上线 80 余类数字员工）。
- **部署形态**：**SaaS 订阅 / 混合部署 / 私有化部署**三种，支持全栈国产化（百度百科 WinWork 词条引新华网，2026-10-22）。
- **数据边界保障**：端云一体架构——端侧可完成 41.9% 智能体任务，按数据安全要求自主路由；私有化方案适配海光/鲲鹏/飞腾、麒麟/统信、达梦/人大金仓（admin5 2026-12-03；澎湃 2026-12-27）。
- **适合**：能源、金融、政企等强合规行业；案例：国家能源集团招投标助手 18 万单评审准确率 97%。

#### ⑬ 奥哲·云枢
- **定位**：低代码 + 流程引擎底座的企业级智能体平台，智能体原生继承企业权限与审批规则。
- **部署形态**：**私有化部署 + 全栈信创**（搜狐对比文章，注意为厂商相关文章）。
- **适合**：希望智能体"进审批流、调存量数据、受企业规则约束"的大中型企业；累计服务 20 万+ 企业。

#### ⑭ 央企/信创桌面智能体（纯内网路线）
据 lfnews.cn《2026 央企智能体平台竞速》（2026-12）与 CSDN 信创实测盘点（2026-12），能进央企内网候选的主要路线：

| 产品 | 技术路线 | 部署与安全边界 | 信创适配 | 场景 |
|---|---|---|---|---|
| **知道创宇 AiPy（企业版/Pro）** | Python-Use 代码沙箱 | 完全内网单机离线、私有化平台、一体机；沙箱隔离 + 代码级全量审计 | 麒麟/统信 UOS，海光/鲲鹏/飞腾/龙芯；2026-09 上架统信商店 | 文档批处理、Excel/PDF 清洗、报表 |
| **中国电信 TeleAgent** | 央企自研超级智能体 + 四层安全闭环 | 私有化版核心推理本地运行 | 麒麟/统信 + 兆芯/海光/飞腾/鲲鹏/龙芯 | 集团办公、政策调研、经营分析 |
| **中国移动 Mobile Work** | 多智能体 + TaaS 可信体系 | 政企私有化，数字身份全程留痕 | ARM/MIPS/x86，十万级终端验证 | 财务/人力/供应链 18 类业务 |
| **中电金信 Cework** | 智能体工厂 | 纯本地知识库，任务沙箱即销毁，L1–L3 分级审批 | 纯本地/混合 | 金融业务协同 |
| **实在 Agent** | RPA + AI 识屏 | 私有化 + 全流程日志 | 麒麟/统信 + 国产芯片 | 无 API 的老旧 ERP/CRM/OA |

#### ⑮ 办公套件型私有化
- **钉钉专属版 / 专有钉钉**：智能体运行时、向量数据库与模型推理整体部署在企业自有服务器（admin5 2026-12-03）。
- **飞书智能伙伴**：专属云与本地化部署，数据分类分级、DLP、审计，权限细到文档级。
- **企业微信**：私有部署形态，围绕客户连接与私域。
- **WPS365 轻舟**：原生私有化架构，辅助模型用 CPU 运行，**1 台普通服务器即可部署，无需 GPU**，面向文档密集政企。

---

## 3. 开源可自托管方案

### 3.1 产品级平台（可视化、开箱即用）

| 项目 | 许可证 | 部署与最低配置 | 数据边界（本地模型 / 向量库） | 企业版边界 | 适合 |
|---|---|---|---|---|---|
| **Dify**（LangGenius） | Dify Open Source License（Apache 2.0 + 附加条款：**未经书面授权不得做多租户服务**） | Docker Compose / Helm + K8s；社区版免费，Cloud $59/月起 | 支持 Ollama、Xinference、LocalAI 本地模型；企业版官方支持向量库 Qdrant（推荐）/Weaviate/Elasticsearch，社区版另支持 Milvus/pgvecto-rs/腾讯云/AnalyticDB/OpenSearch（Dify 企业文档 3.14.x） | 企业版含 SCIM/SSO、审计、多工作区等（商业授权） | 中小团队到企业；需要"一个平台搭所有 LLM 应用"；160k+ GitHub stars |
| **RAGFlow**（InfiniFlow） | Apache 2.0 | Docker Compose；建议 4 核/16GB/50GB；**1.0.0 GA 2026-11-06** | Ollama / vLLM 本地模型（官方文档）；默认 Elasticsearch，可选 Infinity | 商业版另售 | 文档密集型 RAG：DeepDoc 解析（OCR + 表格结构 + 版面），Agentic RAG 四档思考模式，Knowledge Compilation（Wiki/图谱/树）（GitHub 2026-11/12） |
| **Coze Studio**（字节开源版） | Apache 2.0 | Docker Compose，最低 2 核/4GB | 支持接入自定义模型（含自部署）；**注意：开源版的知识库/上传组件默认依赖火山引擎等第三方服务**，需替换为本地组件才能做到数据不出域（GitHub Wiki） | 功能少于企业版（无 VPC/KMS） | 想要扣子体验但要自托管的团队；需自行替换云依赖组件 |
| **FastGPT**（环际云） | Apache 2.0（官方百科口径；商业版另售） | Docker Compose / K8s；29k+ stars（2026-09） | 本地模型经 AI Proxy 接入；向量库 pgvector（≤500 万）/Milvus（≥1000 万）/Zilliz/OceanBase/OpenGauss；数据库 MongoDB/达梦 | 商业版增加 SSO、多租户、文件级权限、飞书/企微/钉钉渠道、评测、全局审计（fastgpt.cn 2026） | 国内私有化知识库 + 客服；细粒度知识治理 |
| **MaxKB**（飞致云） | 开源 + 商业版 | 离线安装路径清晰 | 支持本地模型与国产数据库 | 专业版 RBAC/SSO/操作日志；企业版多租户/集群；支持档位 5×8 / 7×24（fastgpt.cn 对比，2026-07-20） | 预算一次报清、采购形态简明的政企项目 |
| **Onyx**（原 Danswer） | 开源 + 企业版 | 一行脚本自托管 | 50+ 应用连接器，**权限感知**检索 | 企业版含 SLA 与合规支持；社区版对 HIPAA/FedRAMP 等文档偏少（ibl.ai 评述，2026） | 跨应用企业搜索 + 助手 |
| **Open WebUI** | BSD-3 基础 + **50 用户以上不得移除品牌**条款 | Docker 单容器 | 对接 Ollama 等 OpenAI 兼容后端；内置文档 RAG | 无 | 个人/小团队本地聊天 + 文档问答 |
| **AnythingLLM** | MIT | 桌面版 / Docker | 默认 LanceDB；Ollama/LM Studio/LocalAI | 无 | 个人/小团队文档对话 |
| **n8n** | Sustainable Use License（fair-code：**仅限内部使用**） | Docker / K8s | AI Agent 节点，可接本地模型 | 企业功能需许可证密钥 | 内部流程自动化 + 智能体 |
| **Langflow** | MIT | Docker | 可视化 LLM 流程 | 无 | 需要宽松许可的可视化构建 |
| **Flowise** | Apache 2.0 | — | — | — | **仓库 2026 年已归档**（Workday 收购后），不建议作新项目底座（aventisia，2026-12-10） |

### 3.2 开发框架（代码级，适合二次开发）

| 框架 | 许可 | 特点 | 数据边界 | 适合 |
|---|---|---|---|---|
| **LangGraph**（LangChain） | MIT | 类型化 StateGraph、原生 checkpoint、分支/重试/可恢复，**适合需要审计轨迹的生产智能体**；LangSmith 做观测（注意 LangSmith 为 SaaS，敏感数据需评估） | 完全自托管 | 复杂多步流程、需要状态持久化与审计 |
| **Microsoft Agent Framework（MAF）** | MIT | AutoGen + Semantic Kernel 的统一继任者，2026 年 1.0 GA（不同来源记为 2026-03/04），Python + .NET，图工作流 + 人机协同状态管理；**AutoGen 已进入维护模式**，官方建议新项目用 MAF | 完全自托管；可部署到 Foundry 托管智能体 | 微软技术栈、企业级特性（会话/类型安全/遥测） |
| **LlamaIndex Workflows** | MIT | 事件驱动编排，文档密集、数据密集型管道最强 | 完全自托管 | 文档/数据管道型智能体 |
| **CrewAI** | MIT | 角色化多智能体，上手快；商业 AMP 套件提供托管部署/观测/治理 | 框架自托管 | 可按角色拆分任务的团队 |
| **Google ADK / OpenAI Agents SDK / AWS Strands Agents / Mastra / PydanticAI / Haystack（Apache 2.0）** | 多为 Apache 2.0 / MIT（以仓库 LICENSE 为准） | 代码优先、模型无关 | 完全自托管 | 有明确技术栈偏好的工程团队 |

> 来源：langchain.com 框架指南、spheron.network（2026）、JetBrains 对比页、Microsoft Learn / devblogs（2026）、aventisia（2026-12-10）、promptquorum（2026-12-11）

### 3.3 本地基础设施层（数据边界的底座）

| 层 | 工具 | 许可 / 说明 |
|---|---|---|
| 模型推理 | **Ollama**（开发/小规模）、**vLLM**（生产高吞吐）、Xinference、LocalAI、LM Studio | 本地运行开源模型；RAGFlow/Dify 均有官方接入文档 |
| 向量库 | **Chroma**（Apache 2.0，可嵌入 Python 进程）、**Qdrant / Milvus**（Apache 2.0，服务器型）、Weaviate（BSD-3 + Weaviate License）、pgvector（已有 Postgres 时）、Elasticsearch/OpenSearch（已有集群时）、Infinity（RAGFlow 可选） | promptquorum 2026-12-11；onyx.app 自托管 RAG 指南 |
| 向量化模型 | bge 系列、nomic-embed、qwen3-embedding 等 | 本地嵌入模型 = 文本不离开内网 |

---

## 4. 选型决策树

```
Q1. 数据能否离开企业边界（含云厂商边界）？—— 法务/合规先回答
│
├─ 可以出域（靠合同与合规保障即可）→ 【SaaS 层】
│    ├─ 系统记录在 M365        → Copilot Studio
│    ├─ 系统记录在 Salesforce   → Agentforce
│    ├─ 系统记录在 Workspace    → Gemini Enterprise
│    ├─ 需要前沿模型做研究/知识工作 → Claude Team（≤150 人）/ Enterprise（SCIM、审计、CMK）
│    ├─ 国内合规要求 + 快速搭建  → 扣子企业版（VPC/KMS）/ 百炼公有云
│    └─ 应用分散需权限感知搜索   → Glean / Gemini Enterprise
│
└─ 不能出域
     │
     ├─ Q2. 是否接受"云上专属网络"（VPC / 私有端点 / 数据驻留）？
     │    ├─ 是 → 【私有云层】
     │    │    ├─ 已在 Azure      → Foundry Agent Service（BYO VNet；2026-12 起可跑自有 AKS）
     │    │    ├─ 国内            → 百炼/方舟私有化、扣子企业旗舰版（VPC）、钉钉专属版
     │    │    └─ 需要前沿模型本地跑 → AWS AI Factories（Claude 本地，2026-12 起）
     │    │
     │    └─ 否（物理隔离 / 等保三级 / 信创硬约束）
     │         │
     │         ├─ Q3. 有研发团队吗？
     │         │    ├─ 没有 → 【一体机 / 套件层】
     │         │    │    ├─ 整机交付      → 千帆一体机、百炼一体机
     │         │    │    ├─ 全栈国产算力  → 讯飞星火私有化 / 星帆 WinWork
     │         │    │    ├─ 文档办公、无 GPU → WPS365 轻舟
     │         │    │    └─ 内网桌面执行  → AiPy / TeleAgent / Mobile Work / 实在 Agent
     │         │    │
     │         │    └─ 有 → 【开源自托管平台层】
     │         │         ├─ 通用 LLM 应用 + 多模型 → Dify（注意多租户许可）/ Coze Studio（替换云依赖）
     │         │         ├─ 文档密集、解析要求高 → RAGFlow
     │         │         ├─ 国内知识库/客服 + 国产数据库 → FastGPT / MaxKB
     │         │         ├─ 跨应用企业搜索      → Onyx
     │         │         └─ 底座统一：vLLM/Ollama + Milvus/Qdrant + 本地向量化模型
     │         │
     │         └─ Q4. 要深度二次开发 / 嵌入业务系统？
     │              └─ 是 → 【框架层】LangGraph（状态+审计）/ MAF（微软栈）/ LlamaIndex Workflows（数据管道）/ CrewAI（角色协作）/ ADK·Agents SDK·Strands
```

### 分人群建议

| 人群 | 推荐 | 理由 |
|---|---|---|
| **个人开发者** | ① 零代码：Ollama + Open WebUI 或 AnythingLLM（注意 Open WebUI 50 用户品牌条款）② 写代码：LangGraph / LlamaIndex + Chroma 或 Qdrant + Ollama | 一台笔记本即可跑通，文本全程不离开本机；许可宽松，便于后续商用 |
| **小团队（5–50 人）** | ① 数据不敏感：Claude Team / 扣子团队版（开箱即用）② 数据要留内网：一台 GPU 服务器自托管 Dify 社区版 / RAGFlow / Coze Studio，接 vLLM 本地模型 | 成本一次性投入，运维一人可兼顾；Dify 多租户许可、Coze Studio 云依赖组件需提前核对 |
| **中大型企业** | 三条路并行评估：(a) 已有云栈 → Foundry Agent Service（BYO VNet）或 Copilot Studio + Purview DLP + Entra Agent ID；(b) 信创/央企 → 千帆或百炼私有化 + 国产模型 + 国产向量库 + AiPy/TeleAgent 桌面执行；(c) 自主可控深度开发 → LangGraph/MAF + Milvus + vLLM | 2026 年信创采购比例已成硬约束（党政 85%、国企 65%，2027 年底 100%）；治理层（身份、DLP、审计）比平台功能更决定能否上线 |

---

## 5. 风险提示与常见坑

1. **"支持私有化" ≠ "数据不出域"**：逐项核对模型、向量库、插件/工具、日志遥测四个环节。典型例子：Coze Studio 开源版知识库组件默认依赖火山引擎；Dify 的插件调用外部 API 时文本会发往插件方；LangGraph 搭配 LangSmith 观测时 trace 会进入 SaaS。
2. **许可证陷阱**：Dify 禁止未经授权做多租户服务；n8n 仅限内部使用；Open WebUI 50 用户以上不得移除品牌；Flowise 已归档；FastGPT 商业功能（SSO/多租户/审计）需 License。对外提供服务前先读 LICENSE。
3. **SaaS 的"数据驻留" ≠ "不出域"**：Claude 区域端点、Copilot EU Data Boundary、扣子 VPC 都是"逻辑边界"，数据仍在厂商机房；需要物理隔离的只能选 A 级。
4. **"不回流训练"要写进合同**：Claude 默认不训练、Enterprise 可设保留期与 CMK；国内厂商条款各异，签约前核对训练使用、保留期、子处理方清单。
5. **市场与政策数据**（供汇报引用）：IDC/赛迪口径，2025 年中国智能体开发平台私有化市场 17.5 亿元，2026 年整体预计 135.3 亿元、增速超 70%（admin5 引用，2026-12-03）；Gartner 预计 2027 年底前超 40% 智能体项目将被取消，Deloitte 调查仅 21% 组织有成熟治理模型、73% 把数据隐私列为首要风险（rework.com 引用，2026-08）；MIT NANDA 统计 95% 企业 GenAI 试点无可量化财务回报，厂商协助部署成功率约 67% vs 自建 33%（onyx.app 引用，2026）。
6. **一体机的能力边界**：单机通常按 1–3 路并发设计，不适合高并发在线服务或海量长文档实时检索；需训练/微调大模型时应选集群方案（百度云社区一体机教程，2026）。

---

## 6. 来源清单

| # | 来源 | 日期 | 用于 |
|---|---|---|---|
| 1 | claude.com/solutions/enterprise；claude.com/resources/articles/unified-claude-enterprise | 2026 | Claude Enterprise 定位、Cowork 云环境说明 |
| 2 | bearly.ai/guides/claude-team-vs-enterprise | 2026-12-04 核对 | Team vs Enterprise 功能（SCIM/审计/保留期/CMK） |
| 3 | strategized.ai Claude Team vs Enterprise Privacy | 2026-12 | 默认不训练 |
| 4 | claude.com/regional-compliance | 2026 | 区域数据驻留 |
| 5 | aboutamazon.com AWS AI Factories 新闻；techcrunch.com | 2026-12-02 | Claude 首次本地部署 |
| 6 | learn.microsoft.com Foundry Agent Service 私有网络；devblogs.microsoft.com/foundry（May 2026、Ignite 2026） | 2026-05 / 2026-11 / 2026-12-04 | Foundry 网络隔离、BYO 资源、AKS 托管智能体 |
| 7 | cloudwars.com；awservices.org Copilot 安全部署 | 2026 | Purview DLP、Entra Agent ID GA 2026-05-01 |
| 8 | datastudios.org（引微软 Copilot 博客） | 2026-11-05 | Claude 纳入 EU Data Boundary |
| 9 | resources.rework.com Best Enterprise AI Agent Platforms 2026 | 2026-08 | 15 平台对比、合规矩阵、Gartner/Deloitte/Okta 数据 |
| 10 | sim.ai Gemini Enterprise 对比 | 2026 | Gemini Enterprise 认证、MCP |
| 11 | IBM watsonx Orchestrate release notes | 2026-02 | watsonx 更新 |
| 12 | docs.coze.cn 订阅套餐 / 企业版 / 数据加密管理 | 2026-12 | 扣子三档套餐、VPC/KMS |
| 13 | coze.cn/overview/enterprise | 2026 | 扣子企业版定位 |
| 14 | news.sohu.com 智能体平台对比（奥哲相关） | 2026 | 扣子不支持私有化的第三方说法、百炼私有化 |
| 15 | enet.com.cn 2026 十大企业 AI 平台盘点 | 2026-12-10 | 百炼/方舟/千帆/盘古/云枢 |
| 16 | mip.admin5.com 私有化部署 AI 办公智能体盘点 | 2026-12-03 | 市场规模、钉钉/飞书/企微/WPS365、讯飞 |
| 17 | lfnews.cn 2026 央企智能体平台竞速 | 2026-12 | AiPy/TeleAgent/Mobile Work/Cework/实在 |
| 18 | nbopen.csdn.net 信创环境 AI 助手实测盘点 | 2026-12 | 信创采购比例政策、AiPy 适配 |
| 19 | baike.baidu.com 讯飞星帆 WinWork（引新华网） | 2026-10-22 | WinWork 三种交付形态 |
| 20 | thepaper.cn 2026 硬核成果 | 2026-12-27 | 端云一体 41.9% 端侧覆盖 |
| 21 | github.com/coze-dev/coze-studio 及 Wiki | 2026 | Coze Studio 许可、配置、组件依赖 |
| 22 | enterprise-docs.dify.ai（3.14.x / 3.1.x 向量库文档）；dify.ai/pricing；GitHub LICENSE | 2026 | Dify 许可、向量库、价格 |
| 23 | swfte.com Dify 对比 | 2026 | Dify 本地模型支持 |
| 24 | github.com/infiniflow/ragflow；release_notes；ragflow.io/docs/deploy_local_llm | 2026-11-06 / 2026-12 | RAGFlow 1.0 GA、许可、本地模型 |
| 25 | xerj.org RAGFlow alternatives | 2026-12-11 | RAGFlow stars |
| 26 | fastgpt.cn 百科 / 社区版 vs 商业版 / 运维成本 | 2026 | FastGPT 许可、向量库、版本边界 |
| 27 | fastgpt.cn MaxKB vs FastGPT | 2026-07-20 | MaxKB 版本与支持档位 |
| 28 | github.com/onyx-dot-app/onyx；onyx.app 自托管 RAG 指南；ibl.ai 评述 | 2026 | Onyx 连接器、权限感知、合规短板 |
| 29 | aventisia.com 开源智能体平台许可指南 | 2026-12-10 | Langflow/n8n/Flowise/Activepieces/CrewAI 许可 |
| 30 | promptquorum.com 本地 RAG 工具 | 2026-12-11 | Open WebUI/AnythingLLM/向量库许可与配置 |
| 31 | langchain.com 框架指南；spheron.network；JetBrains 对比；learn.microsoft.com/agent-framework；devblogs；mikezupper.com | 2026 | LangGraph/MAF/CrewAI/LlamaIndex/ADK 对比，MAF 1.0 GA |
| 32 | aenix.io 私有 LLM 部署指南 | 2026-05 | 私有化触发条件 |
| 33 | cloud.baidu.com 智能体一体机教程 | 2026 | 一体机适用/不适用场景 |
| 34 | ithome.com 2026 企业智能体开发商路径观察 | 2026 | 七家厂商交付方式 |

> 注：部分内容可能由AI生成
