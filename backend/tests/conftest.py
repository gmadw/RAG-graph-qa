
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
    "chunks_fts", "message_verifications", "retrieval_logs", "daily_metrics", "approvals",
    "config_snapshots", "eval_runs", "prompt_versions", "ingestion_jobs",
    "sync_state", "document_texts", "sessions", "api_tokens", "kb_acl",
    "note_links", "relations", "entity_aliases", "chunks", "documents",
    "feedback", "messages", "chats", "entities", "knowledge_bases",
    "users", "settings",
)
_FLAT_SETTINGS = ("auth.setup", "auth.mode", "security.acl_epoch", "security.policy_version",
                  "security.dual_approval", "security.egress_enforce", "security.local_endpoints",
                  "authority.l3_managed", "provider_policy_ack",
                  "monitor.degraded", "monitor.last_daily_day", "scheduler.last_tick")


@pytest.fixture(scope="session", autouse=True)
def _init_db():
    from app import jobs
    jobs.set_inline(True)
    db.init_db()


@pytest.fixture(autouse=True)
def _clean_db():
    conn = db.get_conn()
    for trig in ("audit_log_no_update", "audit_log_no_delete"):
        conn.execute(f"DROP TRIGGER IF EXISTS {trig}")
    for table in _TABLES:
        conn.execute(f"DELETE FROM {table}")
    conn.execute("DELETE FROM audit_log")
    conn.execute("DELETE FROM sqlite_sequence WHERE name='audit_log'")
    for key in _FLAT_SETTINGS:
        conn.execute("DELETE FROM settings WHERE key=?", (key,))
    conn.execute(
        "CREATE TRIGGER IF NOT EXISTS audit_log_no_update BEFORE UPDATE ON audit_log "
        "BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;"
    )
    conn.execute(
        "CREATE TRIGGER IF NOT EXISTS audit_log_no_delete BEFORE DELETE ON audit_log "
        "BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;"
    )
    conn.commit()

    db.invalidate_search_cache()
    from app import jobs
    jobs._RESULTS.clear()
    db._seed_default_kb(conn)
    from app import prompts
    prompts.ensure_seeded()
    prompts.invalidate_cache()

    db.set_setting("settings", {
        "llm": {"base_url": ""},
        "embedding": {"base_url": ""},
        "rerank": {"enabled": False},
    })
    yield


@pytest.fixture
def kb_id():
    return db.list_kbs()[0]["id"]