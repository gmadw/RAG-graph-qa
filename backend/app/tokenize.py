"""中英混排词法分词：CJK 重叠 bigram + ASCII 词，供 FTS5 索引与查询共用。"""

import re
import unicodedata

_CJK = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]+")
_ASCII = re.compile(r"[a-z0-9_]+")


def zh_tokens(text) -> list[str]:
    s = unicodedata.normalize("NFKC", str(text or "")).lower()
    out = []
    for seg in _CJK.findall(s):
        if len(seg) == 1:
            out.append(seg)
        else:
            out.extend(seg[i:i + 2] for i in range(len(seg) - 1))
    out.extend(_ASCII.findall(s))
    return out


def fts_tokens(text) -> str:
    """去重后空格拼接，供写入 chunks_fts.tokens。"""
    return " ".join(dict.fromkeys(zh_tokens(text)))


def fts_query(text, max_terms: int = 40) -> str:
    """查询表达式：每个 token 用双引号包裹，词间 OR，防 FTS 语法注入。"""
    toks = list(dict.fromkeys(zh_tokens(text)))[:max_terms]
    return " OR ".join('"' + t.replace('"', '""') + '"' for t in toks)
