"""向量检索：内存矩阵 + cosine 相似度（中小规模知识库零额外依赖）。"""
import asyncio

import numpy as np
from . import db
from .config import get_settings, embed_tag

_ZERO_USAGE = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "estimated": False}


async def embed_query(query: str):
    """查询向量化，返回 (向量, usage)。"""
    from .providers import embed_texts
    vecs, usage = await embed_texts([query], return_usage=True)
    return np.asarray(vecs[0], dtype=np.float32), usage


async def vector_search(query: str, top_k: int = 6, kb_id: int = None):
    """返回 ([{chunk_id, doc_id, text, score}], 向量模型签名, usage)，按 cosine 降序。
    指定 kb_id 时仅在该知识库的文档分块中检索。"""
    cfg = get_settings()
    tag = embed_tag(cfg)
    # 缓存未命中时要读全表 BLOB 并拼装矩阵（2 万分块约 80ms+），矩阵乘也是
    # CPU 密集操作；放进线程池，避免整个 uvicorn 事件循环被单次检索卡住。
    ids, texts, docs, mat = await asyncio.to_thread(db.all_vectors, tag, kb_id)
    # ids 是 numpy.ndarray（缓存命中）或 list（空库）。不能用 `not ids`：
    # 元素数 > 1 的数组无法隐式转 bool，会抛 ValueError 并中断整个问答流程。
    if mat is None or len(ids) == 0:
        return [], tag, dict(_ZERO_USAGE)
    qvec, eusage = await embed_query(query)

    def _rank():
        qn = np.linalg.norm(qvec) + 1e-10
        matn = np.linalg.norm(mat, axis=1) + 1e-10
        sims = (mat @ qvec) / (matn * qn)
        order = np.argsort(-sims)[:top_k]
        return [
            {
                "chunk_id": int(ids[i]),
                "doc_id": int(docs[i]),
                "text": texts[i],
                "score": float(sims[i]),
            }
            for i in order
        ]

    return await asyncio.to_thread(_rank), tag, eusage
