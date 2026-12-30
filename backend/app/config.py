
import os
import threading
from . import db


PRESETS = {
    "siliconflow_free": {
        "label": "硅基流动（免费额度，推荐）",
        "base_url": "https://api.siliconflow.cn/v1",


        "llm_model": "THUDM/GLM-4-9B-0414",
        "llm_models": [
            "THUDM/GLM-4-9B-0414",
            "Qwen/Qwen3-30B-A3B-Instruct-2507",
            "Qwen/Qwen3-8B",
        ],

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

        "ocr_model": "glm-ocr",
        "ocr_models": [
            "glm-ocr",
            "glm-ocr:q8_0",
            "richardyoung/unlimited-ocr",
            "qwen2.5vl:7b",
            "minicpm-v",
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

        "ocr_model": "",
        "ocr_models": [],
        "note": "本地规则式伪模型，仅用于跑通流程；真实效果请配置其他提供商",
        "key_url": "",
    },
}



RETIRED_PROVIDERS = {"zhipu_free": "siliconflow_free"}


_SECTION_MODEL_FIELD = {
    "llm": "llm_model",
    "embedding": "embed_model",
    "rerank": "rerank_model",
    "ocr": "ocr_model",
}


def _migrate_retired(cfg: dict) -> dict:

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
        c["api_key"] = ""
    return cfg


_KEY_SECTIONS = ("embedding", "llm", "rerank", "ocr")
_MASK_MARK = "••"


def _get_vault(cfg: dict) -> dict:

    v = cfg.get("provider_keys")
    if not isinstance(v, dict):
        return {}
    return {s: dict(keys) for s, keys in v.items() if isinstance(keys, dict)}


def _infer_missing_provider(cfg: dict) -> dict:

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

    for section in _KEY_SECTIONS:
        c = cfg.get(section)
        if not isinstance(c, dict) or c.get("api_key"):
            continue
        saved = (vault.get(section) or {}).get(c.get("provider"))
        if saved:
            c["api_key"] = saved
    return cfg


def _reuse_provider_keys(cfg: dict) -> dict:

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

    ds = {
        "llm": {
            "provider": "siliconflow_free",
            "base_url": PRESETS["siliconflow_free"]["base_url"],
            "api_key": "",
            "model": PRESETS["siliconflow_free"]["llm_model"],
            "temperature": 0.3,



            "max_tokens": 0,
            "max_tokens_auto": True,
            "max_continuations": 4,


            "context_length": 0,
            "max_output_tokens": 0,

            "reasoning_level": "",

            "reasoning_protocol": "auto",
        },
        "embedding": {
            "provider": "siliconflow_free",
            "base_url": PRESETS["siliconflow_free"]["base_url"],
            "api_key": "",
            "model": PRESETS["siliconflow_free"]["embed_model"],
        },
        "rerank": {

            "enabled": True,
            "provider": "siliconflow_free",
            "base_url": PRESETS["siliconflow_free"]["base_url"],
            "api_key": "",
            "model": PRESETS["siliconflow_free"]["rerank_model"],
            "candidate_k": 20,
        },
        "ocr": {
            "enabled": False,
            "provider": "siliconflow_free",
            "base_url": PRESETS["siliconflow_free"]["base_url"],
            "api_key": "",
            "model": PRESETS["siliconflow_free"]["ocr_model"],
            "dpi": 150,
            "max_pages": 50,
            "min_chars": 50,
        },
        "graph": {
            "build_on_upload": True,
            "max_chunks_per_run": 500,
            "extract_concurrency": 4,
            "completion": False,
        },
        "ontology": {
            "enabled": False,
            "entity_types": "",
            "relation_types": "",
            "filter_search": False,
        },
        "retrieval": {
            "mode": "hybrid",
            "top_k": 6,
            "graph_hops": 2,


            "use_native_context": True,
            "bm25_enabled": True,
            "bm25_k": 20,
            "candidate_k": 15,
            "graph_read_use_bm25": True,
            "rrf_weights": {"vector": 1.0, "bm25": 1.0, "graph": 1.0},
            "abstain_min_score": None,
        },
        "citations": {
            "mode": "warn",
            "judge": "none",
            "min_lexical_support": 0.20,
        },
        "evals": {"gate_required": True, "daily_hour": 3, "daily_generate": False,
                  "monitor_enabled": True},
        "monitor": {"thresholds": {
            "recall_drop_pp": 2.0, "recall_baseline_gap_pp": 3.0,
            "top5_sigma": 2.0, "rerank_jaccard": 0.6,
            "abstain_rise_pp": 10.0, "citation_support_min": 0.95,
            "job_failed_24h": 3,
        }},
        "index": {"active_embed_tag": "", "pending_embed_tag": ""},
        "sync": {"enabled": True, "interval_minutes": 15, "freshness_sla_minutes": 60},
        "scheduler": {"enabled": True, "tick_seconds": 30},
        "redaction": {"enabled": True},
        "security": {"egress_enforce": True, "dual_approval": False},
        "audit": {"auto_prune": False},
        "provider_keys": {},
    }
    if os.environ.get("RAG_MOCK") == "1":
        mk = PRESETS["mock"]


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

    env_map = {
        "siliconflow_free": os.environ.get("SILICONFLOW_API_KEY", ""),
        "deepseek": os.environ.get("DEEPSEEK_API_KEY", ""),
        "custom": os.environ.get("CUSTOM_API_KEY", ""),
    }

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
            out[k] = _get_vault(saved)
        elif isinstance(v, dict):
            out[k] = {**v, **(saved.get(k) or {})}
        else:
            out[k] = saved.get(k, v)
    return out





_settings_cache = None
_settings_cache_env = None
_settings_cache_lock = threading.RLock()
_settings_override = None


def set_settings_override(cfg: dict | None):
    """仅用于评测 candidate 配置，进程级临时生效（跨线程可见），不改动线上 settings 表。"""
    global _settings_override
    with _settings_cache_lock:
        _settings_override = _clone_settings(cfg) if cfg is not None else None


def get_settings_override() -> dict | None:
    with _settings_cache_lock:
        return _clone_settings(_settings_override) if _settings_override is not None else None


_ENV_KEYS = (
    "SILICONFLOW_API_KEY", "DEEPSEEK_API_KEY", "CUSTOM_API_KEY",
    "OLLAMA_BASE_URL", "LLAMA_CPP_BASE_URL", "LM_STUDIO_BASE_URL",
)


def _clone_settings(cfg: dict) -> dict:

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

    global _settings_cache, _settings_cache_env
    with _settings_cache_lock:
        _settings_cache = None
        _settings_cache_env = None


db.register_settings_invalidator(invalidate_settings_cache)


def get_settings() -> dict:

    global _settings_cache, _settings_cache_env
    override = get_settings_override()
    if override is not None:
        return _clone_settings(override)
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


    stored = db.get_setting("settings", {}) or {}
    vault = _get_vault(stored)



    new_cfg = dict(new_cfg)
    for section in _KEY_SECTIONS:
        sec = new_cfg.get(section)
        if isinstance(sec, dict) and not str(sec.get("provider") or "").strip():
            new_cfg[section] = {k: v for k, v in sec.items() if k != "provider"}
    merged = {}
    for k, v in default_settings().items():
        if k == "provider_keys":
            continue
        if isinstance(v, dict):
            merged[k] = {**v, **(stored.get(k) or {}), **(new_cfg.get(k) or {})}
        else:
            merged[k] = new_cfg.get(k, stored.get(k, v))

    merged = _infer_missing_provider(merged)
    merged = _migrate_retired(merged)



    for section in _KEY_SECTIONS:
        old_sec = current.get(section) or {}
        new_sec = merged.get(section) or {}
        old_provider = old_sec.get("provider") or ""
        new_provider = new_sec.get("provider") or ""
        submitted = str(new_sec.get("api_key") or "")


        stored_sec = stored.get(section) or {}
        stored_key = stored_sec.get("api_key") or ""
        stored_provider = stored_sec.get("provider") or old_provider
        if stored_key and _MASK_MARK not in stored_key and stored_provider:
            vault.setdefault(section, {})[stored_provider] = stored_key

        if submitted and _MASK_MARK not in submitted:

            if new_provider:
                vault.setdefault(section, {})[new_provider] = submitted
            continue

        if _MASK_MARK in submitted:

            new_sec["api_key"] = ((old_sec.get("api_key") or "")
                                  if new_provider == old_provider
                                  else (vault.get(section) or {}).get(new_provider, ""))
            continue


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


def active_embed_tag(cfg: dict) -> str:
    """检索用 tag：重嵌入未完成前继续使用旧 active tag，避免索引与模型不一致。"""
    tag = str(db.get_setting("index.active_embed_tag") or "").strip()
    return tag or embed_tag(cfg)
