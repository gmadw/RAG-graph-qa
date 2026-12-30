#!/usr/bin/env python3
"""回填存量分块的 char_start/char_end/page_no 与 document_texts（幂等，不触发 OCR）。"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app import db, documents  # noqa: E402


def backfill(kb_id: int | None = None, verbose: bool = True) -> dict:
    db.init_db()
    sql = (
        "SELECT d.id, d.filename, d.kb_id FROM documents d WHERE "
        "EXISTS (SELECT 1 FROM chunks c WHERE c.doc_id=d.id AND c.char_start<0)"
    )
    params = ()
    if kb_id is not None:
        sql += " AND d.kb_id=?"
        params = (kb_id,)
    docs = db.get_conn().execute(sql + " ORDER BY d.id", params).fetchall()
    updated_docs, updated_chunks, skipped = 0, 0, []
    for d in docs:
        did = d["id"]
        body = (db.get_document_text(did) or {}).get("text") or ""
        if not body.strip():
            doc = db.get_document(did)
            if doc:
                path = db.resolve_document_path(doc)
                if path.is_file():
                    try:
                        body = documents.normalize_body(documents.extract_text(path))
                    except Exception:
                        body = ""
        if not body.strip():
            skipped.append({"doc_id": did, "filename": d["filename"],
                            "reason": "纯扫描件或无文字层，已跳过（不触发 OCR）"})
            continue
        db.upsert_document_text(did, body)
        chunks = db.get_conn().execute(
            "SELECT id, text FROM chunks WHERE doc_id=? ORDER BY chunk_index, id", (did,)
        ).fetchall()
        spans = documents.locate_chunks(body, [r["text"] or "" for r in chunks])
        with db.write_lock:
            conn = db.get_conn()
            for c, (cs, ce, pno) in zip(chunks, spans):
                conn.execute(
                    "UPDATE chunks SET char_start=?, char_end=?, page_no=? WHERE id=?",
                    (cs, ce, pno, c["id"]),
                )
                updated_chunks += 1
            conn.commit()
        updated_docs += 1
    result = {"docs": updated_docs, "chunks": updated_chunks, "skipped": skipped}
    if verbose:
        print(f"偏移回填完成：{updated_docs} 篇文档 / {updated_chunks} 个分块；跳过 {len(skipped)} 篇")
        for s in skipped:
            print(f"  [警告] 文档 #{s['doc_id']} {s['filename']}：{s['reason']}")
    return result


def main():
    parser = argparse.ArgumentParser(description="回填存量分块偏移与页码")
    parser.add_argument("--kb", type=int, default=None)
    args = parser.parse_args()
    backfill(args.kb)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
