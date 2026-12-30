
from __future__ import annotations

import hashlib
import os
import threading
from pathlib import Path

from . import audit, db

SUPPORTED_SUFFIXES = {
    ".pdf", ".docx", ".md", ".markdown", ".txt",

    ".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff",
}


SKIP_DIRS = {
    ".git", ".svn", ".hg", ".obsidian", ".trash", ".venv", "venv",
    "node_modules", "__pycache__", ".idea", ".vscode",
}

_HASH_BLOCK = 1024 * 1024
_SYNC_LOCK = threading.RLock()


def normalize_dir(raw: str) -> Path:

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

    return os.path.normcase(os.path.abspath(str(path)))


def sync_kb(kb_id: int, *, trigger: str = "manual", actor=None) -> dict:

    with _SYNC_LOCK:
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
                    and abs(float(doc.get("source_mtime") or 0) - mtime) < 0.001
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
                audit.audit_event(
                    "doc.ingest", actor=actor, resource_type="document",
                    resource_id=doc["id"], kb_id=kb_id,
                    params={"trigger": trigger, "action": "update", "filename": rel},
                )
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
            audit.audit_event(
                "doc.ingest", actor=actor, resource_type="document",
                resource_id=doc_id, kb_id=kb_id,
                params={"trigger": trigger, "action": "add", "filename": rel},
            )

        removed = 0
        for key, doc in existing.items():
            if key in seen:
                continue
            db.delete_document(doc["id"])
            removed += 1
            audit.audit_event(
                "doc.delete", actor=actor, resource_type="document",
                resource_id=doc["id"], kb_id=kb_id,
                params={"trigger": trigger, "filename": doc.get("filename") or ""},
            )

        if added or updated or removed:
            db.invalidate_search_cache()

        return {
            "source_dir": str(root),
            "added": added,
            "updated": updated,
            "removed": removed,
            "unchanged": unchanged,
            "failed": failed,
            "process_ids": process_ids,
        }
