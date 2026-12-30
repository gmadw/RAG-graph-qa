# 知识库问答系统（RAG + 知识图谱）

一个自托管的智能知识库问答系统：**向量检索（RAG）+ 知识图谱（GraphRAG）双引擎**，
支持多轮对话、流式回答、引用溯源、图谱可视化。

- 后端：FastAPI + SQLite（零外部数据库依赖）+ numpy + NetworkX
- 前端：原生 JS 单页应用 + ECharts（本地内置，离线可用）
- 模型层：统一 OpenAI 兼容协议，**免费模型优先**，支持线上免费 API / 本地 Ollama / 任意自定义端点

## ✨ 功能特性

| 功能 | 说明 |
|---|---|
| 多知识库 | 可创建多个自定义知识库，文档分库归档、分库提问，检索与图谱按库隔离 |
| 文档入库 | PDF / Word(docx) / Markdown / TXT / 图片(PNG/JPG)，自动解析、分块、向量化 |
| 扫描件 OCR | 扫描件 PDF 与图片走多模态模型识别文字，支持 PaddleOCR-VL、DeepSeek-OCR，以及本地 Ollama 的 glm-ocr / unlimited-ocr；文字型 PDF 自动跳过 OCR |
| 三种检索模式 | 向量检索 / 知识图谱检索 / 混合检索（RRF 融合排序） |
| 图谱解读 | 把子图翻译成 AI 能直接读的自然语言：实体档案、多跳关系路径、概念社群；新增「图谱解读」检索模式 |
| Obsidian 双链 | 解析 `[[笔记]]` / `[[笔记#锚点]]` / `![[嵌入]]` / `[文本](笔记.md)` / frontmatter / `#标签`，双链落成图谱边，支持反链接与出链（不依赖 Obsidian 客户端，只要 Markdown 里有链接语法） |
| 笔记网络 | 按入链/出链识别知识枢纽，提示「尚未创建的链接目标」（知识缺口），问答时注入反链接语境 |
| 联网搜索 | 聊天页一键开启，Bing RSS 免费搜索 + 网页正文抓取（HTML/PDF），结果带链接引用，无需 API Key |
| 知识图谱 | LLM 自动抽取实体与关系三元组，ECharts 力导向图可视化 |
| 流式问答 | SSE 流式输出，句末 `[编号]` 引用标注，可展开查看原文 |
| 用量统计 | 回答下方实时显示当前模型的生成速率（tok/s）、首字延迟与 token 用量，随会话持久化 |
| 检索调试 | 单独查看检索命中内容，便于调参与排错 |
| 重排序 | 可选 rerank 模型，提升检索精度 |
| 多会话 | 会话历史持久化，随时回看 |
| Mock 模式 | 无 API Key 也能完整体验全流程 |

## 🚀 快速开始

### 1. 安装依赖（推荐先做一次）

项目根目录提供独立安装脚本，会在**项目根目录**创建虚拟环境 `.venv`，并按依赖清单安装全部包
（依赖清单优先用根目录 `requirements.txt`，没有时用 `backend/requirements.txt`）。
脚本可重复执行：已存在的 `.venv` 会被复用，pip 只补装缺失的包。

**Windows**（CMD / PowerShell，或直接双击）：

```bat
install.bat
```

**macOS / Linux**：

```bash
chmod +x install.sh    # 首次需要：赋予可执行权限
./install.sh
```

安装完成后 `.venv` 就在项目根目录：

- 激活虚拟环境：Windows `".venv\Scripts\activate.bat"`；macOS/Linux `source .venv/bin/activate`
- 不激活也可以，直接用 `.venv` 里的 Python 启动：
  Windows `".venv\Scripts\python.exe" backend\run.py`；
  macOS/Linux `./.venv/bin/python backend/run.py`

> 需要 Python 3.10+。若提示找不到 Python，请安装时勾选「Add python.exe to PATH」后重开终端；
> Linux 上建虚拟环境报错时，先装 `python3-venv`。项目路径含空格也能正常工作（脚本已处理引号）。

`start.bat` / `start.sh` 会优先使用根目录 `.venv` 里的 Python；没有 `.venv` 时才回退到系统 Python
（并在首次运行时自动装依赖）。推荐先运行上面的安装脚本，启动即走隔离环境。

### 2. 启动服务

#### Windows

在 PowerShell 里执行（或直接在文件管理器里双击 `start.bat`）：

```bat
.\start.bat                       :: 默认 8730 端口
.\start.bat --port 8010           :: 指定主服务端口（避免与其它项目冲突）
.\start.bat --mock                :: 无 Key 体验：同时启动主服务 + Mock 模型服务
.\start.bat --mock --port 8010    :: 参数可任意组合
.\start.bat --help                :: 查看用法
```

> 也兼容环境变量：`set PORT=8010 && start.bat`；命令行参数优先级高于环境变量。

脚本会自动定位 Python（优先根目录 `.venv`，没有则用系统 Python）并检查依赖：用 `.venv` 时会逐个核对依赖，
缺包会列出具体包名并提示先运行 `install.bat` / `install.sh`；用系统 Python 时缺依赖会自动 `pip install -r backend/requirements.txt`。
主服务就绪后自动打开浏览器。

> **注意**：PowerShell / CMD 原生没有 `bash`，直接敲 `bash start.sh` 或 `start.sh` 会报
> "无法将 bash 项识别为 cmdlet"。请用 `start.bat`。若你装了 Git Bash，也可以
> `& "C:\Program Files\Git\bin\bash.exe" start.sh`。

#### macOS / Linux

```bash
chmod +x start.sh               # 首次需要
./start.sh                      # 默认 8730 端口
./start.sh --port 8010          # 指定主服务端口
./start.sh --mock               # 无 Key 体验模式
./start.sh --mock --port 8010   # 参数可任意组合
./start.sh --help               # 查看用法
```

> 也兼容环境变量：`PORT=8010 ./start.sh`；命令行参数优先级高于环境变量。

### 打开界面

启动主服务后会**自动打开浏览器**进入主页（服务就绪需要几秒）；也可以手动访问 **http://localhost:8730** （若用 `--port` 指定了端口，换成对应端口）。`--mock-only` 模式只是模型接口、没有网页，不会打开浏览器。

### 无 Key 体验（Mock 模式）

以 `--mock` 参数启动后（Windows: `.\start.bat --mock`，macOS/Linux: `./start.sh --mock`），**主服务会自动将 LLM / Embedding / Rerank 三项默认指向本地 Mock 服务**（`http://127.0.0.1:9999/v1`），打开网页即可直接使用，无需手动填写。

如需手动验证或自定义，也可在「模型设置」页把三项 Base URL 都填 `http://127.0.0.1:9999/v1`、API Key 随意（如 `mock`）。保存后到「文档库」上传 `demo_docs/` 里的示例文档即可体验。

> Mock 模式使用规则式伪抽取与词袋向量，仅用于跑通流程；真实效果请配置下列免费模型。

## 🆓 免费模型配置（推荐顺序）

### 1. 硅基流动 SiliconFlow（推荐，一套配齐）

注册 **https://cloud.siliconflow.cn/i/tj7ZFZnQ** 创建API Key，且以下模型**长期免费**：

| 用途 | 模型 | 费用 |
|---|---|---|
| LLM | `THUDM/GLM-4-9B-0414`（默认）、`Qwen/Qwen3-30B-A3B-Instruct-2507 (I: 0.7/M, O: 2.8/M)`、`Qwen/Qwen3-8B` | 免费 |
| Embedding | `BAAI/bge-m3` | 免费 |
| Rerank | `BAAI/bge-reranker-v2-m3` | 免费 |
| OCR（可选） | `PaddlePaddle/PaddleOCR-VL-1.5`、`deepseek-ai/DeepSeek-OCR`（本地 Ollama 可用 `glm-ocr`） | 免费 |

> **一把硅基流动 Key 就够了**：LLM / Embedding / Rerank / OCR 全部走同一家，
> Key 填一次即可（其余节留空会自动复用同提供商的 Key）。
>
> 三个 LLM 的取舍：`THUDM/GLM-4-9B-0414` 是**非推理模型**，响应最快、最省 token，
> 适合默认使用；`Qwen/Qwen3-30B-A3B-Instruct-2507 (I: 0.7/M, O: 2.8/M)` 与 `Qwen/Qwen3-8B` 是**推理模型**，
> 会先输出一段思考链（实测简单问题也要 200～300 tokens），首字延迟明显更高。
>
> **推理模型不再需要回避**：回答生成被 `max_tokens` 截断时，后端会自动带着已写内容
> 续写下一轮（「自动续写轮数」默认 4），思考链烧光预算也能在下一轮拿到新预算继续产出正文。
> 图谱抽取这类要 JSON 输出的任务仍建议用非推理模型，因为截断的 JSON 续写效果差。

### 接入大上下文 / 推理模型 API（1M 窗口等）

填好 Base URL 与 API Key 后，在「模型设置 → 对话模型」点 **「探测模型」**：后端会调用
`GET {Base URL}/models` 拉回模型列表做成下拉菜单，并把每个模型的**原生上下文窗口**一起读出来
（兼容 OpenRouter `top_provider.context_length`、vLLM `max_model_len`、
LM Studio `max_context_length`、Gemini `input_token_limit`、Ollama 原生 `/api/show`）。
接口不返回时按模型名推测，界面上会标注「推测值，可手改」。

选中模型后，以下几项都跟随原生能力自动调整，不再写死 4096 / 6000 字：

| 设置项 | 行为 |
|---|---|
| 单次回答最大生成 token 数 | 勾选「自动」时：优先用服务商报告的输出上限，否则取上下文窗口的 1/4（夹在 2048~65536），1M 窗口可拿到 65536。手动填 0 仍表示「不传该字段」 |
| 参考资料篇幅预算 | 按窗口的 45% 换算（6000 字起步，最多 40 万字） |
| 引用条数（Top K） | 勾选「按模型原生上下文窗口扩容检索」时，每 32K 窗口 +1 条（1M 窗口约 30 条，上限 40），窗口未知或 ≤32K 时完全按手填值 |
| 上下文用量 | 每条回答底部的用量行会显示 `上下文 12.3K/1M（1%）` |

**思考深度**可手动调节（「不干预 / 关闭 / 极简 / 低 / 中 / 高」），并自动翻译成当前服务商认的参数：

- OpenAI `o1/o3/o4/gpt-5`、Gemini OpenAI 兼容层 → `reasoning_effort`
- OpenRouter → `reasoning: {effort}`（关闭时 `{enabled:false}`）
- Qwen3（含硅基流动、DashScope）→ `enable_thinking` + `thinking_budget`
- Anthropic 兼容层 → `thinking: {type, budget_tokens}`（会自动把 `max_tokens` 抬到预算之上）

「思考参数口径」可手动锁定；默认「自动识别」在认不出服务商时**不发任何参数**，
若服务端仍因未知字段返回 400，后端会自动去掉思考参数重试一次，不会让整轮问答失败。
对话页工具栏的「思考深度」只覆盖本次请求，不改动设置。图谱抽取等 JSON 任务固定关闭思考。

API Key 申请：https://cloud.siliconflow.cn/account/ak
在「模型设置」页选「硅基流动（免费额度，推荐）」预设 → 填入 Key → 保存 → 点「测试」。

### 2. Ollama 本地部署（完全免费 + 数据不出本机）

```bash
# 安装：https://ollama.com/download
ollama pull qwen3:8b            # LLM（约 5.2GB）
ollama pull bge-m3              # Embedding（约 1.2GB）
ollama pull glm-ocr             # OCR（约 2.7GB，扫描件识别，可选）
ollama serve                    # 默认端口 11434
```

「模型设置」页选「Ollama 本地」预设：
- Base URL：`http://localhost:11434/v1`
- LLM 模型：`qwen3:8b`；Embedding 模型：`bge-m3`；OCR 模型：`glm-ocr`（启用 OCR 时）
- API Key 留空即可

> Qwen3 是推理模型，默认会先输出思考链，首字较慢；想更快可改用列表里的 `qwen2.5:7b`。
> 本地 Rerank 可用 `ollama pull qwen2.5-reranker` 或直接关闭重排开关。

### 3. llama.cpp / LM Studio 本地服务器

「模型设置」页直接选对应预设，Base URL 会自动填好：

| 预设 | 默认 Base URL | 启动方式 |
|---|---|---|
| llama.cpp（llama-server） | `http://localhost:8080/v1` | `llama-server -m 模型.gguf --port 8080`（向量检索需加 `--embeddings`） |
| LM Studio | `http://localhost:1234/v1` | 「开发者」页启动服务器，或 `lms server start` |

- 模型名填服务端 `GET /v1/models` 返回的 id；API Key 默认留空（启动时加了 `--api-key` 才需要填）。
- 改过端口就改 Base URL，也可用环境变量 `LLAMA_CPP_BASE_URL` / `LM_STUDIO_BASE_URL` 覆盖（Ollama 对应 `OLLAMA_BASE_URL`）。
- Embedding / 重排 / OCR 需要服务端确实加载了对应模型，否则这几项测试会失败。

### 4. 自定义端点

任何 OpenAI 兼容服务（vLLM / One-API / 其它云厂商）都能接入：
填 Base URL + API Key + 模型名即可。

## 📖 使用流程

1. **模型设置**：选择提供商预设 → 填 Key → 保存 → 分别点「测试」确认三个绿灯
2. **文档库**：拖入或选择文件上传（支持多选）→ 等待状态变为「完成」
   - 默认自动构建知识图谱（可在设置页关闭以加速入库）
   - 可对单个文档重建图谱、重新解析、或删除
   - **扫描件 PDF / 图片**需先在「模型设置 → 文档 OCR」启用 OCR；未启用时会明确提示「没有文字层」。
     已上传但解析失败的文档点「重解析」即可重跑，不必删掉重传
   - **Obsidian 笔记**（`.md`）会自动解析 frontmatter、`[[双链]]`、`#标签`，生成反链接；
     笔记之间的上传顺序不影响链接解析（后传的笔记会自动补上前面的链接）
   - 文档库每行若有 `[[笔记标题]]` 徽标，点「双链」可查看**反向链接 / 出链**明细；
     升级前上传的存量 Markdown 点右上「笔记双链」即可补解析（不会重新向量化）
3. **问答**：输入问题，流式获得带引用的回答；顶部可切换检索模式（推荐「图谱解读」，回答会沿关系路径做多跳推理），也可打开「联网搜索」补充最新网页信息
4. **知识图谱**：查看全库实体关系图，支持拖拽、缩放、点击实体查看关系；「图解读」可查看 AI 实际读到的实体档案/路径/社群，「重建双链」用于批量导入笔记后刷新链接
5. **检索调试**：只看检索命中不看生成，用于验证知识库内容是否被正确召回

## 🔍 扫描件 OCR

扫描件 PDF 是「图片型 PDF」——页面里没有可提取的文字层，`pypdf` 抽出来是空的，
所以和对话模型无关：**不接 OCR，扫描件永远进不了知识库**。

开启方式：**模型设置 → 文档 OCR → 启用 OCR**，选提供商预设（云端 / Ollama / llama.cpp / LM Studio）
后会自动带出 Base URL，填好模型名后点「测试」验证连通性。

**云端：硅基流动**（走 OpenAI 兼容的 `chat/completions` 多模态接口）

| 模型 | 特点 |
|---|---|
| `PaddlePaddle/PaddleOCR-VL-1.5` | 通用文字识别，中英混排、竖排、手写较稳，输出纯文本 |
| `deepseek-ai/DeepSeek-OCR` | 面向文档，按 grounding 转 Markdown，表格与版面结构保留更好。实测在硅基流动上输出不够稳定（偶发乱码/幻觉），**建议优先用 PaddleOCR-VL** |

**本地：Ollama**（预设选「Ollama 本地部署」，Base URL 自动填 `http://localhost:11434/v1`，Key 留空）

| 模型 | 体积 | 特点 |
|---|---|---|
| `glm-ocr` | 2.7 GB（0.9B） | 智谱官方文档解析模型，OmniDocBench V1.5 得分 94.62 排名第一，**首选**。另有 `glm-ocr:q8_0`（1.8 GB）省显存 |
| `richardyoung/unlimited-ocr` | 2.8 GB（3.3B） | 百度 Unlimited-OCR 的社区 GGUF，超长文档可整篇连续解析；输出带版面坐标，本项目会自动剥掉坐标只留文字 |
| `qwen2.5vl:7b` / `minicpm-v` | 6 GB / 5 GB | 通用视觉模型，版面复杂或特殊语种时兜底，不是专用 OCR 模型 |

```bash
ollama pull glm-ocr
# 或
ollama pull richardyoung/unlimited-ocr
```

> **提示词是硬约束**：GLM-OCR 只认 `Text Recognition:` 这类任务前缀，Unlimited-OCR 只认
> `Free OCR.`——提示词写错会直接返回空文本，不是模型坏了。本项目按模型名自动选用对应提示词
> （`providers._ocr_prompt`），无需手动修改。
>
> Ollama 的 OpenAI 兼容层对视觉输入支持不完整，`glm-ocr` 可能返回 502 或空 body。此时程序会
> 自动改用 Ollama 原生 `/api/generate` 重试一次（`providers._ocr_ollama_native`），无需干预。

解析策略（`backend/app/documents.py`）：

- **文字型 PDF**：只走文字层，零 OCR 开销，不会被送去识别。
- **扫描件 PDF**：整份判定无文字层 → 逐页渲染成图片 → 并发 OCR（3 路）。
- **混合型 PDF**：只对文字层过少的页做 OCR，其余页保留原文字。
- **图片文件**（PNG/JPG/WEBP/BMP/TIFF）：整张 OCR。
- 单页失败只跳过该页，不中断整份文档；全部失败才报错。
- 进度实时显示在文档状态列（`OCR 识别 3/10 页`）。

可调参数：

| 参数 | 默认 | 说明 |
|---|---|---|
| `dpi` | 150 | 页面渲染分辨率。字小/模糊可提到 200，越高越慢、请求越大 |
| `max_pages` | 50 | 单份 PDF 最多 OCR 页数，防止超长文档耗时过久、消耗过多额度 |
| `min_chars` | 50 | 单页去空白后少于该字符数即视为需要 OCR |

> 扫描件识别质量取决于原件清晰度与模型能力，OCR 会引入错字，重要信息建议人工核对。

## 🌐 联网搜索（免费，无需 Key）

聊天工具栏打开「联网搜索」后，每次提问会先联网检索，再把网页正文作为额外参考资料加入上下文：

- **检索词改写**：先结合知识库检索到的资料，把「这篇文章」「它」等指代补全为具体主题，再生成搜索关键词；不再把整句口语直接丢给搜索引擎
- **Web Search**：中文问题优先 360 搜索；Bing RSS（`format=rss`）/ DuckDuckGo HTML 兜底
- **退化结果过滤**：自动识别 Bing「只匹配首个词」的异常结果（例如搜「这篇文章是仿写哪篇文章」只返回「这」的词典页）并换下一个引擎，避免垃圾网页进入上下文
- **Web Fetch**：并发抓取前 3 个网页正文，支持 HTML / 纯文本 / PDF；抓取失败时退回搜索摘要
- **引用**：网页结果编号接在知识库引用之后，来源可点击跳转，回答中的 `[n]` 与之一一对应；引用面板会显示实际使用的联网检索词
- **安全**：只允许公网 HTTP/HTTPS，拒绝回环 / 内网 / 保留地址，逐跳校验重定向，并限制响应体积与超时

> 联网搜索会额外增加首字等待（搜索 + 抓取通常几秒）；网络不可用时自动降级为仅知识库回答，
> 并在引用面板提示失败原因。与「纯模型问答（不走检索）」同时开启时，只使用网页结果，不查本地知识库。
>
> 隐私提示：搜索词会发送给所用搜索引擎（360 / Bing）。对隐私敏感的内容请关闭该开关。

## 🔌 MCP 服务

项目可作为 MCP Server 被 Agent / IDE 调用，工具直接复用现有解析、检索、问答与图谱逻辑，与 Web UI 共享同一份知识库和模型设置。

**启动方式**

```bash
# Windows：默认 stdio，供本地 MCP 客户端挂载
start_mcp.bat

# Streamable HTTP（默认仅本机 8731 端口）
start_mcp.bat --transport streamable-http --port 8731

# macOS / Linux
./start_mcp.sh --transport streamable-http
```

也可以直接运行：`python backend/mcp_server.py`。启动脚本会检查 `FastMCP` v1 API；缺失或误装 MCP 2.x 时，会自动安装兼容的 `mcp>=1.30,<2.0`。

**客户端配置示例**（写入客户端的 MCP 配置，如 WorkBuddy 的 `~/.workbuddy/mcp.json`）：

```json
{
  "mcpServers": {
    "rag-graph-qa": {
      "command": "D:/AI/RAG-graph-qa/.venv/Scripts/python.exe",
      "args": ["D:/AI/RAG-graph-qa/backend/mcp_server.py"]
    }
  }
}
```

HTTP 模式接入地址为 `http://127.0.0.1:8731/mcp`。

**文档解析主链路**

1. `list_directories` / `list_supported_files`：定位本机待解析文档。
2. `ingest_document` / `ingest_documents`：解析 PDF、DOCX、Markdown、TXT 或图片，完成分块、向量化与图谱构建。
3. `ingest_text`：把 Agent 提供的文本保存为 Markdown 并走相同解析管线。
4. `get_document_status`：查询解析、向量化和图谱构建状态。
5. `search_knowledge` / `ask_knowledge`：获得带引用的检索证据或 RAG 回答。
6. `graph_search` / `read_graph` / `entity_detail`：获得知识图谱、实体关系与原文证据。

**完整工具集（38 个）**

| 类别 | 工具 |
| --- | --- |
| 知识库 | `list_knowledge_bases`、`create_knowledge_base`、`update_knowledge_base`、`delete_knowledge_base`、`scan_knowledge_base_source` |
| 本机文件 | `list_directories`、`list_supported_files` |
| 文档 | `list_documents`、`get_document_status`、`get_document_chunks`、`ingest_document`、`ingest_documents`、`ingest_text`、`reprocess_document`、`rebuild_document_graph`、`delete_document` |
| RAG | `search_knowledge`、`ask_knowledge` |
| 图谱与实体 | `graph_stats`、`graph_data`、`graph_search`、`read_graph`、`graph_insights`、`search_entities`、`entity_detail` |
| 笔记双链 | `list_notes`、`note_links`、`note_context`、`relink_notes` |
| 会话与反馈 | `list_chats`、`get_chat_messages`、`delete_chat`、`submit_feedback` |
| 模型配置 | `get_runtime_settings`、`update_runtime_settings`、`list_model_presets`、`test_model_section`、`list_models` |

> 删除类工具必须显式传入 `confirm=true`。模型端点与 API Key 不开放写入；`update_runtime_settings` 只允许修改检索、图谱和本体配置。所有长文本输出均做长度裁剪，避免撑爆 Agent 上下文。

## 🏗️ 架构说明

```
用户提问
   │
   ├─ 向量检索 ──┐
   │  (query嵌入 → cosine topK)          混合模式：RRF 融合
   ├─ 图谱检索 ──┤ → (可选 rerank) → 构建带编号上下文 → LLM 流式生成
   │  (LLM实体链接 → 子图扩展 → 关联chunk)
   │
   └─ 引用映射：回答中的 [n] ↔ 原文分块
```

- **分块策略**：按中文句子边界切分，目标 500 字、重叠 80 字（Markdown 笔记会先剥掉 frontmatter）
- **图谱构建**：逐 chunk 调 LLM 抽取 `(头实体, 关系, 尾实体)` 三元组，实体合并去重
- **图检索**：LLM 从问题提取关键词 → 双向子串匹配实体 → N 跳子图扩展 → 关联原文分块
- **图谱解读**：子图 → 实体档案 / 有向多跳路径 / 贪心模块度社群 → 自然语言，按「原文直述 / 多跳推出」区分
- **笔记双链**：`[[目标]]` → `note_links` → 每次入库后跨笔记解析 → 图谱 `kind='wikilink'` 边 → 反链接上下文
- **向量存储**：SQLite 存向量 + 内存矩阵计算，万级分块内性能良好，无需外部向量库

## 📁 目录结构

```
rag-graph-qa/
├── install.bat             # 依赖安装（Windows，创建根目录 .venv）
├── install.sh              # 依赖安装（macOS / Linux，创建根目录 .venv）
├── start.sh                # 一键启动（macOS / Linux）
├── start.bat               # 一键启动（Windows）
├── start_mcp.sh            # MCP 服务启动（macOS / Linux）
├── start_mcp.bat           # MCP 服务启动（Windows）
├── mock_server.py          # Mock OpenAI 兼容服务（无 Key 体验）
├── backend/
│   ├── run.py              # Web 服务启动入口
│   ├── mcp_server.py       # MCP 服务启动入口
│   ├── requirements.txt
│   ├── app/
│   │   ├── main.py         # FastAPI 路由
│   │   ├── db.py           # SQLite 存储层
│   │   ├── config.py       # 设置与提供商预设
│   │   ├── providers.py    # LLM/Embedding/Rerank 客户端
│   │   ├── documents.py    # 解析与分块管线
│   │   ├── vectorstore.py  # 向量检索
│   │   ├── websearch.py    # 免费联网搜索与网页正文抓取
│   │   ├── graph.py        # 知识图谱构建与检索
│   │   ├── graph_context.py# 图谱可读化（实体档案/多跳路径/社群 → 自然语言）
│   │   ├── notes.py        # Obsidian 双链、标签、反链接索引
│   │   └── rag.py          # RAG 编排与流式生成
│   ├── tests/              # pytest 单元 + API 测试
│   └── data/               # 运行时生成：DB + 上传文件
├── frontend/
│   ├── index.html
│   └── static/             # app.js / style.css / echarts.min.js
├── docs/
│   └── cognee-gap-analysis.md  # 与 Cognee 的能力差距 & 演进方案
├── demo_docs/              # 示例文档
├── .venv/                  # 虚拟环境（install 脚本创建，已在 .gitignore 中忽略）
└── LICENSE                 # GNU AGPL-3.0 完整协议文本
```

## ✅ 运行测试

```bash
pip install pytest pytest-asyncio
cd backend && python3 -m pytest tests -q
```

测试使用临时数据目录（`RAG_DATA_DIR`），不会污染 `backend/data/`；模型端点被置空，
所有用例不依赖外部模型服务。

> 用根目录 `.venv` 时可改为 `.venv\Scripts\python -m pytest backend/tests -q`
> （Windows）或 `./.venv/bin/python -m pytest backend/tests -q`（macOS / Linux）。

## 🔐 权限与团队模式

默认 `auth.mode=single`（本机单用户，行为与升级前一致）。团队使用时切换为 `team`：
`PUT /api/settings {"auth":{"mode":"team"}}`（仅本机可切回 single），首次启动打印 30 分钟一次性初始化令牌，
用 `POST /api/auth/setup` 创建首个管理员；之后通过 `/api/auth/login` 获取会话 Cookie，或由管理员用
`backend/scripts/auth_admin.py` / `/api/tokens` 签发带 `scopes.kb_ids` 的 API Token（MCP HTTP 传输强制 Bearer）。

- **角色**：`admin`（系统管理）、`editor`（库 write）、`viewer`（只读）；知识库级 `kb_acl` 支持 `read/write/admin`。
- **读路径 fail-closed**：所有向量、BM25、图谱、实体、笔记、文档与会话读取在 SQL 层前置按
  `(kb_id IN … AND sensitivity <= clearance)` 过滤，空权限生成 `1=0`，绝不回退全量。
- **高危动作审批**：team 模式下删除知识库、批量删除（>10 篇或清空库）、ACL 提权至 admin、
  提升文档至 L2/L3、导出审计需复认证（口令 + 服务端推导确认串）；双管理员时要求两个不同 admin
  批准，单管理员以「复认证 + 证据包 + 审计」降级替代。执行时一次性消费 `approval_id` 并校验参数摘要。
- **密级与出域控制**：知识库默认密级在「新建知识库」下拉或「文档库 → 设置密级 / 管理与审计 → 知识库密级与 ACL」设置
  （API：`POST/PUT /api/kbs` 的 `default_sensitivity`，1=L1 普通、2=L2 机密、3=L3 绝密；单篇可用
  `PATCH /api/documents/{id}` 调整）。密级 ≥ 2 时，LLM / Embedding / Rerank / OCR 必须为本地端点且禁止联网搜索，
  否则由代码拒绝并写 `egress.denied` 审计；局域网地址须加入 `security.local_endpoints` 白名单。
  新建机密库自动启用 `strict` 去标识化；库升密会同步提升存量低密级文档，降密不会自动降低单篇已标注密级。
  `/api/health.egress.confidential_kbs` 仅给出机密库数量（不含库名），前端据是否存在机密库显示对应提示。
  「管理与审计」页标题右侧的 **?** 按钮可打开 `frontend/static/admin-guide.html` 设置教程，逐项说明密级、ACL、角色、评测指标与英文选项含义。

## 📊 评测与闸门

检索与回答质量由 golden 评测集和闸门守护，配置/模型高危变更需先过闸门才生效：

```bash
python backend/scripts/export_golden_candidates.py --kb 1 --sample 50 --out candidates.csv
python backend/evals/run_eval.py --dataset backend/evals/golden/baseline.jsonl --kb 1 --mode hybrid
python backend/evals/gate.py --run-id <RUN_ID> --baseline backend/evals/baseline.json
```

- 指标：recall@6、doc_recall@6、mrr@10、ndcg@10、citation_support_rate、coverage、
  abstention/false_answer、p50/p95 延迟，并检测相对上一已知良好 run 的回归。
- `evals/baseline.json` 需由熟悉语料的人导出候选、人工标注 ≥200 条并实测确认后将 `confirmed` 置为 `true`；
  未确认前闸门一律拒绝放行，不会用占位集冒充基线。
- Prompt 晋级需 `eval_runs.gate_passed=1` 且 `prompt_hash` 与 active 一致：
  `python backend/evals/promote_prompt.py --name system --version <V> --run-id <ID>`。

## 🩺 系统状态与运维脚本

`GET /api/health`（免登录，仅聚合状态、不含知识库名）返回 `db` / `scheduler` / `sync` / `index` /
`evals` / `audit` / `egress` / `citations` / `monitor` / `authority`；`?probe=1` 可选探测本地模型可达性。

```bash
python backend/scripts/backup_db.py                 # SQLite 在线备份（保留最近 10 份）
python backend/scripts/rebuild_bm25.py              # BM25 FTS5 回填/重建（幂等）
python backend/scripts/backfill_offsets.py          # 分块原文偏移/页码回填（幂等）
python backend/scripts/verify_audit.py              # 审计哈希链 + 必记事件覆盖 + 脱敏核查
python backend/scripts/check_acl.py --suite backend/evals/acl_cases.json  # 越权验收 leak=0
python backend/scripts/check_milestones.py          # G0–G5 排期里程碑与 DoD 可执行核查
python backend/scripts/run_acceptance.py            # §5.3 全链路验收（含 --mock 与备份恢复演练）
python backend/scripts/rollback.py db --list        # 列出可用历史备份与完整性
python backend/scripts/rollback.py db --restore <备份文件>   # 停服后恢复数据库（自动留安全备份）
python backend/scripts/rollback.py prompt system   # Prompt 回退到上一 active
python backend/scripts/rollback.py embedding       # 放弃待切换 embedding 指针，保留旧索引
```

**回滚口径**：迁移只增表/列、可被旧代码忽略；整体回退 = 停服 → `git checkout <稳定提交>` →
`rollback.py db --restore <备份>`。局部回退见上方 `prompt` / `config` / `embedding` 命令及
`POST /api/prompts/{name}/rollback`、`POST /api/config/snapshots/{id}/rollback`、
`POST /api/index/embedding/rollback`（均需 admin，写审计）。全部功能开关与风险边界见
`docs/upgrade-plan-2026-12.md` §6 与 `SECURITY.md`。

任务持久化在 `ingestion_jobs`，重启后自动恢复未完成任务；文件夹来源知识库由 `scheduler.py` 每 30s
检查到期同步并把状态写入 `sync_state`，超过 `sync.freshness_sla_minutes` 时 `/api/health.sync_breaches`
与前端徽标告警；去标识化由 `redaction.enabled`（默认 true）与各库 `redaction_policy`（默认 off）联合控制，
见 `docs/security/data-classification.md` 中的法律与部署边界。

## ❓ 常见问题

**Q: 上传后一直显示「处理中」？**
首见于模型服务不通。到「模型设置」点「测试」；另看后端日志中的错误详情。

**Q: 图谱检索为空？**
图谱依赖实体名匹配，问题中需包含文档里出现过的实体名；或切换到混合模式（向量兜底）。
若想「让 AI 按图推理」，切到「图谱解读」模式。

**Q: 笔记反链接一直是空的？**
按这个顺序排查：
1. 文档库里文件名前有没有 `[[标题]]` 徽标？没有说明是升级前上传的存量文档，
   点文档库右上「笔记双链」补解析（会从 `backend/data/uploads/` 读原文件，不重新向量化）。
2. 有徽标但反链接为空：目标笔记还没上传（出链会标「尚未创建」），
   或链接不是 `[[笔记名]]` / `[文本](笔记.md)` 这两种写法。
3. 刚升级完还没重启服务：`note_links` 表与新增列在后端启动时创建。
4. 只有 `.md` / `.markdown` 会解析；PDF/Word 里的 `[[...]]` 是正文符号，不建边。

**Q: 图谱解读模式比混合模式慢？**
它会多做一次「问题 → 实体」的 LLM 链接调用。日常问答可用混合模式；
需要多跳推理、梳理知识脉络时再切「图谱解读」。

**Q: 换了 Embedding 模型后检索不到旧文档？**
向量与模型绑定（embed_tag 标记）。重新上传文档，或删除后重新入库。

**Q: 如何重置全部数据？**
停止服务后删除 `backend/data/` 目录即可。

**Q: 终端显示 `http://0.0.0.0:8730` 打不开？**
`0.0.0.0` 是服务器绑定地址，浏览器请访问 **http://localhost:8730** 。默认仅监听本机（127.0.0.1）；如需局域网/远程访问，启动时加参数：`python backend/run.py --host 0.0.0.0`。

**Q: 公网/多人使用时响应慢？**
内置服务没开 gzip（开了会把 SSE 流式回答缓冲成一次性输出）。生产建议前置 Nginx 开压缩，
注意对 `/api/chat`（text/event-stream）保持 `proxy_buffering off; gzip off;`，其余路径正常 gzip 即可。

**Q: 部署到局域网/公网有哪些安全限制？**
本工具按「单机个人使用」设计，接口无登录鉴权，安全默认值如下：
- **CORS 默认只放行本机来源**（`localhost` / `127.0.0.1` / `[::1]` 任意端口）：防止任意网页
  从访问者浏览器静默调用删除文档、改设置等破坏性接口。跨机调试时用环境变量
  `RAG_CORS_ORIGINS=http://a.example,https://b.example` 显式放行
- **上传限制**：单文件默认 ≤100MB（`RAG_MAX_UPLOAD_MB` 可调）、单次 ≤20 个；
  超限返回 413 并自动回滚，不留半截文件
- **问答长度**：单条问题 ≤8000 字（超限 422）
- **联网抓取 SSRF 防护**：仅 http/https 标准端口，拒绝回环/内网/链路本地/保留地址
  （含 DNS 解析结果），重定向逐跳复检
- 设置页返回的 API Key 永远是打码值，回传打码值不会覆盖真实 Key

**Q: Windows 上执行 `bash start.sh` 报「无法将 bash 项识别为 cmdlet」？**
PowerShell / CMD 不带 bash。请改用 `.\start.bat`（等价功能），或安装 Git for Windows 后用
`& "C:\Program Files\Git\bin\bash.exe" start.sh`。

**Q: `start.bat` 提示 Python not found？**
Python 未加入 PATH。重新安装 Python 并勾选 "Add Python to PATH"，或改用 `py` 启动器，脚本会自动尝试。
若项目根目录已有 `.venv`（`install.bat` 创建），脚本会直接使用它，无需系统 Python 在 PATH 中。

**Q: 启动报 `[Errno 10048] error while attempting to bind on address` / 端口已被占用？**
不是代码问题，是 8730 端口上已有一个实例在跑（多半是上一次没关掉的窗口）。先用浏览器打开
http://127.0.0.1:8730 ，能打开就说明旧实例还在正常服务，直接用即可。要跑新实例，先结束旧进程：

```bat
netstat -ano | findstr :8730
taskkill /PID <上面查到的PID> /F
```

或者换个端口启动：`.\start.bat --port 8010`（macOS / Linux：`./start.sh --port 8010`）。
也可继续用环境变量：`set PORT=8010 && start.bat` / `PORT=8010 ./start.sh`。
`start.bat` / `start.sh` 现在会先检测端口，被占用时直接给出提示，不再抛异常堆栈。

## 📄 开源协议

本项目采用 **GNU Affero General Public License v3.0（AGPL-3.0）** 发布，
完整协议文本见根目录 [LICENSE](LICENSE)。

采用 AGPL-3.0 的原因：本项目使用 **PyMuPDF** 渲染 PDF 页面与提取文本（扫描件 OCR 管线依赖它），
PyMuPDF 以 AGPL-3.0 授权，因此整个项目按 AGPL-3.0 分发。AGPL-3.0 的关键义务：

- 分发本软件（含修改版）时，必须提供完整的对应源代码，并保留相同的 AGPL-3.0 授权；
- **通过网络向用户提供服务**也视为分发：需要让使用者能够获取源代码（协议第 13 条）；
- 本软件按「不提供担保」发布，详见协议第 15、16 条。

如需闭源商用或其它授权方式，请自行向 Artifex 取得 PyMuPDF 商业授权，或替换掉该依赖。

