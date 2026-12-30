"""配置快照与闸门：高危模型/端点变更先入 candidate，评测通过后才应用，失败回滚并审计。"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

from . import audit, config, db, jobs

HIGH_RISK_SECTIONS = ("llm", "embedding", "rerank", "ocr")
HIGH_RISK_FIELDS = ("base_url", "model", "reasoning_level", "reasoning_protocol", "temperature")


def baseline_path() -> Path:
    return Path(os.environ.get("RAG_EVAL_BASELINE") or (Path(__file__).resolve().parents[2] / "evals" / "baseline.json"))


def golden_dataset_path() -> Path:
    return Path(os.environ.get("RAG_GOLDEN_DATASET") or
                (Path(__file__).resolve().parents[2] / "evals" / "golden" / "baseline.jsonl"))


def gating_active() -> bool:
    """人工确认 baseline + gate_required 时，模型/端点变更必须先过闸门才生效。"""
    if not (config.get_settings().get("evals") or {}).get("gate_required", True):
        return False
    p = baseline_path()
    if not p.is_file():
        return False
    try:
        return bool(json.loads(p.read_text(encoding="utf-8")).get("confirmed"))
    except Exception:
        return False


def snapshot_if_high_risk(before: dict, after: dict, changed_by: int | None = None) -> dict | None:
    """检测 llm/embedding/rerank/ocr 的高危字段变更，返回 candidate 快照或 None。"""
    diffs = {}
    for section in HIGH_RISK_SECTIONS:
        b = (before.get(section) or {})
        a = (after.get(section) or {})
        changed = {k: {"before": b.get(k), "after": a.get(k)}
                   for k in HIGH_RISK_FIELDS if b.get(k) != a.get(k)}
        if changed:
            diffs[section] = changed
    if not diffs:
        return None
    section = ",".join(sorted(diffs))
    with db.write_lock:
        conn = db.get_conn()
        cur = conn.execute(
            "INSERT INTO config_snapshots(section,before_json,after_json,status,changed_by,created_at) "
            "VALUES(?,?,?,'candidate',?,?)",
            (section,
             json.dumps({s: before.get(s) for s in diffs}, ensure_ascii=False),
             json.dumps({s: after.get(s) for s in diffs}, ensure_ascii=False),
             changed_by, time.time()),
        )
        conn.commit()
        sid = cur.lastrowid
    return {"id": sid, "sections": diffs}


def finalize(snapshot_id: int, *, passed: bool, run_id: int | None = None, actor=None) -> dict:
    """评测闸门结论落地：通过则应用并设置 active；失败保留原配置并写 config.rollback。"""
    row = db.get_conn().execute(
        "SELECT * FROM config_snapshots WHERE id=?", (snapshot_id,)
    ).fetchone()
    if not row:
        raise ValueError("配置快照不存在")
    snap = dict(row)
    if snap["status"] != "candidate":
        return snap
    before = json.loads(snap["before_json"] or "{}")
    after = json.loads(snap["after_json"] or "{}")
    if passed:
        saved = db.get_setting("settings", {}) or {}
        for section, sec_cfg in after.items():
            if isinstance(sec_cfg, dict):
                saved[section] = {**saved.get(section, {}), **sec_cfg}
        db.set_setting("settings", saved)
        status = "active"
        audit.audit_event("config.applied", actor=actor, resource_type="config_snapshot",
                          resource_id=snapshot_id, params={"sections": sorted(after),
                                                          "eval_run_id": run_id})
    else:
        status = "rejected"
        audit.audit_event("config.rollback", actor=actor, resource_type="config_snapshot",
                          resource_id=snapshot_id, decision="deny", result="error",
                          error="评测闸门未通过，候选配置已丢弃",
                          params={"before": before, "after": after, "eval_run_id": run_id})
    with db.write_lock:
        db.get_conn().execute(
            "UPDATE config_snapshots SET status=?, eval_run_id=?, resolved_at=? WHERE id=?",
            (status, run_id, time.time(), snapshot_id),
        )
        db.get_conn().commit()
    return dict(db.get_conn().execute("SELECT * FROM config_snapshots WHERE id=?", (snapshot_id,)).fetchone())


def begin_embedding_transition(new_tag: str, *, actor=None) -> int:
    """写 pending_embed_tag 并为每个有 chunk 的文档入队 reembed；active 保持不变。"""
    db.set_setting("index.pending_embed_tag", new_tag)
    rows = db.get_conn().execute(
        "SELECT DISTINCT c.doc_id, d.kb_id FROM chunks c "
        "JOIN documents d ON d.id=c.doc_id WHERE c.doc_id IS NOT NULL"
    ).fetchall()
    for r in rows:
        jobs.enqueue("reembed", doc_id=r["doc_id"], kb_id=r["kb_id"],
                     payload={"embed_tag": new_tag}, actor=actor, replace_pending=False)
    audit.audit_event("embedding.reembed_started", actor=actor,
                      params={"pending_tag": new_tag, "docs": len(rows)})
    return len(rows)


def complete_embedding_transition(*, actor=None) -> str:
    """所有 reembed 完成后由评测闸门触发原子切换 active tag。"""
    pending = str(db.get_setting("index.pending_embed_tag") or "").strip()
    if not pending:
        raise ValueError("没有待切换的 embedding tag")
    remaining = db.get_conn().execute(
        "SELECT COUNT(*) c FROM ingestion_jobs WHERE kind='reembed' AND status IN ('pending','running')"
    ).fetchone()["c"]
    if remaining:
        raise ValueError(f"仍有 {remaining} 个 reembed 任务未完成")
    db.set_setting("index.active_embed_tag", pending)
    db.set_setting("index.pending_embed_tag", "")
    db.invalidate_search_cache()
    audit.audit_event("embedding.active_switched", actor=actor, params={"active_tag": pending})
    # 过渡期新入库文档可能使用旧的 active tag，补入队使其在切换后追平新模型
    stale = db.get_conn().execute(
        "SELECT DISTINCT c.doc_id, d.kb_id FROM chunks c JOIN documents d ON d.id=c.doc_id "
        "WHERE c.embed_tag != ? AND c.doc_id IS NOT NULL", (pending,)
    ).fetchall()
    for r in stale:
        jobs.enqueue("reembed", doc_id=r["doc_id"], kb_id=r["kb_id"],
                     payload={"embed_tag": pending}, actor=actor, replace_pending=False)
    return pending


def abort_embedding_transition(*, actor=None) -> dict:
    """放弃待切换的 embedding 指针：保留旧 active_tag 与旧向量，取消未完成的 reembed 任务。"""
    pending = str(db.get_setting("index.pending_embed_tag") or "").strip()
    with db.write_lock:
        cur = db.get_conn().execute(
            "UPDATE ingestion_jobs SET status='cancelled', error='embedding rollback', finished_at=? "
            "WHERE kind='reembed' AND status IN ('pending','running')", (time.time(),)
        )
        cancelled = cur.rowcount
        db.get_conn().commit()
    if pending:
        db.set_setting("index.pending_embed_tag", "")
        db.invalidate_search_cache()
    active = config.active_embed_tag(config.get_settings())
    audit.audit_event("embedding.rollback", actor=actor, params={
        "aborted_tag": pending, "active_tag": active, "cancelled_jobs": cancelled,
    })
    return {"aborted_tag": pending, "active_tag": active, "cancelled_jobs": cancelled}


def rollback(snapshot_id: int, *, actor=None) -> dict:
    """按 config_snapshots.before_json 恢复生效配置，处理 embedding 指针并写 config.rollback。"""
    row = db.get_conn().execute(
        "SELECT * FROM config_snapshots WHERE id=?", (snapshot_id,)
    ).fetchone()
    if not row:
        raise ValueError("配置快照不存在")
    snap = dict(row)
    if snap["status"] not in ("active", "candidate", "unverified"):
        raise ValueError("仅 active/candidate/unverified 快照可回退")
    before = json.loads(snap["before_json"] or "{}")
    current = config.get_settings()
    saved = db.get_setting("settings", {}) or {}
    for section, sec_cfg in before.items():
        if isinstance(sec_cfg, dict):
            saved[section] = {**saved.get(section, {}), **sec_cfg}
    target = {**current, **{s: {**current.get(s, {}), **v}
                            for s, v in before.items() if isinstance(v, dict)}}
    embedding_changed = config.embed_tag(current) != config.embed_tag(target)
    db.set_setting("settings", saved)
    if embedding_changed:
        abort_embedding_transition(actor=actor)
        db.set_setting("index.active_embed_tag", "")
        db.invalidate_search_cache()
    with db.write_lock:
        db.get_conn().execute(
            "UPDATE config_snapshots SET status='rolled_back', resolved_at=? WHERE id=?",
            (time.time(), snapshot_id),
        )
        db.get_conn().commit()
    audit.audit_event("config.rollback", actor=actor, resource_type="config_snapshot",
                      resource_id=snapshot_id, params={
                          "restored_sections": sorted(before),
                          "embedding_reverted": embedding_changed,
                          "active_embed_tag": config.active_embed_tag(config.get_settings()),
                      })
    return dict(db.get_conn().execute(
        "SELECT * FROM config_snapshots WHERE id=?", (snapshot_id,)
    ).fetchone())
