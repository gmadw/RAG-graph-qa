"""G0 / WP0：升级前备份、幂等迁移、存量密级回填测试。"""

import sqlite3
import time

import pytest

from app import db


def _make_legacy_db(path):
    """构造迁移前的 v1 数据库（仅含旧表/旧列）。"""
    conn = sqlite3.connect(path)
    conn.executescript("""
    CREATE TABLE knowledge_bases(
      id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL,
      description TEXT DEFAULT '', source_dir TEXT DEFAULT '', created_at REAL
    );
    CREATE TABLE documents(
      id INTEGER PRIMARY KEY AUTOINCREMENT, kb_id INTEGER,
      filename TEXT NOT NULL, filetype TEXT DEFAULT '', size INTEGER DEFAULT 0,
      status TEXT DEFAULT 'pending', stage TEXT DEFAULT '', error TEXT DEFAULT '',
      chunk_count INTEGER DEFAULT 0, triple_count INTEGER DEFAULT 0,
      embed_tag TEXT DEFAULT '', source_path TEXT DEFAULT '', source_mtime REAL DEFAULT 0,
      note_title TEXT DEFAULT '', note_meta TEXT DEFAULT '', created_at REAL
    );
    CREATE TABLE chunks(
      id INTEGER PRIMARY KEY AUTOINCREMENT, doc_id INTEGER, chunk_index INTEGER DEFAULT 0,
      text TEXT DEFAULT '', vector BLOB, embed_tag TEXT DEFAULT ''
    );
    CREATE TABLE chats(id INTEGER PRIMARY KEY AUTOINCREMENT, kb_id INTEGER, title TEXT DEFAULT '新对话', created_at REAL);
    CREATE TABLE messages(id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id INTEGER, role TEXT,
      content TEXT DEFAULT '', refs TEXT DEFAULT '[]', created_at REAL);
    CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT);
    PRAGMA user_version=0;
    """)
    now = time.time()
    conn.execute("INSERT INTO knowledge_bases(name,created_at) VALUES('旧知识库',?)", (now,))
    conn.execute("INSERT INTO documents(kb_id,filename,status,created_at) VALUES(1,'legacy.md','done',?)", (now,))
    conn.execute("INSERT INTO chats(kb_id,title,created_at) VALUES(1,'旧会话',?)", (now,))
    conn.commit()
    conn.close()


@pytest.fixture
def isolated_db(tmp_path, monkeypatch):
    old_path, old_dir = db.DB_PATH, db.DATA_DIR
    old_conn = getattr(db._local, "conn", None)
    new_dir = tmp_path / "data"
    new_dir.mkdir()
    monkeypatch.setattr(db, "DATA_DIR", new_dir)
    monkeypatch.setattr(db, "DB_PATH", new_dir / "app.db")
    if hasattr(db._local, "conn"):
        delattr(db._local, "conn")
    yield new_dir
    conn = getattr(db._local, "conn", None)
    if conn is not None:
        conn.close()
    if old_conn is not None:
        db._local.conn = old_conn
    elif hasattr(db._local, "conn"):
        delattr(db._local, "conn")
    monkeypatch.setattr(db, "DATA_DIR", old_dir)
    monkeypatch.setattr(db, "DB_PATH", old_path)


def test_legacy_upgrade_backs_up_and_migrates_idempotently(isolated_db):
    db_path = isolated_db / "app.db"
    _make_legacy_db(db_path)
    db.init_db()
    backups = sorted((isolated_db / "backups").glob("app-*.db"))
    assert len(backups) == 1, "迁移前必须用 SQLite backup API 生成备份"
    bk = sqlite3.connect(backups[0])
    try:
        assert bk.execute("PRAGMA user_version").fetchone()[0] == 0
        assert bk.execute("SELECT name FROM knowledge_bases").fetchone()[0] == "旧知识库"
        assert bk.execute("SELECT filename FROM documents").fetchone()[0] == "legacy.md"
        assert "audit_log" not in {r[0] for r in bk.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        bk.close()

    conn = db.get_conn()
    assert conn.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
    tables = {r["name"] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    expected = {
        "users", "sessions", "api_tokens", "kb_acl", "document_texts",
        "ingestion_jobs", "sync_state", "message_verifications", "prompt_versions",
        "eval_runs", "config_snapshots", "audit_log", "approvals",
        "retrieval_logs", "daily_metrics",
    }
    assert expected.issubset(tables)
    kb = conn.execute("SELECT * FROM knowledge_bases WHERE id=1").fetchone()
    doc = conn.execute("SELECT * FROM documents WHERE id=1").fetchone()
    assert kb["default_sensitivity"] == 1
    assert doc["sensitivity"] == kb["default_sensitivity"]
    assert doc["content_hash"] == ""
    assert conn.execute("SELECT COUNT(*) FROM chats WHERE user_id IS NULL").fetchone()[0] == 1

    # 再执行一次 init_db：幂等、不重复建列、不再重复备份
    db.init_db()
    assert len(list((isolated_db / "backups").glob("app-*.db"))) == 1
    assert conn.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
    assert conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0] == 1
    assert db.get_conn() is conn


def test_backup_keeps_only_latest_ten(isolated_db, monkeypatch):
    db.init_db()
    monkeypatch.setattr(db, "DATA_DIR", isolated_db)
    for i in range(13):
        db.backup_db(label=f"manual{i}")
    files = sorted((isolated_db / "backups").glob("app-*.db"))
    assert len(files) == 10
    assert all(f.stat().st_size > 0 for f in files)
