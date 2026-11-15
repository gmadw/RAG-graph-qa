"""文件夹来源：把用户本地目录作为知识库的数据源，原地索引、不复制文件。

设计取舍：
- 不引入文件监听（watchdog 之类的常驻线程）：目录变化由创建/「重新扫描」触发，
  避免后台线程与现有单线程解析管线抢 SQLite 写锁。
- 同一目录可以被多个知识库引用：每个库各自持有 documents/chunks，互不影响；
  删除文档或知识库只清索引，绝不删除用户原位文件（见 db.delete_document）。
- 文档身份是绝对路径（Windows 下做 normcase）。文件改名表现为「删旧 + 增新」，
  会重新解析一次；内容未变的文件靠 size + mtime 跳过哈希，避免每次扫描全量读盘。
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path

from . import db

SUPPORTED_SUFFIXES = {
    ".pdf", ".docx", ".md", ".markdown", ".txt",
    # 图片走 OCR（需在设置页启用）
    ".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff",
}

# 扫描时跳过的噪声目录：版本库 / 依赖 / 编辑器缓存，避免把无关文件灌进索引
SKIP_DIRS = {
    ".git", ".svn", ".hg", ".obsidian", ".trash", ".venv", "venv",
    "node_modules", "__pycache__", ".idea", ".vscode",
}

_HASH_BLOCK = 1024 * 1024


def normalize_dir(raw: str) -> Path:
    """校验用户输入的目录并返回规范绝对路径；非法输入抛 ValueError（路由层转 400）。"""
    text = (raw or "").strip().strip('"').strip("'")
    if not text:
        raise ValueError("请填写文件夹路径")
    path = Path(text).expanduser()
    if not path.is_absolute():
        raise ValueError("请填写绝对路径，例如 D:\\资料\\产品手册")
    try:
        path = path.resolve()
    except OSError:
        raise ValueError("路径无法解析")
    if not path.is_dir():
        raise ValueError(f"目录不存在或不是文件夹：{path}")
    return path


def scan_files(root: Path) -> list:
    """递归列出目录下受支持的文件：[(绝对路径, 相对路径, 大小, mtime)]。

    相对路径用 POSIX 分隔符存进 documents.filename：既能在界面上看出来源子目录，
    又能保证同名文件不冲突（文件夹来源不经过 document_path_for 的 doc_id 前缀）。
    """
    found = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(
            d for d in dirnames
            if d.lower() not in SKIP_DIRS and not d.startswith(".")
        )
        for name in sorted(filenames):
            if name.startswith("."):
                continue
            path = Path(dirpath) / name
            if path.suffix.lower() not in SUPPORTED_SUFFIXES:
                continue
            try:
                st = path.stat()
            except OSError:
                continue
            found.append((path, path.relative_to(root).as_posix(), st.st_size, st.st_mtime))
    return found


def file_hash(path: Path) -> str:
    hasher = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            block = f.read(_HASH_BLOCK)
            if not block:
                break
            hasher.update(block)
    return hasher.hexdigest()


def _key(path) -> str:
    """路径比较键：Windows 大小写不敏感，统一 normcase；不要求文件仍然存在。"""
    return os.path.normcase(os.path.abspath(str(path)))


def sync_kb(kb_id: int) -> dict:
    """按目录当前内容增量同步知识库索引，返回统计与待处理文档 id。

    只做元信息与数据库操作，不解析内容；调用方拿 process_ids 调度后台管线。
    新增 → 建 pending 记录；变更 → 重置分块后重解析；消失 → 仅移除索引。
    """
    kb = db.get_kb(kb_id)
    if not kb:
        raise ValueError("知识库不存在")
    raw = (kb.get("source_dir") or "").strip()
    if not raw:
        raise ValueError("该知识库没有文件夹来源")
    root = normalize_dir(raw)

    existing = {}
    for doc in db.list_documents(kb_id):
        src = (doc.get("source_path") or "").strip()
        if src:
            existing[_key(src)] = doc

    seen = set()
    process_ids = []
    added = updated = unchanged = 0
    failed = []

    for path, rel, size, mtime in scan_files(root):
        key = _key(path)
        seen.add(key)
        doc = existing.get(key)

        if doc is not None:
            unchanged_meta = (
                int(doc.get("size") or 0) == size
                and abs(float(doc.get("source_mtime") or 0) - mtime) < 1
            )
            if unchanged_meta:
                unchanged += 1
                continue
            try:
                digest = file_hash(path)
            except OSError as e:
                failed.append({"file": rel, "error": str(e)[:200]})
                continue
            db.update_document(doc["id"], size=size, source_mtime=mtime, filename=rel)
            if digest == (doc.get("content_hash") or ""):
                unchanged += 1
                continue
            db.reset_document_for_reprocess(doc["id"])
            db.update_document(doc["id"], content_hash=digest)
            process_ids.append(doc["id"])
            updated += 1
            continue

        try:
            digest = file_hash(path)
        except OSError as e:
            failed.append({"file": rel, "error": str(e)[:200]})
            continue
        doc_id = db.insert_document(
            rel, path.suffix.lower(), size, digest,
            kb_id=kb_id, source_path=str(path), source_mtime=mtime,
        )
        process_ids.append(doc_id)
        added += 1

    removed = 0
    for key, doc in existing.items():
        if key in seen:
            continue
        db.delete_document(doc["id"])   # source_path 非空：不会删除原位文件
        removed += 1

    return {
        "source_dir": str(root),
        "added": added,
        "updated": updated,
        "removed": removed,
        "unchanged": unchanged,
        "failed": failed,
        "process_ids": process_ids,
    }
