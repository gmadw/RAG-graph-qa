
import asyncio
import hashlib
import json
import os
from pathlib import Path

from fastapi import FastAPI, UploadFile, File, BackgroundTasks, HTTPException
from fastapi.responses import FileResponse, StreamingResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from . import db, config, documents, folder_source, graph, notes, rag
from .providers import test_section, list_models, ProviderError

ROOT = Path(__file__).resolve().parent.parent.parent
FRONTEND = ROOT / "frontend"

if os.environ.get("RAG_FRONTEND"):
    FRONTEND = Path(os.environ["RAG_FRONTEND"])



_BACKGROUND_TASKS: set = set()

app = FastAPI(title="RAG Graph QA", version="1.0.0")
app.add_middleware(
    CORSMiddleware,




    allow_origin_regex=r"^https?://(localhost|127\.0\.0\.1|\[::1\])(:\d+)?$",
    allow_origins=[o.strip() for o in os.environ.get("RAG_CORS_ORIGINS", "").split(",") if o.strip()],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.middleware("http")
async def frontend_no_cache(request, call_next):

    response = await call_next(request)
    path = request.url.path
    if path == "/" or path.startswith("/static/") or path.endswith(
        (".html", ".js", ".css", ".map")
    ):
        if "cache-control" not in {k.lower() for k in response.headers}:
            response.headers["Cache-Control"] = "no-cache, must-revalidate"
    return response



ALLOWED_SUFFIXES = folder_source.SUPPORTED_SUFFIXES


@app.on_event("startup")
def startup():
    db.init_db()




@app.get("/")
def index():
    return FileResponse(FRONTEND / "index.html")




@app.get("/api/presets")
def presets():
    return config.PRESETS


@app.get("/api/settings")
def get_settings():
    return config.mask_settings(config.get_settings())


class SettingsIn(BaseModel):
    llm: dict | None = None
    embedding: dict | None = None
    rerank: dict | None = None
    ocr: dict | None = None
    graph: dict | None = None
    retrieval: dict | None = None
    ontology: dict | None = None


@app.put("/api/settings")
def put_settings(cfg: SettingsIn):
    saved = config.save_settings(cfg.model_dump(exclude_none=True))
    return {"ok": True, "settings": config.mask_settings(saved)}


@app.post("/api/settings/test/{section}")
async def test_conn(section: str):
    if section not in ("llm", "embedding", "rerank", "ocr"):
        raise HTTPException(400, "section 必须是 llm/embedding/rerank/ocr")
    return await test_section(section)


@app.get("/api/settings/models/{section}")
async def probe_models(section: str):

    if section not in ("llm", "embedding", "rerank", "ocr"):
        raise HTTPException(400, "section 必须是 llm/embedding/rerank/ocr")
    try:
        return await list_models(section)
    except ProviderError as e:
        return {"ok": False, "models": [], "error": str(e)}




class KbIn(BaseModel):
    name: str

    description: str | None = None

    source_dir: str | None = None


@app.get("/api/kbs")
def list_kbs():
    return db.list_kbs()


@app.post("/api/kbs")
async def create_kb(body: KbIn, background: BackgroundTasks):
    name = (body.name or "").strip()
    if not name:
        raise HTTPException(400, "知识库名称不能为空")
    if len(name) > 60:
        raise HTTPException(400, "知识库名称过长（最多 60 字）")
    source_dir = ""
    if (body.source_dir or "").strip():
        try:
            source_dir = str(folder_source.normalize_dir(body.source_dir))
        except ValueError as e:
            raise HTTPException(400, str(e))
    kb_id = db.create_kb(name, body.description or "", source_dir)
    if not source_dir:
        return {"ok": True, "id": kb_id}
    try:
        result = await asyncio.to_thread(folder_source.sync_kb, kb_id)
    except (ValueError, OSError) as e:

        return {"ok": True, "id": kb_id, "source_dir": source_dir, "scan_error": str(e)}
    background.add_task(_run_folder_pipeline, kb_id, result.pop("process_ids"))
    return {"ok": True, "id": kb_id, "scan": result}


@app.put("/api/kbs/{kb_id}")
def update_kb(kb_id: int, body: KbIn):
    if not db.kb_exists(kb_id):
        raise HTTPException(404, "知识库不存在")
    name = (body.name or "").strip()
    if not name:
        raise HTTPException(400, "知识库名称不能为空")
    if len(name) > 60:
        raise HTTPException(400, "知识库名称过长（最多 60 字）")
    db.rename_kb(kb_id, name, body.description)
    return {"ok": True}


@app.delete("/api/kbs/{kb_id}")
def delete_kb(kb_id: int):
    if not db.kb_exists(kb_id):
        raise HTTPException(404, "知识库不存在")
    if db.count_kbs() <= 1:
        raise HTTPException(400, "至少需要保留一个知识库")
    removed = db.delete_kb(kb_id)
    return {"ok": True, "removed_docs": removed}


@app.post("/api/kbs/{kb_id}/source/scan")
async def scan_kb_source(kb_id: int, background: BackgroundTasks):

    if not db.kb_exists(kb_id):
        raise HTTPException(404, "知识库不存在")
    try:

        async with _pipeline_lock:
            result = await asyncio.to_thread(folder_source.sync_kb, kb_id)
    except (ValueError, OSError) as e:
        raise HTTPException(400, str(e))
    background.add_task(_run_folder_pipeline, kb_id, result.pop("process_ids"))
    return {"ok": True, **result}


@app.get("/api/fs/dirs")
def browse_dirs(path: str = ""):

    raw = (path or "").strip().strip('"').strip("'")
    if raw:
        try:
            cur = Path(raw).expanduser().resolve()
        except OSError:
            raise HTTPException(400, "路径无法解析")
        if not cur.is_dir():
            raise HTTPException(400, f"目录不存在：{cur}")
    else:
        home = Path.home()
        cur = home if home.is_dir() else Path("/")
    roots = []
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
    dirs = []
    try:
        entries = sorted(cur.iterdir(), key=lambda p: p.name.lower())
    except PermissionError:
        raise HTTPException(403, "没有权限访问该目录")
    except OSError as e:
        raise HTTPException(400, str(e))
    for entry in entries:
        try:
            if entry.is_dir() and not entry.name.startswith("."):
                dirs.append({"name": entry.name, "path": str(entry)})
        except OSError:
            continue
    return {
        "path": str(cur),
        "parent": str(cur.parent) if cur.parent != cur else "",
        "dirs": dirs,
        "roots": roots,
    }





MAX_UPLOAD_FILES = 20
MAX_UPLOAD_MB = int(os.environ.get("RAG_MAX_UPLOAD_MB", "100"))
MAX_UPLOAD_BYTES = MAX_UPLOAD_MB * 1024 * 1024


@app.post("/api/documents/upload")
async def upload(files: list[UploadFile] = File(...), kb_id: int | None = None,
                 background: BackgroundTasks = None):
    if len(files) > MAX_UPLOAD_FILES:
        raise HTTPException(413, f"单次最多上传 {MAX_UPLOAD_FILES} 个文件，请分批导入")
    if kb_id is None:
        kbs = db.list_kbs()
        kb_id = kbs[0]["id"] if kbs else None
    elif not db.kb_exists(kb_id):
        raise HTTPException(400, "指定的知识库不存在")


    rejected = []
    prepared = []
    for f in files:

        safe_name = Path((f.filename or "upload").replace("\\", "/")).name or "upload"
        suffix = Path(safe_name).suffix.lower()
        if suffix not in ALLOWED_SUFFIXES:
            rejected.append(safe_name)
            continue
        prepared.append((f, safe_name))
    if rejected and not prepared:
        raise HTTPException(
            400, f"不支持的文件类型：{ '、'.join(rejected[:5]) }{'…' if len(rejected) > 5 else ''}，"
                 "仅支持 pdf/docx/md/txt 与常见图片格式"
        )
    saved_ids = []
    skipped = []
    for f, safe_name in prepared:
        suffix = Path(safe_name).suffix.lower()
        doc_id = db.insert_document(safe_name, suffix, 0, "", kb_id=kb_id)
        dest = db.document_path_for(kb_id, doc_id, safe_name)
        size = 0
        hasher = hashlib.sha256()
        try:
            with open(dest, "wb") as out:
                while True:
                    buf = await f.read(1024 * 256)
                    if not buf:
                        break
                    size += len(buf)
                    if size > MAX_UPLOAD_BYTES:
                        raise HTTPException(
                            413,
                            f"文件 {safe_name} 超过单文件上限 {MAX_UPLOAD_MB}MB，已中止保存",
                        )
                    hasher.update(buf)
                    out.write(buf)
        except HTTPException:

            db.delete_document(doc_id)
            try:
                dest.unlink()
            except OSError:
                pass
            raise
        except Exception:

            db.delete_document(doc_id)
            try:
                dest.unlink()
            except OSError:
                pass
            raise HTTPException(500, f"文件 {safe_name} 保存失败")
        content_hash = hasher.hexdigest()
        dup = db.find_document_by_hash(content_hash, kb_id=kb_id)
        if dup:

            db.delete_document(doc_id)
            try:
                dest.unlink()
            except OSError:
                pass
            skipped.append({"filename": safe_name, "existing_id": dup["id"]})
            continue
        db.update_document(doc_id, size=size, content_hash=content_hash)
        saved_ids.append(doc_id)
    if saved_ids:


        background.add_task(_run_batch_pipeline, saved_ids)
    return {"ok": True, "doc_ids": saved_ids, "skipped": skipped, "rejected": rejected}


async def _run_pipeline(doc_id: int):

    async with _pipeline_lock:
        await _process_one(doc_id)
        kb_id = (db.get_document(doc_id) or {}).get("kb_id")
        await _finalize_kb_notes(kb_id)


async def _process_one(doc_id: int):
    await documents.process_document(doc_id)
    await _post_graph_tasks(doc_id, kb_finalize=False)


async def _run_batch_pipeline(doc_ids: list[int]):

    async with _pipeline_lock:
        kb_ids = set()
        for doc_id in doc_ids:
            d = db.get_document(doc_id) or {}
            if d.get("kb_id") is not None:
                kb_ids.add(d["kb_id"])
            try:
                await _process_one(doc_id)
            except Exception as e:

                print(f"[pipeline] 文档#{doc_id} 处理失败（已忽略）：{e}")
        for kb_id in kb_ids:
            await _finalize_kb_notes(kb_id)


async def _run_folder_pipeline(kb_id: int, doc_ids: list[int]):

    async with _pipeline_lock:
        for doc_id in doc_ids:
            try:
                await _process_one(doc_id)
            except Exception as e:
                print(f"[folder] 文档#{doc_id} 处理失败（已忽略）：{e}")
        await _finalize_kb_notes(kb_id)


async def _finalize_kb_notes(kb_id):

    try:
        if db.note_link_stats(kb_id)["notes"]:
            edges = notes.link_notes(kb_id)
            if edges:
                print(f"[notes] 知识库#{kb_id} 双链边：{edges} 条")
    except Exception as e:
        print(f"[notes] 知识库#{kb_id} 双链重建失败（已忽略）：{e}")


async def _post_graph_tasks(doc_id: int, *, kb_finalize: bool = True):

    try:
        merged = await graph.detect_aliases_for_doc(doc_id)
        if merged:
            print(f"[graph] 文档#{doc_id} 实体消解：合并 {merged} 个别名实体")
        described = await graph.describe_entities_for_doc(doc_id)
        if described:
            print(f"[graph] 文档#{doc_id} 实体描述：生成 {described} 条")
        if config.get_settings().get("graph", {}).get("completion"):
            added = await graph.complete_graph_for_doc(doc_id)
            if added:
                print(f"[graph] 文档#{doc_id} 图谱补全：新增 {added} 条推断关系")
    except Exception as e:
        print(f"[graph] 文档#{doc_id} 图谱后处理失败（已忽略）：{e}")
    if kb_finalize:
        kb_id = (db.get_document(doc_id) or {}).get("kb_id")
        await _finalize_kb_notes(kb_id)


_pipeline_lock = asyncio.Lock()


@app.get("/api/documents")
def list_docs(kb_id: int | None = None):
    return db.list_documents(kb_id)


@app.delete("/api/documents/{doc_id}")
def del_doc(doc_id: int):
    if not db.get_document(doc_id):
        raise HTTPException(404, "文档不存在")
    db.delete_document(doc_id)
    return {"ok": True}


@app.post("/api/documents/{doc_id}/reprocess")
async def reprocess_doc(doc_id: int, background: BackgroundTasks):

    doc = db.get_document(doc_id)
    if not doc:
        raise HTTPException(404, "文档不存在")
    path = db.resolve_document_path(doc)
    if not path.exists():
        if (doc.get("source_path") or "").strip():
            raise HTTPException(400, "原文件已不在文件夹原位，请重新扫描或检查该目录")
        raise HTTPException(400, "原始文件已丢失，请重新上传")
    db.reset_document_for_reprocess(doc_id)
    background.add_task(_run_pipeline, doc_id)
    return {"ok": True}


@app.post("/api/documents/{doc_id}/graph")
async def rebuild_graph(doc_id: int, background: BackgroundTasks):
    doc = db.get_document(doc_id)
    if not doc:
        raise HTTPException(404, "文档不存在")
    if doc["status"] != "done":
        raise HTTPException(400, "文档尚未处理完成，无法构建图谱")
    db.update_document(doc_id, status="processing", stage="构建知识图谱", error="")
    background.add_task(_run_graph_build, doc_id)
    return {"ok": True}


async def _run_graph_build(doc_id: int):
    async with _pipeline_lock:
        try:
            count = await graph.build_graph_for_doc(doc_id, force=True)
            await _post_graph_tasks(doc_id)

            db.update_document(doc_id, status="done", stage="", error="", triple_count=count)
        except Exception as e:
            db.update_document(doc_id, status="done", error=f"图谱构建失败：{e}")




@app.get("/api/graph")
def get_graph(limit: int = 300, q: str = "", kb_id: int | None = None):
    return db.graph_data(limit=limit, query=q.strip() or None, kb_id=kb_id)


@app.get("/api/graph/stats")
def graph_stats_api(kb_id: int | None = None):

    out = db.graph_stats(kb_id)
    out.update(db.note_link_stats(kb_id))
    return out


@app.get("/api/graph/read")
async def graph_read_api(q: str = "", kb_id: int | None = None, hops: int = 2):

    from . import graph_context
    try:
        g = await graph_context.read_graph(q.strip(), kb_id=kb_id, hops=max(1, min(hops, 3)))
    except ProviderError as e:
        raise HTTPException(502, f"实体链接失败：{e}")
    return {
        "narrative": g["narrative"],
        "entities": g["entities"],
        "paths": g["paths"],
        "communities": g["communities"],
        "triples": g["triples"][:30],
        "stats": g["stats"],
    }




@app.get("/api/notes")
def list_notes(kb_id: int | None = None):

    return {
        "notes": db.notes_in_kb(kb_id),
        "stats": db.note_link_stats(kb_id),
        "unresolved": db.unresolved_links(kb_id, limit=20),
    }


@app.get("/api/notes/{doc_id}/backlinks")
def note_backlinks_api(doc_id: int):

    meta = db.get_note_meta(doc_id)
    if not meta:
        raise HTTPException(404, "文档不存在")
    if not meta.get("title"):
        raise HTTPException(400, "该文档不是 Markdown 笔记，没有双链信息")
    return {
        "meta": meta,
        "backlinks": db.note_backlinks(doc_id, limit=50),
        "outlinks": db.note_outlinks(doc_id, limit=100),
    }


class RelinkIn(BaseModel):
    kb_id: int | None = None


@app.post("/api/notes/relink")
def relink_notes(body: RelinkIn):

    backfilled = notes.backfill_notes(body.kb_id)
    resolved = db.resolve_note_links(body.kb_id)
    edges = notes.link_notes(body.kb_id)
    return {"ok": True, "backfilled": backfilled, "resolved": resolved, "edges": edges,
            "stats": db.note_link_stats(body.kb_id)}


@app.get("/api/graph/entity/{entity_id}")
def entity_api(entity_id: int, kb_id: int | None = None):
    d = db.entity_detail(entity_id, kb_id=kb_id)
    if not d:
        raise HTTPException(404, "实体不存在")
    return d




class ChatIn(BaseModel):
    chat_id: int | None = None


    query: str = Field(..., min_length=1, max_length=8000)
    mode: str | None = None
    kb_id: int | None = None
    web: bool | None = False

    reasoning: str | None = None


def _prepare_chat_sync(body: ChatIn):

    query = body.query.strip()
    kb_id = body.kb_id
    if body.chat_id:
        chat_row = db.get_chat(body.chat_id)
        if not chat_row:
            body.chat_id = None
        else:
            kb_id = chat_row.get("kb_id") or kb_id
    if kb_id is not None and not db.kb_exists(kb_id):
        kb_id = None
    if kb_id is None:
        kbs = db.list_kbs()
        kb_id = kbs[0]["id"] if kbs else None
    if not body.chat_id:
        body.chat_id = db.create_chat(query[:24], kb_id=kb_id)
    history = db.get_messages(body.chat_id)
    db.add_message(body.chat_id, "user", query)
    return kb_id, history


@app.post("/api/chat")
async def chat(body: ChatIn):
    query = body.query.strip()
    if not query:
        raise HTTPException(400, "问题不能为空")
    kb_id, history = await asyncio.to_thread(_prepare_chat_sync, body)



    queue: asyncio.Queue = asyncio.Queue()
    _DONE = object()

    async def produce():
        answer_parts, refs, stats, msg_id = [], [], None, None
        try:
            async for ev in rag.answer_stream_events(
                query, history, mode_override=body.mode, kb_id=kb_id, web=bool(body.web),
                reasoning=(body.reasoning or None),
            ):
                await queue.put(ev)
                if ev["event"] == "meta":
                    refs = ev["data"].get("refs", [])
                elif ev["event"] == "stats":
                    stats = ev["data"]
                elif ev["event"] == "delta":
                    answer_parts.append(ev["data"]["text"])
        except Exception as e:
            await queue.put({"event": "error", "data": {"message": str(e)[:300]}})
        finally:

            try:
                text = "".join(answer_parts)
                if text.strip():
                    msg_id = db.add_message(body.chat_id, "assistant", text, refs, stats=stats)
                else:
                    msg_id = db.add_message(
                        body.chat_id, "assistant",
                        "（本轮回答未完成：模型未返回内容或生成被中断，请重新提问）", [],
                    )
            except Exception:
                pass
            await queue.put({"event": "end", "data": {
                "chat_id": body.chat_id, "message_id": msg_id, "kb_id": kb_id}})
            await queue.put(_DONE)

    task = asyncio.create_task(produce())
    _BACKGROUND_TASKS.add(task)
    task.add_done_callback(_BACKGROUND_TASKS.discard)

    async def gen():


        yield f"event: chat\ndata: {json.dumps({'chat_id': body.chat_id, 'kb_id': kb_id}, ensure_ascii=False)}\n\n"
        while True:
            ev = await queue.get()
            if ev is _DONE:
                break
            yield f"event: {ev['event']}\ndata: {json.dumps(ev['data'], ensure_ascii=False)}\n\n"



    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no",
                                      "X-Chat-Id": str(body.chat_id)})


@app.get("/api/chats")
def chats():
    return db.list_chats()


class FeedbackIn(BaseModel):
    message_id: int
    vote: int


@app.post("/api/feedback")
async def feedback(body: FeedbackIn):

    def _sync():
        msg = db.get_message(body.message_id)
        if not msg or msg["role"] != "assistant":
            raise HTTPException(400, "消息不存在或不是助手回答")
        query = db.prev_user_query(msg["chat_id"], body.message_id)
        vote = 1 if body.vote >= 0 else -1
        items = [
            (msg["chat_id"], body.message_id, r["chunk_id"], query, vote)
            for r in msg["refs"]
            if isinstance(r, dict) and r.get("chunk_id")
        ]
        return db.add_feedback_bulk(items)

    recorded = await asyncio.to_thread(_sync)
    return {"ok": True, "recorded": recorded}


@app.get("/api/chats/{chat_id}/messages")
def chat_messages(chat_id: int):
    return db.get_messages(chat_id)


@app.delete("/api/chats/{chat_id}")
def del_chat(chat_id: int):
    db.delete_chat(chat_id)
    return {"ok": True}




class RetrieveIn(BaseModel):
    query: str = Field(..., min_length=1, max_length=8000)
    mode: str | None = None
    kb_id: int | None = None
    web: bool = False


@app.post("/api/retrieve-preview")
async def retrieve_preview(body: RetrieveIn):
    try:
        chunks, gctx, _aux, web_ctx = await rag.retrieve(
            body.query, mode_override=body.mode, kb_id=body.kb_id, web=bool(body.web)
        )
    except ProviderError as e:
        return JSONResponse({"error": str(e)}, status_code=502)
    return {
        "chunks": [
            {
                "n": i,
                "doc": (c.get("title") or c.get("url") or "网页")
                       if c.get("source") == "web" else _doc_name(c["doc_id"]),
                "score": round(float(c.get("score", 0)), 4),
                "text": c["text"][:600],
                "url": c.get("url"),
                "source": c.get("source"),
            }
            for i, c in enumerate(chunks, 1)
        ],
        "graph_entities": gctx.get("entities", []),
        "graph_triples": gctx.get("triples", [])[:30],
        "graph_narrative": (gctx.get("narrative") or "")[:2000],
        "graph_paths": [p.get("text") for p in (gctx.get("paths") or [])][:8],
        "notes": (gctx.get("notes") or "")[:1500],
        "web": web_ctx,
    }


def _doc_name(doc_id: int) -> str:

    if not doc_id:
        return "图谱洞察"
    d = db.get_document(doc_id)
    return d["filename"] if d else f"文档#{doc_id}"


app.mount("/static", StaticFiles(directory=str(FRONTEND / "static")), name="static")
