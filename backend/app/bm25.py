"""SQLite FTS5 词法检索（BM25）：与向量/图谱并列为第三路召回。

索引表 chunks_fts(rowid=chunks.id, tokens)；分词见 tokenize.py。
所有检索均经 authz.doc_filter_sql 在 LIMIT 前下推 SQL 过滤。
"""

from . import authz, db
from .tokenize import fts_query, fts_tokens, zh_tokens

SINGLE_CHAR_LIKE_LIMIT = 50


def index_chunk(conn, chunk_id: int, text: str) -> None:
    tokens = fts_tokens(text)
    if not tokens:
        return
    conn.execute("DELETE FROM chunks_fts WHERE rowid=?", (chunk_id,))
    conn.execute("INSERT INTO chunks_fts(rowid,tokens) VALUES(?,?)", (chunk_id, tokens))


def index_chunks(conn, items) -> int:
    """items: [(chunk_id, text), ...]；调用方负责事务。"""
    count = 0
    for cid, text in items:
        tokens = fts_tokens(text)
        if not tokens:
            continue
        conn.execute("DELETE FROM chunks_fts WHERE rowid=?", (cid,))
        conn.execute("INSERT INTO chunks_fts(rowid,tokens) VALUES(?,?)", (cid, tokens))
        count += 1
    return count


def delete_chunk_ids(conn, chunk_ids) -> None:
    for part in db.in_batches(list(chunk_ids)):
        marks = ",".join("?" for _ in part)
        conn.execute(f"DELETE FROM chunks_fts WHERE rowid IN ({marks})", tuple(part))


def delete_doc_chunks(conn, doc_id: int) -> None:
    conn.execute(
        "DELETE FROM chunks_fts WHERE rowid IN (SELECT id FROM chunks WHERE doc_id=?)",
        (doc_id,),
    )


def backfill_missing(limit: int | None = None) -> int:
    """回填 chunks 中缺失的 FTS 行，幂等。"""
    conn = db.get_conn()
    sql = (
        "SELECT c.id, c.text FROM chunks c WHERE c.id NOT IN (SELECT rowid FROM chunks_fts) "
        "ORDER BY c.id"
    )
    params = ()
    if limit:
        sql += " LIMIT ?"
        params = (limit,)
    rows = conn.execute(sql, params).fetchall()
    if not rows:
        return 0
    with db.write_lock:
        count = index_chunks(conn, [(r["id"], r["text"] or "") for r in rows])
        conn.commit()
    return count


def rebuild_all() -> int:
    """全量重建 FTS 索引，幂等。"""
    conn = db.get_conn()
    with db.write_lock:
        conn.execute("DELETE FROM chunks_fts")
        rows = conn.execute("SELECT id, text FROM chunks ORDER BY id").fetchall()
        count = index_chunks(conn, [(r["id"], r["text"] or "") for r in rows])
        conn.commit()
    return count


def bm25_search(query: str, top_k: int = 20, scope=None) -> list[dict]:
    """返回 [{"chunk_id","doc_id","text","score"}]；空权限返回 []。"""
    s = authz.resolve_scope(scope)
    if not s.kb_ids or not (query or "").strip():
        return []
    tokens = zh_tokens(query)
    if not tokens:
        return []
    conn = db.get_conn()
    cond, params = authz.doc_filter_sql(s, "d")

    # 单字查询：FTS5 unicode61 无法可靠匹配单字 bigram，降级 LIKE（最多 50 条）
    if len(tokens) == 1 and len(tokens[0]) == 1:
        rows = conn.execute(
            "SELECT c.id, c.doc_id, c.text FROM chunks c "
            "JOIN documents d ON d.id=c.doc_id "
            "WHERE c.text LIKE ? ESCAPE '\\' AND " + cond + " AND d.status='done' "
            "LIMIT ?",
            (f"%{db.like_escape(tokens[0])}%", *params, min(top_k, SINGLE_CHAR_LIKE_LIMIT)),
        ).fetchall()
        return [
            {"chunk_id": r["id"], "doc_id": r["doc_id"], "text": r["text"] or "", "score": 1.0}
            for r in rows
        ]

    match = fts_query(query)
    if not match:
        return []
    rows = conn.execute(
        "SELECT c.id, c.doc_id, c.text, -bm25(chunks_fts) AS score FROM chunks_fts "
        "JOIN chunks c ON c.id=chunks_fts.rowid "
        "JOIN documents d ON d.id=c.doc_id "
        "WHERE chunks_fts MATCH ? AND " + cond + " AND d.status='done' "
        "ORDER BY bm25(chunks_fts) LIMIT ?",
        (match, *params, max(1, int(top_k))),
    ).fetchall()
    return [
        {"chunk_id": r["id"], "doc_id": r["doc_id"], "text": r["text"] or "",
         "score": float(r["score"] or 0.0)}
        for r in rows
    ]
