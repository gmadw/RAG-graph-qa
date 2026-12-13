
import os
import sqlite3
import json
import threading
import time
from pathlib import Path


DATA_DIR = Path(os.environ.get("RAG_DATA_DIR") or (Path(__file__).resolve().parent.parent / "data"))
DATA_DIR.mkdir(parents=True, exist_ok=True)
UPLOAD_DIR = DATA_DIR / "uploads"
UPLOAD_DIR.mkdir(exist_ok=True)
DB_PATH = DATA_DIR / "app.db"


def kb_upload_dir(kb_id) -> Path:

    name = f"kb_{kb_id}" if kb_id is not None else "kb_unassigned"
    d = UPLOAD_DIR / name
    d.mkdir(parents=True, exist_ok=True)
    return d


def document_path_for(kb_id, doc_id, filename: str) -> Path:

    return kb_upload_dir(kb_id) / f"{doc_id}_{Path(filename or 'upload').name}"


def document_path(doc) -> Path:

    return document_path_for(doc.get("kb_id"), doc["id"], doc.get("filename"))


def legacy_document_path(doc_or_id, filename: str = None) -> Path:

    if isinstance(doc_or_id, dict):
        doc_id, filename = doc_or_id["id"], doc_or_id.get("filename")
    else:
        doc_id = doc_or_id
    return UPLOAD_DIR / f"{doc_id}_{Path(filename or 'upload').name}"


def resolve_document_path(doc) -> Path:

    source = (doc.get("source_path") or "").strip()
    if source:
        return Path(source)
    path = document_path(doc)
    if path.exists():
        return path
    old = legacy_document_path(doc)
    return old if old.exists() else path


def migrate_legacy_uploads() -> int:

    moved = 0

    rows = get_conn().execute(
        "SELECT id,kb_id,filename FROM documents WHERE COALESCE(source_path,'')=''"
    ).fetchall()
    for row in rows:
        legacy = legacy_document_path(row["id"], row["filename"])
        if not legacy.is_file():
            continue
        target = document_path(dict(row))
        if target.exists():
            continue
        try:
            legacy.replace(target)
            moved += 1
        except OSError:
            continue
    return moved

_local = threading.local()


write_lock = threading.RLock()



_SQLITE_MAX_VARS = 900


MAX_GRAPH_ENTITIES = 400


def in_batches(values, size=_SQLITE_MAX_VARS):
    values = list(values)
    for i in range(0, len(values), size):
        yield values[i:i + size]


def like_escape(s) -> str:

    return str(s or "").replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


SCHEMA = """
CREATE TABLE IF NOT EXISTS knowledge_bases(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  description TEXT DEFAULT '',
  source_dir TEXT DEFAULT '',        -- 文件夹来源的绝对路径，空串表示普通上传型知识库
  created_at REAL
);
CREATE TABLE IF NOT EXISTS documents(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kb_id INTEGER REFERENCES knowledge_bases(id) ON DELETE SET NULL,
  filename TEXT NOT NULL,
  filetype TEXT DEFAULT '',
  size INTEGER DEFAULT 0,
  status TEXT DEFAULT 'pending',      -- pending/processing/done/error
  stage TEXT DEFAULT '',              -- 当前处理阶段描述
  error TEXT DEFAULT '',
  chunk_count INTEGER DEFAULT 0,
  triple_count INTEGER DEFAULT 0,
  embed_tag TEXT DEFAULT '',          -- 向量模型签名（provider/model）
  content_hash TEXT DEFAULT '',       -- 文件内容 SHA256，用于上传去重
  source_path TEXT DEFAULT '',        -- 文件夹来源时的原位绝对路径，空串表示托管副本
  source_mtime REAL DEFAULT 0,        -- 原位文件修改时间，用于增量扫描跳过未变文件
  note_title TEXT DEFAULT '',         -- Obsidian/ Markdown 笔记标题（非笔记为空）
  note_meta TEXT DEFAULT '',          -- 笔记元信息 JSON：aliases/tags/frontmatter
  created_at REAL
);
CREATE TABLE IF NOT EXISTS chunks(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  doc_id INTEGER REFERENCES documents(id) ON DELETE CASCADE,
  chunk_index INTEGER DEFAULT 0,
  text TEXT DEFAULT '',
  vector BLOB,
  embed_tag TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS entities(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT UNIQUE,
  norm TEXT,                          -- 归一化名称（小写去空白）用于合并
  type TEXT DEFAULT '',
  description TEXT DEFAULT '',
  mention_count INTEGER DEFAULT 1
);
CREATE TABLE IF NOT EXISTS relations(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  head_id INTEGER REFERENCES entities(id) ON DELETE CASCADE,
  tail_id INTEGER REFERENCES entities(id) ON DELETE CASCADE,
  relation TEXT DEFAULT '',
  chunk_id INTEGER,
  doc_id INTEGER,
  inferred INTEGER DEFAULT 0,         -- 1 表示图谱补全推断出的关系（非原文直述）
  kind TEXT DEFAULT 'extracted'       -- extracted 抽取 / inferred 推断 / wikilink 笔记双链
);
CREATE TABLE IF NOT EXISTS note_links(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  src_doc_id INTEGER REFERENCES documents(id) ON DELETE CASCADE,
  dst_title TEXT DEFAULT '',          -- 原始链接目标（不含锚点与展示文本）
  dst_norm TEXT DEFAULT '',           -- 归一化目标（小写去空白），用于跨笔记解析
  dst_doc_id INTEGER,                 -- 解析到的目标笔记文档 id，NULL 表示尚未创建
  kind TEXT DEFAULT 'wikilink',       -- wikilink 普通链接 / embed 嵌入
  anchor TEXT DEFAULT '',             -- [[笔记#标题]] 的锚点
  display TEXT DEFAULT '',            -- [[笔记|展示文本]] 的展示文本
  context TEXT DEFAULT '',            -- 链接所在段落（反链接引文，回答时作为上下文）
  line_no INTEGER DEFAULT 0,
  created_at REAL
);
CREATE TABLE IF NOT EXISTS feedback(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  chat_id INTEGER,
  message_id INTEGER,
  chunk_id INTEGER,
  query TEXT DEFAULT '',
  vote INTEGER DEFAULT 0,             -- 1 赞 / -1 踩
  created_at REAL
);
CREATE TABLE IF NOT EXISTS entity_aliases(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  entity_id INTEGER REFERENCES entities(id) ON DELETE CASCADE,
  alias TEXT NOT NULL,
  norm TEXT,                          -- 归一化别名（小写去空白）用于匹配
  UNIQUE(entity_id, alias)
);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS chats(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kb_id INTEGER REFERENCES knowledge_bases(id) ON DELETE SET NULL,
  title TEXT DEFAULT '新对话',
  created_at REAL
);
CREATE TABLE IF NOT EXISTS messages(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  chat_id INTEGER REFERENCES chats(id) ON DELETE CASCADE,
  role TEXT,
  content TEXT DEFAULT '',
  refs TEXT DEFAULT '[]',
  stats TEXT DEFAULT '',              -- 模型用量统计 JSON（token/速率），空串表示无
  created_at REAL
);
CREATE INDEX IF NOT EXISTS idx_chunks_doc ON chunks(doc_id);
CREATE INDEX IF NOT EXISTS idx_documents_hash ON documents(content_hash);
CREATE INDEX IF NOT EXISTS idx_documents_kb ON documents(kb_id);
CREATE INDEX IF NOT EXISTS idx_chats_kb ON chats(kb_id);
CREATE INDEX IF NOT EXISTS idx_entities_norm ON entities(norm);
CREATE INDEX IF NOT EXISTS idx_aliases_norm ON entity_aliases(norm);
CREATE INDEX IF NOT EXISTS idx_relations_head ON relations(head_id);
CREATE INDEX IF NOT EXISTS idx_relations_tail ON relations(tail_id);
CREATE INDEX IF NOT EXISTS idx_relations_doc ON relations(doc_id);
CREATE INDEX IF NOT EXISTS idx_note_links_src ON note_links(src_doc_id);
CREATE INDEX IF NOT EXISTS idx_note_links_dst ON note_links(dst_doc_id);
CREATE INDEX IF NOT EXISTS idx_note_links_norm ON note_links(dst_norm);
CREATE INDEX IF NOT EXISTS idx_messages_chat ON messages(chat_id);
-- 高频检索条件补索引：all_vectors 按 embed_tag 过滤、反馈聚合、笔记元数据查询
CREATE INDEX IF NOT EXISTS idx_chunks_tag ON chunks(embed_tag, doc_id);
CREATE INDEX IF NOT EXISTS idx_chunks_doc_idx ON chunks(doc_id, chunk_index);
CREATE INDEX IF NOT EXISTS idx_feedback_chunk ON feedback(chunk_id);
CREATE INDEX IF NOT EXISTS idx_feedback_chat ON feedback(chat_id);
CREATE INDEX IF NOT EXISTS idx_feedback_msg ON feedback(message_id);
CREATE INDEX IF NOT EXISTS idx_documents_note_title ON documents(note_title);
CREATE INDEX IF NOT EXISTS idx_documents_hash_kb ON documents(content_hash, kb_id);
CREATE INDEX IF NOT EXISTS idx_relations_kind ON relations(kind);
CREATE INDEX IF NOT EXISTS idx_entities_mentions ON entities(mention_count DESC);
CREATE INDEX IF NOT EXISTS idx_messages_chat_role_id ON messages(chat_id, role, id);
"""


def get_conn() -> sqlite3.Connection:
    conn = getattr(_local, "conn", None)
    if conn is None:
        conn = sqlite3.connect(DB_PATH, check_same_thread=False, timeout=30)
        conn.row_factory = sqlite3.Row


        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=30000")
        _local.conn = conn
    return conn


def init_db():
    with write_lock:
        conn = get_conn()
        conn.execute("PRAGMA journal_mode=WAL")

        _migrate(conn)
        conn.executescript(SCHEMA)
        _seed_default_kb(conn)
        conn.commit()
    moved = migrate_legacy_uploads()
    if moved:
        print(f"[migrate] 已把 {moved} 个历史文档归位到各自知识库目录（uploads/kb_*）")


def _migrate(conn):

    tables = {r["name"] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'"
    ).fetchall()}
    if "documents" in tables:
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(documents)").fetchall()}
        if "content_hash" not in cols:
            conn.execute("ALTER TABLE documents ADD COLUMN content_hash TEXT DEFAULT ''")
        if "kb_id" not in cols:
            conn.execute("ALTER TABLE documents ADD COLUMN kb_id INTEGER")
        if "note_title" not in cols:
            conn.execute("ALTER TABLE documents ADD COLUMN note_title TEXT DEFAULT ''")
        if "note_meta" not in cols:
            conn.execute("ALTER TABLE documents ADD COLUMN note_meta TEXT DEFAULT ''")
        if "source_path" not in cols:
            conn.execute("ALTER TABLE documents ADD COLUMN source_path TEXT DEFAULT ''")
        if "source_mtime" not in cols:
            conn.execute("ALTER TABLE documents ADD COLUMN source_mtime REAL DEFAULT 0")
    if "knowledge_bases" in tables:
        kcols = {r["name"] for r in conn.execute("PRAGMA table_info(knowledge_bases)").fetchall()}
        if "source_dir" not in kcols:
            conn.execute("ALTER TABLE knowledge_bases ADD COLUMN source_dir TEXT DEFAULT ''")
    if "relations" in tables:
        rcols = {r["name"] for r in conn.execute("PRAGMA table_info(relations)").fetchall()}
        if "inferred" not in rcols:
            conn.execute("ALTER TABLE relations ADD COLUMN inferred INTEGER DEFAULT 0")
        if "kind" not in rcols:
            conn.execute("ALTER TABLE relations ADD COLUMN kind TEXT DEFAULT 'extracted'")
    if "chats" in tables:
        ccols = {r["name"] for r in conn.execute("PRAGMA table_info(chats)").fetchall()}
        if "kb_id" not in ccols:
            conn.execute("ALTER TABLE chats ADD COLUMN kb_id INTEGER")
    if "messages" in tables:
        mcols = {r["name"] for r in conn.execute("PRAGMA table_info(messages)").fetchall()}
        if "stats" not in mcols:
            conn.execute("ALTER TABLE messages ADD COLUMN stats TEXT DEFAULT ''")
    conn.commit()


def _seed_default_kb(conn):

    row = conn.execute("SELECT id FROM knowledge_bases ORDER BY id LIMIT 1").fetchone()
    if row is None:
        cur = conn.execute(
            "INSERT INTO knowledge_bases(name,description,created_at) VALUES(?,?,?)",
            ("默认知识库", "系统自动创建，用于归集历史文档", time.time()),
        )
        kb_id = cur.lastrowid
    else:
        kb_id = row["id"]
    conn.execute("UPDATE documents SET kb_id=? WHERE kb_id IS NULL", (kb_id,))
    conn.execute("UPDATE chats SET kb_id=? WHERE kb_id IS NULL", (kb_id,))
    conn.commit()






_settings_invalidators = []


def register_settings_invalidator(fn):
    if fn not in _settings_invalidators:
        _settings_invalidators.append(fn)


def get_setting(key: str, default=None):
    row = get_conn().execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    if row is None:
        return default
    try:
        return json.loads(row["value"])
    except Exception:
        return default


def set_setting(key: str, value):
    with write_lock:
        conn = get_conn()
        conn.execute(
            "INSERT INTO settings(key,value) VALUES(?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, json.dumps(value, ensure_ascii=False)),
        )
        conn.commit()
    if key == "settings":
        for fn in list(_settings_invalidators):
            try:
                fn()
            except Exception:
                pass




def create_kb(name: str, description: str = "", source_dir: str = "") -> int:
    with write_lock:
        conn = get_conn()
        cur = conn.execute(
            "INSERT INTO knowledge_bases(name,description,source_dir,created_at) VALUES(?,?,?,?)",
            ((name or "未命名知识库").strip()[:60], (description or "").strip()[:200],
             (source_dir or "").strip(), time.time()),
        )
        conn.commit()
        return cur.lastrowid


def get_kb(kb_id: int):
    row = get_conn().execute("SELECT * FROM knowledge_bases WHERE id=?", (kb_id,)).fetchone()
    return dict(row) if row else None


def kb_exists(kb_id) -> bool:
    if not kb_id:
        return False
    return get_conn().execute(
        "SELECT 1 FROM knowledge_bases WHERE id=?", (kb_id,)
    ).fetchone() is not None


def list_kbs():
    rows = get_conn().execute(
        "SELECT kb.id, kb.name, kb.description, kb.source_dir, kb.created_at, "
        " (SELECT COUNT(*) FROM documents d WHERE d.kb_id=kb.id) AS doc_count, "
        " (SELECT COALESCE(SUM(d.chunk_count),0) FROM documents d WHERE d.kb_id=kb.id) AS chunk_count "
        "FROM knowledge_bases kb ORDER BY kb.id"
    ).fetchall()
    return [dict(r) for r in rows]


def rename_kb(kb_id: int, name: str, description: str = None):
    with write_lock:
        conn = get_conn()
        if description is None:
            conn.execute(
                "UPDATE knowledge_bases SET name=? WHERE id=?",
                ((name or "").strip()[:60], kb_id),
            )
        else:
            conn.execute(
                "UPDATE knowledge_bases SET name=?, description=? WHERE id=?",
                ((name or "").strip()[:60], (description or "").strip()[:200], kb_id),
            )
        conn.commit()


def count_kbs() -> int:
    return get_conn().execute("SELECT COUNT(*) c FROM knowledge_bases").fetchone()["c"]


def delete_kb(kb_id: int) -> int:

    with write_lock:
        conn = get_conn()
        doc_ids = [r["id"] for r in conn.execute(
            "SELECT id FROM documents WHERE kb_id=?", (kb_id,)
        ).fetchall()]
    for did in doc_ids:
        delete_document(did)
    with write_lock:
        conn = get_conn()
        row = conn.execute(
            "SELECT id FROM knowledge_bases WHERE id!=? ORDER BY id LIMIT 1", (kb_id,)
        ).fetchone()
        fallback = row["id"] if row else None
        conn.execute("UPDATE chats SET kb_id=? WHERE kb_id=?", (fallback, kb_id))
        conn.execute("DELETE FROM knowledge_bases WHERE id=?", (kb_id,))
        conn.commit()
    return len(doc_ids)


def entity_ids_in_kb(kb_id) -> set:

    if not kb_id:
        return set()
    rows = get_conn().execute(
        "SELECT DISTINCT head_id AS id FROM relations WHERE doc_id IN "
        "(SELECT id FROM documents WHERE kb_id=?) "
        "UNION SELECT DISTINCT tail_id AS id FROM relations WHERE doc_id IN "
        "(SELECT id FROM documents WHERE kb_id=?)",
        (kb_id, kb_id),
    ).fetchall()
    return {r["id"] for r in rows}




def insert_document(filename: str, filetype: str, size: int, content_hash: str = "",
                    kb_id: int = None, source_path: str = "", source_mtime: float = 0) -> int:
    with write_lock:
        conn = get_conn()
        cur = conn.execute(
            "INSERT INTO documents(kb_id,filename,filetype,size,status,content_hash,"
            "source_path,source_mtime,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
            (kb_id, filename, filetype, size, "pending", content_hash,
             source_path or "", source_mtime or 0, time.time()),
        )
        conn.commit()
    invalidate_search_cache()
    return cur.lastrowid


def find_document_by_hash(content_hash: str, kb_id: int = None):

    if not content_hash:
        return None
    if kb_id is None:
        row = get_conn().execute(
            "SELECT id,filename,status FROM documents WHERE content_hash=? AND status!='error' "
            "ORDER BY id DESC LIMIT 1",
            (content_hash,),
        ).fetchone()
    else:
        row = get_conn().execute(
            "SELECT id,filename,status FROM documents WHERE content_hash=? AND kb_id=? "
            "AND status!='error' ORDER BY id DESC LIMIT 1",
            (content_hash, kb_id),
        ).fetchone()
    return dict(row) if row else None


def update_document(doc_id: int, **fields):
    if not fields:
        return
    cols = ",".join(f"{k}=?" for k in fields)
    with write_lock:
        conn = get_conn()
        conn.execute(f"UPDATE documents SET {cols} WHERE id=?", (*fields.values(), doc_id))
        conn.commit()


    if "kb_id" in fields:
        invalidate_search_cache()


def list_documents(kb_id: int = None):
    if kb_id is None:
        rows = get_conn().execute(
            "SELECT id,kb_id,filename,filetype,size,status,stage,error,chunk_count,triple_count,embed_tag,note_title,source_path,source_mtime,created_at "
            "FROM documents ORDER BY id DESC"
        ).fetchall()
    else:
        rows = get_conn().execute(
            "SELECT id,kb_id,filename,filetype,size,status,stage,error,chunk_count,triple_count,embed_tag,note_title,source_path,source_mtime,created_at "
            "FROM documents WHERE kb_id=? ORDER BY id DESC",
            (kb_id,),
        ).fetchall()
    return [dict(r) for r in rows]


def get_document(doc_id: int):
    row = get_conn().execute("SELECT * FROM documents WHERE id=?", (doc_id,)).fetchone()
    return dict(row) if row else None


def clear_doc_relations(doc_id: int):

    with write_lock:
        conn = get_conn()
        conn.execute("DELETE FROM relations WHERE doc_id=?", (doc_id,))
        conn.execute(


            "DELETE FROM entities WHERE NOT EXISTS "
            "(SELECT 1 FROM relations r WHERE r.head_id=entities.id OR r.tail_id=entities.id)"
        )
        conn.commit()


def reset_document_for_reprocess(doc_id: int):

    with write_lock:
        conn = get_conn()

        conn.execute(
            "DELETE FROM feedback WHERE chunk_id IN (SELECT id FROM chunks WHERE doc_id=?)",
            (doc_id,),
        )
        conn.execute("DELETE FROM chunks WHERE doc_id=?", (doc_id,))
        conn.execute("DELETE FROM relations WHERE doc_id=?", (doc_id,))

        conn.execute("DELETE FROM note_links WHERE src_doc_id=?", (doc_id,))
        conn.execute(


            "DELETE FROM entities WHERE NOT EXISTS "
            "(SELECT 1 FROM relations r WHERE r.head_id=entities.id OR r.tail_id=entities.id)"
        )
        conn.execute(
            "UPDATE documents SET status='pending', stage='', error='', chunk_count=0, "
            "triple_count=0, embed_tag='' WHERE id=?",
            (doc_id,),
        )
        conn.commit()
    invalidate_search_cache()


def delete_document(doc_id: int):
    filename = None
    kb_id = None
    source_path = ""
    with write_lock:
        conn = get_conn()
        row = conn.execute(
            "SELECT kb_id, filename, source_path FROM documents WHERE id=?", (doc_id,)
        ).fetchone()
        filename = row["filename"] if row else None
        kb_id = row["kb_id"] if row else None
        source_path = (row["source_path"] or "") if row else ""
        conn.execute(
            "DELETE FROM feedback WHERE chunk_id IN (SELECT id FROM chunks WHERE doc_id=?)",
            (doc_id,),
        )
        conn.execute("DELETE FROM chunks WHERE doc_id=?", (doc_id,))
        conn.execute("DELETE FROM relations WHERE doc_id=?", (doc_id,))


        conn.execute("DELETE FROM note_links WHERE src_doc_id=?", (doc_id,))
        conn.execute("UPDATE note_links SET dst_doc_id=NULL WHERE dst_doc_id=?", (doc_id,))
        conn.execute(


            "DELETE FROM entities WHERE NOT EXISTS "
            "(SELECT 1 FROM relations r WHERE r.head_id=entities.id OR r.tail_id=entities.id)"
        )
        conn.execute("DELETE FROM documents WHERE id=?", (doc_id,))
        conn.commit()
    invalidate_search_cache()


    if filename and not source_path:
        for path in (document_path_for(kb_id, doc_id, filename),
                     legacy_document_path(doc_id, filename)):
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass


def insert_chunks(doc_id: int, embed_tag: str, items):

    with write_lock:
        conn = get_conn()
        for idx, text, vec in items:
            conn.execute(
                "INSERT INTO chunks(doc_id,chunk_index,text,vector,embed_tag) VALUES(?,?,?,?,?)",
                (doc_id, idx, text, vec.tobytes() if vec is not None else None, embed_tag),
            )
        conn.commit()
    invalidate_search_cache()






_VECTOR_CACHE = {}
_VECTOR_CACHE_LOCK = threading.RLock()
_DOC_KB = None


def invalidate_search_cache():

    global _DOC_KB
    with _VECTOR_CACHE_LOCK:
        _VECTOR_CACHE.clear()
        _DOC_KB = None


def _doc_kb_map():
    global _DOC_KB
    with _VECTOR_CACHE_LOCK:
        if _DOC_KB is None:
            rows = get_conn().execute("SELECT id, kb_id FROM documents").fetchall()
            _DOC_KB = {r["id"]: r["kb_id"] for r in rows}
        return _DOC_KB


def all_vectors(embed_tag: str, kb_id: int = None):

    import numpy as np

    with _VECTOR_CACHE_LOCK:
        cached = _VECTOR_CACHE.get(embed_tag)
        if cached is None:
            rows = get_conn().execute(
                "SELECT id, text, doc_id, vector FROM chunks "
                "WHERE vector IS NOT NULL AND embed_tag=? AND length(vector)>0",
                (embed_tag,),
            ).fetchall()
            if not rows:
                return [], [], [], None


            valid, dim = [], 0
            for r in rows:
                try:
                    v = np.frombuffer(r["vector"], dtype=np.float32)
                except (ValueError, TypeError):
                    continue
                if v.size == 0:
                    continue
                if dim == 0:
                    dim = v.size
                if v.size != dim:
                    continue
                valid.append((r, v))
            if not valid:
                return [], [], [], None

            n = len(valid)
            ids = np.empty(n, dtype=np.int64)
            docs = np.empty(n, dtype=np.int64)
            kb_arr = np.empty(n, dtype=np.int64)
            mat = np.empty((n, dim), dtype=np.float32)
            texts = [None] * n
            doc_kb = _doc_kb_map()
            for i, (r, v) in enumerate(valid):
                ids[i] = r["id"]
                docs[i] = r["doc_id"]
                texts[i] = r["text"]
                kb = doc_kb.get(r["doc_id"])
                kb_arr[i] = int(kb) if kb is not None else -1
                mat[i] = v
            cached = (ids, texts, docs, kb_arr, mat)
            _VECTOR_CACHE[embed_tag] = cached

        ids, texts, docs, kb_arr, mat = cached
        if kb_id is None:
            return ids, texts, docs, mat
        idx = np.nonzero(kb_arr == int(kb_id))[0]
        if idx.size == 0:
            return [], [], [], None
        return (
            ids[idx],
            [texts[i] for i in idx],
            docs[idx],
            mat[idx],
        )




def bump_entity_mention(entity_id: int, etype: str = ""):

    with write_lock:
        conn = get_conn()
        conn.execute(
            "UPDATE entities SET mention_count=mention_count+1, "
            "type=CASE WHEN ?!='' AND type='' THEN ? ELSE type END WHERE id=?",
            (etype, etype, entity_id),
        )
        conn.commit()


def upsert_entity(name: str, etype: str) -> int:
    norm = name.strip().lower()
    conn = get_conn()
    with write_lock:
        row = conn.execute("SELECT id FROM entities WHERE norm=?", (norm,)).fetchone()
        if row:
            bump_entity_mention(row["id"], etype)
            return row["id"]
        cur = conn.execute(
            "INSERT INTO entities(name,norm,type,description) VALUES(?,?,?,'')",
            (name.strip(), norm, etype),
        )
        conn.commit()
        return cur.lastrowid


def insert_relation(head_id: int, tail_id: int, relation: str, chunk_id: int, doc_id: int,
                    inferred: int = 0, kind: str = ""):

    kind = kind or ("inferred" if inferred else "extracted")
    with write_lock:
        conn = get_conn()
        conn.execute(
            "INSERT INTO relations(head_id,tail_id,relation,chunk_id,doc_id,inferred,kind) "
            "VALUES(?,?,?,?,?,?,?)",
            (head_id, tail_id, relation, chunk_id, doc_id, 1 if inferred else 0, kind),
        )
        conn.commit()


def resolve_entities_bulk(entries):

    if not entries:
        return {}
    counts, names, types = {}, {}, {}
    for name, etype in entries:
        n = (name or "").strip()
        norm = n.lower()
        if not norm:
            continue
        counts[norm] = counts.get(norm, 0) + 1
        names.setdefault(norm, n)
        if etype and norm not in types:
            types[norm] = etype
    if not counts:
        return {}
    with write_lock:
        conn = get_conn()
        resolved = {}
        for part in in_batches(list(counts)):
            marks = ",".join("?" * len(part))
            for r in conn.execute(
                "SELECT a.norm AS norm, e.id AS id FROM entity_aliases a "
                f"JOIN entities e ON a.entity_id=e.id WHERE a.norm IN ({marks})", part
            ).fetchall():
                resolved.setdefault(r["norm"], r["id"])
            missing = [n for n in part if n not in resolved]
            if missing:
                m2 = ",".join("?" * len(missing))
                for r in conn.execute(
                    f"SELECT norm, id FROM entities WHERE norm IN ({m2})", missing
                ).fetchall():
                    resolved.setdefault(r["norm"], r["id"])
            for n in missing:
                if n not in resolved:


                    cur = conn.execute(
                        "INSERT INTO entities(name,norm,type,description,mention_count) "
                        "VALUES(?,?,?,'',0)",
                        (names[n], n, types.get(n, "")),
                    )
                    resolved[n] = cur.lastrowid
        bump = {}
        for norm, cnt in counts.items():
            eid = resolved[norm]
            if eid not in bump:
                bump[eid] = [0, types.get(norm, "")]
            bump[eid][0] += cnt
        for eid, (cnt, etype) in bump.items():
            conn.execute(
                "UPDATE entities SET mention_count=mention_count+?, "
                "type=CASE WHEN type='' THEN ? ELSE type END WHERE id=?",
                (cnt, etype, eid),
            )
        conn.commit()
    return resolved


def ensure_entities_bulk(names, etype="") -> dict:

    norm_map = {}
    for n in names:
        s = (n or "").strip()
        if s:
            norm_map.setdefault(s.lower(), s)
    if not norm_map:
        return {}
    with write_lock:
        conn = get_conn()
        resolved = {}
        for part in in_batches(list(norm_map)):
            marks = ",".join("?" * len(part))
            for r in conn.execute(
                f"SELECT norm,id FROM entities WHERE norm IN ({marks})", part
            ).fetchall():
                resolved[r["norm"]] = r["id"]
            for n in part:
                if n not in resolved:
                    cur = conn.execute(
                        "INSERT INTO entities(name,norm,type,description) VALUES(?,?,?,'')",
                        (norm_map[n], n, etype),
                    )
                    resolved[n] = cur.lastrowid
        conn.commit()
    return resolved


def insert_relations_bulk(items, inferred=0):

    if not items:
        return 0
    rows = [(h, t, r, c, d, inferred, k) for (h, t, r, c, d, k) in items]
    with write_lock:
        conn = get_conn()
        conn.executemany(
            "INSERT INTO relations(head_id,tail_id,relation,chunk_id,doc_id,inferred,kind) "
            "VALUES(?,?,?,?,?,?,?)",
            rows,
        )
        conn.commit()
    return len(rows)


def find_entity_by_name(name: str):

    norm = (name or "").strip().lower()
    if not norm:
        return None
    row = get_conn().execute("SELECT id FROM entities WHERE norm=?", (norm,)).fetchone()
    return row["id"] if row else None


def relation_exists(head_id: int, tail_id: int, relation: str) -> bool:
    row = get_conn().execute(
        "SELECT 1 FROM relations WHERE head_id=? AND tail_id=? AND relation=? LIMIT 1",
        (head_id, tail_id, relation),
    ).fetchone()
    return row is not None


def processed_chunk_ids(doc_id: int) -> set:

    rows = get_conn().execute(
        "SELECT DISTINCT chunk_id FROM relations WHERE doc_id=? AND chunk_id IS NOT NULL",
        (doc_id,),
    ).fetchall()
    return {r["chunk_id"] for r in rows}


def delete_doc_chunks(doc_id: int):

    with write_lock:
        conn = get_conn()
        conn.execute("DELETE FROM chunks WHERE doc_id=?", (doc_id,))
        conn.commit()
    invalidate_search_cache()




_NOTE_EXT = (".md", ".markdown")


def note_norm(name: str) -> str:

    n = (name or "").strip().replace("\\", "/").split("/")[-1]
    for ext in _NOTE_EXT:
        if n.lower().endswith(ext):
            n = n[: -len(ext)]
            break
    return " ".join(n.split()).lower()


def set_note_meta(doc_id: int, title: str, aliases=None, tags=None, frontmatter=None):

    meta = {
        "aliases": [str(a).strip() for a in (aliases or []) if str(a).strip()],
        "tags": [str(t).strip().lstrip("#") for t in (tags or []) if str(t).strip()],
        "frontmatter": frontmatter or {},
    }
    with write_lock:
        conn = get_conn()
        conn.execute(
            "UPDATE documents SET note_title=?, note_meta=? WHERE id=?",
            ((title or "").strip()[:200], json.dumps(meta, ensure_ascii=False), doc_id),
        )
        conn.commit()


def get_note_meta(doc_id: int) -> dict:
    row = get_conn().execute(
        "SELECT id,kb_id,filename,note_title,note_meta FROM documents WHERE id=?", (doc_id,)
    ).fetchone()
    if not row:
        return {}
    try:
        meta = json.loads(row["note_meta"] or "{}")
    except Exception:
        meta = {}
    return {
        "doc_id": row["id"],
        "kb_id": row["kb_id"],
        "filename": row["filename"],
        "title": row["note_title"] or "",
        "aliases": meta.get("aliases") or [],
        "tags": meta.get("tags") or [],
        "frontmatter": meta.get("frontmatter") or {},
    }


def replace_note_links(doc_id: int, links):

    with write_lock:
        conn = get_conn()
        conn.execute("DELETE FROM note_links WHERE src_doc_id=?", (doc_id,))
        now = time.time()
        for ln in links or []:
            target = (ln.get("target") or "").strip()
            if not target:
                continue
            conn.execute(
                "INSERT INTO note_links(src_doc_id,dst_title,dst_norm,kind,anchor,display,context,line_no,created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    doc_id,
                    target[:200],
                    note_norm(target),
                    (ln.get("kind") or "wikilink")[:20],
                    (ln.get("anchor") or "")[:200],
                    (ln.get("display") or "")[:200],
                    (ln.get("context") or "")[:500],
                    int(ln.get("line_no") or 0),
                    now,
                ),
            )
        conn.commit()


def note_norm_map(kb_id: int = None) -> dict:

    if kb_id is None:
        rows = get_conn().execute(
            "SELECT id,note_title,note_meta FROM documents WHERE note_title!='' ORDER BY id"
        ).fetchall()
    else:
        rows = get_conn().execute(
            "SELECT id,note_title,note_meta FROM documents "
            "WHERE note_title!='' AND kb_id=? ORDER BY id",
            (kb_id,),
        ).fetchall()
    out = {}
    for r in rows:
        out.setdefault(note_norm(r["note_title"]), r["id"])
        try:
            meta = json.loads(r["note_meta"] or "{}")
        except Exception:
            meta = {}
        for alias in meta.get("aliases") or []:
            key = note_norm(alias)
            if key:
                out.setdefault(key, r["id"])
    return out


def resolve_note_links(kb_id: int = None) -> int:

    norm_map = note_norm_map(kb_id)
    if not norm_map:
        return 0
    with write_lock:
        conn = get_conn()
        if kb_id is None:
            rows = conn.execute(
                "SELECT id,dst_norm FROM note_links WHERE dst_doc_id IS NULL"
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT l.id,l.dst_norm FROM note_links l JOIN documents d ON d.id=l.src_doc_id "
                "WHERE l.dst_doc_id IS NULL AND d.kb_id=?",
                (kb_id,),
            ).fetchall()
        updates = [
            (norm_map[r["dst_norm"]], r["id"])
            for r in rows if norm_map.get(r["dst_norm"])
        ]
        if updates:
            conn.executemany("UPDATE note_links SET dst_doc_id=? WHERE id=?", updates)
        conn.commit()
    return len(updates)


def note_backlinks(doc_id: int, limit: int = 20):

    rows = get_conn().execute(
        "SELECT l.id, l.src_doc_id, l.anchor, l.display, l.context, l.line_no, l.kind, "
        "       d.note_title AS src_title, d.filename AS src_filename "
        "FROM note_links l JOIN documents d ON d.id=l.src_doc_id "
        "WHERE l.dst_doc_id=? ORDER BY l.id LIMIT ?",
        (doc_id, limit),
    ).fetchall()
    out = []
    for r in rows:
        out.append({
            "doc_id": r["src_doc_id"],
            "title": r["src_title"] or r["src_filename"],
            "filename": r["src_filename"],
            "anchor": r["anchor"],
            "display": r["display"],
            "context": r["context"],
            "line_no": r["line_no"],
            "kind": r["kind"],
        })
    return out


def note_outlinks(doc_id: int, limit: int = 50):

    rows = get_conn().execute(
        "SELECT l.id, l.dst_title, l.dst_doc_id, l.anchor, l.display, l.kind, l.line_no, "
        "       d.note_title AS dst_doc_title "
        "FROM note_links l LEFT JOIN documents d ON d.id=l.dst_doc_id "
        "WHERE l.src_doc_id=? ORDER BY l.id LIMIT ?",
        (doc_id, limit),
    ).fetchall()
    return [dict(r) for r in rows]


def note_outlinks_bulk(doc_ids, limit: int = 50) -> dict:

    out = {}
    for part in in_batches(list(doc_ids), 400):
        marks = ",".join("?" * len(part))
        rows = get_conn().execute(
            "SELECT l.id, l.src_doc_id, l.dst_title, l.dst_doc_id, l.anchor, "
            "       l.display, l.kind, l.line_no, d.note_title AS dst_doc_title "
            "FROM note_links l LEFT JOIN documents d ON d.id=l.dst_doc_id "
            f"WHERE l.src_doc_id IN ({marks}) ORDER BY l.src_doc_id, l.id",
            tuple(part),
        ).fetchall()
        for r in rows:
            lst = out.setdefault(r["src_doc_id"], [])
            if len(lst) < limit:
                lst.append(dict(r))
    return out


def chunks_by_docs(doc_ids) -> dict:

    out = {}
    for part in in_batches(list(doc_ids), 400):
        marks = ",".join("?" * len(part))
        for r in get_conn().execute(
            f"SELECT id, doc_id, text FROM chunks WHERE doc_id IN ({marks}) "
            f"ORDER BY doc_id, chunk_index", tuple(part)
        ).fetchall():
            out.setdefault(r["doc_id"], []).append((r["id"], r["text"] or ""))
    return out


def notes_in_kb(kb_id: int = None):

    if kb_id is None:
        rows = get_conn().execute(
            "SELECT d.id AS doc_id, d.note_title, d.filename, d.note_meta, d.status, "
            " (SELECT COUNT(*) FROM note_links l WHERE l.src_doc_id=d.id) AS outlinks, "
            " (SELECT COUNT(*) FROM note_links l WHERE l.dst_doc_id=d.id) AS inlinks "
            "FROM documents d WHERE d.note_title!='' ORDER BY inlinks DESC, d.id"
        ).fetchall()
    else:
        rows = get_conn().execute(
            "SELECT d.id AS doc_id, d.note_title, d.filename, d.note_meta, d.status, "
            " (SELECT COUNT(*) FROM note_links l WHERE l.src_doc_id=d.id) AS outlinks, "
            " (SELECT COUNT(*) FROM note_links l WHERE l.dst_doc_id=d.id) AS inlinks "
            "FROM documents d WHERE d.note_title!='' AND d.kb_id=? ORDER BY inlinks DESC, d.id",
            (kb_id,),
        ).fetchall()
    out = []
    for r in rows:
        try:
            meta = json.loads(r["note_meta"] or "{}")
        except Exception:
            meta = {}
        out.append({
            "doc_id": r["doc_id"],
            "title": r["note_title"],
            "filename": r["filename"],
            "status": r["status"],
            "tags": meta.get("tags") or [],
            "aliases": meta.get("aliases") or [],
            "inlinks": r["inlinks"],
            "outlinks": r["outlinks"],
        })
    return out


def unresolved_links(kb_id: int = None, limit: int = 50):

    if kb_id is None:
        rows = get_conn().execute(
            "SELECT l.id,l.dst_title,d.note_title AS src_title,d.id AS src_doc_id "
            "FROM note_links l JOIN documents d ON d.id=l.src_doc_id "
            "WHERE l.dst_doc_id IS NULL ORDER BY l.id LIMIT ?",
            (limit,),
        ).fetchall()
    else:
        rows = get_conn().execute(
            "SELECT l.id,l.dst_title,d.note_title AS src_title,d.id AS src_doc_id "
            "FROM note_links l JOIN documents d ON d.id=l.src_doc_id "
            "WHERE l.dst_doc_id IS NULL AND d.kb_id=? ORDER BY l.id LIMIT ?",
            (kb_id, limit),
        ).fetchall()
    return [dict(r) for r in rows]


def note_link_stats(kb_id: int = None) -> dict:

    conn = get_conn()
    if kb_id is None:
        notes = conn.execute("SELECT COUNT(*) c FROM documents WHERE note_title!=''").fetchone()["c"]
        links = conn.execute("SELECT COUNT(*) c FROM note_links").fetchone()["c"]
        resolved = conn.execute(
            "SELECT COUNT(*) c FROM note_links WHERE dst_doc_id IS NOT NULL"
        ).fetchone()["c"]
    else:
        notes = conn.execute(
            "SELECT COUNT(*) c FROM documents WHERE note_title!='' AND kb_id=?", (kb_id,)
        ).fetchone()["c"]
        links = conn.execute(
            "SELECT COUNT(*) c FROM note_links l JOIN documents d ON d.id=l.src_doc_id WHERE d.kb_id=?",
            (kb_id,),
        ).fetchone()["c"]
        resolved = conn.execute(
            "SELECT COUNT(*) c FROM note_links l JOIN documents d ON d.id=l.src_doc_id "
            "WHERE l.dst_doc_id IS NOT NULL AND d.kb_id=?",
            (kb_id,),
        ).fetchone()["c"]
    return {
        "notes": notes,
        "links": links,
        "resolved": resolved,
        "unresolved": max(0, links - resolved),
    }


def note_chunks(doc_id: int, limit: int = 3):

    rows = get_conn().execute(
        "SELECT id,chunk_index,text FROM chunks WHERE doc_id=? ORDER BY chunk_index LIMIT ?",
        (doc_id, limit),
    ).fetchall()
    return [dict(r) for r in rows]


def chunk_id_for_text(doc_id: int, needle: str):

    if not needle:
        return None
    escaped = like_escape(needle)
    row = get_conn().execute(
        "SELECT id FROM chunks WHERE doc_id=? AND text LIKE ? ESCAPE '\\' "
        "ORDER BY chunk_index LIMIT 1",
        (doc_id, f"%{escaped}%"),
    ).fetchone()
    return row["id"] if row else None


def clear_wikilink_relations(kb_id: int = None):

    with write_lock:
        conn = get_conn()
        if kb_id is None:
            conn.execute("DELETE FROM relations WHERE kind='wikilink'")
        else:
            conn.execute(
                "DELETE FROM relations WHERE kind='wikilink' AND doc_id IN "
                "(SELECT id FROM documents WHERE kb_id=?)",
                (kb_id,),
            )
        conn.execute(


            "DELETE FROM entities WHERE NOT EXISTS "
            "(SELECT 1 FROM relations r WHERE r.head_id=entities.id OR r.tail_id=entities.id)"
        )
        conn.commit()




def resolve_entity_by_alias(name: str):

    norm = (name or "").strip().lower()
    if not norm:
        return None
    row = get_conn().execute(
        "SELECT e.id, e.name, e.type FROM entity_aliases a "
        "JOIN entities e ON a.entity_id=e.id WHERE a.norm=? LIMIT 1",
        (norm,),
    ).fetchone()
    return dict(row) if row else None


def add_entity_alias(entity_id: int, alias: str):
    alias = (alias or "").strip()
    if not alias:
        return
    with write_lock:
        conn = get_conn()
        conn.execute(
            "INSERT OR IGNORE INTO entity_aliases(entity_id,alias,norm) VALUES(?,?,?)",
            (entity_id, alias, alias.lower()),
        )
        conn.commit()


def merge_entities(canonical_id: int, alias_ids: list):

    if not alias_ids:
        return
    with write_lock:
        conn = get_conn()
        for aid in alias_ids:
            if aid == canonical_id:
                continue
            row = conn.execute(
                "SELECT name, mention_count FROM entities WHERE id=?", (aid,)
            ).fetchone()
            if not row:
                continue
            conn.execute("UPDATE relations SET head_id=? WHERE head_id=?", (canonical_id, aid))
            conn.execute("UPDATE relations SET tail_id=? WHERE tail_id=?", (canonical_id, aid))
            conn.execute(
                "UPDATE entities SET mention_count=mention_count+?, "
                "type=CASE WHEN type='' THEN (SELECT type FROM entities WHERE id=?) ELSE type END, "
                "description=CASE WHEN description='' "
                "THEN (SELECT description FROM entities WHERE id=?) ELSE description END "
                "WHERE id=?",
                (row["mention_count"], aid, aid, canonical_id),
            )

            conn.execute(
                "UPDATE OR IGNORE entity_aliases SET entity_id=? WHERE entity_id=?",
                (canonical_id, aid),
            )
            conn.execute(
                "INSERT OR IGNORE INTO entity_aliases(entity_id,alias,norm) VALUES(?,?,?)",
                (canonical_id, row["name"], row["name"].strip().lower()),
            )
            conn.execute("DELETE FROM entities WHERE id=?", (aid,))
        conn.commit()


def entity_aliases_list(entity_id: int) -> list:
    rows = get_conn().execute(
        "SELECT alias FROM entity_aliases WHERE entity_id=? ORDER BY id", (entity_id,)
    ).fetchall()
    return [r["alias"] for r in rows]


def update_entity_description(entity_id: int, description: str):
    with write_lock:
        conn = get_conn()
        conn.execute(
            "UPDATE entities SET description=? WHERE id=?", ((description or "")[:500], entity_id)
        )
        conn.commit()


def set_entity_description_if_empty(entity_id: int, description: str):

    if not (description or "").strip():
        return
    with write_lock:
        conn = get_conn()
        conn.execute(
            "UPDATE entities SET description=? WHERE id=? AND (description IS NULL OR description='')",
            (description.strip()[:500], entity_id),
        )
        conn.commit()


def set_entity_descriptions_if_empty(items) -> int:

    if not items:
        return 0
    rows = [((text or "").strip()[:500], eid) for eid, text in items]
    with write_lock:
        conn = get_conn()
        conn.executemany(
            "UPDATE entities SET description=? WHERE id=? "
            "AND (description IS NULL OR description='')",
            rows,
        )
        conn.commit()
    return len(rows)


def doc_entity_ids(doc_id: int, limit: int = 200) -> list:

    rows = get_conn().execute(
        "SELECT DISTINCT id FROM entities WHERE id IN "
        "(SELECT head_id FROM relations WHERE doc_id=? "
        " UNION SELECT tail_id FROM relations WHERE doc_id=?) LIMIT ?",
        (doc_id, doc_id, limit),
    ).fetchall()
    return [r["id"] for r in rows]


def entity_evidence(entity_id: int, limit: int = 5, kb_id: int = None) -> list:

    conn = get_conn()
    row = conn.execute("SELECT name FROM entities WHERE id=?", (entity_id,)).fetchone()
    if not row:
        return []
    kb_join, kb_where, kb_params = "", "", ()
    if kb_id is not None:
        kb_join = " JOIN documents d ON d.id=c.doc_id "
        kb_where = " AND d.kb_id=? "
        kb_params = (kb_id,)
    texts, seen = [], set()
    rows = conn.execute(
        "SELECT DISTINCT c.id, c.text FROM relations r "
        "JOIN chunks c ON r.chunk_id=c.id " + kb_join +
        "WHERE (r.head_id=? OR r.tail_id=?) " + kb_where + " LIMIT ?",
        (entity_id, entity_id) + kb_params + (limit,),
    ).fetchall()
    for r in rows:
        if r["id"] not in seen:
            seen.add(r["id"])
            texts.append(r["text"][:400])
    if len(texts) < limit:
        rows = conn.execute(
            "SELECT c.id, c.text FROM chunks c " + kb_join +
            "WHERE c.text LIKE ? ESCAPE '\\' " + kb_where + " LIMIT ?",
            (f"%{like_escape(row['name'])}%",) + kb_params + (limit,),
        ).fetchall()
        for r in rows:
            if r["id"] not in seen:
                seen.add(r["id"])
                texts.append(r["text"][:400])
    return texts[:limit]


def top_entity_ids(kb_id: int = None, limit: int = 5) -> list:

    if kb_id is None:
        rows = get_conn().execute(
            "SELECT id FROM entities WHERE id IN "
            "(SELECT head_id FROM relations UNION SELECT tail_id FROM relations) "
            "ORDER BY mention_count DESC, id LIMIT ?",
            (limit,),
        ).fetchall()
    else:
        sub = "(SELECT id FROM documents WHERE kb_id=?)"
        rows = get_conn().execute(
            "SELECT id FROM entities WHERE id IN ("
            "  SELECT head_id FROM relations WHERE doc_id IN " + sub +
            "  UNION SELECT tail_id FROM relations WHERE doc_id IN " + sub +
            ") ORDER BY mention_count DESC, id LIMIT ?",
            (kb_id, kb_id, limit),
        ).fetchall()
    return [r["id"] for r in rows]


def graph_stats(kb_id: int = None):
    conn = get_conn()
    if kb_id is None:
        n = conn.execute("SELECT COUNT(*) c FROM entities").fetchone()["c"]
        r = conn.execute("SELECT COUNT(*) c FROM relations").fetchone()["c"]
        return {"entities": n, "relations": r}
    sub = "(SELECT id FROM documents WHERE kb_id=?)"
    r = conn.execute(
        f"SELECT COUNT(*) c FROM relations WHERE doc_id IN {sub}", (kb_id,)
    ).fetchone()["c"]
    n = conn.execute(
        f"SELECT COUNT(*) c FROM ("
        f"SELECT head_id AS id FROM relations WHERE doc_id IN {sub} "
        f"UNION SELECT tail_id AS id FROM relations WHERE doc_id IN {sub})",
        (kb_id, kb_id),
    ).fetchone()["c"]
    return {"entities": n, "relations": r}


def graph_data(limit=300, query=None, kb_id: int = None):

    conn = get_conn()
    sub = "(SELECT id FROM documents WHERE kb_id=?)"
    if query:
        ents = search_entities(query, limit=30)
        ent_ids = {e["id"] for e in ents}
        if kb_id is not None:
            ent_ids &= entity_ids_in_kb(kb_id)


        neigh = set()
        for part in in_batches(list(ent_ids), 400):
            m2 = ",".join("?" * len(part))
            if kb_id is None:
                rows = conn.execute(
                    f"SELECT head_id,tail_id FROM relations "
                    f"WHERE head_id IN ({m2}) OR tail_id IN ({m2}) LIMIT 3000",
                    tuple(part) * 2,
                ).fetchall()
            else:
                rows = conn.execute(
                    f"SELECT head_id,tail_id FROM relations "
                    f"WHERE (head_id IN ({m2}) OR tail_id IN ({m2})) "
                    f"AND doc_id IN {sub} LIMIT 3000",
                    tuple(part) * 2 + (kb_id,),
                ).fetchall()
            for r in rows:
                if r["head_id"] is not None:
                    neigh.add(r["head_id"])
                if r["tail_id"] is not None:
                    neigh.add(r["tail_id"])
        extra = sorted(x for x in neigh if x is not None and x not in ent_ids)
        ent_ids |= set(extra[:max(0, MAX_GRAPH_ENTITIES - len(ent_ids))])
    else:
        if kb_id is None:
            rows = conn.execute(
                "SELECT e.id, COUNT(r.id)+0 AS deg FROM entities e "
                "LEFT JOIN relations r ON r.head_id=e.id OR r.tail_id=e.id "
                "GROUP BY e.id ORDER BY deg DESC LIMIT ?",
                (limit,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT e.id, COUNT(r.id)+0 AS deg FROM entities e "
                "JOIN relations r ON r.head_id=e.id OR r.tail_id=e.id "
                f"WHERE r.doc_id IN {sub} "
                "GROUP BY e.id ORDER BY deg DESC LIMIT ?",
                (kb_id, limit),
            ).fetchall()
        ent_ids = {r["id"] for r in rows}

    if not ent_ids:
        return {"nodes": [], "links": [], "categories": []}
    ent_ids = set(sorted(ent_ids)[:MAX_GRAPH_ENTITIES])

    marks = ",".join("?" * len(ent_ids))
    ents = conn.execute(
        f"SELECT id,name,type,mention_count,description FROM entities WHERE id IN ({marks})",
        tuple(ent_ids),
    ).fetchall()
    ent_map = {r["id"]: r for r in ents}

    if kb_id is None:
        links = conn.execute(
            f"SELECT head_id,tail_id,relation,inferred,kind FROM relations "
            f"WHERE head_id IN ({marks}) AND tail_id IN ({marks}) LIMIT 1500",
            tuple(ent_ids) * 2,
        ).fetchall()
    else:
        links = conn.execute(
            f"SELECT head_id,tail_id,relation,inferred,kind FROM relations "
            f"WHERE head_id IN ({marks}) AND tail_id IN ({marks}) "
            f"AND doc_id IN {sub} LIMIT 1500",
            tuple(ent_ids) * 2 + (kb_id,),
        ).fetchall()


    cats = sorted({(r["type"] or "其他") for r in ents})
    cat_index = {c: i for i, c in enumerate(cats)}

    deg = {}
    for l in links:
        deg[l["head_id"]] = deg.get(l["head_id"], 0) + 1
        deg[l["tail_id"]] = deg.get(l["tail_id"], 0) + 1

    nodes = [
        {
            "id": r["id"],
            "name": r["name"],
            "category": cat_index.get(r["type"] or "其他", 0),
            "symbolSize": min(20 + deg.get(r["id"], 0) * 6, 60),
            "value": deg.get(r["id"], 0),
            "desc": (r["description"] or "")[:80],
        }
        for r in ents
    ]
    elinks = [
        {
            "source": ent_map[l["head_id"]]["name"],
            "target": ent_map[l["tail_id"]]["name"],
            "value": l["relation"],
            "kind": l["kind"] or "extracted",

            **({"lineStyle": {"type": "dashed", "color": "#a78bfa"}} if l["inferred"] else {}),
        }
        for l in links
        if l["head_id"] in ent_map and l["tail_id"] in ent_map
    ]
    return {
        "nodes": nodes,
        "links": elinks,
        "categories": [{"name": c} for c in cats],
    }


def entity_detail(entity_id: int, kb_id: int = None):

    conn = get_conn()
    e = conn.execute("SELECT id,name,type,description,mention_count FROM entities WHERE id=?", (entity_id,)).fetchone()
    if not e:
        return None
    sql = (
        "SELECT r.relation, r.chunk_id, r.inferred, he.name hname, te.name tname "
        "FROM relations r JOIN entities he ON r.head_id=he.id JOIN entities te ON r.tail_id=te.id "
        "WHERE (r.head_id=? OR r.tail_id=?)"
    )
    params = [entity_id, entity_id]
    if kb_id is not None:
        sql += " AND r.doc_id IN (SELECT id FROM documents WHERE kb_id=?)"
        params.append(kb_id)
    rels = conn.execute(sql + " LIMIT 100", tuple(params)).fetchall()
    return {
        "entity": dict(e),
        "relations": [dict(r) for r in rels],
        "aliases": entity_aliases_list(entity_id),
    }


def search_entities(query: str, limit=30):

    conn = get_conn()
    q = query.strip()
    if not q:
        return []


    needle = q.lower()
    rows = conn.execute(
        "SELECT DISTINCT e.id, e.name, e.type, e.mention_count FROM entities e "
        "LEFT JOIN entity_aliases a ON a.entity_id=e.id "
        "WHERE instr(lower(e.name), ?) > 0 OR instr(?, lower(e.name)) > 0 "
        "   OR instr(lower(a.alias), ?) > 0 OR instr(?, lower(a.alias)) > 0 "
        "ORDER BY e.mention_count DESC LIMIT ?",
        (needle, needle, needle, needle, limit),
    ).fetchall()
    return [dict(r) for r in rows]




def create_chat(title="新对话", kb_id: int = None) -> int:
    with write_lock:
        conn = get_conn()
        cur = conn.execute(
            "INSERT INTO chats(kb_id,title,created_at) VALUES(?,?,?)", (kb_id, title, time.time())
        )
        conn.commit()
        return cur.lastrowid


def get_chat(chat_id: int):
    row = get_conn().execute(
        "SELECT id,kb_id,title,created_at FROM chats WHERE id=?", (chat_id,)
    ).fetchone()
    return dict(row) if row else None


def list_chats():
    rows = get_conn().execute(
        "SELECT c.id,c.kb_id,c.title,c.created_at,kb.name AS kb_name FROM chats c "
        "LEFT JOIN knowledge_bases kb ON c.kb_id=kb.id ORDER BY c.id DESC LIMIT 100"
    ).fetchall()
    return [dict(r) for r in rows]


def delete_chat(chat_id: int):
    with write_lock:
        conn = get_conn()

        conn.execute("DELETE FROM feedback WHERE chat_id=?", (chat_id,))
        conn.execute("DELETE FROM messages WHERE chat_id=?", (chat_id,))
        conn.execute("DELETE FROM chats WHERE id=?", (chat_id,))
        conn.commit()


def add_message(chat_id: int, role: str, content: str, refs=None, stats=None) -> int:
    with write_lock:
        conn = get_conn()
        cur = conn.execute(
            "INSERT INTO messages(chat_id,role,content,refs,stats,created_at) VALUES(?,?,?,?,?,?)",
            (chat_id, role, content,
             json.dumps(refs or [], ensure_ascii=False),
             json.dumps(stats, ensure_ascii=False) if stats else "",
             time.time()),
        )
        conn.commit()
        return cur.lastrowid


def _parse_message_row(d: dict) -> dict:

    try:
        d["refs"] = json.loads(d.get("refs") or "[]")
    except Exception:
        d["refs"] = []
    try:
        d["stats"] = json.loads(d["stats"]) if d.get("stats") else None
    except Exception:
        d["stats"] = None
    return d


def get_messages(chat_id: int):
    rows = get_conn().execute(
        "SELECT id,role,content,refs,stats,created_at FROM messages WHERE chat_id=? ORDER BY id",
        (chat_id,),
    ).fetchall()
    return [_parse_message_row(dict(r)) for r in rows]


def get_message(message_id: int):
    row = get_conn().execute(
        "SELECT id,chat_id,role,content,refs,stats FROM messages WHERE id=?", (message_id,)
    ).fetchone()
    if not row:
        return None
    return _parse_message_row(dict(row))


def prev_user_query(chat_id: int, message_id: int) -> str:

    row = get_conn().execute(
        "SELECT content FROM messages WHERE chat_id=? AND role='user' AND id<? "
        "ORDER BY id DESC LIMIT 1",
        (chat_id, message_id),
    ).fetchone()
    return row["content"] if row else ""




def add_feedback(chat_id: int, message_id: int, chunk_id: int, query: str, vote: int):
    with write_lock:
        conn = get_conn()
        conn.execute(
            "INSERT INTO feedback(chat_id,message_id,chunk_id,query,vote,created_at) "
            "VALUES(?,?,?,?,?,?)",
            (chat_id, message_id, chunk_id, query[:200], 1 if vote > 0 else -1, time.time()),
        )
        conn.commit()


def add_feedback_bulk(items) -> int:

    if not items:
        return 0
    rows = [
        (c, m, cid, (q or "")[:200], 1 if v > 0 else -1, time.time())
        for (c, m, cid, q, v) in items
    ]
    with write_lock:
        conn = get_conn()
        conn.executemany(
            "INSERT INTO feedback(chat_id,message_id,chunk_id,query,vote,created_at) "
            "VALUES(?,?,?,?,?,?)",
            rows,
        )
        conn.commit()
    return len(rows)


def chunk_vote_scores() -> dict:

    rows = get_conn().execute(
        "SELECT chunk_id, SUM(vote) s FROM feedback WHERE chunk_id IS NOT NULL GROUP BY chunk_id"
    ).fetchall()
    return {r["chunk_id"]: r["s"] for r in rows if r["s"]}


def rename_chat(chat_id: int, title: str):
    update = get_conn()
    with write_lock:
        update.execute("UPDATE chats SET title=? WHERE id=?", (title, chat_id))
        update.commit()
