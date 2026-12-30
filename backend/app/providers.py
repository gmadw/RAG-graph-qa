
import asyncio
import json
import re
import weakref

import httpx

from .config import get_settings
from . import redaction

TIMEOUT = httpx.Timeout(120.0, connect=15.0)


class ProviderError(Exception):
    pass







_HTTP_CLIENTS = {}


def shared_http_client() -> httpx.AsyncClient:

    loop = asyncio.get_running_loop()
    entry = _HTTP_CLIENTS.get(id(loop))
    if entry:
        client, loop_ref = entry
        if loop_ref() is not None and not client.is_closed:
            return client
        _HTTP_CLIENTS.pop(id(loop), None)
    client = httpx.AsyncClient(
        timeout=None,
        limits=httpx.Limits(max_connections=32, max_keepalive_connections=16),
    )
    _HTTP_CLIENTS[id(loop)] = (client, weakref.ref(loop))
    if len(_HTTP_CLIENTS) > 8:
        for k in [k for k, (_c, lr) in _HTTP_CLIENTS.items() if lr() is None]:
            _HTTP_CLIENTS.pop(k, None)
    return client


_ENDPOINT_TAILS = ("/chat/completions", "/embeddings", "/rerank", "/completions")


def normalize_base_url(url: str) -> str:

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








_REASONING_KEYS = ("reasoning_content", "reasoning", "thinking", "thought")
_THINK_OPEN = "<think>"
_THINK_CLOSE = "</think>"


def _split_delta(choice: dict) -> tuple[str, str]:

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

    m = m.rsplit("/", 1)[-1]
    for keys, ctx in _KNOWN_CONTEXT:
        for key in keys:
            if m == key or m.startswith(key + "-"):
                return ctx
    return 0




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

    m = (model_id or "").strip().lower()
    for kind, pattern in _MODEL_KIND_PATTERNS:
        if pattern.search(m):
            return kind
    return "llm"


def filter_models_by_section(models: list, section: str) -> list:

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
        "context_source": source,
        "owned_by": str(item.get("owned_by") or item.get("publisher") or "")[:60],
    }


async def _fill_ollama_context(base_url: str, models: list) -> None:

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
    except Exception:
        return


async def list_models(section: str = "llm") -> dict:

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










_REASONING_LEVELS = ("off", "minimal", "low", "medium", "high")
_THINKING_BUDGET = {"minimal": 1024, "low": 2048, "medium": 6144, "high": 16384}
_PROTOCOLS = ("auto", "effort", "openrouter", "qwen", "thinking", "none")

_REASONING_PAYLOAD_KEYS = (
    "reasoning_effort", "reasoning", "thinking", "enable_thinking", "thinking_budget",
)


def _is_native_openai_reasoning_model(model: str) -> bool:

    return bool(re.match(r"^(o[1-9](?:\b|[-.])|gpt-5)", (model or "").strip().lower()))


def _max_tokens_field(model: str) -> str:
    return "max_completion_tokens" if _is_native_openai_reasoning_model(model) else "max_tokens"


def reasoning_protocol(conf: dict) -> str:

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
        return "effort"
    if _is_native_openai_reasoning_model(model) or model.startswith("gemini"):
        return "effort"
    if model.startswith(("qwen3", "qwen-3", "qwq")):
        return "qwen"
    return "none"


def reasoning_params(conf: dict, level: str) -> dict:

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

    if level == "off":
        return {"reasoning_effort": "minimal"} if model.startswith("gpt-5") else {}
    return {"reasoning_effort": "low" if level == "minimal" else level}


def _strip_reasoning(payload: dict) -> dict:
    return {k: v for k, v in payload.items() if k not in _REASONING_PAYLOAD_KEYS}


def _has_reasoning(payload: dict) -> bool:
    return any(k in payload for k in _REASONING_PAYLOAD_KEYS)


def context_window_tokens(llm_cfg: dict) -> int:

    return _as_int((llm_cfg or {}).get("context_length"))


def context_budget_chars(cfg: dict, *, web: bool = False) -> int:

    legacy = 9000 if web else 6000
    window = context_window_tokens((cfg or {}).get("llm") or {})
    if window <= 0:
        return legacy
    return int(min(max(int(window * 0.45), legacy), 400000))


def _derive_max_tokens(extra: dict) -> int:

    native = _as_int((extra or {}).get("max_output_tokens"))
    if native:
        return int(min(native, 131072))
    ctx = _as_int((extra or {}).get("context_length"))
    if ctx <= 0:
        return 4096
    return int(min(max(int(ctx * 0.25), 2048), 65536))


def _default_max_tokens(conf: dict) -> int:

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
        return _derive_max_tokens(extra)
    return v


def _max_continuations(conf: dict) -> int:

    try:
        v = int((conf.get("extra") or {}).get("max_continuations"))
    except (TypeError, ValueError):
        v = 4
    return max(0, min(v, 10))


def _merge_usage(acc: dict | None, u: dict | None) -> dict | None:

    if not u:
        return acc
    if not acc:
        return dict(u)
    out = dict(acc)
    for k in ("prompt_tokens", "completion_tokens", "total_tokens", "reasoning_tokens"):
        out[k] = int(acc.get(k) or 0) + int(u.get(k) or 0)

    out["estimated"] = bool(acc.get("estimated")) or bool(u.get("estimated"))
    return out


def estimate_tokens(text: str) -> int:

    if not text:
        return 0
    cjk = sum(1 for ch in text if "\u3400" <= ch <= "\u9fff")
    return max(1, round(cjk + (len(text) - cjk) / 4))


def estimate_messages_tokens(messages) -> int:

    return sum(
        estimate_tokens(m.get("content") or "")
        for m in (messages or []) if isinstance(m, dict)
    )


def _norm_usage(u) -> dict | None:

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

    conf = _conf(section)
    if max_tokens is None:
        max_tokens = _default_max_tokens(conf)
    temperature = 0.3 if temperature is None else temperature
    extra = conf.get("extra") or {}
    level = extra.get("reasoning_level") if reasoning is None else reasoning
    rparams = reasoning_params(conf, level or "")
    if redaction.enabled():
        messages = [
            {**m, "content": redaction.redact_text(str(m.get("content") or ""), "strict")}
            if isinstance(m, dict) else m
            for m in messages
        ]
    payload = {
        "model": conf["model"],
        "messages": messages,
        "stream": stream,
    }

    if not _is_native_openai_reasoning_model(conf["model"]):
        payload["temperature"] = temperature

    budget = _as_int((rparams.get("thinking") or {}).get("budget_tokens"))
    if budget and (not max_tokens or max_tokens <= budget):
        max_tokens = budget + 2048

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

            think = _ThinkFilter()
            round_text = []
            round_usage = None
            finish_reason = ""
            failure = None
            try:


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





                                    round_usage = u
                                    out_usage = _merge_usage(total_usage, round_usage)
                            if piece or out_usage:
                                yield piece, out_usage
                        tail = think.finish()
                        reasoning_chars += think.skipped
                        if tail:
                            round_text.append(tail)
                            emitted = True
                            yield tail, None
                    break
            except ProviderError as e:
                failure = e
            except httpx.HTTPError as e:
                failure = ProviderError(f"LLM 流式网络错误：{e}")


            total_usage = _merge_usage(total_usage, round_usage)
            content_parts.extend(round_text)
            if failure is not None:


                if content_parts:
                    break
                raise failure
            truncated = finish_reason in ("length", "max_tokens")
            has_body = bool("".join(content_parts).strip())
            if attempt >= rounds_left or (not truncated and has_body):
                break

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

    for open_c, close_c in (("[", "]"), ("{", "}")):
        i, j = t.find(open_c), t.rfind(close_c)
        if i != -1 and j > i:
            try:
                return json.loads(t[i : j + 1])
            except Exception:
                continue
    return None




async def embed_texts(texts: list, return_usage: bool = False):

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




async def rerank(query: str, texts: list, top_k: int = None):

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




_LAYOUT_PREFIX = re.compile(r"^\s*[a-zA-Z_]+ \[\s*\d+\s*,\s*\d+\s*,\s*\d+\s*,\s*\d+\s*\]\s*")







_LAYOUT_BLOCK = re.compile(r"<BLOCK>\s*[a-zA-Z_]+\s*\[[^\]]*\]\s*(?:<FORK>\s*)?")
_LAYOUT_TAG = re.compile(r"</?(?:PAGE|BLOCK|FORK|MERGE|DOC|LINE|REGION)\s*>")






_REPEAT_UNIT = re.compile(r"(.{1,4}?)(?:\s*\1){4,}")




_MATH_TEXT = re.compile(r"\\text\{([^{}]*)\}")
_MATH_DELIM = re.compile(r"\$+")


def _strip_layout_tags(text: str) -> str:
    text = text or ""

    if _LAYOUT_BLOCK.search(text) or _LAYOUT_TAG.search(text):
        text = _LAYOUT_BLOCK.sub(" ", text)
        text = _LAYOUT_TAG.sub(" ", text)

        text = "\n".join(ln.strip() for ln in text.splitlines() if ln.strip())
    lines = text.splitlines()

    if sum(1 for ln in lines if _LAYOUT_PREFIX.match(ln)) < 2:
        return text.strip()
    out = []
    for ln in lines:
        m = _LAYOUT_PREFIX.match(ln)
        if m:
            rest = ln[m.end() :].strip()
            if rest:
                out.append(rest)
            continue
        out.append(ln)
    return "\n".join(out).strip()


def strip_repeats(text: str) -> str:

    return _REPEAT_UNIT.sub("", text or "")


def is_degenerate_text(text: str, min_cover: float = 0.5) -> bool:

    clean = re.sub(r"\s+", "", text or "")
    if len(clean) < 20:
        return False
    m = _REPEAT_UNIT.search(clean)
    if not m:
        return False
    return (m.end() - m.start()) >= len(clean) * min_cover


def clean_ocr_text(text: str) -> str:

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

    if prov in ("llama_cpp", "lm_studio"):
        return False
    return ":11434" in (base_url or "")


async def _ocr_openai(url: str, key: str, payload: dict, retries: int) -> str:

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
    if isinstance(content, list):
        content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
    return content or ""


async def _ocr_ollama_native(base_url: str, model: str, image: bytes, prompt: str, max_tokens: int) -> str:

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


    text = re.sub(r"<\|/?grounding\|>", "", text or "")
    return clean_ocr_text(text)




def _make_doc_test_image() -> bytes:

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

    from io import BytesIO

    from PIL import Image, ImageDraw, ImageFont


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
            font = ImageFont.load_default(size=64)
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


            doc_like = any(k in model.lower() for k in ("deepseek-ocr", "unlimited-ocr", "glm-ocr"))
            img = _make_doc_test_image() if doc_like else _make_test_image()
            text = await ocr_image(img, max_tokens=512)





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

# >>> fast-anything: app.providers.is_degenerate_text >>>
# Uses the verified Rust port. FAST_ANYTHING_DISABLE=1 runs the Python above instead.
# Undo with:  fast-anything disable app.providers.is_degenerate_text
def _fast_anything_load():
    import os, sys
    if os.environ.get("FAST_ANYTHING_DISABLE"):
        return None
    lib = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "../.fast/lib"))
    if lib not in sys.path:
        sys.path.append(lib)
    try:
        from fa_app_providers_is_degenerate_text import is_degenerate_text
    except ImportError:
        return None
    return is_degenerate_text
is_degenerate_text = _fast_anything_load() or is_degenerate_text
del _fast_anything_load
# <<< fast-anything: app.providers.is_degenerate_text <<<

# >>> fast-anything: app.providers.estimate_tokens >>>
# Uses the verified Rust port. FAST_ANYTHING_DISABLE=1 runs the Python above instead.
# Undo with:  fast-anything disable app.providers.estimate_tokens
def _fast_anything_load():
    import os, sys
    if os.environ.get("FAST_ANYTHING_DISABLE"):
        return None
    lib = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "../.fast/lib"))
    if lib not in sys.path:
        sys.path.append(lib)
    try:
        from fa_app_providers_estimate_tokens import estimate_tokens
    except ImportError:
        return None
    return estimate_tokens
estimate_tokens = _fast_anything_load() or estimate_tokens
del _fast_anything_load
# <<< fast-anything: app.providers.estimate_tokens <<<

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
