#!/usr/bin/env python3
"""RAG Graph QA 的 MCP 服务端。

默认以 stdio 传输启动，供支持 MCP 的 Agent / IDE 直接挂载；
也可通过 --transport streamable-http 以 HTTP 方式对外提供。

工具直接复用 backend/app 下已有的业务函数，覆盖：
知识库管理、文档解析入库、RAG 检索问答、知识图谱、实体关系、
笔记双链、会话记录以及只读的模型配置检查。
"""

from __future__ import annotations

import argparse
import asyncio
import contextvars
import functools
import hashlib
import inspect
import json
import os
import re
import shutil
import sys
import threading
from contextlib import asynccontextmanager, redirect_stdout
from pathlib import Path
from typing import Any, Optional

from mcp.server.fastmcp import FastMCP

from app import auth, authz, audit, config, db, documents, folder_source, graph, graph_context, notes, rag
from app.providers import (
    ProviderError,
    list_models as provider_list_models,
    test_section as provider_test_section,
)


MAX_INGEST_FILES = 20
MAX_INGEST_MB = int(os.environ.get("RAG_MAX_UPLOAD_MB", "100"))
MAX_INGEST_BYTES = MAX_INGEST_MB * 1024 * 1024
SUPPORTED_SUFFIXES = folder_source.SUPPORTED_SUFFIXES
MODEL_SECTIONS = ("llm", "embedding", "rerank", "ocr")


_DB_READY = False
_DB_LOCK = threading.Lock()


def _ensure_db() -> None:
    """首次调用时初始化数据库；应用层输出改写到 stderr，避免污染 stdio 协议。"""
    global _DB_READY
    if not _DB_READY:
        with _DB_LOCK:
            if not _DB_READY:
                with redirect_stdout(sys.stderr):
                    db.init_db()
                _DB_READY = True


@asynccontextmanager
async def _lifespan(_server: FastMCP):
    _ensure_db()
    yield


mcp = FastMCP(
    "rag-graph-qa",
    instructions=(
        "本地知识库问答：支持知识库与文档管理、文档解析入库、混合检索、"
        "带引用问答、知识图谱与实体关系、笔记双链和会话记录。"
    ),
    lifespan=_lifespan,
)


def _clip(text: Any, limit: int) -> str:
    """把长文本裁剪到安全长度，避免单个工具响应撑爆 Agent 上下文。"""
    s = str(text or "")
    limit = max(0, int(limit))
    return s if len(s) <= limit else s[:limit] + "…"


def _jsonable(value: Any) -> Any:
    """把 sqlite.Row / tuple / numpy 标量等转换成可序列化结构。"""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_jsonable(v) for v in value]
    if hasattr(value, "item"):
        try:
            return value.item()
        except Exception:
            pass
    return str(value)


def _dump(payload: Any) -> str:
    return json.dumps(_jsonable(payload), ensure_ascii=False, indent=2)


def _error(message: str, **extra: Any) -> str:
    return _dump({"error": message, **extra})


def _clamp(value: int, low: int, high: int) -> int:
    return max(low, min(int(value), high))


def _resolve_kb(kb_id: Optional[int]) -> int:
    scope = authz.current_scope()
    if kb_id is None:
        ids = sorted(scope.kb_ids)
        if not ids:
            raise ValueError("没有可读知识库")
        return ids[0]
    try:
        kid = int(kb_id)
    except (TypeError, ValueError):
        raise ValueError(f"知识库 {kb_id} 不存在或无权访问")
    if kid not in scope.kb_ids:
        raise ValueError(f"知识库 {kb_id} 不存在或无权访问")
    return kid


# ---------------------------------------------------------------------------
# MCP 网关：传输级身份、tool/write/admin/kb_ids 作用域、审计
# ---------------------------------------------------------------------------

_MCP_AUTH_HEADER: contextvars.ContextVar[str] = contextvars.ContextVar("mcp_auth_header", default="")
_MCP_TRANSPORT: contextvars.ContextVar[str] = contextvars.ContextVar("mcp_transport", default="stdio")

# 工具权限映射：write=写操作，admin=管理/高危操作
_TOOL_POLICY: dict[str, tuple[bool, bool]] = {
    "list_knowledge_bases": (False, False),
    "create_knowledge_base": (True, True),
    "update_knowledge_base": (True, True),
    "delete_knowledge_base": (True, True),
    "list_directories": (False, True),
    "list_supported_files": (False, True),
    "scan_knowledge_base_source": (True, False),
    "list_documents": (False, False),
    "get_document_status": (False, False),
    "get_document_chunks": (False, False),
    "ingest_document": (True, False),
    "ingest_documents": (True, False),
    "ingest_text": (True, False),
    "reprocess_document": (True, False),
    "rebuild_document_graph": (True, False),
    "delete_document": (True, True),
    "search_knowledge": (False, False),
    "ask_knowledge": (False, False),
    "graph_stats": (False, False),
    "graph_data": (False, False),
    "graph_search": (False, False),
    "read_graph": (False, False),
    "graph_insights": (False, False),
    "search_entities": (False, False),
    "entity_detail": (False, False),
    "list_notes": (False, False),
    "note_links": (False, False),
    "note_context": (False, False),
    "relink_notes": (True, False),
    "list_chats": (False, False),
    "get_chat_messages": (False, False),
    "delete_chat": (True, False),
    "submit_feedback": (False, False),
    "get_runtime_settings": (False, True),
    "update_runtime_settings": (True, True),
    "list_model_presets": (False, False),
    "test_model_section": (False, True),
    "list_models": (False, True),
}


def _mcp_principal() -> Optional[authz.Principal]:
    transport = _MCP_TRANSPORT.get()
    header = _MCP_AUTH_HEADER.get()
    if transport == "streamable-http":
        if auth.auth_mode() == "team" or os.environ.get("RAG_MCP_REQUIRE_TOKEN") == "1":
            if not header.lower().startswith("bearer "):
                return None
            return auth.resolve_api_token(header[7:].strip())
        return authz.Principal.single()
    # stdio：默认 local-admin；RAG_MCP_USER 可映射到指定用户
    mcp_user = (os.environ.get("RAG_MCP_USER") or "").strip()
    if mcp_user and auth.auth_mode() == "team":
        row = auth.get_user_by_username(mcp_user)
        if not row or row["disabled"]:
            return None
        return authz.Principal.from_user_row(row, auth_mode="team")
    return authz.Principal.single()


def _mcp_denied(tool: str, principal, params: dict, reason: str) -> str:
    audit.audit_event(
        "mcp." + tool, actor=principal, tool="mcp:" + tool,
        params=params, decision="deny", result="error", error=reason,
    )
    return _error(reason)


def _fs_roots() -> list[Path]:
    """team 模式下 RAG_FS_ROOTS 目录白名单；未配置返回空列表（默认拒绝）。"""
    roots = []
    for raw in os.environ.get("RAG_FS_ROOTS", "").split(";"):
        if not raw.strip():
            continue
        try:
            p = Path(raw.strip()).expanduser().resolve()
            if p.is_dir():
                roots.append(p)
        except OSError:
            continue
    return roots


def _fs_allowed(path: Path) -> bool:
    if auth.auth_mode() != "team":
        return True
    roots = _fs_roots()
    return any(path == r or r in path.parents for r in roots)


def _guard(tool: str, *, write: bool | None = None, admin: bool | None = None,
           kb_arg: str = "kb_id", doc_arg: str = "doc_id",
           chat_arg: str = "chat_id"):
    """统一网关：身份→作用域→目标资源→审计；同时注入 ambient scope 给业务函数。"""
    pw, pa = _TOOL_POLICY.get(tool, (False, False))
    write = pw if write is None else write
    admin = pa if admin is None else admin

    def deco(fn):
        sig = inspect.signature(fn)

        def prepare(args, kwargs):
            _ensure_db()
            bound = sig.bind(*args, **kwargs)
            params = audit.redact_params(_jsonable(dict(bound.arguments)))
            principal = _mcp_principal()
            if principal is None:
                return None, None, None, _mcp_denied(tool, None, params, "未认证或凭证无效")
            scope = authz.scope_for(principal)
            allowed_tools = (principal.scopes or {}).get("tools", ["*"])
            if allowed_tools not in (["*"], "*", None) and tool not in allowed_tools:
                return None, None, None, _mcp_denied(tool, principal, params, "令牌无权调用该工具")
            if admin and principal.auth_mode != "single" and not principal.is_admin:
                return None, None, None, _mcp_denied(tool, principal, params, "该工具需要 admin 权限")
            if write and principal.auth_mode != "single" and not (principal.scopes or {}).get("write", False):
                return None, None, None, _mcp_denied(tool, principal, params, "只读令牌不能执行写操作")

            vals = bound.arguments
            kb_id = vals.get(kb_arg)
            if kb_id is not None:
                try:
                    kid = int(kb_id)
                except (TypeError, ValueError):
                    return None, None, None, _mcp_denied(tool, principal, params, "知识库不存在或无权访问")
                if not authz.can_read_kb(scope, kid):
                    return None, None, None, _mcp_denied(tool, principal, params, "知识库不存在或无权访问")
                if write and not authz.can_write_kb(principal, kid):
                    return None, None, None, _mcp_denied(tool, principal, params, "无权写入该知识库")
            elif write and kb_arg in sig.parameters and principal.auth_mode == "team":
                writable = [k for k in sorted(scope.kb_ids) if authz.can_write_kb(principal, k)]
                if not writable:
                    return None, None, None, _mcp_denied(tool, principal, params, "没有可写的知识库")
                bound.arguments[kb_arg] = writable[0]
                kb_id = writable[0]

            doc_id = vals.get(doc_arg)
            if doc_id is not None:
                doc = db.get_document(doc_id, scope=scope)
                if not doc:
                    return None, None, None, _mcp_denied(tool, principal, params, "文档不存在或无权访问")
                if write and not authz.can_write_kb(principal, doc.get("kb_id")):
                    return None, None, None, _mcp_denied(tool, principal, params, "无权修改该文档")

            chat_id = vals.get(chat_arg)
            if chat_id is not None and principal.auth_mode == "team":
                chat = db.get_chat(chat_id)
                if not chat or (not principal.is_admin and chat.get("user_id") != principal.user_id):
                    return None, None, None, _mcp_denied(tool, principal, params, "会话不存在或无权访问")
                if chat.get("kb_id") is not None and not authz.can_read_kb(scope, chat["kb_id"]):
                    return None, None, None, _mcp_denied(tool, principal, params, "会话不存在或无权访问")
            return bound, principal, scope, params

        def finish(principal, params, result, exc):
            err = ""
            status = "ok"
            if exc is not None:
                status, err = "error", str(exc)[:300]
            elif isinstance(result, str):
                try:
                    parsed = json.loads(result)
                    if isinstance(parsed, dict) and parsed.get("error"):
                        status, err = "error", str(parsed["error"])[:300]
                except Exception:
                    pass
            audit.audit_event(
                "mcp." + tool, actor=principal, tool="mcp:" + tool,
                params=params, decision="allow", result=status, error=err,
            )

        if inspect.iscoroutinefunction(fn):
            @functools.wraps(fn)
            async def async_wrapper(*args, **kwargs):
                bound, principal, scope, params = prepare(args, kwargs)
                if bound is None:
                    return params
                scope_token = authz.set_scope(scope)
                principal_token = authz.set_principal(principal)
                trace_token = audit.set_trace_id(audit.new_trace_id())
                try:
                    result = await fn(*bound.args, **bound.kwargs)
                except Exception as exc:
                    finish(principal, params, None, exc)
                    raise
                else:
                    finish(principal, params, result, None)
                    return result
                finally:
                    audit.reset_trace_id(trace_token)
                    authz.reset_principal(principal_token)
                    authz.reset_scope(scope_token)
            return async_wrapper

        @functools.wraps(fn)
        def sync_wrapper(*args, **kwargs):
            bound, principal, scope, params = prepare(args, kwargs)
            if bound is None:
                return params
            scope_token = authz.set_scope(scope)
            principal_token = authz.set_principal(principal)
            trace_token = audit.set_trace_id(audit.new_trace_id())
            try:
                result = fn(*bound.args, **bound.kwargs)
            except Exception as exc:
                finish(principal, params, None, exc)
                raise
            else:
                finish(principal, params, result, None)
                return result
            finally:
                audit.reset_trace_id(trace_token)
                authz.reset_principal(principal_token)
                authz.reset_scope(scope_token)
        return sync_wrapper
    return deco


def _safe_filename(name: str, default: str = "document") -> str:
    raw = Path(str(name or default).replace("\\", "/")).name
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", raw).strip(" .")
    return cleaned or default


def _prepare_local_file(raw: str) -> tuple[Path, int]:
    text = str(raw or "").strip().strip('"').strip("'")
    if not text:
        raise ValueError("文件路径不能为空")
    try:
        path = Path(text).expanduser().resolve()
    except OSError as exc:
        raise ValueError(f"路径无法解析：{exc}") from exc
    if not path.is_file():
        raise ValueError(f"文件不存在或不是普通文件：{path}")
    if path.suffix.lower() not in SUPPORTED_SUFFIXES:
        raise ValueError(
            f"不支持的文件类型：{path.suffix or '无后缀'}；"
            f"仅支持 {', '.join(sorted(SUPPORTED_SUFFIXES))}"
        )
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise ValueError(f"无法读取文件：{exc}") from exc
    if size > MAX_INGEST_BYTES:
        raise ValueError(f"文件超过单文件上限 {MAX_INGEST_MB}MB：{path.name}")
    return path, size


def _document_result(doc_id: int, **extra: Any) -> dict:
    doc = db.get_document(doc_id) or {}
    return {
        "doc_id": doc_id,
        "kb_id": doc.get("kb_id"),
        "filename": doc.get("filename"),
        "filetype": doc.get("filetype"),
        "size": doc.get("size"),
        "status": doc.get("status"),
        "stage": doc.get("stage"),
        "error": doc.get("error"),
        "chunk_count": doc.get("chunk_count"),
        "triple_count": doc.get("triple_count"),
        "embed_tag": doc.get("embed_tag"),
        "note_title": doc.get("note_title"),
        **extra,
    }


async def _post_graph_tasks(doc_id: int) -> dict:
    """与 Web 管线保持一致：实体消解、实体描述、可选图谱补全。"""
    result = {"aliases_merged": 0, "entities_described": 0, "relations_completed": 0}
    try:
        result["aliases_merged"] = await graph.detect_aliases_for_doc(doc_id) or 0
        result["entities_described"] = await graph.describe_entities_for_doc(doc_id) or 0
        if config.get_settings().get("graph", {}).get("completion"):
            result["relations_completed"] = await graph.complete_graph_for_doc(doc_id) or 0
    except Exception as exc:
        result["warning"] = f"图谱后处理失败：{str(exc)[:300]}"
    return result


def _finalize_notes(kb_id: Optional[int]) -> dict:
    if kb_id is None:
        return {"note_edges": 0}
    try:
        if db.note_link_stats(kb_id).get("notes"):
            return {"note_edges": notes.link_notes(kb_id) or 0}
    except Exception as exc:
        return {"note_edges": 0, "warning": f"笔记双链重建失败：{str(exc)[:300]}"}
    return {"note_edges": 0}


async def _run_document_pipeline(doc_id: int, build_graph: Optional[bool] = None) -> dict:
    """解析、分块、向量化、构图，并执行与 Web 相同的图谱/笔记后处理。"""
    await documents.process_document(doc_id, build_graph=build_graph)
    doc = db.get_document(doc_id) or {}
    if doc.get("status") != "done":
        return _document_result(doc_id)

    post_graph = await _post_graph_tasks(doc_id)
    note_result = _finalize_notes(doc.get("kb_id"))
    return _document_result(doc_id, post_graph=post_graph, notes=note_result)


def _copy_file_into_kb(path: Path, size: int, kb_id: int) -> dict:
    digest = folder_source.file_hash(path)
    duplicate = db.find_document_by_hash(digest, kb_id=kb_id)
    if duplicate:
        return {
            "status": "skipped",
            "reason": "duplicate",
            "filename": path.name,
            "existing_doc_id": duplicate["id"],
            "existing_status": duplicate.get("status"),
        }

    doc_id = db.insert_document(
        path.name, path.suffix.lower(), size, digest, kb_id=kb_id
    )
    dest = db.document_path_for(kb_id, doc_id, path.name)
    try:
        shutil.copyfile(path, dest)
    except Exception:
        db.delete_document(doc_id)
        raise
    return {"status": "created", "doc_id": doc_id, "filename": path.name}


def _write_text_into_kb(filename: str, text: str, kb_id: int) -> dict:
    data = text.encode("utf-8")
    if len(data) > MAX_INGEST_BYTES:
        raise ValueError(f"文本超过单文档上限 {MAX_INGEST_MB}MB")
    digest = hashlib.sha256(data).hexdigest()
    duplicate = db.find_document_by_hash(digest, kb_id=kb_id)
    if duplicate:
        return {
            "status": "skipped",
            "reason": "duplicate",
            "filename": filename,
            "existing_doc_id": duplicate["id"],
            "existing_status": duplicate.get("status"),
        }

    suffix = Path(filename).suffix.lower() or ".md"
    doc_id = db.insert_document(filename, suffix, len(data), digest, kb_id=kb_id)
    dest = db.document_path_for(kb_id, doc_id, filename)
    try:
        dest.write_bytes(data)
    except Exception:
        db.delete_document(doc_id)
        raise
    return {"status": "created", "doc_id": doc_id, "filename": filename}


async def _ingest_paths(
    file_paths: list[str], kb_id: int, build_graph: Optional[bool]
) -> list[dict]:
    results = []
    for raw in file_paths:
        try:
            path, size = _prepare_local_file(raw)
            prepared = _copy_file_into_kb(path, size, kb_id)
            if prepared.get("status") == "skipped":
                results.append(prepared)
                continue
            results.append(
                await _run_document_pipeline(prepared["doc_id"], build_graph=build_graph)
            )
        except Exception as exc:
            results.append(
                {"file": str(raw), "status": "error", "error": str(exc)[:500]}
            )
    return results


async def _scan_kb_source(kb_id: int) -> dict:
    result = await asyncio.to_thread(folder_source.sync_kb, kb_id)
    process_ids = result.pop("process_ids", [])
    processed = []
    for doc_id in process_ids:
        try:
            processed.append(await _run_document_pipeline(doc_id))
        except Exception as exc:
            processed.append(
                {"doc_id": doc_id, "status": "error", "error": str(exc)[:500]}
            )
    result["processed"] = processed
    return result


# ---------------------------------------------------------------------------
# 知识库与本地文件
# ---------------------------------------------------------------------------


@mcp.tool()
@_guard("list_knowledge_bases")
def list_knowledge_bases() -> str:
    """列出全部知识库及其文档数、分块数，用于确认可检索范围。"""
    _ensure_db()
    return _dump(db.list_kbs())


@mcp.tool()
@_guard("create_knowledge_base")
async def create_knowledge_base(
    name: str, description: str = "", source_dir: str = ""
) -> str:
    """创建知识库；source_dir 非空时会立即扫描该文件夹并处理新增/变更文档。"""
    _ensure_db()
    clean_name = (name or "").strip()
    if not clean_name:
        return _error("知识库名称不能为空")
    if len(clean_name) > 60:
        return _error("知识库名称过长（最多 60 字）")

    normalized = ""
    if (source_dir or "").strip():
        try:
            normalized = str(folder_source.normalize_dir(source_dir))
        except ValueError as exc:
            return _error(str(exc))

    kb_id = db.create_kb(clean_name, description or "", normalized)
    payload = {"ok": True, "id": kb_id, "source_dir": normalized}
    if normalized:
        try:
            payload["scan"] = await _scan_kb_source(kb_id)
        except (ValueError, OSError) as exc:
            payload["scan_error"] = str(exc)
    return _dump(payload)


@mcp.tool()
@_guard("update_knowledge_base")
def update_knowledge_base(
    kb_id: int, name: str, description: Optional[str] = None
) -> str:
    """修改知识库名称；description 非空时同时修改描述。"""
    _ensure_db()
    if not db.kb_exists(kb_id):
        return _error(f"知识库 {kb_id} 不存在")
    clean_name = (name or "").strip()
    if not clean_name:
        return _error("知识库名称不能为空")
    if len(clean_name) > 60:
        return _error("知识库名称过长（最多 60 字）")
    db.rename_kb(kb_id, clean_name, description)
    return _dump({"ok": True, "knowledge_base": db.get_kb(kb_id)})


@mcp.tool()
@_guard("delete_knowledge_base")
def delete_knowledge_base(kb_id: int, confirm: bool = False) -> str:
    """删除知识库及其文档。必须显式传入 confirm=true 才会执行。"""
    _ensure_db()
    if not confirm:
        return _error("删除操作需要 confirm=true")
    if not db.kb_exists(kb_id):
        return _error(f"知识库 {kb_id} 不存在")
    if db.count_kbs() <= 1:
        return _error("至少需要保留一个知识库")
    removed = db.delete_kb(kb_id)
    return _dump({"ok": True, "removed_docs": removed})


@mcp.tool()
@_guard("list_directories")
def list_directories(path: str = "") -> str:
    """浏览本机目录，供 Agent 找到待解析文档；path 为空时从用户主目录开始。"""
    team = auth.auth_mode() == "team"
    roots = _fs_roots()
    if team and not roots:
        return _error("team 模式未配置 RAG_FS_ROOTS（分号分隔的绝对路径），默认禁止浏览服务器目录")
    raw = (path or "").strip().strip('"').strip("'")
    try:
        if raw:
            current = Path(raw).expanduser().resolve()
            if not _fs_allowed(current):
                return _error("目录超出 RAG_FS_ROOTS 允许范围")
            if not current.is_dir():
                return _error(f"目录不存在：{current}")
        else:
            current = roots[0] if team else (Path.home() if Path.home().is_dir() else Path("/"))
    except OSError:
        return _error("路径无法解析")

    roots = [str(r) for r in roots] if team else []
    if not team:
        if os.name == "nt":
            for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
                drive = Path(f"{letter}:\\")
                try:
                    if drive.exists():
                        roots.append(str(drive))
                except OSError:
                    continue
        else:
            roots = ["/"]

    directories = []
    try:
        entries = sorted(current.iterdir(), key=lambda p: p.name.lower())
    except PermissionError:
        return _error("没有权限访问该目录")
    except OSError as exc:
        return _error(str(exc))
    for entry in entries:
        try:
            if entry.is_dir() and not entry.name.startswith("."):
                directories.append({"name": entry.name, "path": str(entry)})
        except OSError:
            continue
    return _dump(
        {
            "path": str(current),
            "parent": str(current.parent) if current.parent != current and (
                not team or _fs_allowed(current.parent)
            ) else "",
            "dirs": directories,
            "roots": roots,
        }
    )


@mcp.tool()
@_guard("list_supported_files")
def list_supported_files(path: str, recursive: bool = False, limit: int = 200) -> str:
    """列出目录中可解析的 PDF/DOCX/Markdown/TXT/图片文件。"""
    _ensure_db()
    try:
        root = folder_source.normalize_dir(path)
    except ValueError as exc:
        return _error(str(exc))
    if auth.auth_mode() == "team" and not _fs_allowed(root):
        return _error("目录超出 RAG_FS_ROOTS 允许范围")

    iterator = root.rglob("*") if recursive else root.iterdir()
    files = []
    for item in iterator:
        try:
            relative = item.relative_to(root)
            if any(part.startswith(".") for part in relative.parts):
                continue
            if any(part.lower() in folder_source.SKIP_DIRS for part in relative.parts):
                continue
            if not item.is_file() or item.suffix.lower() not in SUPPORTED_SUFFIXES:
                continue
            stat = item.stat()
        except (OSError, ValueError):
            continue
        files.append(
            {
                "name": item.name,
                "path": str(item),
                "relative_path": relative.as_posix(),
                "suffix": item.suffix.lower(),
                "size": stat.st_size,
                "mtime": stat.st_mtime,
            }
        )
        if len(files) >= _clamp(limit, 1, 1000):
            break
    files.sort(key=lambda item: item["relative_path"].lower())
    return _dump({"root": str(root), "recursive": bool(recursive), "files": files})


@mcp.tool()
@_guard("scan_knowledge_base_source")
async def scan_knowledge_base_source(kb_id: int) -> str:
    """扫描知识库绑定的文件夹，同步新增/修改/删除并处理变更文档。"""
    _ensure_db()
    if not db.kb_exists(kb_id):
        return _error(f"知识库 {kb_id} 不存在")
    try:
        return _dump({"ok": True, **(await _scan_kb_source(kb_id))})
    except (ValueError, OSError) as exc:
        return _error(str(exc))


# ---------------------------------------------------------------------------
# 文档解析与生命周期
# ---------------------------------------------------------------------------


@mcp.tool()
@_guard("list_documents")
def list_documents(kb_id: Optional[int] = None, limit: int = 50) -> str:
    """列出知识库中的文档。kb_id 为空时列出全部文档；limit 控制返回条数。"""
    _ensure_db()
    docs = db.list_documents(kb_id=kb_id)
    return _dump(docs[: _clamp(limit, 1, 200)])


@mcp.tool()
@_guard("get_document_status")
def get_document_status(doc_id: int) -> str:
    """查询文档解析、向量化和图谱构建状态。"""
    _ensure_db()
    doc = db.get_document(doc_id)
    if not doc:
        return _error(f"文档 {doc_id} 不存在")
    payload = _document_result(doc_id)
    payload["entity_count"] = len(db.doc_entity_ids(doc_id, limit=10000))
    return _dump(payload)


@mcp.tool()
@_guard("get_document_chunks")
def get_document_chunks(doc_id: int, limit: int = 20, max_chars: int = 1200) -> str:
    """按文档 ID 读取原始分块内容，适合在检索命中后展开全文上下文。"""
    _ensure_db()
    grouped = db.chunks_by_docs([doc_id])
    items = [
        {"chunk_id": chunk_id, "text": _clip(text, max_chars)}
        for chunk_id, text in (grouped.get(doc_id) or [])[: _clamp(limit, 1, 100)]
    ]
    doc = db.get_document(doc_id)
    return _dump(
        {
            "document": {"id": doc_id, "filename": (doc or {}).get("filename")},
            "chunks": items,
        }
    )


@mcp.tool()
@_guard("ingest_document")
async def ingest_document(
    file_path: str, kb_id: Optional[int] = None, build_graph: Optional[bool] = None
) -> str:
    """解析指定的本机文档并入库：提取文本、分块、向量化，可选构建知识图谱。

    build_graph 留空时使用项目设置；重复文档会跳过并返回已有 doc_id。
    """
    _ensure_db()
    try:
        resolved_kb = _resolve_kb(kb_id)
        results = await _ingest_paths([file_path], resolved_kb, build_graph)
    except ValueError as exc:
        return _error(str(exc))
    return _dump(results[0] if results else {"status": "error", "error": "未处理任何文件"})


@mcp.tool()
@_guard("ingest_documents")
async def ingest_documents(
    file_paths: list[str],
    kb_id: Optional[int] = None,
    build_graph: Optional[bool] = None,
) -> str:
    """批量解析本机文档并入库，单次最多 20 个文件。"""
    _ensure_db()
    if not file_paths:
        return _error("file_paths 不能为空")
    if len(file_paths) > MAX_INGEST_FILES:
        return _error(f"单次最多处理 {MAX_INGEST_FILES} 个文件")
    try:
        resolved_kb = _resolve_kb(kb_id)
    except ValueError as exc:
        return _error(str(exc))
    results = await _ingest_paths(file_paths, resolved_kb, build_graph)
    return _dump(
        {
            "kb_id": resolved_kb,
            "total": len(results),
            "created": sum(1 for r in results if r.get("doc_id") and r.get("status") == "done"),
            "skipped": sum(1 for r in results if r.get("status") == "skipped"),
            "failed": sum(1 for r in results if r.get("status") == "error"),
            "results": results,
        }
    )


@mcp.tool()
@_guard("ingest_text")
async def ingest_text(
    title: str,
    text: str,
    kb_id: Optional[int] = None,
    build_graph: Optional[bool] = None,
) -> str:
    """把 Agent 提供的文本保存为 Markdown 文档并执行完整解析入库流程。"""
    _ensure_db()
    if not (text or "").strip():
        return _error("text 不能为空")
    try:
        resolved_kb = _resolve_kb(kb_id)
    except ValueError as exc:
        return _error(str(exc))

    filename = _safe_filename(title or "agent-note", "agent-note.md")
    if Path(filename).suffix.lower() not in SUPPORTED_SUFFIXES:
        filename += ".md"
    try:
        prepared = _write_text_into_kb(filename, text, resolved_kb)
        if prepared.get("status") == "skipped":
            return _dump(prepared)
        return _dump(
            await _run_document_pipeline(prepared["doc_id"], build_graph=build_graph)
        )
    except Exception as exc:
        return _error(f"文本入库失败：{str(exc)[:500]}")


@mcp.tool()
@_guard("reprocess_document")
async def reprocess_document(
    doc_id: int, build_graph: Optional[bool] = None
) -> str:
    """重新解析文档并重建分块、向量和可选知识图谱。"""
    _ensure_db()
    doc = db.get_document(doc_id)
    if not doc:
        return _error(f"文档 {doc_id} 不存在")
    path = db.resolve_document_path(doc)
    if not path.exists():
        return _error("原始文件已丢失，请重新导入或检查文件夹来源")
    db.reset_document_for_reprocess(doc_id)
    return _dump(await _run_document_pipeline(doc_id, build_graph=build_graph))


@mcp.tool()
@_guard("rebuild_document_graph")
async def rebuild_document_graph(doc_id: int) -> str:
    """强制重建指定文档的知识图谱，并执行实体消解与描述后处理。"""
    _ensure_db()
    doc = db.get_document(doc_id)
    if not doc:
        return _error(f"文档 {doc_id} 不存在")
    if doc.get("status") != "done":
        return _error("文档尚未处理完成，无法构建图谱")

    db.update_document(doc_id, status="processing", stage="构建知识图谱", error="")
    try:
        triple_count = await graph.build_graph_for_doc(doc_id, force=True)
        post_graph = await _post_graph_tasks(doc_id)
        note_result = _finalize_notes(doc.get("kb_id"))
        db.update_document(
            doc_id, status="done", stage="", error="", triple_count=triple_count
        )
        return _dump(
            _document_result(
                doc_id, post_graph=post_graph, notes=note_result
            )
        )
    except Exception as exc:
        message = f"图谱构建失败：{str(exc)[:300]}"
        db.update_document(doc_id, status="done", stage="", error=message)
        return _error(message, doc_id=doc_id)


@mcp.tool()
@_guard("delete_document")
def delete_document(doc_id: int, confirm: bool = False) -> str:
    """删除文档及其分块、关系。必须显式传入 confirm=true 才会执行。"""
    _ensure_db()
    if not confirm:
        return _error("删除操作需要 confirm=true")
    doc = db.get_document(doc_id)
    if not doc:
        return _error(f"文档 {doc_id} 不存在")
    db.delete_document(doc_id)
    return _dump({"ok": True, "doc_id": doc_id, "filename": doc.get("filename")})


# ---------------------------------------------------------------------------
# RAG 检索与问答
# ---------------------------------------------------------------------------


@mcp.tool()
@_guard("search_knowledge")
async def search_knowledge(
    query: str,
    kb_id: Optional[int] = None,
    mode: Optional[str] = None,
    web: bool = False,
    max_chars: int = 1000,
) -> str:
    """检索知识库并返回带来源的证据片段。

    mode 可传 vector / graph / graph_read / insights / hybrid / web；
    留空时使用后端已保存的检索配置。web=true 会额外联网检索。
    """
    _ensure_db()
    try:
        chunks, graph_ctx, usage, web_ctx = await rag.retrieve(
            query, mode_override=mode, kb_id=kb_id, web=bool(web)
        )
    except Exception as exc:
        return _error(f"检索失败：{exc}")

    refs = rag.refs_payload(chunks, graph_ctx)
    for ref in refs:
        ref["text"] = _clip(ref.get("text"), max_chars)
    payload = {
        "query": query,
        "mode": mode or (rag.get_settings().get("retrieval") or {}).get("mode", "hybrid"),
        "refs": refs,
        "graph_entities": _jsonable((graph_ctx or {}).get("entities", []))[:30],
        "graph_triples": _jsonable((graph_ctx or {}).get("triples", []))[:20],
        "graph_narrative": _clip((graph_ctx or {}).get("narrative"), 1600),
        "graph_paths": [
            p.get("text") if isinstance(p, dict) else p
            for p in ((graph_ctx or {}).get("paths") or [])[:8]
        ],
        "notes": _clip((graph_ctx or {}).get("notes"), 1200),
        "web": web_ctx,
        "usage": usage,
    }
    return _dump(payload)


@mcp.tool()
@_guard("ask_knowledge")
async def ask_knowledge(
    query: str,
    kb_id: Optional[int] = None,
    mode: Optional[str] = None,
    web: bool = False,
    history: Optional[list[dict]] = None,
    reasoning: Optional[str] = None,
    chat_id: Optional[int] = None,
    persist: bool = False,
) -> str:
    """向知识库提问，返回模型答案、引用、图谱上下文和用量统计。

    history 是可选对话历史。persist=true 时会把本轮问答写入项目会话表；
    chat_id 可用于延续已有会话，延续时自动读取历史。
    """
    _ensure_db()
    if not (query or "").strip():
        return _error("问题不能为空")

    try:
        resolved_kb = kb_id
        if chat_id is not None:
            chat = db.get_chat(chat_id)
            if not chat:
                return _error(f"会话 {chat_id} 不存在")
            if resolved_kb is None:
                resolved_kb = chat.get("kb_id")
            if history is None:
                history = db.get_messages(chat_id)
        resolved_kb = _resolve_kb(resolved_kb)
        if persist and chat_id is None:
            p = _mcp_principal() or authz.Principal.single()
            chat_id = db.create_chat(
                query[:24], kb_id=resolved_kb,
                user_id=p.user_id if p.auth_mode == "team" else None,
            )
        if persist:
            db.add_message(chat_id, "user", query)
    except ValueError as exc:
        return _error(str(exc))

    answer_parts: list[str] = []
    meta: dict = {}
    stats: dict = {}
    error = ""
    try:
        async for event in rag.answer_stream_events(
            query,
            history or [],
            mode_override=mode,
            kb_id=resolved_kb,
            web=bool(web),
            reasoning=reasoning,
        ):
            name = event.get("event")
            data = event.get("data") or {}
            if name == "delta":
                answer_parts.append(str(data.get("text") or ""))
            elif name == "meta":
                meta = data
            elif name == "stats":
                stats = data
            elif name == "error":
                error = str(data.get("message") or "")
    except Exception as exc:
        error = f"问答失败：{exc}"

    answer = "".join(answer_parts)
    refs = meta.get("refs", [])
    message_id = None
    if persist:
        stored = answer if answer.strip() else f"（本轮回答未完成：{error or '模型未返回内容'}）"
        message_id = db.add_message(chat_id, "assistant", stored, refs, stats=stats)

    payload = {
        "query": query,
        "answer": answer,
        "refs": refs,
        "graph_entities": meta.get("graph_entities", []),
        "graph_triples": meta.get("graph_triples", []),
        "graph_paths": meta.get("graph_paths", []),
        "notes": meta.get("notes", ""),
        "search_query": meta.get("search_query"),
        "web": meta.get("web", {}),
        "stats": stats,
        "error": error,
        "chat_id": chat_id,
        "message_id": message_id,
    }
    return _dump(payload)


# ---------------------------------------------------------------------------
# 知识图谱与实体关系
# ---------------------------------------------------------------------------


@mcp.tool()
@_guard("graph_stats")
def graph_stats(kb_id: Optional[int] = None) -> str:
    """获取实体数、关系数以及笔记双链统计；kb_id 为空时统计全库。"""
    _ensure_db()
    payload = db.graph_stats(kb_id=kb_id)
    payload.update(db.note_link_stats(kb_id))
    return _dump(payload)


@mcp.tool()
@_guard("graph_data")
def graph_data(
    query: str = "", kb_id: Optional[int] = None, limit: int = 300
) -> str:
    """返回可视化图谱数据（节点、边、实体类型）；query 非空时围绕匹配实体扩展。"""
    _ensure_db()
    data = db.graph_data(
        limit=_clamp(limit, 1, 500), query=query.strip() or None, kb_id=kb_id
    )
    return _dump(
        {
            "query": query,
            "kb_id": kb_id,
            "counts": {
                "nodes": len(data.get("nodes", [])),
                "links": len(data.get("links", [])),
                "categories": len(data.get("categories", [])),
            },
            **data,
        }
    )


@mcp.tool()
@_guard("graph_search")
async def graph_search(
    query: str, hops: int = 2, top_k: int = 8, kb_id: Optional[int] = None
) -> str:
    """按实体与关系搜索知识图谱，返回相关三元组、实体和证据分块。"""
    _ensure_db()
    try:
        result = await graph.graph_search(
            query,
            hops=_clamp(hops, 1, 3),
            top_k=_clamp(top_k, 1, 40),
            kb_id=kb_id,
        )
    except Exception as exc:
        return _error(f"图谱检索失败：{exc}")
    payload = {
        "query": query,
        "entities": result.get("entities", [])[:40],
        "triples": result.get("triples", [])[:50],
        "chunks": [
            {
                "chunk_id": c.get("chunk_id"),
                "doc_id": c.get("doc_id"),
                "score": c.get("score"),
                "text": _clip(c.get("text"), 1000),
            }
            for c in (result.get("chunks") or [])[: _clamp(top_k, 1, 40)]
        ],
        "usage": result.get("usage"),
    }
    return _dump(payload)


@mcp.tool()
@_guard("read_graph")
async def read_graph(
    query: str = "",
    kb_id: Optional[int] = None,
    hops: int = 2,
    max_chunks: int = 6,
) -> str:
    """把图谱子图解读为实体档案、多跳路径、社群和自然语言摘要。"""
    _ensure_db()
    try:
        result = await graph_context.read_graph(
            query.strip(),
            kb_id=kb_id,
            hops=_clamp(hops, 1, 3),
            max_chunks=_clamp(max_chunks, 1, 20),
        )
    except ProviderError as exc:
        return _error(f"实体链接失败：{exc}")
    except Exception as exc:
        return _error(f"图谱解读失败：{exc}")
    payload = {
        "query": query,
        "narrative": _clip(result.get("narrative"), 6000),
        "entities": result.get("entities", []),
        "paths": result.get("paths", [])[:20],
        "communities": result.get("communities", [])[:20],
        "cards": result.get("cards", [])[:30],
        "triples": result.get("triples", [])[:30],
        "chunks": [
            {
                "chunk_id": c.get("chunk_id"),
                "doc_id": c.get("doc_id"),
                "text": _clip(c.get("text"), 1000),
            }
            for c in (result.get("chunks") or [])[:20]
        ],
        "stats": result.get("stats", {}),
        "usage": result.get("usage"),
    }
    return _dump(payload)


@mcp.tool()
@_guard("graph_insights")
async def graph_insights(
    query: str = "", kb_id: Optional[int] = None, hops: int = 2, top_k: int = 8
) -> str:
    """分析图谱核心实体、实体社群和桥接实体，用于宏观结构洞察。"""
    _ensure_db()
    try:
        result = await graph.graph_insights(
            query,
            hops=_clamp(hops, 1, 3),
            top_k=_clamp(top_k, 1, 40),
            kb_id=kb_id,
        )
    except Exception as exc:
        return _error(f"图谱洞察失败：{exc}")
    return _dump(
        {
            "query": query,
            "entities": result.get("entities", []),
            "triples": result.get("triples", [])[:60],
            "insights": [
                _clip(c.get("text"), 3000) for c in (result.get("chunks") or [])
            ],
            "usage": result.get("usage"),
        }
    )


@mcp.tool()
@_guard("search_entities")
def search_entities(query: str, kb_id: Optional[int] = None, limit: int = 30) -> str:
    """按名称或别名搜索实体；指定 kb_id 时只保留该知识库中的实体。"""
    _ensure_db()
    rows = db.search_entities(query, limit=_clamp(limit, 1, 200))
    if kb_id is not None:
        allowed = db.entity_ids_in_kb(kb_id)
        rows = [row for row in rows if row["id"] in allowed]
    return _dump({"query": query, "kb_id": kb_id, "entities": rows})


@mcp.tool()
@_guard("entity_detail")
def entity_detail(
    entity_id: int,
    kb_id: Optional[int] = None,
    relation_limit: int = 100,
    evidence_limit: int = 5,
) -> str:
    """查看实体定义、别名、关系三元组以及支撑这些关系的原文证据。"""
    _ensure_db()
    detail = db.entity_detail(entity_id, kb_id=kb_id)
    if detail is None:
        return _error(f"实体 {entity_id} 不存在")
    detail["relations"] = detail.get("relations", [])[: _clamp(relation_limit, 1, 500)]
    detail["evidence"] = db.entity_evidence(
        entity_id, limit=_clamp(evidence_limit, 0, 20), kb_id=kb_id
    )
    return _dump(detail)


# ---------------------------------------------------------------------------
# Markdown 笔记与双链
# ---------------------------------------------------------------------------


@mcp.tool()
@_guard("list_notes")
def list_notes(kb_id: Optional[int] = None, limit: int = 100) -> str:
    """列出 Markdown 笔记、双链统计和未解析链接。"""
    _ensure_db()
    return _dump(
        {
            "notes": db.notes_in_kb(kb_id)[: _clamp(limit, 1, 500)],
            "stats": db.note_link_stats(kb_id),
            "unresolved": db.unresolved_links(kb_id, limit=20),
        }
    )


@mcp.tool()
@_guard("note_links")
def note_links(
    doc_id: int, backlink_limit: int = 50, outlink_limit: int = 100
) -> str:
    """查看某篇 Markdown 笔记的元数据、反向链接和出链。"""
    _ensure_db()
    meta = db.get_note_meta(doc_id)
    if not meta:
        return _error(f"文档 {doc_id} 不存在")
    if not meta.get("title"):
        return _error("该文档不是 Markdown 笔记，没有双链信息")
    return _dump(
        {
            "meta": meta,
            "backlinks": db.note_backlinks(
                doc_id, limit=_clamp(backlink_limit, 1, 200)
            ),
            "outlinks": db.note_outlinks(doc_id, limit=_clamp(outlink_limit, 1, 500)),
        }
    )


@mcp.tool()
@_guard("note_context")
def note_context(doc_id: int, backlink_limit: int = 5) -> str:
    """读取某篇笔记的正文摘要与反向链接上下文。"""
    _ensure_db()
    doc = db.get_document(doc_id)
    if not doc:
        return _error(f"文档 {doc_id} 不存在")
    return _dump(
        {
            "doc_id": doc_id,
            "note_title": doc.get("note_title") or "",
            "context": _clip(
                notes.note_context(
                    doc_id, backlink_limit=_clamp(backlink_limit, 0, 20)
                ),
                6000,
            ),
        }
    )


@mcp.tool()
@_guard("relink_notes")
def relink_notes(kb_id: Optional[int] = None) -> str:
    """回填笔记元数据、重新解析双链并重建图谱中的 wikilink 边。"""
    _ensure_db()
    backfilled = notes.backfill_notes(kb_id)
    resolved = db.resolve_note_links(kb_id)
    edges = notes.link_notes(kb_id)
    return _dump(
        {
            "ok": True,
            "backfilled": backfilled,
            "resolved": resolved,
            "edges": edges,
            "stats": db.note_link_stats(kb_id),
        }
    )


# ---------------------------------------------------------------------------
# 会话与反馈
# ---------------------------------------------------------------------------


@mcp.tool()
@_guard("list_chats")
def list_chats() -> str:
    """列出当前身份可见的问答会话。"""
    _ensure_db()
    p = _mcp_principal() or authz.Principal.single()
    if p.auth_mode == "team":
        return _dump(db.list_chats(
            user_id=p.user_id, scope=authz.scope_for(p), include_all=p.is_admin,
        ))
    return _dump(db.list_chats())


@mcp.tool()
@_guard("get_chat_messages")
def get_chat_messages(chat_id: int) -> str:
    """读取指定会话的消息、引用和用量统计。"""
    _ensure_db()
    if not db.get_chat(chat_id):
        return _error(f"会话 {chat_id} 不存在")
    return _dump(db.get_messages(chat_id))


@mcp.tool()
@_guard("delete_chat")
def delete_chat(chat_id: int, confirm: bool = False) -> str:
    """删除会话及其消息。必须显式传入 confirm=true 才会执行。"""
    _ensure_db()
    if not confirm:
        return _error("删除操作需要 confirm=true")
    if not db.get_chat(chat_id):
        return _error(f"会话 {chat_id} 不存在")
    db.delete_chat(chat_id)
    return _dump({"ok": True, "chat_id": chat_id})


@mcp.tool()
@_guard("submit_feedback")
def submit_feedback(message_id: int, vote: int) -> str:
    """给助手回答点赞或点踩；vote>=0 为赞同，vote<0 为反对。"""
    _ensure_db()
    message = db.get_message(message_id)
    if not message or message.get("role") != "assistant":
        return _error("消息不存在或不是助手回答")
    p = _mcp_principal() or authz.Principal.single()
    chat = db.get_chat(message["chat_id"])
    if p.auth_mode == "team" and (
        not chat or (not p.is_admin and chat.get("user_id") != p.user_id)
    ):
        return _error("消息不存在或无权访问")
    query = db.prev_user_query(message["chat_id"], message_id)
    normalized_vote = 1 if int(vote) >= 0 else -1
    items = [
        (message["chat_id"], message_id, ref["chunk_id"], query, normalized_vote)
        for ref in message.get("refs", [])
        if isinstance(ref, dict) and ref.get("chunk_id")
    ]
    return _dump({"ok": True, "recorded": db.add_feedback_bulk(items)})


# ---------------------------------------------------------------------------
# 模型与运行配置（不开放 API Key 写入）
# ---------------------------------------------------------------------------


@mcp.tool()
@_guard("get_runtime_settings")
def get_runtime_settings() -> str:
    """读取当前运行配置；API Key 仅返回打码值。"""
    _ensure_db()
    return _dump(config.mask_settings(config.get_settings()))


@mcp.tool()
@_guard("update_runtime_settings")
def update_runtime_settings(
    retrieval: Optional[dict] = None,
    graph_settings: Optional[dict] = None,
    ontology: Optional[dict] = None,
) -> str:
    """更新检索、图谱和本体配置；不开放模型端点与 API Key 修改。"""
    _ensure_db()
    updates = {}
    if retrieval is not None:
        updates["retrieval"] = retrieval
    if graph_settings is not None:
        updates["graph"] = graph_settings
    if ontology is not None:
        updates["ontology"] = ontology
    if not updates:
        return _error("至少提供一个要更新的配置段")
    saved = config.save_settings(updates)
    return _dump({"ok": True, "settings": config.mask_settings(saved)})


@mcp.tool()
@_guard("list_model_presets")
def list_model_presets() -> str:
    """列出项目内置的模型服务预设。"""
    _ensure_db()
    return _dump(config.PRESETS)


@mcp.tool()
@_guard("test_model_section")
async def test_model_section(section: str) -> str:
    """测试 LLM/Embedding/Rerank/OCR 四个模型配置段的连通性。"""
    _ensure_db()
    if section not in MODEL_SECTIONS:
        return _error(f"section 必须是 {'/'.join(MODEL_SECTIONS)}")
    try:
        return _dump(await provider_test_section(section))
    except ProviderError as exc:
        return _error(str(exc), section=section)


@mcp.tool()
@_guard("list_models")
async def list_models(section: str) -> str:
    """查询模型服务端点当前可用的模型列表。"""
    _ensure_db()
    if section not in MODEL_SECTIONS:
        return _error(f"section 必须是 {'/'.join(MODEL_SECTIONS)}")
    try:
        return _dump(await provider_list_models(section))
    except ProviderError as exc:
        return _dump({"ok": False, "models": [], "error": str(exc), "section": section})


class _McpGatewayASGI:
    """HTTP 传输的传输级鉴权：在 MCP 会话建立前拒绝无凭证/无效凭证并写审计。"""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        from starlette.responses import JSONResponse
        headers = dict(scope.get("headers") or [])
        auth_header = headers.get(b"authorization", b"").decode("latin-1")
        trace_header = headers.get(b"x-trace-id", b"").decode("latin-1")
        t_transport = _MCP_TRANSPORT.set("streamable-http")
        t_auth = _MCP_AUTH_HEADER.set(auth_header)
        t_trace = audit.set_trace_id(trace_header)
        try:
            need_token = auth.auth_mode() == "team" or os.environ.get("RAG_MCP_REQUIRE_TOKEN") == "1"
            if need_token:
                token = auth_header[7:].strip() if auth_header.lower().startswith("bearer ") else ""
                principal = auth.resolve_api_token(token) if token else None
                if principal is None:
                    audit.audit_event(
                        "mcp.http_denied", decision="deny", result="error",
                        error="HTTP 模式缺少或无效 Bearer Token", tool=scope.get("path", "/mcp"),
                    )
                    resp = JSONResponse(
                        {"error": "未认证：HTTP 模式必须提供有效的 Bearer API Token"},
                        status_code=401,
                    )
                    await resp(scope, receive, send)
                    return
            await self.app(scope, receive, send)
        finally:
            audit.reset_trace_id(t_trace)
            _MCP_AUTH_HEADER.reset(t_auth)
            _MCP_TRANSPORT.reset(t_transport)


def main() -> None:
    parser = argparse.ArgumentParser(description="RAG Graph QA MCP Server")
    parser.add_argument(
        "--transport",
        choices=["stdio", "streamable-http"],
        default="stdio",
        help="传输方式：stdio（默认，供本地 Agent 挂载）或 streamable-http",
    )
    parser.add_argument("--host", default="127.0.0.1", help="HTTP 监听地址，默认仅本机")
    parser.add_argument("--port", type=int, default=8731, help="HTTP 端口，默认 8731")
    args = parser.parse_args()

    mcp.settings.host = args.host
    mcp.settings.port = args.port
    if args.transport == "streamable-http":
        try:
            auth.check_listen_guard(args.host)
        except auth.InsecureListenError as exc:
            print(f"[启动拒绝] {exc}", file=sys.stderr)
            raise SystemExit(2)
        import uvicorn
        print(f"[*] MCP Streamable HTTP: http://{args.host}:{args.port}/mcp")
        uvicorn.run(_McpGatewayASGI(mcp.streamable_http_app()),
                    host=args.host, port=args.port, log_level="info")
    else:
        _MCP_TRANSPORT.set("stdio")
        mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
