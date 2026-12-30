
import asyncio

import numpy as np
from . import db
from .config import get_settings, active_embed_tag

_ZERO_USAGE = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "estimated": False}


async def embed_query(query: str):

    from .providers import embed_texts
    vecs, usage = await embed_texts([query], return_usage=True)
    return np.asarray(vecs[0], dtype=np.float32), usage


async def vector_search(query: str, top_k: int = 6, kb_id: int = None, scope=None):

    cfg = get_settings()
    from . import authz, policy
    policy.egress_check(
        policy.max_sensitivity_for_scope(authz.narrow_scope(scope, kb_id)),
        section="embedding", cfg=cfg,
    )
    tag = active_embed_tag(cfg)


    ids, texts, docs, mat = await asyncio.to_thread(db.all_vectors, tag, kb_id, scope)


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
