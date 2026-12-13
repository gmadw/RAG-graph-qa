
import os
import sys
import tempfile
from pathlib import Path

os.environ["RAG_DATA_DIR"] = tempfile.mkdtemp(prefix="rag-graph-qa-test-")

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import pytest
from app import db

_TABLES = (
    "note_links", "relations", "entities", "chunks", "documents",
    "feedback", "messages", "chats", "knowledge_bases", "settings",
)


@pytest.fixture(scope="session", autouse=True)
def _init_db():
    db.init_db()


@pytest.fixture(autouse=True)
def _clean_db():
    conn = db.get_conn()
    for table in _TABLES:
        conn.execute(f"DELETE FROM {table}")
    conn.commit()

    db.invalidate_search_cache()
    db._seed_default_kb(conn)

    db.set_setting("settings", {
        "llm": {"base_url": ""},
        "embedding": {"base_url": ""},
        "rerank": {"enabled": False},
    })
    yield


@pytest.fixture
def kb_id():
    return db.list_kbs()[0]["id"]