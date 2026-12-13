
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import db
from app.providers import clean_ocr_text



MIN_CONTENT_CHARS = 10


def main():
    conn = db.get_conn()
    docs = {r["id"]: r["filename"] for r in conn.execute("SELECT id, filename FROM documents")}
    rows = conn.execute("SELECT id, doc_id, text FROM chunks").fetchall()

    with db.write_lock:
        deleted, updated = [], 0
        for r in rows:
            cleaned = clean_ocr_text(r["text"])
            if len(re.sub(r"\s", "", cleaned)) < MIN_CONTENT_CHARS:
                deleted.append(r["id"])
                continue
            if cleaned != r["text"]:
                conn.execute("UPDATE chunks SET text=? WHERE id=?", (cleaned, r["id"]))
                updated += 1
        if deleted:
            marks = ",".join("?" * len(deleted))
            conn.execute(f"DELETE FROM chunks WHERE id IN ({marks})", tuple(deleted))

        for doc_id in docs:
            n = conn.execute(
                "SELECT count(*) FROM chunks WHERE doc_id=?", (doc_id,)
            ).fetchone()[0]
            conn.execute("UPDATE documents SET chunk_count=? WHERE id=?", (n, doc_id))
        conn.commit()

    for doc_id, name in docs.items():
        n = conn.execute(
            "SELECT count(*) FROM chunks WHERE doc_id=?", (doc_id,)
        ).fetchone()[0]
        print(f"文档#{doc_id} {name}：现存 {n} 块")
    print(f"共扫描 {len(rows)} 块：原地清洗 {updated} 块，删除纯噪音 {len(deleted)} 块")
    print("如后端正在运行，请重启服务以刷新向量矩阵缓存。")


if __name__ == "__main__":
    main()
