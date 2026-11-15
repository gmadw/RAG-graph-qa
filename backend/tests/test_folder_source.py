"""文件夹来源：原地索引、增量扫描、删除安全与多库共享。

覆盖用户关心的边界：不复制原文件、目录增删改、删除文档/知识库不误删原位文件、
同一文件夹被多个知识库引用、上传型文档保持原有托管副本行为。
"""
import pytest
from fastapi.testclient import TestClient

import app.providers as providers
from app import db
from app.main import app


async def _fake_embed(texts, return_usage=False):
    vecs = [[float(len(t) % 7), 1.0, 0.5] for t in texts]
    if return_usage:
        return vecs, {"prompt_tokens": 1, "completion_tokens": 0,
                      "total_tokens": 1, "estimated": False}
    return vecs


@pytest.fixture(autouse=True)
def _no_network_embedding(monkeypatch):
    monkeypatch.setattr(providers, "embed_texts", _fake_embed)


def _make_tree(root):
    (root / "fa.md").write_text("# 甲\n这是甲文档。", encoding="utf-8")
    (root / "fb.txt").write_text("乙文档纯文本", encoding="utf-8")
    sub = root / "sub"
    sub.mkdir()
    (sub / "fc.md").write_text("# 丙\n来自子目录。", encoding="utf-8")
    (root / "ignore.exe").write_bytes(b"binary")   # 不支持的类型应被忽略


def _create_folder_kb(client, name, folder):
    r = client.post("/api/kbs", json={"name": name, "source_dir": str(folder)})
    assert r.status_code == 200, r.text
    return r.json()


def test_create_kb_with_folder_indexes_in_place(tmp_path):
    src = tmp_path / "资料"
    src.mkdir()
    _make_tree(src)
    with TestClient(app) as client:
        body = _create_folder_kb(client, "文件夹库", src)
        kb_id = body["id"]
        assert body["scan"]["added"] == 3
        docs = client.get("/api/documents", params={"kb_id": kb_id}).json()

    assert {d["filename"] for d in docs} == {"fa.md", "fb.txt", "sub/fc.md"}
    assert all(d["source_path"] and d["chunk_count"] > 0 for d in docs), docs
    # 原始文件留在原位，uploads 下不应出现副本
    assert (src / "fa.md").is_file()
    assert not any(p.name.endswith("fa.md") for p in db.UPLOAD_DIR.rglob("*"))


def test_create_kb_rejects_missing_folder(tmp_path):
    with TestClient(app) as client:
        r = client.post("/api/kbs", json={"name": "坏目录", "source_dir": str(tmp_path / "不存在")})
    assert r.status_code == 400


def test_rescan_handles_add_modify_remove(tmp_path):
    src = tmp_path / "资料"
    src.mkdir()
    _make_tree(src)
    with TestClient(app) as client:
        kb_id = _create_folder_kb(client, "增量库", src)["id"]

        again = client.post(f"/api/kbs/{kb_id}/source/scan").json()
        assert (again["added"], again["updated"], again["removed"]) == (0, 0, 0)
        assert again["unchanged"] == 3

        (src / "fb.txt").write_text("乙文档内容改长了一些", encoding="utf-8")
        (src / "new.md").write_text("# 新文件", encoding="utf-8")
        (src / "fa.md").unlink()

        changed = client.post(f"/api/kbs/{kb_id}/source/scan").json()
        assert (changed["added"], changed["updated"], changed["removed"]) == (1, 1, 1)
        docs = client.get("/api/documents", params={"kb_id": kb_id}).json()

    assert {d["filename"] for d in docs} == {"fb.txt", "new.md", "sub/fc.md"}


def test_delete_document_and_kb_keep_original_files(tmp_path):
    src = tmp_path / "资料"
    src.mkdir()
    _make_tree(src)
    with TestClient(app) as client:
        kb_id = _create_folder_kb(client, "待删库", src)["id"]
        doc = client.get("/api/documents", params={"kb_id": kb_id}).json()[0]
        assert client.delete(f"/api/documents/{doc['id']}").status_code == 200
        assert (src / "fa.md").is_file() and (src / "fb.txt").is_file()

        assert client.delete(f"/api/kbs/{kb_id}").status_code == 200

    assert (src / "fa.md").is_file()
    assert (src / "fb.txt").is_file()
    assert (src / "sub" / "fc.md").is_file()


def test_same_folder_shared_by_two_kbs(tmp_path):
    src = tmp_path / "共享"
    src.mkdir()
    _make_tree(src)
    with TestClient(app) as client:
        kb_a = _create_folder_kb(client, "库A", src)["id"]
        kb_b = _create_folder_kb(client, "库B", src)["id"]
        docs_a = client.get("/api/documents", params={"kb_id": kb_a}).json()
        docs_b = client.get("/api/documents", params={"kb_id": kb_b}).json()
        assert len(docs_a) == len(docs_b) == 3
        assert not ({d["id"] for d in docs_a} & {d["id"] for d in docs_b})

        # 删掉 A 库不应影响 B 库的索引与磁盘文件
        assert client.delete(f"/api/kbs/{kb_a}").status_code == 200
        docs_b = client.get("/api/documents", params={"kb_id": kb_b}).json()

    assert len(docs_b) == 3
    assert (src / "fa.md").is_file()


def test_upload_documents_keep_managed_copy(kb_id):
    """回归：上传型文档仍复制到 uploads/kb_{id}，删除时清理副本。"""
    with TestClient(app) as client:
        r = client.post(
            f"/api/documents/upload?kb_id={kb_id}",
            files=[("files", ("up.txt", "hello upload".encode("utf-8"), "text/plain"))],
        )
        assert r.status_code == 200
        doc_id = r.json()["doc_ids"][0]
        doc = db.get_document(doc_id)
        path = db.document_path(doc)
        assert path.is_file()
        assert path.parent == db.UPLOAD_DIR / f"kb_{kb_id}"
        assert doc["source_path"] == ""

        assert client.delete(f"/api/documents/{doc_id}").status_code == 200
    assert not path.exists()


def test_browse_dirs_lists_only_directories(tmp_path):
    (tmp_path / "子目录").mkdir()
    (tmp_path / "文件.txt").write_text("x", encoding="utf-8")
    with TestClient(app) as client:
        body = client.get("/api/fs/dirs", params={"path": str(tmp_path)}).json()
    assert [d["name"] for d in body["dirs"]] == ["子目录"]
    assert body["path"]
