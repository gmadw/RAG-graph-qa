"""模型配置：免费优先的提供商预设 + 用户设置存取。"""
import os
import threading
from . import db

# 各预设默认模型（均为免费档或可免费使用）
PRESETS = {
    "siliconflow_free": {
        "label": "硅基流动（免费额度，推荐）",
        "base_url": "https://api.siliconflow.cn/v1",
        # 默认用非推理模型：回答生成与图谱抽取（JSON）都不需要思考链，
        # 推理模型会先产出一大段 reasoning，首字延迟高且更费 token。
        "llm_model": "THUDM/GLM-4-9B-0414",
        "llm_models": [
            "THUDM/GLM-4-9B-0414",                 # 非推理，最快最省，默认
            "Qwen/Qwen3-30B-A3B-Instruct-2507",  # 非推理模型，复杂问题更强
            "Qwen/Qwen3-8B",                       # 推理模型，中文能力好
        ],
        # 快速填入按钮的显示标注（模型 id → 名称后缀），不影响实际请求的模型 id
        "llm_model_notes": {
            "Qwen/Qwen3-30B-A3B-Instruct-2507": "(I: 0.7/M, O: 2.8/M)",
        },
        "embed_model": "BAAI/bge-m3",
        "embed_models": ["BAAI/bge-m3", "netease-youdao/bce-embedding-base_v1"],
        "rerank_model": "BAAI/bge-reranker-v2-m3",
        "rerank_models": ["BAAI/bge-reranker-v2-m3"],
        "ocr_model": "PaddlePaddle/PaddleOCR-VL-1.5",
        "ocr_models": ["PaddlePaddle/PaddleOCR-VL-1.5", "deepseek-ai/DeepSeek-OCR"],
        "note": "注册 siliconflow.cn 创建 API Key；上列 LLM 与 bge 系列长期免费",
        "key_url": "https://cloud.siliconflow.cn/i/tj7ZFZnQ",
    },
    "ollama_local": {
        "label": "Ollama 本地部署（完全免费离线）",
        "base_url": "http://localhost:11434/v1",
        "llm_model": "qwen3:8b",
        "llm_models": ["qwen3:8b", "qwen3:14b", "qwen2.5:7b", "llama3.1:8b", "glm4:9b"],
        "embed_model": "bge-m3",
        "embed_models": ["bge-m3", "nomic-embed-text", "bge-m3:567m", "quentinz/bge-large-zh-v1.5"],
        "rerank_model": "",
        "rerank_models": [],
        # 本地 OCR：专用文档解析模型优于通用视觉模型（后者会把版面「描述」成一句话）
        "ocr_model": "glm-ocr",
        "ocr_models": [
            "glm-ocr",                        # 智谱 0.9B，2.7GB，官方库，per-page 精度最好，推荐
            "glm-ocr:q8_0",                   # 同上 8bit 量化，1.8GB，省显存
            "richardyoung/unlimited-ocr",     # 百度 3.3B 社区 GGUF，2.8GB，长文档/带坐标
            "qwen2.5vl:7b",                   # 通用视觉，版面复杂时兜底，非专用 OCR
            "minicpm-v",                      # 轻量通用视觉，低配机器兜底
        ],
        "note": (
            "需先安装 Ollama 并拉取模型：ollama pull qwen3:8b && ollama pull bge-m3 && ollama pull glm-ocr"
            "（Qwen3 默认输出思考链，觉得慢可换 qwen2.5:7b）。"
            "OCR 用专用模型更准：glm-ocr 为智谱 0.9B 文档解析模型，"
            "richardyoung/unlimited-ocr 为百度 3.3B 长文档模型（输出带坐标，已自动清理）"
        ),
        "key_url": "https://ollama.com",
    },
    "llama_cpp": {
        "label": "llama.cpp（llama-server 本地）",
        "base_url": "http://localhost:8080/v1",
        "llm_model": "",
        "llm_models": [],
        "embed_model": "",
        "embed_models": [],
        "rerank_model": "",
        "rerank_models": [],
        "ocr_model": "",
        "ocr_models": [],
        "note": (
            "用 llama-server -m 模型.gguf --port 8080 启动；改过 --port 请同步修改 Base URL。"
            "模型名填服务端 GET /v1/models 返回的 id（留空时多数版本使用当前加载的模型）。"
            "默认无需 API Key，启动时加了 --api-key 才需要填；"
            "要用向量检索请以 --embeddings 启动。"
        ),
        "key_url": "",
    },
    "lm_studio": {
        "label": "LM Studio（本地服务器）",
        "base_url": "http://localhost:1234/v1",
        "llm_model": "",
        "llm_models": [],
        "embed_model": "",
        "embed_models": [],
        "rerank_model": "",
        "rerank_models": [],
        "ocr_model": "",
        "ocr_models": [],
        "note": (
            "在 LM Studio「开发者」页启动本地服务器（或 lms server start），默认端口 1234；"
            "改过端口请同步修改 Base URL。模型名填已加载模型的 ID（GET /v1/models 可查）。"
            "默认无需 API Key；Embedding / 重排 / OCR 需要 LM Studio 已加载对应模型。"
        ),
        "key_url": "",
    },
    "custom": {
        "label": "自定义（任意 OpenAI 兼容 API）",
        "base_url": "",
        "llm_model": "",
        "llm_models": [],
        "embed_model": "",
        "embed_models": [],
        "rerank_model": "",
        "rerank_models": [],
        "ocr_model": "",
        "ocr_models": [],
        "note": "vLLM / Xinference / LM Studio / DeepSeek / 通义等，任何 OpenAI 兼容接口",
        "key_url": "",
    },
    "mock": {
        "label": "Mock 模型（无 Key 体验，--mock 自动启用）",
        "base_url": "http://127.0.0.1:9999/v1",
        "llm_model": "mock",
        "llm_models": ["mock"],
        "embed_model": "mock-embed",
        "embed_models": ["mock-embed"],
        "rerank_model": "mock-rerank",
        "rerank_models": ["mock-rerank"],
        # OCR 字段必须存在（哪怕为空）：缺少时前端切换预设会残留上一家的模型名
        "ocr_model": "",
        "ocr_models": [],
        "note": "本地规则式伪模型，仅用于跑通流程；真实效果请配置其他提供商",
        "key_url": "",
    },
}

# 已下线的提供商 → 迁移目标预设。
# 只填一处硅基流动 Key 即可覆盖 LLM/Embedding/Rerank/OCR，无需第二家服务商。
RETIRED_PROVIDERS = {"zhipu_free": "siliconflow_free"}

# 各配置节对应的「模型名」字段（迁移时按此取目标预设的默认模型）
_SECTION_MODEL_FIELD = {
    "llm": "llm_model",
    "embedding": "embed_model",
    "rerank": "rerank_model",
    "ocr": "ocr_model",
}


def _migrate_retired(cfg: dict) -> dict:
    """把已下线提供商的存量配置迁到目标预设。

    老用户库里可能还存着 provider="zhipu_free"，而该预设已从 PRESETS 移除。
    若不迁移，设置页该节的提供商下拉会选不中（显示空白），保存后模型名与
    base_url 会错配，调用直接失败。
    """
    for section, field in _SECTION_MODEL_FIELD.items():
        c = cfg.get(section)
        if not isinstance(c, dict):
            continue
        target = RETIRED_PROVIDERS.get(c.get("provider", ""))
        if not target:
            continue
        preset = PRESETS[target]
        c["provider"] = target
        c["base_url"] = preset["base_url"]
        c["model"] = preset[field]
        c["api_key"] = ""   # 原 Key 属于已下线服务商，不能用于新服务商
    return cfg


_KEY_SECTIONS = ("embedding", "llm", "rerank", "ocr")
_MASK_MARK = "••"


def _get_vault(cfg: dict) -> dict:
    """密钥分仓：{section: {provider: 真实 key}}。只存在本地 settings，不下发前端。"""
    v = cfg.get("provider_keys")
    if not isinstance(v, dict):
        return {}
    return {s: dict(keys) for s, keys in v.items() if isinstance(keys, dict)}


def _infer_missing_provider(cfg: dict) -> dict:
    """provider 丢失时按 Base URL 反推预设。

    provider 是设置页里唯一来自「动态填充下拉框」的字段：下拉选项尚未加载完、
    或历史版本写入了空串时，它会以 "" 落库，设置页随后只能显示「自定义」。
    Base URL 是用户实际填写并保存的值，按它精确匹配预设即可恢复上次的选择。
    只处理空值：用户主动选的自定义（"custom"）不会被改动。
    """
    by_url = {}
    for key, preset in PRESETS.items():
        base = (preset.get("base_url") or "").rstrip("/")
        if base:
            by_url.setdefault(base, key)
    for section in _KEY_SECTIONS:
        c = cfg.get(section)
        if not isinstance(c, dict) or (c.get("provider") or "").strip():
            continue
        base = (c.get("base_url") or "").strip().rstrip("/")
        provider = by_url.get(base)
        if provider:
            c["provider"] = provider
    return cfg


def _restore_provider_keys(cfg: dict, vault: dict) -> dict:
    """当前节的 Key 为空时，按「当前提供商」从分仓取回。

    用户从硅基流动切到本地模型再切回来，DB 里的 api_key 已被清掉，
    但分仓仍按 provider 记着，这里补回去，无需重复输入。
    """
    for section in _KEY_SECTIONS:
        c = cfg.get(section)
        if not isinstance(c, dict) or c.get("api_key"):
            continue
        saved = (vault.get(section) or {}).get(c.get("provider"))
        if saved:
            c["api_key"] = saved
    return cfg


def _reuse_provider_keys(cfg: dict) -> dict:
    """同一提供商只需填一次 Key：某节 Key 为空时，复用其他同提供商节的 Key。

    典型场景：LLM / Embedding / Rerank / OCR 全用硅基流动，用户只填了一处，
    其余留空即可正常工作，不必把同一把 Key 粘四遍。显式填写的 Key 不会被覆盖。
    """
    for section in _KEY_SECTIONS:
        c = cfg.get(section)
        if not isinstance(c, dict) or c.get("api_key"):
            continue
        prov = c.get("provider")
        if not prov:
            continue
        for other in _KEY_SECTIONS:
            o = cfg.get(other) or {}
            if other != section and o.get("provider") == prov and o.get("api_key"):
                c["api_key"] = o["api_key"]
                break
    return cfg


def default_settings() -> dict:
    """默认设置。当环境变量 RAG_MOCK=1（start.sh --mock）时，三项模型默认指向本地
    Mock 服务，免去在「模型设置」页手动填写三遍 Base URL。已保存过设置的用户不受影响。"""
    ds = {
        "llm": {
            "provider": "siliconflow_free",
            "base_url": PRESETS["siliconflow_free"]["base_url"],
            "api_key": "",
            "model": PRESETS["siliconflow_free"]["llm_model"],
            "temperature": 0.3,
            # 0 + max_tokens_auto：按 API 原生上下文窗口推导单次生成长度
            # （1M 窗口的模型不再被写死的 4096 卡住）；手动填正数则按填的值，
            # 填 0 且关掉自动 = 不传该字段，交给服务端决定。
            "max_tokens": 0,
            "max_tokens_auto": True,
            "max_continuations": 4,  # 被 max_tokens 截断时自动续写的轮数，解除总长度上限
            # 模型能力：由「探测模型」从 /models 读取（或按模型名推测），用于
            # 按原生上下文窗口调整生成长度与检索规模。0 = 未知，保持历史行为。
            "context_length": 0,
            "max_output_tokens": 0,
            # 思考深度：""=不干预（默认） / off / minimal / low / medium / high
            "reasoning_level": "",
            # 思考参数口径：auto=按服务商与模型自动识别 / none=不发送
            "reasoning_protocol": "auto",
        },
        "embedding": {
            "provider": "siliconflow_free",
            "base_url": PRESETS["siliconflow_free"]["base_url"],
            "api_key": "",
            "model": PRESETS["siliconflow_free"]["embed_model"],
        },
        "rerank": {
            # 默认开启重排序；已保存过 enabled=false 的配置会在合并时保留用户选择
            "enabled": True,
            "provider": "siliconflow_free",
            "base_url": PRESETS["siliconflow_free"]["base_url"],
            "api_key": "",
            "model": PRESETS["siliconflow_free"]["rerank_model"],
        },
        "ocr": {
            "enabled": False,              # 扫描件 PDF / 图片的文字识别（多模态模型）
            "provider": "siliconflow_free",
            "base_url": PRESETS["siliconflow_free"]["base_url"],
            "api_key": "",
            "model": PRESETS["siliconflow_free"]["ocr_model"],
            "dpi": 150,                    # 页面渲染分辨率，越高越准也越慢
            "max_pages": 50,               # 单份 PDF 最多 OCR 页数，防止超长文档耗时过久
            "min_chars": 50,               # 单页文字少于该值即视为扫描页，需要 OCR
        },
        "graph": {
            "build_on_upload": True,
            "max_chunks_per_run": 500,     # 单次图谱构建最多处理的分块数
            "extract_concurrency": 4,     # chunk 级 LLM 抽取并发上限（本地模型不宜过高）
            "completion": False,           # 图谱补全：LLM 推理隐含关系（离线确认 + 在线补充）
        },
        "ontology": {
            "enabled": False,              # 启用自定义本体（约束抽取的实体/关系类型）
            "entity_types": "",            # 换行或逗号分隔，如：人物\n公司\n技术
            "relation_types": "",          # 换行或逗号分隔，如：任职于\n投资\n竞争
            "filter_search": False,        # 图谱检索时仅匹配上述类型
        },
        "retrieval": {
            "mode": "hybrid",     # vector / graph / hybrid
            "top_k": 6,
            "graph_hops": 2,
            # 按模型原生上下文窗口自动扩容引用条数：1M 窗口的模型能把 Top K 提到
            # 30 条而不浪费窗口，8K 的老模型保持原样（不会因为扩容反而塞爆）
            "use_native_context": True,
        },
        "provider_keys": {},    # 按「配置节 → 提供商」归档的真实 Key；不下发前端
    }
    if os.environ.get("RAG_MOCK") == "1":
        mk = PRESETS["mock"]
        # 跟随 MOCK_PORT：start.bat / start.sh 允许改 Mock 端口，若仍写死 9999
        # 会出现「Mock 起在 9998、主服务却连 9999」的错配。
        port = (os.environ.get("MOCK_PORT") or "").strip()
        base = f"http://127.0.0.1:{port}/v1" if port.isdigit() else mk["base_url"]
        ds["llm"] = {"provider": "mock", "base_url": base, "api_key": "mock",
                     "model": mk["llm_model"], "temperature": 0.3, "max_tokens": 0,
                     "max_tokens_auto": True, "max_continuations": 4,
                     "context_length": 0, "max_output_tokens": 0,
                     "reasoning_level": "", "reasoning_protocol": "auto"}
        ds["embedding"] = {"provider": "mock", "base_url": base, "api_key": "mock",
                           "model": mk["embed_model"]}
        ds["rerank"] = {"provider": "mock", "base_url": base, "api_key": "mock",
                        "model": mk["rerank_model"], "enabled": True}
    return ds

def _apply_env(cfg):
    """环境变量兜底：云端 Key + 各本地服务商的 Base URL。"""
    env_map = {
        "siliconflow_free": os.environ.get("SILICONFLOW_API_KEY", ""),
        "deepseek": os.environ.get("DEEPSEEK_API_KEY", ""),
        "custom": os.environ.get("CUSTOM_API_KEY", ""),
    }
    # 本地服务跑在别的机器或改过端口时，用环境变量覆盖预设 URL
    base_env = {
        "ollama_local": "OLLAMA_BASE_URL",
        "llama_cpp": "LLAMA_CPP_BASE_URL",
        "lm_studio": "LM_STUDIO_BASE_URL",
    }
    for section in _KEY_SECTIONS:
        c = cfg.get(section) or {}
        prov = c.get("provider", "")
        key = env_map.get(prov, "")
        if key and not c.get("api_key"):
            c["api_key"] = key
        raw = (os.environ.get(base_env[prov], "") if prov in base_env else "").strip()
        if raw:
            url = raw.rstrip("/")
            c["base_url"] = url if url.endswith("/v1") else url + "/v1"
    return cfg


def _merge_defaults(saved: dict) -> dict:
    out = {}
    for k, v in default_settings().items():
        if k == "provider_keys":
            out[k] = _get_vault(saved)  # 密钥分仓只认本地存储，不参与通用合并
        elif isinstance(v, dict):
            out[k] = {**v, **(saved.get(k) or {})}
        else:
            out[k] = saved.get(k, v)
    return out


# 一次问答会调用 get_settings() 7~10 次（retrieve / vector_search / 每次 provider
# 调用…）。未缓存时每次都要读 SQLite + 反序列化整份配置 + 重建默认字典 + 跑
# 迁移/Key 分仓/环境变量/同提供商复用，属于可完全消除的重复工作。
_settings_cache = None
_settings_cache_env = None
_settings_cache_lock = threading.RLock()

# 环境变量也能覆盖配置；快照变化时自动重建缓存，避免改了环境变量却仍读旧值。
_ENV_KEYS = (
    "SILICONFLOW_API_KEY", "DEEPSEEK_API_KEY", "CUSTOM_API_KEY",
    "OLLAMA_BASE_URL", "LLAMA_CPP_BASE_URL", "LM_STUDIO_BASE_URL",
)


def _clone_settings(cfg: dict) -> dict:
    """配置只有两层（顶层节 + 各节字段，provider_keys 多一层）。

    手写浅层拷贝比 copy.deepcopy 快一个数量级——实测用 deepcopy 返回副本时，
    缓存反而比「每次读库重建」更慢，是缓存能否真正提速的关键。
    """
    out = {}
    for k, v in cfg.items():
        if k == "provider_keys" and isinstance(v, dict):
            out[k] = {s: dict(keys) for s, keys in v.items()}
        elif isinstance(v, dict):
            out[k] = dict(v)
        else:
            out[k] = v
    return out


def invalidate_settings_cache():
    """配置写入后主动失效；由 db.set_setting 的钩子调用。"""
    global _settings_cache, _settings_cache_env
    with _settings_cache_lock:
        _settings_cache = None
        _settings_cache_env = None


db.register_settings_invalidator(invalidate_settings_cache)


def get_settings() -> dict:
    """返回进程内缓存的配置副本。副本是必要的：_reuse_provider_keys 等会就地改字典。"""
    global _settings_cache, _settings_cache_env
    env = tuple(os.environ.get(k) for k in _ENV_KEYS)
    with _settings_cache_lock:
        if _settings_cache is not None and _settings_cache_env == env:
            return _clone_settings(_settings_cache)
        saved = db.get_setting("settings", {}) or {}
        cfg = _migrate_retired(_merge_defaults(saved))
        cfg = _infer_missing_provider(cfg)
        cfg = _restore_provider_keys(cfg, _get_vault(saved))
        cfg = _reuse_provider_keys(_apply_env(cfg))
        _settings_cache = _clone_settings(cfg)
        _settings_cache_env = env
        return cfg


def save_settings(new_cfg: dict) -> dict:
    current = get_settings()
    # 合并基底用数据库里的原值，而不是默认值：只提交部分配置节时，
    # 未提交的节必须保持原样，否则会被悄悄重置成默认（如 OCR 配置被 LLM 设置冲掉）。
    stored = db.get_setting("settings", {}) or {}
    vault = _get_vault(stored)
    # 空 provider 只是「下拉框还没填充」的表象，不是用户的选择：若当成显式值
    # 合并会永久覆盖已保存的预设（重启后「提供商预设」变回自定义）。直接丢弃，
    # 让已保存的 provider 生效；库里本来就是空值的历史配置由下方反推兜底。
    new_cfg = dict(new_cfg)
    for section in _KEY_SECTIONS:
        sec = new_cfg.get(section)
        if isinstance(sec, dict) and not str(sec.get("provider") or "").strip():
            new_cfg[section] = {k: v for k, v in sec.items() if k != "provider"}
    merged = {}
    for k, v in default_settings().items():
        if k == "provider_keys":
            continue  # 分仓由 vault 单独维护，不接受前端提交覆盖
        if isinstance(v, dict):
            merged[k] = {**v, **(stored.get(k) or {}), **(new_cfg.get(k) or {})}
        else:
            merged[k] = new_cfg.get(k, stored.get(k, v))
    # 已下线提供商（如历史上的智谱）在保存时同样迁移，避免脏配置被写回
    merged = _infer_missing_provider(merged)
    merged = _migrate_retired(merged)

    # Key 解析必须在 _reuse_provider_keys 之前：那时各节可能还带着打码串，
    # 复用会把 "••" 当成真 Key 扩散到同提供商的其它配置节。
    for section in _KEY_SECTIONS:
        old_sec = current.get(section) or {}
        new_sec = merged.get(section) or {}
        old_provider = old_sec.get("provider") or ""
        new_provider = new_sec.get("provider") or ""
        submitted = str(new_sec.get("api_key") or "")

        # 存量配置先归档：升级前已保存的 Key 立即纳入分仓，不必重填一次。
        stored_sec = stored.get(section) or {}
        stored_key = stored_sec.get("api_key") or ""
        stored_provider = stored_sec.get("provider") or old_provider
        if stored_key and _MASK_MARK not in stored_key and stored_provider:
            vault.setdefault(section, {})[stored_provider] = stored_key

        if submitted and _MASK_MARK not in submitted:
            # 用户显式填写的真实 Key：按当前提供商归档
            if new_provider:
                vault.setdefault(section, {})[new_provider] = submitted
            continue

        if _MASK_MARK in submitted:
            # 打码值：同一家沿用旧值；换了提供商则从分仓取回该家的 Key
            new_sec["api_key"] = ((old_sec.get("api_key") or "")
                                  if new_provider == old_provider
                                  else (vault.get(section) or {}).get(new_provider, ""))
            continue

        # 显式留空：同一家清空 = 主动删除；切换提供商时留空 = 不想重输，自动恢复
        if new_provider == old_provider:
            new_sec["api_key"] = ""
            if new_provider:
                (vault.get(section) or {}).pop(new_provider, None)
        else:
            new_sec["api_key"] = (vault.get(section) or {}).get(new_provider, "")

    merged = _reuse_provider_keys(merged)
    merged["provider_keys"] = vault
    db.set_setting("settings", merged)
    return merged


def mask_settings(cfg: dict) -> dict:
    """API key 打码后返回给前端；密钥分仓只下发「哪些提供商已存过 Key」，不下发密钥。"""
    vault = _get_vault(cfg)
    out = {}
    for k, v in cfg.items():
        if k == "provider_keys":
            continue
        if isinstance(v, dict):
            v = dict(v)
            if v.get("api_key"):
                key = v["api_key"]
                v["api_key"] = (key[:3] + _MASK_MARK + key[-4:]) if len(key) > 8 else _MASK_MARK * 2
            out[k] = v
        else:
            out[k] = v
    out["saved_key_providers"] = {
        section: sorted(keys) for section, keys in vault.items() if keys
    }
    return out


def embed_tag(cfg: dict) -> str:
    e = cfg.get("embedding", {})
    return f"{e.get('provider','?')}::{e.get('model','?')}"
