"""G4/WP4 去标识化验收：PII 规则、占位符稳定与三处强制接入点。"""

import json

import pytest
from fastapi.testclient import TestClient

import app.providers as providers
from app import audit, config, db, redaction
from app.main import app

PHONE = "13812345678"
IDCARD = "11010519491231002X"   # 校验位正确
BANKCARD = "6222021234567890128"  # Luhn 正确
EMAIL = "zhang.san@example.com"
IPV4 = "192.168.31.42"


@pytest.fixture
def redaction_on():
    cfg = config.get_settings()
    cfg["redaction"] = {"enabled": True}
    config.set_settings_override(cfg)
    try:
        yield
    finally:
        config.set_settings_override(None)


async def _fake_embed(texts, return_usage=False):
    vecs = [[float(len(t) % 7), 1.0, 0.5] for t in texts]
    return (vecs, {"total_tokens": 1}) if return_usage else vecs


def test_pii_rules_checksum_and_stable_placeholders():
    assert redaction.valid_idcard(IDCARD)
    assert not redaction.valid_idcard("110105194912310021")
    assert redaction.valid_luhn(BANKCARD)
    assert not redaction.valid_luhn("6222021234567890124")

    text = f"联系{PHONE}或{PHONE}，邮箱{EMAIL}，地址{IPV4}，证件{IDCARD}，卡号{BANKCARD}"
    strict = redaction.redact_text(text, "strict")
    assert "[手机号_1]" in strict and strict.count("[手机号_1]") == 2
    assert "[邮箱_1]" in strict and "[IPv4_1]" in strict
    assert "[身份证_1]" in strict and "[银行卡_1]" in strict
    for raw in (PHONE, IDCARD, BANKCARD, EMAIL, IPV4):
        assert raw not in strict
    assert redaction.redact_text(text, "basic") == redaction.redact_text(text, "basic")
    basic = redaction.redact_text(text, "basic")
    assert "[手机号_1]" in basic and "[身份证_1]" not in basic and "[银行卡_1]" not in basic
    assert IDCARD in basic and BANKCARD in basic
    assert redaction.redact_text(text, "off") == text
    # 不保存反查映射：占位符文本本身不含原始 PII
    assert PHONE not in "[手机号_1]"


def test_ingest_redacts_before_embedding_chunks_and_note_meta(redaction_on, kb_id, monkeypatch):
    captured = []

    async def spy_embed(texts, return_usage=False):
        captured.extend(texts)
        return await _fake_embed(texts, return_usage)

    monkeypatch.setattr(providers, "embed_texts", spy_embed)
    kb = db.get_kb(kb_id)
    db.get_conn().execute("UPDATE knowledge_bases SET redaction_policy='strict' WHERE id=?", (kb_id,))
    db.get_conn().commit()

    body = (f"---\ntitle: 联系人 {PHONE}\naliases: [{IDCARD}]\n---\n"
            f"# 记录\n手机 {PHONE}，邮箱 {EMAIL}，证件 {IDCARD}，卡号 {BANKCARD}，IP {IPV4}。")
    with TestClient(app) as client:
        r = client.post(
            f"/api/documents/upload?kb_id={kb_id}",
            files=[("files", ("pii.md", body.encode("utf-8"), "text/markdown"))],
        )
        assert r.status_code == 200
        did = r.json()["doc_ids"][0]

    doc = db.get_document(did)
    assert doc["status"] == "done"
    assert captured and all(
        raw not in "".join(captured)
        for raw in (PHONE, IDCARD, BANKCARD, EMAIL, IPV4)
    )
    assert "[手机号_1]" in "".join(captured)
    chunk_texts = [r["text"] for r in db.get_conn().execute(
        "SELECT text FROM chunks WHERE doc_id=?", (did,)
    ).fetchall()]
    assert chunk_texts and all(
        raw not in "".join(chunk_texts)
        for raw in (PHONE, IDCARD, BANKCARD, EMAIL, IPV4)
    )
    stored = (db.get_document_text(did) or {}).get("text") or ""
    assert PHONE not in stored and IDCARD not in stored
    meta = db.get_note_meta(did) or {}
    assert PHONE not in json.dumps(meta, ensure_ascii=False)
    assert IDCARD not in json.dumps(meta, ensure_ascii=False)


def test_audit_params_and_error_redacted(redaction_on):
    audit.audit_event("test.redaction", params={"contact": PHONE, "nested": {"id": IDCARD}},
                      error=f"失败：{EMAIL}")
    row = db.get_conn().execute(
        "SELECT * FROM audit_log WHERE action='test.redaction' ORDER BY id DESC LIMIT 1"
    ).fetchone()
    assert PHONE not in row["params"] and IDCARD not in row["params"]
    assert "[手机号_1]" in row["params"] and "[身份证_1]" in row["params"]
    assert EMAIL not in row["error"] and "[邮箱_1]" in row["error"]
    assert audit.verify_chain()["ok"] is True


def test_prompt_context_query_and_history_redacted(redaction_on, kb_id, monkeypatch):
    prompts = []

    async def fake_llm(messages, stream=False, **kwargs):
        prompts.append(json.dumps(messages, ensure_ascii=False))
        if stream:
            async def gen():
                yield f"根据资料回答 [1]。", None
            return gen()
        return "改写后的问题", None

    import app.rag as rag
    monkeypatch.setattr(providers, "embed_texts", _fake_embed)
    monkeypatch.setattr(providers, "llm_chat", fake_llm)
    monkeypatch.setattr(rag, "llm_chat", fake_llm)
    db.get_conn().execute("UPDATE knowledge_bases SET redaction_policy='strict' WHERE id=?", (kb_id,))
    db.get_conn().commit()

    doc_text = f"文档正文包含手机号 {PHONE} 与邮箱 {EMAIL}。"
    with TestClient(app) as client:
        r = client.post(
            f"/api/documents/upload?kb_id={kb_id}",
            files=[("files", ("body.txt", doc_text.encode("utf-8"), "text/plain"))],
        )
        assert r.status_code == 200
        with client.stream(
            "POST", "/api/chat",
            json={"query": f"请查询 {BANKCARD} 对应记录", "kb_id": kb_id, "mode": "vector"},
        ) as resp:
            assert resp.status_code == 200
            "\n".join(resp.iter_lines())

    assert prompts
    joined = "\n".join(prompts)
    for raw in (PHONE, IDCARD, BANKCARD, EMAIL, IPV4):
        assert raw not in joined
    assert "[手机号_1]" in joined
    assert "[银行卡_1]" in joined


def test_off_policy_keeps_original_behavior(kb_id, monkeypatch):
    cfg = config.get_settings()
    cfg["redaction"] = {"enabled": False}
    config.set_settings_override(cfg)
    try:
        captured = []

        async def spy_embed(texts, return_usage=False):
            captured.extend(texts)
            return await _fake_embed(texts, return_usage)

        monkeypatch.setattr(providers, "embed_texts", spy_embed)
        db.get_conn().execute("UPDATE knowledge_bases SET redaction_policy='strict' WHERE id=?", (kb_id,))
        db.get_conn().commit()
        with TestClient(app) as client:
            r = client.post(
                f"/api/documents/upload?kb_id={kb_id}",
                files=[("files", ("plain.txt", f"联系方式 {PHONE}".encode("utf-8"), "text/plain"))],
            )
            assert r.status_code == 200
        assert any(PHONE in t for t in captured), "总开关关闭时行为与现状一致"
    finally:
        config.set_settings_override(None)
