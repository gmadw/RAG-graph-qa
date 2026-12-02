#!/usr/bin/env python3
"""代表性 CPU 负载：模拟「批量入库 + 连续问答」的服务端计算部分（不含模型/网络 I/O）。

用途：给 fast-anything 做热点扫描与前后对比的基准负载。
  python scripts/perf_workload.py            # 默认规模，约 20~40s
  python scripts/perf_workload.py --scale 2  # 放大一倍

不写用户数据库：把 backend/data/app.db 复制到临时目录，通过 RAG_DATA_DIR 隔离。
"""
import argparse
import os
import random
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

BACKEND = Path(__file__).resolve().parent
if not (BACKEND / "app").is_dir():
    BACKEND = BACKEND.parent
sys.path.insert(0, str(BACKEND))


def prepare_data_dir() -> Path:
    tmp = Path(tempfile.mkdtemp(prefix="rag_perf_"))
    src = BACKEND / "data" / "app.db"
    if src.exists():
        shutil.copy2(src, tmp / "app.db")
    os.environ["RAG_DATA_DIR"] = str(tmp)
    return tmp


def load_corpus(tmp: Path) -> list:
    db_path = tmp / "app.db"
    if not db_path.exists():
        raise SystemExit("找不到 backend/data/app.db：请先准备一个含分块数据的库")
    conn = sqlite3.connect(str(db_path))
    rows = [r[0] for r in conn.execute("SELECT text FROM chunks WHERE text IS NOT NULL")]
    docs = [r[0] for r in conn.execute("SELECT filename FROM documents")]
    notes = [
        (r[0] or "", r[1] or "")
        for r in conn.execute("SELECT filename, note_title FROM documents")
    ] if _has_col(conn, "documents", "note_title") else []
    conn.close()
    if not rows:
        raise SystemExit("库中没有分块文本，无法构造负载")
    return rows, docs, notes


def _has_col(conn, table, col) -> bool:
    try:
        return any(r[1] == col for r in conn.execute(f"PRAGMA table_info({table})"))
    except Exception:
        return False


def build_docs(chunks: list, count: int, chars: int) -> list:
    """把真实分块拼成接近单本书规模的文档文本，并混入真实 OCR 噪声。"""
    random.seed(7)
    out = []
    for i in range(count):
        parts, size = [], 0
        while size < chars:
            c = chunks[(i * 7 + len(parts) * 13) % len(chunks)]
            parts.append(c)
            size += len(c) + 2
        text = "\n\n".join(parts)
        # 约 1/8 的页是 OCR 复读/版式噪声页（真实扫描件的常见比例）
        if i % 8 == 0:
            text = (
                "<BLOCK>image[1,2,3,4]<FORK>"
                + text[: chars // 3]
                + ("麻麻麻" * 120)
                + " $ \\text{ふ} $ $ \\text{ふ} $ " * 40
            )
        out.append(text)
    return out


def build_note_text(chunks: list, needle: str) -> str:
    body = "\n\n".join(chunks[::11])[:4000]
    return (
        "---\ntitle: " + needle + "\ntags: [知识库, 测试]\n---\n\n"
        + "# " + needle + "\n\n"
        + "引用：[[" + needle + "]]、[[道德经]]、[[礼记|礼]]\n"
        + "#笔记 #知识图谱 #索引\n\n" + body + "\n"
    )


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--scale", type=float, default=1.0, help="负载放大倍数")
    ap.add_argument("--seed", type=int, default=7)
    args = ap.parse_args()
    random.seed(args.seed)

    tmp = prepare_data_dir()

    from app import db, documents, notes, providers, rag, graph_context as gc
    import networkx as nx

    chunks, doc_names, note_rows = load_corpus(tmp)
    doc_chars = 80000
    doc_count = int(400 * args.scale)
    docs = build_docs(chunks, doc_count, doc_chars)

    # ---------- 阶段 1：批量入库（解析后清洗 → 分块 → 分块级质检 → 笔记解析） ----------
    total_chunks = 0
    for i, text in enumerate(docs):
        cleaned = providers.clean_ocr_text(text)
        pieces = documents.chunk_text(cleaned)
        total_chunks += len(pieces)
        for c in pieces:
            if providers.is_degenerate_text(c):
                continue
            providers.estimate_tokens(c)
        if i % 5 == 0:
            note_text = build_note_text(chunks, doc_names[i % max(1, len(doc_names))] if doc_names else "笔记")
            _fm, body = notes.parse_frontmatter(note_text)
            notes.extract_links(body)
            notes.extract_tags(body)

    # ---------- 阶段 2：连续问答（上下文预算、融合排序、图谱解读） ----------
    entities = db.get_conn().execute("SELECT id, name, type FROM entities").fetchall()
    rels = db.get_conn().execute(
        "SELECT head_id, tail_id, relation, chunk_id, kind, inferred FROM relations"
    ).fetchall()
    names = {r["id"]: r["name"] for r in entities}
    edges = [dict(r) for r in rels]
    G = gc._build_digraph(edges)
    seeds_pool = [r["id"] for r in entities] or []

    q_count = int(120 * args.scale) + 1
    for q in range(q_count):
        picked = [chunks[(q * 17 + k * 3) % len(chunks)] for k in range(14)]
        context = rag.build_context(
            [{"text": t, "score": 0.5, "doc_id": 1, "chunk_id": k} for k, t in enumerate(picked)],
            {}, max_chars=8000,
        )
        messages = [
            {"role": "system", "content": rag.SYSTEM_PROMPT},
            {"role": "user", "content": context + "\n\n问题：" + picked[0][:40]},
        ]
        providers.estimate_messages_tokens(messages)
        providers.context_budget_chars({"llm": {"context_length": 8192}})
        rag._rrf_merge([
            [{"chunk_id": k, "score": 0.9 - k * 0.01} for k in range(20)],
            [{"chunk_id": 30 + k, "score": 0.8 - k * 0.01} for k in range(20)],
            [{"chunk_id": 50 + k, "score": 0.7 - k * 0.01} for k in range(20)],
        ])
        if seeds_pool:
            seeds = {seeds_pool[(q + k) % len(seeds_pool)] for k in range(2)}
            paths = gc._relation_paths(G, seeds, names)
            gc._communities(G, names, seeds)
            gc._render([names.get(s, "?") for s in seeds], [], paths, [], "", {})

    print(f"[workload] docs={len(docs)} chars/篇={doc_chars} chunks={total_chunks} queries={q_count}")


if __name__ == "__main__":
    main()
