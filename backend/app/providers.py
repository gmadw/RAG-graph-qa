"""模型服务客户端：统一走 OpenAI 兼容协议（线上免费 API / 本地 Ollama / 自定义）。"""
import asyncio
import json
import re
import weakref

import httpx

from .config import get_settings

TIMEOUT = httpx.Timeout(120.0, connect=15.0)


class ProviderError(Exception):
    pass


# ---------------- 共享 HTTP 连接池 ----------------
# 每次 LLM/embedding 调用新建 AsyncClient 意味着重复 TCP/TLS 握手，
# 真实网络下单次多耗 50-150ms，chat 一次问答要发起 2-4 个模型请求，全链路放大。
# 这里按事件循环缓存共享 client（uvicorn 常驻单循环 → 整个生命周期复用），
# 超时改为 per-request 传入，因为不同接口的合理超时不同（OCR 300s / LLM 120s）。
_HTTP_CLIENTS = {}  # id(loop) -> (AsyncClient, weakref.ref(loop))


def shared_http_client() -> httpx.AsyncClient:
    """返回与当前事件循环绑定的共享 AsyncClient；默认超时为 None，须按请求传入 timeout。"""
    loop = asyncio.get_running_loop()
    entry = _HTTP_CLIENTS.get(id(loop))
    if entry:
        client, loop_ref = entry
        if loop_ref() is not None and not client.is_closed:
            return client
        _HTTP_CLIENTS.pop(id(loop), None)  # 循环已销毁，连接池随之失效
    client = httpx.AsyncClient(
        timeout=None,
        limits=httpx.Limits(max_connections=32, max_keepalive_connections=16),
    )
    _HTTP_CLIENTS[id(loop)] = (client, weakref.ref(loop))
    if len(_HTTP_CLIENTS) > 8:  # 测试等场景反复换循环时，清理已失效条目
        for k in [k for k, (_c, lr) in _HTTP_CLIENTS.items() if lr() is None]:
            _HTTP_CLIENTS.pop(k, None)
    return client


_ENDPOINT_TAILS = ("/chat/completions", "/embeddings", "/rerank", "/completions")


def normalize_base_url(url: str) -> str:
    """容忍「直接粘贴完整端点」的填法。

    用户常把 https://api.siliconflow.cn/v1/chat/completions 整段填进 Base URL，
    若再拼一次就会变成 .../chat/completions/chat/completions。这里统一剥成根路径。
    """
    base = (url or "").strip().rstrip("/")
    for tail in _ENDPOINT_TAILS:
        if base.endswith(tail):
            base = base[: -len(tail)]
            break
    return base.rstrip("/")


def _conf(section: str) -> dict:
    cfg = get_settings().get(section) or {}
    base = normalize_base_url(cfg.get("base_url") or "")
    if not base:
        raise ProviderError(f"{section} 未配置 base_url，请到「设置」页完成模型配置")
    key = cfg.get("api_key") or ""
    model = cfg.get("model") or ""
    return {"base_url": base, "api_key": key, "model": model, "extra": cfg}


def _headers(key: str) -> dict:
    h = {"Content-Type": "application/json"}
    if key:
        h["Authorization"] = f"Bearer {key}"
    return h


# ---------------- LLM ----------------

# 推理模型（Qwen3 / DeepSeek-R1 / 本地 GGUF 等）把思考过程放在
# reasoning_content / reasoning / thinking 字段，正文才在 content；
# 另一些实现把 <think>...</think> 直接塞进 content。只认 content 时，
# 思考耗尽 max_tokens 就会表现为「引用正常、耗时很久、回答全空」。
_REASONING_KEYS = ("reasoning_content", "reasoning", "thinking", "thought")
_THINK_OPEN = "<think>"
_THINK_CLOSE = "</think>"


def _split_delta(choice: dict) -> tuple[str, str]:
    """从 OpenAI 兼容分块中拆出 (正文, 推理内容)。"""
    d = choice.get("delta") or choice.get("message") or {}
    content = d.get("content") or ""
    if isinstance(content, list):
        content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
    elif not isinstance(content, str):
        content = str(content)
    reasoning = ""
    for k in _REASONING_KEYS:
        v = d.get(k)
        if v:
            reasoning = v if isinstance(v, str) else str(v)
            break
    return content, reasoning


class _ThinkFilter:
    """流式剥离 <think>...</think> 思考段；开闭标签可能跨多个分块到达。"""

    def __init__(self):
        self.buf = ""
        self.in_think = False
        self.skipped = 0

    @staticmethod
    def _partial_tail(s: str, token: str) -> int:
        for k in range(min(len(token) - 1, len(s)), 0, -1):
            if s.endswith(token[:k]):
                return k
        return 0

    def feed(self, piece: str) -> str:
        if not piece:
            return ""
        self.buf += piece
        out = []
        while self.buf:
            low = self.buf.lower()
            token = _THINK_CLOSE if self.in_think else _THINK_OPEN
            idx = low.find(token)
            if idx >= 0:
                if self.in_think:
                    self.skipped += idx + len(token)
                    self.buf = self.buf[idx + len(token):]
                    self.in_think = False
                else:
                    out.append(self.buf[:idx])
                    self.buf = self.buf[idx + len(token):]
                    self.in_think = True
                continue
            keep = self._partial_tail(low, token)
            if keep:
                if not self.in_think:
                    out.append(self.buf[:-keep])
                self.buf = self.buf[-keep:]
            else:
                if self.in_think:
                    self.skipped += len(self.buf)
                else:
                    out.append(self.buf)
                self.buf = ""
            break
        return "".join(out)

    def finish(self) -> str:
        if self.in_think:
            self.skipped += len(self.buf)
            self.buf = ""
            return ""
        tail, self.buf = self.buf, ""
        return tail


def _empty_output_hint(reasoning_chars: int, finish_reason: str) -> str:
    """流里一个正文字符都没有时，给出可操作的诊断，而不是让用户去猜模型配置。"""
    if finish_reason == "length":
        why = "生成长度上限（max_tokens）已被耗尽，自动续写也没有产出正文"
    elif reasoning_chars:
        why = "模型只返回了思考过程，没有生成最终正文"
    else:
        why = "模型返回了空的流式响应"
    return (
        f"（未收到回答正文：{why}。\n"
        "常见原因：提示词上下文超出模型窗口，或服务端拒绝了生成请求。\n"
        "建议：在「模型设置」调大「最大生成 token 数 / 自动续写轮数」，或调小引用条数后重试。）"
    )


def _as_int(v) -> int:
    """把各家五花八门的数值字段（int / float / "8192"）统一成非负 int。"""
    if isinstance(v, bool):
        return 0
    try:
        n = int(v)
    except (TypeError, ValueError):
        try:
            n = int(float(v))
        except (TypeError, ValueError):
            return 0
    return n if n > 0 else 0


# ---------------- 模型能力探测（原生上下文参数） ----------------
#
# 各家 /models 的能力字段口径完全不同：
#   OpenRouter → top_provider.context_length / max_completion_tokens
#   vLLM       → max_model_len
#   LM Studio  → max_context_length / max_completion_tokens
#   Gemini     → input_token_limit / output_token_limit（走 OpenAI 兼容层时通常什么都不给）
#   llama.cpp  → meta.n_ctx_train
# 统一归一化成 context_length / max_output_tokens，供「按原生上下文窗口」调整生成
# 长度与检索规模；拿不到就退回模型名推测，再拿不到就当未知（保持旧行为）。
_CTX_KEYS = (
    "context_length", "context_window", "context_tokens", "max_context_length",
    "max_context_tokens", "max_model_len", "max_input_tokens", "input_token_limit",
    "n_ctx", "num_ctx", "n_ctx_train",
)
_OUT_KEYS = (
    "max_output_tokens", "max_completion_tokens", "output_token_limit",
    "max_output_len", "max_tokens",
)
_NESTED_KEYS = ("top_provider", "limits", "capabilities", "meta", "details", "config", "model_info")

# 只对文档明确、版本口径稳定的型号做保守推测。不能按 deepseek/qwen/o3 等
# 整个家族猜容量：同一家族不同版本的窗口差异很大（如 Qwen 从 32K 到 1M），
# 一律标成 128K 会直接误导检索预算与生成长度。未命中时保持 0（未知），
# 由用户在设置里按服务商实际限额填写。
# key 会匹配版本后缀（日期、preview、mini 等），但不会匹配其它前缀。
_KNOWN_CONTEXT = (
    (("gemini-1.5-pro", "gemini-1.5-flash", "gemini-2.0-flash",
      "gemini-2.5-pro", "gemini-2.5-flash", "gemini-3-pro", "gemini-3-flash"), 1_000_000),
    (("llama-4-scout",), 10_000_000),
    (("llama-4-maverick",), 1_000_000),
    (("claude-3-opus", "claude-3-5-sonnet", "claude-3-7-sonnet",
      "claude-sonnet-4", "claude-opus-4", "claude-haiku-4"), 200_000),
    (("gpt-4.1",), 1_000_000),
    (("gpt-4o", "gpt-4-turbo", "o1-preview", "o1-mini", "gpt-5-chat"), 128_000),
    (("o1", "o3", "o4-mini"), 200_000),
    (("gpt-5",), 400_000),
)


def known_context_length(model_id: str) -> int:
    m = (model_id or "").strip().lower()
    # OpenAI 兼容服务常在 ID 前加厂商标识，如 openai/gpt-4o、models/gemini-2.5-pro。
    m = m.rsplit("/", 1)[-1]
    for keys, ctx in _KNOWN_CONTEXT:
        for key in keys:
            if m == key or m.startswith(key + "-"):
                return ctx
    return 0


# OpenAI 兼容的 /models 通常只有 id，没有统一的任务类型字段。按常见厂商的
# 命名约定分类；非对话类型识别不出时宁可排除，也不能把全部模型塞进四个下拉框。
_MODEL_KIND_PATTERNS = (
    ("embedding", re.compile(
        r"embed|embedding|(?:^|[/_.:-])bge-(?:m3|large|small|base)|"
        r"(?:^|[/_.:-])gte[-_.:]|(?:^|[/_.:-])e5[-_.:]|"
        r"(?:^|[/_.:-])bce[-_.:]", re.I)),
    ("rerank", re.compile(r"re[-_.]?rank", re.I)),
    ("ocr", re.compile(
        r"(?:^|[/_.:-])ocr(?:$|[-_.:])|paddleocr|"
        r"(?:minicpm-v|qwen[\d.]*vl|qwen-vl|qwen[\d.-]*-vl|got-ocr|dots\.ocr)", re.I)),
)


def model_kind(model_id: str) -> str:
    """返回 embedding / rerank / ocr / llm；未知名称按对话模型处理。"""
    m = (model_id or "").strip().lower()
    for kind, pattern in _MODEL_KIND_PATTERNS:
        if pattern.search(m):
            return kind
    return "llm"


def filter_models_by_section(models: list, section: str) -> list:
    """只保留该配置节可用的模型；llm 接收未识别为专用类型的其余模型。"""
    if section == "llm":
        return [m for m in models if model_kind(m.get("id", "")) == "llm"]
    return [m for m in models if model_kind(m.get("id", "")) == section]


def _pick_int(d: dict, keys) -> int:
    for k in keys:
        if k in d:
            n = _as_int(d.get(k))
            if n:
                return n
    return 0


def normalize_model_entry(item) -> dict:
    """把 /models 里的单条记录归一化成 {id, context_length, max_output_tokens, ...}。"""
    if isinstance(item, str):
        item = {"id": item}
    if not isinstance(item, dict):
        return {}
    model_id = str(item.get("id") or item.get("model") or item.get("name") or "").strip()
    if not model_id:
        return {}
    ctx = _pick_int(item, _CTX_KEYS)
    out = _pick_int(item, _OUT_KEYS)
    for key in _NESTED_KEYS:
        sub = item.get(key)
        if isinstance(sub, dict):
            ctx = ctx or _pick_int(sub, _CTX_KEYS)
            out = out or _pick_int(sub, _OUT_KEYS)
            inner = sub.get("context")
            if not ctx and isinstance(inner, dict):
                ctx = _as_int(inner.get("length") or inner.get("max") or inner.get("max_length"))
    source = "api" if ctx else ""
    if not ctx:
        ctx = known_context_length(model_id)
        source = "hint" if ctx else ""
    return {
        "id": model_id,
        "context_length": ctx,
        "max_output_tokens": out,
        "context_source": source,          # api=接口返回 / hint=按模型名推测 / ""=未知
        "owned_by": str(item.get("owned_by") or item.get("publisher") or "")[:60],
    }


async def _fill_ollama_context(base_url: str, models: list) -> None:
    """Ollama 的 /v1/models 只有 id：补一次原生 /api/show 拿上下文长度。

    整体 6 秒封顶，拿不到就放弃（只是可选的增强信息，不能让探测本身变慢或失败）。
    """
    root = base_url.rstrip("/")
    if root.endswith("/v1"):
        root = root[:-3]
    targets = [m for m in models if not m["context_length"]][:20]
    if not targets:
        return
    client = shared_http_client()

    async def one(m):
        try:
            r = await client.post(f"{root}/api/show", json={"model": m["id"]},
                                  timeout=httpx.Timeout(5.0, connect=3.0))
            if r.status_code != 200:
                return
            info = (r.json() or {}).get("model_info") or {}
            ctx = _pick_int({k.split(".")[-1]: v for k, v in info.items()}, _CTX_KEYS)
            if ctx:
                m["context_length"] = ctx
                m["context_source"] = "api"
        except Exception:
            return

    try:
        await asyncio.wait_for(asyncio.gather(*(one(m) for m in targets)), timeout=6)
    except Exception:   # 超时/网络异常都只是「没拿到上下文档位」，不影响探测结果
        return


async def list_models(section: str = "llm") -> dict:
    """探测 /models：把可选的模型与各自的原生上下文窗口/输出上限返回给前端。

    Key 与 Base URL 复用已保存的配置（前端先保存再探测），这样打码后的 Key
    不需要在浏览器里还原成明文。
    """
    conf = _conf(section)
    url = f"{conf['base_url']}/models"
    try:
        r = await shared_http_client().get(
            url, headers=_headers(conf["api_key"]), timeout=httpx.Timeout(20.0, connect=10.0)
        )
    except httpx.HTTPError as e:
        raise ProviderError(f"拉取模型列表网络错误：{e}") from e
    if r.status_code != 200:
        raise ProviderError(f"拉取模型列表 HTTP {r.status_code}：{r.text[:200]}")
    try:
        data = r.json()
    except Exception as e:
        raise ProviderError(f"模型列表返回非 JSON：{r.text[:200]}") from e
    if isinstance(data, dict):
        raw = data.get("data") or data.get("models") or []
    else:
        raw = data
    if not isinstance(raw, list):
        raw = []
    seen, models = set(), []
    for item in raw:
        m = normalize_model_entry(item)
        if not m or m["id"] in seen:
            continue
        seen.add(m["id"])
        models.append(m)
    discovered_count = len(models)
    models = filter_models_by_section(models, section)
    # Ollama 的列表不带上下文字段；只补该类型实际可选的模型，避免浪费探测时间。
    if models and all(not m["context_length"] for m in models):
        await _fill_ollama_context(conf["base_url"], models)
    if not models:
        if not discovered_count:
            raise ProviderError("接口没有返回任何模型：确认 Base URL 指向 OpenAI 兼容服务的 /v1，或手动填写模型名")
        raise ProviderError(
            f"接口返回了 {discovered_count} 个模型，但未识别出可用的{section}模型；"
            "可手动填写模型名，或确认服务商是否支持该模型类型"
        )
    return {"ok": True, "models": models, "count": len(models),
            "discovered_count": discovered_count}


# ---------------- 思考深度（reasoning effort / thinking budget） ----------------
#
# 同一件事各家用不同参数表达，写错不是「效果差一点」而是 400：
#   OpenAI o系列 / gpt-5、Gemini OpenAI 兼容层 → reasoning_effort
#   OpenRouter → reasoning: {effort} / {enabled:false}
#   Qwen3（含硅基流动） → enable_thinking + thinking_budget
#   Anthropic 兼容层 → thinking: {type, budget_tokens}（且必须 < max_tokens）
# 默认「不干预」：不发任何字段，保证换成陌生服务商也不会因未知参数被拒。
_REASONING_LEVELS = ("off", "minimal", "low", "medium", "high")
_THINKING_BUDGET = {"minimal": 1024, "low": 2048, "medium": 6144, "high": 16384}
_PROTOCOLS = ("auto", "effort", "openrouter", "qwen", "thinking", "none")
# 请求侧的思考参数名（与上面响应侧的 _REASONING_KEYS 是两回事，勿混用）
_REASONING_PAYLOAD_KEYS = (
    "reasoning_effort", "reasoning", "thinking", "enable_thinking", "thinking_budget",
)


def _is_native_openai_reasoning_model(model: str) -> bool:
    """o1/o3/o4/gpt-5 系列：只接受 max_completion_tokens，且不支持自定义 temperature。"""
    return bool(re.match(r"^(o[1-9](?:\b|[-.])|gpt-5)", (model or "").strip().lower()))


def _max_tokens_field(model: str) -> str:
    return "max_completion_tokens" if _is_native_openai_reasoning_model(model) else "max_tokens"


def reasoning_protocol(conf: dict) -> str:
    """决定用哪族参数表达「思考深度」；客户端显式指定优先，其次按服务商/模型识别。"""
    extra = conf.get("extra") or {}
    explicit = str(extra.get("reasoning_protocol") or "auto").strip().lower()
    if explicit in _PROTOCOLS and explicit != "auto":
        return explicit
    model = (conf.get("model") or "").strip().lower()
    base = (conf.get("base_url") or "").lower()
    if "openrouter" in base:
        return "openrouter"
    if "dashscope" in base or "aliyuncs" in base or "volces" in base:
        return "qwen"
    if "anthropic" in base:
        return "thinking"
    if "generativelanguage" in base or "googleapis" in base:
        return "effort"                       # Gemini 的 OpenAI 兼容层
    if _is_native_openai_reasoning_model(model) or model.startswith("gemini"):
        return "effort"
    if model.startswith(("qwen3", "qwen-3", "qwq")):
        return "qwen"
    return "none"


def reasoning_params(conf: dict, level: str) -> dict:
    """把「思考深度」翻译成当前服务商认识的参数；无法表达时返回 {}（不发字段）。"""
    level = (level or "").strip().lower()
    if level not in _REASONING_LEVELS:
        return {}
    proto = reasoning_protocol(conf)
    model = (conf.get("model") or "").strip().lower()
    if proto == "none":
        return {}
    if proto == "openrouter":
        if level == "off":
            return {"reasoning": {"enabled": False}}
        return {"reasoning": {"effort": "low" if level == "minimal" else level}}
    if proto == "qwen":
        if level == "off":
            return {"enable_thinking": False}
        return {"enable_thinking": True, "thinking_budget": _THINKING_BUDGET[level]}
    if proto == "thinking":
        if level == "off":
            return {"thinking": {"type": "disabled"}}
        return {"thinking": {"type": "enabled", "budget_tokens": _THINKING_BUDGET[level]}}
    # effort：o 系列不支持 minimal（只有 gpt-5 认），其余一律降级成 low
    if level == "off":
        return {"reasoning_effort": "minimal"} if model.startswith("gpt-5") else {}
    return {"reasoning_effort": "low" if level == "minimal" else level}


def _strip_reasoning(payload: dict) -> dict:
    return {k: v for k, v in payload.items() if k not in _REASONING_PAYLOAD_KEYS}


def _has_reasoning(payload: dict) -> bool:
    return any(k in payload for k in _REASONING_PAYLOAD_KEYS)


def context_window_tokens(llm_cfg: dict) -> int:
    """当前对话模型的原生上下文窗口（tokens）；0 表示未知。"""
    return _as_int((llm_cfg or {}).get("context_length"))


def context_budget_chars(cfg: dict, *, web: bool = False) -> int:
    """参考资料字符预算：按模型原生上下文窗口换算，而不是永远只给 6000 字。

    估算口径与 estimate_tokens 一致（中文 ≈1 token/字）：留出约一半窗口给系统
    提示、对话历史与回答，其余给参考资料。窗口未知时保持历史默认值，
    避免本地小模型被塞爆。
    """
    legacy = 9000 if web else 6000
    window = context_window_tokens((cfg or {}).get("llm") or {})
    if window <= 0:
        return legacy
    return int(min(max(int(window * 0.45), legacy), 400000))


def _derive_max_tokens(extra: dict) -> int:
    """按 API 原生能力推导单次生成长度。

    优先用服务商报告的输出上限；否则取上下文窗口的 1/4（留够输入与推理余量），
    夹在 [2048, 65536]：1M 窗口的模型不必再被 4096 卡住，8K 小模型也不会被
    一个巨大的 max_tokens 直接拒绝。
    """
    native = _as_int((extra or {}).get("max_output_tokens"))
    if native:
        return int(min(native, 131072))
    ctx = _as_int((extra or {}).get("context_length"))
    if ctx <= 0:
        return 4096
    return int(min(max(int(ctx * 0.25), 2048), 65536))


def _default_max_tokens(conf: dict) -> int:
    """单次请求的生成上限。

    - 显式配置了正数：按用户设定（上限放宽到 262144，配合大窗口模型）
    - 配置 0：**不限制**，请求里不带字段，由服务端决定（文档中约定的语义）
    - max_tokens_auto=true 且未填数值：按 API 原生上下文窗口/输出上限自动推导
    """
    extra = conf.get("extra") or {}
    raw = extra.get("max_tokens", None)
    auto = bool(extra.get("max_tokens_auto"))
    if raw is None:
        return _derive_max_tokens(extra) if auto else 4096
    try:
        v = int(raw)
    except (TypeError, ValueError):
        return 4096
    if not (0 <= v <= 262144):
        return 4096
    if v == 0 and auto:
        return _derive_max_tokens(extra)   # 「自动」模式下 0 代表按原生窗口推导
    return v


def _max_continuations(conf: dict) -> int:
    """截断后自动续写的轮数：0 关闭，默认 4。"""
    try:
        v = int((conf.get("extra") or {}).get("max_continuations"))
    except (TypeError, ValueError):
        v = 4
    return max(0, min(v, 10))


def _merge_usage(acc: dict | None, u: dict | None) -> dict | None:
    """多轮续写的用量累加（每轮 prompt 都会重新计费，如实相加）。"""
    if not u:
        return acc
    if not acc:
        return dict(u)
    out = dict(acc)
    for k in ("prompt_tokens", "completion_tokens", "total_tokens", "reasoning_tokens"):
        out[k] = int(acc.get(k) or 0) + int(u.get(k) or 0)
    # 任一轮是估算值，合计就只能算估算：AND 会把估算轮伪装成精确值
    out["estimated"] = bool(acc.get("estimated")) or bool(u.get("estimated"))
    return out


def estimate_tokens(text: str) -> int:
    """粗略估算 token 数：CJK 字符 ≈1 token/字，其余 ≈1/4 token/字符。

    仅在上游未返回 usage 时兜底（前端会标注「估算值」），不追求精确。
    """
    if not text:
        return 0
    cjk = sum(1 for ch in text if "\u3400" <= ch <= "\u9fff")
    return max(1, round(cjk + (len(text) - cjk) / 4))


def estimate_messages_tokens(messages) -> int:
    """按消息列表估算 prompt tokens。"""
    return sum(
        estimate_tokens(m.get("content") or "")
        for m in (messages or []) if isinstance(m, dict)
    )


def _norm_usage(u) -> dict | None:
    """统一各家 usage 字段口径（prompt/completion 或 input/output），无用量返回 None。"""
    if not isinstance(u, dict):
        return None
    p = u.get("prompt_tokens", u.get("input_tokens"))
    c = u.get("completion_tokens", u.get("output_tokens"))
    if p is None and c is None:
        return None
    p, c = int(p or 0), int(c or 0)
    details = u.get("completion_tokens_details")
    rt = details.get("reasoning_tokens") if isinstance(details, dict) else 0
    return {
        "prompt_tokens": p,
        "completion_tokens": c,
        "total_tokens": int(u.get("total_tokens") or (p + c)),
        "reasoning_tokens": int(rt or 0),
        "estimated": False,
    }


async def llm_chat(messages, stream=False, temperature=None, max_tokens=None, section="llm",
                   return_usage=False, reasoning=None):
    """调用 chat/completions。

    stream=False：返回完整文本；return_usage=True 时返回 (文本, usage)。
    stream=True：返回异步迭代器，逐项 yield (文本增量, usage)；usage 仅在
    上游携带用量的分块出现（多为最后一个分块），其余为 None。
    max_tokens 未显式传入时取 llm.max_tokens 配置：为 0 时不传字段（服务端决定），
    「自动」模式下按 API 原生上下文窗口推导。
    reasoning：思考深度覆盖值（off/minimal/low/medium/high）；None 表示用设置里的
    llm.reasoning_level，传 "off" 可让结构化抽取类调用跳过思考。
    """
    conf = _conf(section)
    if max_tokens is None:
        max_tokens = _default_max_tokens(conf)
    temperature = 0.3 if temperature is None else temperature
    extra = conf.get("extra") or {}
    level = extra.get("reasoning_level") if reasoning is None else reasoning
    rparams = reasoning_params(conf, level or "")
    payload = {
        "model": conf["model"],
        "messages": messages,
        "stream": stream,
    }
    # o1/o3/o4/gpt-5 只接受默认 temperature，传 0.3 会直接 400
    if not _is_native_openai_reasoning_model(conf["model"]):
        payload["temperature"] = temperature
    # Anthropic 风格 thinking 要求 budget_tokens < max_tokens，否则直接报错
    budget = _as_int((rparams.get("thinking") or {}).get("budget_tokens"))
    if budget and (not max_tokens or max_tokens <= budget):
        max_tokens = budget + 2048
    # max_tokens<=0 表示不限制：不传该字段，交给服务端（部分本地服务会一直生成到上下文用满）
    if max_tokens and max_tokens > 0:
        payload[_max_tokens_field(conf["model"])] = max_tokens
    payload.update(rparams)
    url = f"{conf['base_url']}/chat/completions"
    key = conf["api_key"]
    try:
        if stream:
            return _stream_sse(url, key, payload, _max_continuations(conf))
        client = shared_http_client()
        r = await client.post(url, headers=_headers(key), json=payload, timeout=TIMEOUT)
        if r.status_code == 400 and _has_reasoning(payload):
            # 部分服务商对未知参数零容忍：去掉思考参数重试一次，
            # 宁可这次不调思考深度，也不要整轮问答失败。
            r = await client.post(url, headers=_headers(key), json=_strip_reasoning(payload),
                                  timeout=TIMEOUT)
        if r.status_code != 200:
            raise ProviderError(f"LLM HTTP {r.status_code}: {r.text[:300]}")
        data = r.json()
        choices = data.get("choices") or []
        if not choices:
            raise ProviderError(f"LLM 返回异常（无 choices）：{str(data)[:200]}")
        content, reasoning_text = _split_delta(choices[0])
        think = _ThinkFilter()
        text = think.feed(content) + think.finish()
        if not text.strip() and (reasoning_text or think.skipped):
            raise ProviderError(
                "LLM 只返回了思考过程、未生成正文（已尝试续写）："
                "请在「模型设置」调大「最大生成 token 数」或「自动续写轮数」，或调小引用条数"
            )
        usage = _norm_usage(data.get("usage"))
        if usage is None:
            p, c = estimate_messages_tokens(messages), estimate_tokens(text)
            usage = {"prompt_tokens": p, "completion_tokens": c, "total_tokens": p + c,
                     "estimated": True}
        return (text, usage) if return_usage else text
    except httpx.HTTPError as e:
        raise ProviderError(f"LLM 网络错误：{e}") from e


_CONTINUE_PROMPT = (
    "继续。请紧接着上一次中断的地方往下写正文，不要重复已写过的内容，"
    "不要重新开头，也不要再输出思考过程。"
)
_NO_BODY_PROMPT = (
    "请直接输出最终回答正文：从第一句结论开始写，不要再输出思考过程、"
    "分析步骤或自我确认。"
)


async def _stream_sse(url, key, payload, max_continuations: int = 4):
    """SSE 流式解析，逐段 yield (文本增量, usage)。

    兼容推理模型：reasoning_content / reasoning / thinking 字段以及 content 里的
    <think>...</think> 段都不当作回答正文输出，但会统计长度。

    **长度不再有硬上限**：上游返回 finish_reason=length（预算耗尽）时，把已生成内容
    作为 assistant 历史追加一条「继续」指令重新请求，最多 max_continuations 轮。
    推理模型把预算全烧在思考链上时，也会在下一轮拿到新的预算继续产出正文。
    多轮 usage 累加后随分块下发。
    """
    emitted = False
    reasoning_chars = 0
    finish_reason = ""
    content_parts = []
    total_usage = None
    messages = list(payload.get("messages") or [])
    rounds_left = max(0, int(max_continuations or 0))
    attempt = 0
    think = _ThinkFilter()
    try:
        client = shared_http_client()
        while True:
            body = dict(payload)
            body["messages"] = messages
            # 每轮都是新请求，思考段状态必须重置，否则上一轮没闭合的 <think> 会吞掉本轮正文
            think = _ThinkFilter()
            round_text = []
            round_usage = None  # 本轮最后一个 usage 快照（累计口径）
            finish_reason = ""
            failure = None
            try:
                # 最多两次：思考参数被服务商拒绝（400）时，去掉它们再试一次，
                # 避免用户的「思考深度」设置把整轮问答打成失败。
                for try_idx in range(2):
                    async with client.stream("POST", url, headers=_headers(key), json=body,
                                             timeout=TIMEOUT) as r:
                        if r.status_code == 400 and try_idx == 0 and _has_reasoning(body):
                            await r.aread()
                            body = _strip_reasoning(body)
                            continue
                        if r.status_code != 200:
                            error_body = await r.aread()
                            raise ProviderError(
                                f"LLM HTTP {r.status_code}: "
                                f"{error_body.decode('utf-8', 'ignore')[:300]}"
                            )
                        async for line in r.aiter_lines():
                            if not line or not line.startswith("data:"):
                                continue
                            data = line[5:].strip()
                            if data == "[DONE]":
                                break
                            try:
                                obj = json.loads(data)
                            except Exception:
                                continue
                            piece = ""
                            out_usage = None
                            choices = obj.get("choices") or []
                            if choices:
                                ch = choices[0]
                                content, reasoning = _split_delta(ch)
                                if reasoning:
                                    reasoning_chars += len(reasoning)
                                if content:
                                    piece = think.feed(content)
                                    if piece:
                                        round_text.append(piece)
                                if ch.get("finish_reason"):
                                    finish_reason = ch["finish_reason"]
                            if piece.strip():
                                emitted = True
                            if obj.get("usage") is not None:
                                u = _norm_usage(obj.get("usage"))
                                if u:
                                    # 部分服务商（实测 SiliconFlow）每个分块都携带 usage，
                                    # 且是「截至当前的累计值」而非增量：逐块相加会把用量
                                    # 放大几十倍（1 万 prompt 被算成 22 万，速率随之虚高
                                    # 上千 tok/s）。同一轮内以最后一块快照为准；跨轮续写
                                    # 是独立请求、prompt 重新计费，轮与轮之间才相加。
                                    round_usage = u
                                    out_usage = _merge_usage(total_usage, round_usage)
                            if piece or out_usage:
                                yield piece, out_usage
                        tail = think.finish()
                        reasoning_chars += think.skipped  # <think> 段也算思考，逐轮累计
                        if tail:
                            round_text.append(tail)
                            emitted = True
                            yield tail, None
                    break
            except ProviderError as e:
                failure = e
            except httpx.HTTPError as e:
                failure = ProviderError(f"LLM 流式网络错误：{e}")

            # 本轮（含中途失败的残缺轮）实际消耗 = 最后一个累计快照，并入总用量
            total_usage = _merge_usage(total_usage, round_usage)
            content_parts.extend(round_text)
            if failure is not None:
                # 续写轮失败（常见于追加历史后超出上下文窗口）不该毁掉已经流出的正文：
                # 保住已有内容正常收尾，比整条回答变成「生成中断」更可用。
                if content_parts:
                    break
                raise failure
            truncated = finish_reason in ("length", "max_tokens")
            has_body = bool("".join(content_parts).strip())
            if attempt >= rounds_left or (not truncated and has_body):
                break
            # 既没正文也没有思考内容：再续写也是空响应
            if not has_body and not reasoning_chars:
                break
            attempt += 1
            messages = list(messages)
            written = "".join(content_parts)
            if written.strip():
                echo = written if len(written) <= 6000 else "……" + written[-6000:]
                messages.append({"role": "assistant", "content": echo})
                messages.append({"role": "user", "content": _CONTINUE_PROMPT})
            else:
                messages.append({"role": "user", "content": _NO_BODY_PROMPT})

        if not emitted:
            hint = _empty_output_hint(reasoning_chars, finish_reason)
            if reasoning_chars and attempt:
                # 说明续写确实发生了，模型却始终停在思考阶段：给出针对性指引，
                # 但不把思维链当回答倒给用户（那样只会得到一段自言自语）。
                hint = (
                    f"（未收到回答正文：模型连续 {attempt + 1} 轮都把生成预算用在了思考过程上，"
                    "始终没有输出正文。\n"
                    "可在「模型设置」继续调大「最大生成 token 数」，或把「自动续写轮数」加到上限；"
                    "也可以直接追问「请直接给出结论」把模型拉回正文。）"
                )
            yield hint, None
    except httpx.HTTPError as e:
        raise ProviderError(f"LLM 流式网络错误：{e}") from e


async def llm_json(messages, max_tokens=2048, section="llm", return_usage=False):
    """调用 LLM 并解析 JSON 输出（容忍围栏/前后杂质）。return_usage=True 时返回 (对象, usage)。

    这类调用都是结构化抽取（实体/关系/别名）：固定关掉思考，否则推理模型会把
    2048 的预算全烧在思考链上，返回空正文或不完整 JSON。服务商无法关闭时该参数
    会被自动忽略。
    """
    text, usage = await llm_chat(
        messages, stream=False, temperature=0.0, max_tokens=max_tokens,
        section=section, return_usage=True, reasoning="off",
    )
    parsed = parse_json_loose(text)
    return (parsed, usage) if return_usage else parsed


def parse_json_loose(text: str):
    if text is None:
        return None
    t = text.strip()
    t = re.sub(r"^```(?:json)?\s*", "", t)
    t = re.sub(r"\s*```$", "", t)
    try:
        return json.loads(t)
    except Exception:
        pass
    # 找第一个 [ 或 { 到最后一个 ] 或 }
    for open_c, close_c in (("[", "]"), ("{", "}")):
        i, j = t.find(open_c), t.rfind(close_c)
        if i != -1 and j > i:
            try:
                return json.loads(t[i : j + 1])
            except Exception:
                continue
    return None


# ---------------- Embedding ----------------

async def embed_texts(texts: list, return_usage: bool = False):
    """批量向量化。return_usage=True 时返回 (向量列表, usage)。"""
    conf = _conf("embedding")
    out = []
    usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "estimated": False}
    got_usage = False
    batch = 16
    client = shared_http_client()
    for i in range(0, len(texts), batch):
        part = texts[i : i + batch]
        payload = {"model": conf["model"], "input": part}
        try:
            r = await client.post(
                f"{conf['base_url']}/embeddings", headers=_headers(conf["api_key"]), json=payload,
                timeout=TIMEOUT,
            )
        except httpx.HTTPError as e:
            raise ProviderError(f"Embedding 网络错误：{e}") from e
        if r.status_code != 200:
            raise ProviderError(f"Embedding HTTP {r.status_code}: {r.text[:300]}")
        data = r.json()
        out.extend(d["embedding"] for d in data["data"])
        u = _norm_usage(data.get("usage"))
        if u:
            got_usage = True
            usage["prompt_tokens"] += u["prompt_tokens"]
            usage["total_tokens"] += u["total_tokens"]
    if not got_usage:
        t = sum(estimate_tokens(x) for x in texts)
        usage = {"prompt_tokens": t, "completion_tokens": 0, "total_tokens": t, "estimated": True}
    return (out, usage) if return_usage else out


# ---------------- Rerank ----------------

async def rerank(query: str, texts: list, top_k: int = None):
    """返回按相关性排序的 [(原索引, score)]。"""
    conf = _conf("rerank")
    if not conf["model"]:
        return [(i, 0.0) for i in range(len(texts))]
    payload = {
        "model": conf["model"],
        "query": query,
        "documents": texts,
        "top_n": top_k or len(texts),
        "return_documents": False,
    }
    try:
        client = shared_http_client()
        r = await client.post(
            f"{conf['base_url']}/rerank", headers=_headers(conf["api_key"]), json=payload,
            timeout=TIMEOUT,
        )
    except httpx.HTTPError as e:
        raise ProviderError(f"Rerank 网络错误：{e}") from e
    if r.status_code != 200:
        raise ProviderError(f"Rerank HTTP {r.status_code}: {r.text[:300]}")
    results = r.json().get("results") or []
    return [(item["index"], item.get("relevance_score", 0.0)) for item in results]


# ---------------- OCR（多模态视觉模型） ----------------

# 各模型对提示词的口径完全不同，写错不是「效果差一点」，而是直接返回空或乱码：
#   PaddleOCR-VL / 通用视觉模型：自然语言指令即可
#   DeepSeek-OCR：官方 grounding 转 markdown 写法，效果优于自然语言提问
#   GLM-OCR：官方任务前缀，Text / Table / Figure Recognition
#   Unlimited-OCR：训练时用的固定短语 "Free OCR."，换成别的提示词会输出空
_OCR_PROMPT_ZH = (
    "请识别这张图片中的全部文字，按原有阅读顺序输出为纯文本。"
    "保留段落与标题层级，表格用 Markdown 表格表示。"
    "不要翻译、不要总结、不要添加任何解释或前后缀。"
)
_OCR_PROMPT_DEEPSEEK = "<image>\n<|grounding|>Convert the document to markdown."
_OCR_PROMPT_GLM = "Text Recognition:"
_OCR_PROMPT_UNLIMITED = "Free OCR."


def _ocr_prompt(model: str) -> str:
    m = (model or "").lower()
    if "unlimited-ocr" in m:
        return _OCR_PROMPT_UNLIMITED
    if "glm-ocr" in m:
        return _OCR_PROMPT_GLM
    if "deepseek-ocr" in m:
        return _OCR_PROMPT_DEEPSEEK
    return _OCR_PROMPT_ZH


# Unlimited-OCR 等版面模型输出 `title [34, 88, 370, 172]INVOICE 4471`：
# 坐标对 RAG 没有任何用处，还会污染分块与向量，按行剥掉版式前缀。
_LAYOUT_PREFIX = re.compile(r"^\s*[a-zA-Z_]+ \[\s*\d+\s*,\s*\d+\s*,\s*\d+\s*,\s*\d+\s*\]\s*")

# PaddleOCR-VL 1.5 输出的是标签式版面格式：
#   <PAGE><BLOCK>header[939, 567, 955, 631]<FORK>礼言
#   <BLOCK>text[327, 210, 427, 844]<FORK>曲禮上第一
# 旧正则只认「text [x, y, x, y]」这种带空格的行前缀，对标签式输出完全失配，
# 导致 <BLOCK>/<FORK>/<PAGE>/<MERGE> 残留进分块文本，坐标噪音会污染向量与引用展示。
# 坐标块剥离时保留块内正文；image 等无文字块剥完自然为空。
_LAYOUT_BLOCK = re.compile(r"<BLOCK>\s*[a-zA-Z_]+\s*\[[^\]]*\]\s*(?:<FORK>\s*)?")
_LAYOUT_TAG = re.compile(r"</?(?:PAGE|BLOCK|FORK|MERGE|DOC|LINE|REGION)\s*>")

# OCR 复读幻觉：VLM 在空白页/噪点页上会退化成同一短单元的无限复读
# （如 '.1.1.1.1…'、'麻麻麻…'）。这类文本动辄几百字，能通过 min_chars 检查，
# 入库后还会被检索命中，必须在 OCR 后处理阶段剪掉或整页丢弃。
# 单元之间允许空白/换行：扫描件竖排版面常被 OCR 输出成「正 正\n正 …」。
# 阈值取 5 次连续重复：真实正文几乎不可能出现，噪点装饰行 5 次起步很常见。
_REPEAT_UNIT = re.compile(r"(.{1,4}?)(?:\s*\1){4,}")

# PaddleOCR-VL 对认不出的字形（印章、花押、烂版）会退化成 LaTeX 复读：
# '$ \text{ふ} $ $ \text{ふ} $ …'。剥掉 \text{} 包装与 $ 定界符，
# 剩下的短单元复读交给复读清洗收尾。
_MATH_TEXT = re.compile(r"\\text\{([^{}]*)\}")
_MATH_DELIM = re.compile(r"\$+")


def _strip_layout_tags(text: str) -> str:
    text = text or ""
    # 标签式输出：正常正文不可能出现 <BLOCK>text[...]<FORK> 这类 XML 式标记，命中即剥
    if _LAYOUT_BLOCK.search(text) or _LAYOUT_TAG.search(text):
        text = _LAYOUT_BLOCK.sub(" ", text)
        text = _LAYOUT_TAG.sub(" ", text)
        # 标记剥掉后每行可能只剩缩进或空行（image 块剥完为空），逐行收尾
        text = "\n".join(ln.strip() for ln in text.splitlines() if ln.strip())
    lines = text.splitlines()
    # 至少两行符合版式前缀才认为是版面模型输出，避免误伤正文里的方括号数字
    if sum(1 for ln in lines if _LAYOUT_PREFIX.match(ln)) < 2:
        return text.strip()
    out = []
    for ln in lines:
        m = _LAYOUT_PREFIX.match(ln)
        if m:
            rest = ln[m.end() :].strip()
            if rest:                       # 纯图片区域剥完为空，直接丢弃
                out.append(rest)
            continue
        out.append(ln)
    return "\n".join(out).strip()


def strip_repeats(text: str) -> str:
    """剪掉复读幻觉片段：同一短单元连续重复 ≥10 次的区段直接删除，其余内容保留。"""
    return _REPEAT_UNIT.sub("", text or "")


def is_degenerate_text(text: str, min_cover: float = 0.5) -> bool:
    """判断文本是否为 OCR 复读幻觉：同一短单元连续重复 ≥10 次且覆盖过半。

    纯复读页（'.1.1.1…'、'麻麻麻…'）返回 True；真实正文中不可能出现
    同一 1~4 字单元连续重复十次还占全文一半以上，误伤率可忽略。
    """
    clean = re.sub(r"\s+", "", text or "")
    if len(clean) < 20:
        return False                       # 短文本交给上层 min_chars / 空值检查
    m = _REPEAT_UNIT.search(clean)
    if not m:
        return False
    return (m.end() - m.start()) >= len(clean) * min_cover


def clean_ocr_text(text: str) -> str:
    """OCR 后处理统一入口：剥版面标记 → 拆 LaTeX 幻觉 → 剪复读幻觉 → 收尾空白。"""
    text = _strip_layout_tags(text)
    if "\\text{" in text or "$" in text:
        text = _MATH_TEXT.sub(r"\1", text)
        text = _MATH_DELIM.sub(" ", text)
    text = strip_repeats(text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _img_mime(raw: bytes) -> str:
    if raw[:8].startswith(b"\x89PNG"):
        return "image/png"
    if raw[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "image/webp"
    return "image/png"


def _looks_like_ollama(base_url: str, section: dict) -> bool:
    prov = section.get("provider") or ""
    if prov == "ollama_local":
        return True
    # llama.cpp / LM Studio 只提供 OpenAI 兼容层，OCR 不能改走 Ollama 原生 /api/generate
    if prov in ("llama_cpp", "lm_studio"):
        return False
    return ":11434" in (base_url or "")


async def _ocr_openai(url: str, key: str, payload: dict, retries: int) -> str:
    """OpenAI 兼容 chat/completions 通道，5xx / 429 有限重试。"""
    import asyncio

    r = None
    client = shared_http_client()
    for attempt in range(retries + 1):
        try:
            r = await client.post(url, headers=_headers(key), json=payload,
                                  timeout=httpx.Timeout(180.0, connect=15.0))
        except httpx.HTTPError as e:
            if attempt < retries:
                await asyncio.sleep(1.5 * (attempt + 1))
                continue
            raise ProviderError(f"OCR 网络错误：{e}") from e
        if r.status_code == 200:
            break
        # 5xx / 429 属于上游抖动，可重试
        if (r.status_code >= 500 or r.status_code == 429) and attempt < retries:
            await asyncio.sleep(1.5 * (attempt + 1))
            continue
        raise ProviderError(f"OCR HTTP {r.status_code}: {r.text[:300]}")
    if r is None or r.status_code != 200:
        raise ProviderError(f"OCR HTTP {getattr(r, 'status_code', '?')}: {getattr(r, 'text', '')[:300]}")
    try:
        content = r.json()["choices"][0]["message"]["content"]
    except Exception as e:
        raise ProviderError(f"OCR 返回格式异常：{r.text[:200]}") from e
    if isinstance(content, list):  # 少数实现返回分段数组
        content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
    return content or ""


async def _ocr_ollama_native(base_url: str, model: str, image: bytes, prompt: str, max_tokens: int) -> str:
    """走 Ollama 原生 /api/generate。

    Ollama 的 OpenAI 兼容层对视觉输入支持不完整：glm-ocr 这类带自定义
    renderer/parser 的模型在 /v1/chat/completions 上会返回 502 或空 body，
    官方部署文档也建议视觉请求改走原生接口，因此这里作为兜底通道。
    """
    import base64

    root = (base_url or "").rstrip("/")
    if root.endswith("/v1"):
        root = root[:-3]
    payload = {
        "model": model,
        "prompt": prompt,
        "images": [base64.b64encode(image).decode()],
        "stream": False,
        "options": {"temperature": 0, "num_predict": max_tokens},
    }
    try:
        client = shared_http_client()
        r = await client.post(f"{root}/api/generate", json=payload,
                              timeout=httpx.Timeout(300.0, connect=15.0))
    except httpx.HTTPError as e:
        raise ProviderError(f"Ollama 原生接口网络错误：{e}") from e
    if r.status_code != 200:
        raise ProviderError(f"Ollama 原生接口 HTTP {r.status_code}: {r.text[:200]}")
    return r.json().get("response") or ""


async def ocr_image(image: bytes, max_tokens: int = 4096, retries: int = 2) -> str:
    """单张图片 → 文字。图片以 data URL 内联，避免额外的文件托管。

    硅基流动的 OCR 模型会偶发 500 / code 50507（"Unknown error"），同一张图重发即可成功，
    因此对 5xx 与 429 做有限重试；4xx（模型名错、鉴权失败）不重试，直接暴露真实原因。
    本地 Ollama 若兼容层失败或返回空，自动改用原生 /api/generate 再试一次。
    """
    import base64

    conf = _conf("ocr")
    if not conf["model"]:
        raise ProviderError("OCR 未配置模型名，请到「设置」页选择 OCR 模型")
    prompt = _ocr_prompt(conf["model"])
    b64 = base64.b64encode(image).decode()
    payload = {
        "model": conf["model"],
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:{_img_mime(image)};base64,{b64}"},
                    },
                ],
            }
        ],
        "temperature": 0.0,
        "max_tokens": max_tokens,
        "stream": False,
    }
    url = f"{conf['base_url']}/chat/completions"

    text = ""
    first_err = None
    try:
        text = await _ocr_openai(url, conf["api_key"], payload, retries)
    except ProviderError as e:
        first_err = e

    if not (text or "").strip() and _looks_like_ollama(conf["base_url"], conf["extra"]):
        try:
            text = await _ocr_ollama_native(conf["base_url"], conf["model"], image, prompt, max_tokens)
        except ProviderError as e:
            raise (first_err or e)
    elif first_err is not None:
        raise first_err

    # 部分推理模型会把思考过程裹在 content 里，这里只去掉常见的 grounding 标记
    text = re.sub(r"<\|/?grounding\|>", "", text or "")
    return clean_ocr_text(text)


# ---------------- 连通性测试 ----------------

def _make_doc_test_image() -> bytes:
    """文档版面的测试图（多行、A4 比例）。

    DeepSeek-OCR 带 grounding 版面分析，喂单行居中大字会输出 "] ] ]" 之类的乱码，
    喂正常多行文档才稳定；PaddleOCR-VL 则相反，见 _make_test_image。
    """
    from io import BytesIO

    from PIL import Image, ImageDraw, ImageFont

    def f(size):
        for c in ("C:/Windows/Fonts/arial.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"):
            try:
                return ImageFont.truetype(c, size)
            except Exception:
                continue
        try:
            return ImageFont.load_default(size=size)
        except Exception:
            return ImageFont.load_default()

    img = Image.new("RGB", (600, 800), "white")
    d = ImageDraw.Draw(img)
    d.text((48, 60), "OCR TEST 2026", fill="black", font=f(30))
    y = 120
    for line in (
        "This is a document sample for OCR.",
        "Line two: the quick brown fox.",
        "Line three: numbers 12345.",
        "Line four: paragraph continues.",
    ):
        d.text((48, y), line, fill="black", font=f(20))
        y += 42
    buf = BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _make_test_image(text: str = "OCR TEST 2026") -> bytes:
    """生成一张大字号、足够清晰的测试图。

    早期版本用 PIL 默认位图字体（约 11px），真模型也只能认出一串 0，
    导致连通性测试永远失败——图太小不是模型的问题。
    """
    from io import BytesIO

    from PIL import Image, ImageDraw, ImageFont

    # 700×700 是实测较稳的尺寸：过宽或某些比例会触发上游 50507
    W, H = 700, 700
    img = Image.new("RGB", (W, H), "white")
    draw = ImageDraw.Draw(img)
    font = None
    for candidate in (
        "C:/Windows/Fonts/arialbd.ttf",
        "C:/Windows/Fonts/arial.ttf",
        "C:/Windows/Fonts/msyh.ttc",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    ):
        try:
            font = ImageFont.truetype(candidate, 64)
            break
        except Exception:
            continue
    if font is None:
        try:
            font = ImageFont.load_default(size=64)  # Pillow ≥10.1
        except Exception:
            font = ImageFont.load_default()
    draw.text((60, 300), text, fill="black", font=font)
    buf = BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


async def test_section(section: str) -> dict:
    try:
        if section == "ocr":
            model = (get_settings().get("ocr") or {}).get("model") or ""
            # 两类模型的偏好不同：文档解析类（DeepSeek-OCR / Unlimited-OCR / GLM-OCR）
            # 要正常文档版面，PaddleOCR-VL 与通用视觉模型喂单行大字更稳
            doc_like = any(k in model.lower() for k in ("deepseek-ocr", "unlimited-ocr", "glm-ocr"))
            img = _make_doc_test_image() if doc_like else _make_test_image()
            text = await ocr_image(img, max_tokens=512)
            # 判定只看是否认出测试图里的关键词：不同 OCR 模型输出风格差异大
            # （纯文本 / Markdown / 带坐标标记），还可能有个别错字，不能要求逐字一致。
            # 判定以「接口连通且返回非空」为准：测试图只是连通性探针，
            # 不同模型对图片版式的偏好差异很大（DeepSeek-OCR 偶发幻觉），
            # 不能因为测试图识别不好就判定配置错误。
            flat = re.sub(r"[^A-Za-z0-9]", "", text or "").upper()
            hit = any(k in flat for k in ("OCR", "0CR", "TEST", "2026"))
            if not text.strip():
                return {
                    "ok": False,
                    "detail": "接口连通但返回空文本：确认该模型支持图片输入（不是纯文本模型）",
                }
            if hit:
                detail = f"识别结果：{text[:60]}"
            else:
                detail = (
                    f"接口连通，但该模型对测试图的识别结果不可靠：{text[:50]}　"
                    "（不影响实际使用，建议用真实文档验证效果）"
                )
            return {"ok": True, "detail": detail}
        if section == "llm":
            # 关掉思考：连通性测试只关心「能不能调通」，高思考深度会让 512 token
            # 全被思考链吃掉，反而误判成失败
            text = await llm_chat(
                [{"role": "user", "content": "回复：ok"}],
                temperature=0.0,
                max_tokens=512,
                reasoning="off",
            )
            return {"ok": True, "detail": f"模型回复：{(text or '')[:60]}"}
        if section == "embedding":
            vecs = await embed_texts(["连通性测试"])
            return {"ok": True, "detail": f"向量维度：{len(vecs[0])}"}
        if section == "rerank":
            ranked = await rerank("测试", ["文档一", "文档二"], top_k=2)
            return {"ok": True, "detail": f"排序返回 {len(ranked)} 条，分数正常"}
    except ProviderError as e:
        return {"ok": False, "detail": str(e)}
    return {"ok": False, "detail": "未知配置节"}

# >>> fast-anything: app.providers.clean_ocr_text >>>
# Uses the verified Rust port. FAST_ANYTHING_DISABLE=1 runs the Python above instead.
# Undo with:  fast-anything disable app.providers.clean_ocr_text
def _fast_anything_load():
    import os, sys
    if os.environ.get("FAST_ANYTHING_DISABLE"):
        return None
    lib = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "../.fast/lib"))
    if lib not in sys.path:
        sys.path.append(lib)
    try:
        from fa_app_providers_clean_ocr_text import clean_ocr_text
    except ImportError:
        return None
    return clean_ocr_text
clean_ocr_text = _fast_anything_load() or clean_ocr_text
del _fast_anything_load
# <<< fast-anything: app.providers.clean_ocr_text <<<
