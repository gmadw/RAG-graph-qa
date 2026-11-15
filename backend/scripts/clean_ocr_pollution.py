"""一次性维护脚本：清洗已入库分块中的 OCR 污染。

修复两类历史数据（均由 PaddleOCR-VL 1.5 输出未清洗导致）：
1. 标签式版面标记：<BLOCK>text[x, y, x, y]<FORK>、<PAGE>、<MERGE> 残留在分块文本里；
2. 复读幻觉页：'.1.1.1…'、'麻麻麻…' 这类 VLM 在噪点页上的退化输出。

处理策略：先按 app.providers.clean_ocr_text 清洗文本——清洗后为空的块
（纯坐标块、纯复读块）直接删除，其余原地更新文本。向量保持不动：
嵌入时虽含噪音，但语义主体不变，不重新调用 Embedding 接口。
若想得到与干净文本完全对齐的向量，可在「文档」页对该文档点「重解析」。

用法：
    cd backend && python scripts/clean_ocr_pollution.py

注意：后端进程在运行时缓存了向量矩阵，清洗后需重启服务（或直接重解析）。
"""
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import db  # noqa: E402  复用 DATA_DIR 解析与写锁
from app.providers import clean_ocr_text  # noqa: E402

# 清洗后有效内容少于此字符数的块一并删除：正常分块以 500 字为目标，
# 只剩页码（'1'）或旁注残字（'不言'）的块没有任何检索价值。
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
        # 分块数可能因删除变化，与 documents.chunk_count 保持一致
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
