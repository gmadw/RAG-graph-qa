"""G5/W13 排期里程碑与功能开关验收。"""

import json
import os
import subprocess
import sys

import numpy as np
import pytest
from fastapi.testclient import TestClient

import app.providers as providers
from app import audit, config, db, policy
from app.main import app

CHECK_SCRIPT = os.path.join(os.path.dirname(__file__), "..", "scripts", "check_milestones.py")


async def _fake_embed(texts, return_usage=False):
    vecs = [np.ones(8, dtype=np.float32) for _ in texts]
    return (vecs, {"total_tokens": 1}) if return_usage else vecs


def test_feature_switch_defaults_align_with_plan_6_1():
    cfg = config.get_settings()
    assert (cfg.get("auth") or {}).get("mode", db.get_setting("auth.mode", "single")) == "single"
    assert (cfg.get("retrieval") or {}).get("bm25_enabled") is True
    assert (cfg.get("citations") or {}).get("mode") == "warn"
    assert (cfg.get("sync") or {}).get("enabled") is True
    assert (cfg.get("scheduler") or {}).get("enabled") is True
    assert (cfg.get("redaction") or {}).get("enabled") is True
    assert (cfg.get("evals") or {}).get("gate_required") is True
    assert db.get_setting("security.egress_enforce", True) is True
    assert db.get_setting("security.dual_approval", False) is False


def test_egress_enforce_switch_disabled_writes_audit(kb_id, monkeypatch):
    monkeypatch.setattr(providers, "embed_texts", _fake_embed)
    cloud = "https://api.invalid.example/v1"
    with TestClient(app) as client:
        assert client.put("/api/settings", json={
            "security": {"egress_enforce": False}}).status_code == 200
        cfg = config.get_settings()
        cfg["llm"] = {**cfg["llm"], "base_url": cloud, "model": "cloud-x"}
        config.set_settings_override(cfg)
        try:
            assert policy.egress_check(2, cfg=cfg) is None
        finally:
            config.set_settings_override(None)
        row = db.get_conn().execute(
            "SELECT * FROM audit_log WHERE action='egress.disabled' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        assert row and row["decision"] == "allow"
        assert client.put("/api/settings", json={
            "security": {"egress_enforce": True}}).status_code == 200
        config.set_settings_override(cfg)
        try:
            with pytest.raises(policy.EgressBlocked):
                policy.egress_check(2, cfg=cfg)
        finally:
            config.set_settings_override(None)


def test_milestone_cli_reports_auto_checks_and_manual_gates():
    env = dict(os.environ, RAG_DATA_DIR=str(db.DATA_DIR))
    proc = subprocess.run([sys.executable, CHECK_SCRIPT, "--json"],
                          env=env, capture_output=True, text=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    report = json.loads(proc.stdout)
    assert report["ok"] is True and report["passed"] == report["total"] >= 15
    names = {c["name"] for c in report["checks"]}
    for gate in ("milestone.G0", "milestone.G1", "milestone.G2",
                 "milestone.G3", "milestone.G4", "milestone.G5"):
        assert gate in names
    assert "manual.golden_baseline" in {m["name"] for m in report["manual"]}
    assert "dependencies.no_new" in names and "css.tokens" in names
    assert audit.verify_chain()["ok"] is True


def test_admin_guide_page_scrolls_independently_of_spa_shell():
    from pathlib import Path
    root = Path(__file__).resolve().parents[2]
    guide = (root / "frontend/static/admin-guide.html").read_text(encoding="utf-8")
    css = (root / "frontend/static/style.css").read_text(encoding="utf-8")
    assert "/static/style.css" in guide
    assert "html, body { height: 100%; }" in css and "overflow: hidden;" in css
    # 教程页内联样式位于外部样式表之后，必须覆盖 SPA 的固定高度与 overflow:hidden
    assert guide.index("/static/style.css") < guide.index("html, body { height: auto;")
    assert "overflow-y: auto" in guide
    assert "height: auto" in guide
