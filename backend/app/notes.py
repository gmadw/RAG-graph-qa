
import re
from pathlib import Path

from . import db

NOTE_SUFFIXES = {".md", ".markdown"}
NOTE_ENTITY_TYPE = "笔记"
MAX_LINKS_PER_NOTE = 500

_FM_FENCE = "---"
_WIKILINK_RE = re.compile(r"(!?)\[\[([^\[\]]{1,300})\]\]")


_MDLINK_RE = re.compile(r"(?<!!)\[([^\]\n]{1,120})\]\(\s*<?([^)\s>]{1,300})>?(?:\s+\"[^\"]*\")?\s*\)")

_TAG_RE = re.compile(r"(?<![#\w/])#([A-Za-z0-9_\u4e00-\u9fff][\w\u4e00-\u9fff/\-]{0,40})")
_FENCE_RE = re.compile(r"```.*?```|~~~.*?~~~", re.S)
_LIST_ITEM_RE = re.compile(r"^\s*-\s+(.+?)\s*$")


def is_note(path) -> bool:

    return Path(str(path)).suffix.lower() in NOTE_SUFFIXES




def _clean_scalar(value: str) -> str:
    v = (value or "").strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
        v = v[1:-1]
    return v.strip()


def _split_inline_list(value: str) -> list:

    v = value.strip()
    if v.startswith("[") and v.endswith("]"):
        v = v[1:-1]
    return [_clean_scalar(x) for x in re.split(r"[,，]", v) if _clean_scalar(x)]


def _parse_frontmatter_block(lines) -> dict:

    meta, current_key, current_list = {}, None, False
    for raw in lines:
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        item = _LIST_ITEM_RE.match(raw)
        if item and current_key:
            if not current_list:
                meta[current_key] = []
                current_list = True
            meta[current_key].append(_clean_scalar(item.group(1)))
            continue
        if ":" not in raw:
            continue
        key, _, value = raw.partition(":")
        key, value = key.strip(), value.strip()
        if not key:
            continue
        current_key, current_list = key, False
        if value == "":
            meta[key] = []
            continue
        if value.startswith("[") or "," in value:
            meta[key] = _split_inline_list(value)
        else:
            meta[key] = _clean_scalar(value)
    return meta


def parse_frontmatter(text: str):

    if not (text or "").startswith(_FM_FENCE):
        return {}, text or ""
    lines = (text or "").splitlines()
    if lines[0].strip() != _FM_FENCE:
        return {}, text
    end = None
    for i in range(1, min(len(lines), 300)):
        if lines[i].strip() == _FM_FENCE:
            end = i
            break
    if end is None:
        return {}, text
    return _parse_frontmatter_block(lines[1:end]), "\n".join(lines[end + 1:])


def _as_list(value) -> list:
    if value is None:
        return []
    if isinstance(value, list):
        return [str(v).strip() for v in value if str(v).strip()]
    if isinstance(value, str):
        return _split_inline_list(value) if ("," in value or "，" in value) else [value.strip()]
    return []


def note_title(path, frontmatter: dict = None) -> str:

    fm = frontmatter or {}
    title = _clean_scalar(str(fm.get("title") or ""))
    if title:
        return title[:200]
    return Path(str(path)).stem[:200]


def note_aliases(frontmatter: dict) -> list:

    fm = frontmatter or {}
    out = []
    for key in ("aliases", "alias", "别名"):
        out.extend(_as_list(fm.get(key)))
    seen, uniq = set(), []
    for a in out:
        k = db.note_norm(a)
        if k and k not in seen:
            seen.add(k)
            uniq.append(a)
    return uniq[:20]




def _line_at(text: str, pos: int) -> tuple:

    start = text.rfind("\n", 0, pos) + 1
    end = text.find("\n", pos)
    if end == -1:
        end = len(text)
    return text.count("\n", 0, pos) + 1, text[start:end]


def _strip_link_syntax(line: str) -> str:

    def repl(m):
        inner = m.group(2)
        target, _, display = inner.partition("|")
        label = display or target.split("#")[0]
        return label.strip()
    return _WIKILINK_RE.sub(repl, line).strip()


def _split_unescaped_pipe(inner: str):

    inner = inner.replace("\\|", "|")
    target, _, display = inner.partition("|")
    return target.strip(), display.strip()


def extract_links(text: str) -> list:

    links, seen = [], set()
    body = text or ""
    for m in _WIKILINK_RE.finditer(body):
        embed = bool(m.group(1))
        inner = (m.group(2) or "").strip()
        if not inner:
            continue
        target_part, display = _split_unescaped_pipe(inner)
        target, _, anchor = target_part.partition("#")
        target, anchor = target.strip(), anchor.strip()
        if not target:
            continue
        line_no, line = _line_at(body, m.start())
        context = _strip_link_syntax(line)
        if len(context) > 300:
            context = context[:300]
        key = (db.note_norm(target), anchor, "embed" if embed else "wikilink")
        if key in seen:
            continue
        seen.add(key)
        links.append({
            "target": target,
            "anchor": anchor,
            "display": display,
            "kind": "embed" if embed else "wikilink",
            "context": context,
            "line_no": line_no,
        })
        if len(links) >= MAX_LINKS_PER_NOTE:
            return links

    for m in _MDLINK_RE.finditer(body):
        display, href = (m.group(1) or "").strip(), (m.group(2) or "").strip()
        if re.match(r"^(https?:|mailto:|tel:|#)", href, re.I):
            continue
        path_part, _, anchor = href.partition("#")
        if not path_part.lower().endswith((".md", ".markdown")):
            continue
        target = path_part.replace("\\", "/").split("/")[-1]
        if not target:
            continue
        line_no, line = _line_at(body, m.start())
        context = re.sub(r"\[([^\]]*)\]\([^)]*\)", lambda mm: mm.group(1), line).strip()
        key = (db.note_norm(target), anchor, "mdlink")
        if key in seen:
            continue
        seen.add(key)
        links.append({
            "target": target,
            "anchor": anchor,
            "display": display,
            "kind": "mdlink",
            "context": context[:300],
            "line_no": line_no,
        })
        if len(links) >= MAX_LINKS_PER_NOTE:
            break
    return links


def extract_tags(text: str) -> list:

    body = _FENCE_RE.sub(" ", text or "")
    out, seen = [], set()
    for m in _TAG_RE.finditer(body):
        line_no, line = _line_at(body, m.start())
        if line.lstrip().startswith("#"):
            continue
        tag = m.group(1).strip()
        if not tag or tag.isdigit():
            continue
        if tag.lower() in seen:
            continue
        seen.add(tag.lower())
        out.append(tag)
    return out[:50]




def sync_note(doc_id: int, path, text: str, body: str = None, source_name: str = None) -> dict:

    fm, parsed_body = parse_frontmatter(text)
    body = parsed_body if body is None else body
    title = note_title(source_name or path, fm)
    aliases = note_aliases(fm)
    tags = extract_tags(body)
    for t in _as_list(fm.get("tags")):
        if t.lstrip("#") not in tags:
            tags.append(t.lstrip("#"))
    links = extract_links(body)
    db.set_note_meta(doc_id, title, aliases=aliases, tags=tags, frontmatter=fm)
    db.replace_note_links(doc_id, links)
    return {"title": title, "aliases": aliases, "tags": tags, "links": len(links)}


def _entity_for(title: str) -> int:

    hit = db.find_entity_by_name(title)
    return hit or db.upsert_entity(title, NOTE_ENTITY_TYPE)


def _plain_excerpt(text: str, limit: int = 80) -> str:

    for line in (text or "").splitlines():
        s = line.strip()
        if not s or s.startswith("#") or s.startswith("---"):
            continue
        s = _strip_link_syntax(s)
        s = re.sub(r"^[>\-\*\s]+", "", s)
        s = re.sub(r"[`*_]{1,3}", "", s)
        s = re.sub(r"\s+", " ", s).strip()
        if s:
            return s[:limit]
    return ""


def resync_document(doc) -> dict:

    from .documents import extract_text

    filename = doc.get("filename") or ""
    if not is_note(filename):
        return None
    path = db.resolve_document_path(doc)
    if not path.exists():
        return None
    text = extract_text(path)
    _, body = parse_frontmatter(text)
    return sync_note(doc["id"], path, text, body=body, source_name=filename)


def backfill_notes(kb_id: int = None) -> int:

    done = 0
    for doc in db.list_documents(kb_id):
        if doc.get("note_title") or not is_note(doc.get("filename") or ""):
            continue
        try:
            if resync_document(doc):
                done += 1
        except Exception:
            continue
    return done


def link_notes(kb_id: int = None) -> int:

    db.resolve_note_links(kb_id)
    db.clear_wikilink_relations(kb_id)
    all_notes = db.notes_in_kb(kb_id)
    doc_ids = [n["doc_id"] for n in all_notes]
    outlinks = db.note_outlinks_bulk(doc_ids, limit=MAX_LINKS_PER_NOTE)
    chunks = db.chunks_by_docs(doc_ids)



    candidates = []
    for note in all_notes:
        for out in outlinks.get(note["doc_id"], []):
            if not out.get("dst_doc_id"):
                continue
            dst_title = out.get("dst_doc_title") or out.get("dst_title") or ""
            if not dst_title or db.note_norm(dst_title) == db.note_norm(note["title"]):
                continue
            candidates.append((note, out, dst_title))
    titles = {n["title"] for n in all_notes} | {c[2] for c in candidates}
    eid_map = db.ensure_entities_bulk(titles, NOTE_ENTITY_TYPE)

    def eid_of(title: str):
        return eid_map.get(title.strip().lower())

    def locate(src_doc: int, needle: str):

        if not needle:
            return None
        low = needle.lower()
        for cid, text in chunks.get(src_doc, []):
            if low in text.lower():
                return cid
        return None

    pending, seen, added = [], set(), 0
    for note, out, dst_title in candidates:
        src_title = note["title"]
        relation = "嵌入" if out.get("kind") == "embed" else "链接到"
        key = (src_title, dst_title, relation)
        if key in seen:
            continue
        seen.add(key)
        hid, tid = eid_of(src_title), eid_of(dst_title)
        if not hid or not tid:
            continue

        chunk_id = (
            locate(note["doc_id"], f"[[{out.get('dst_title') or ''}")
            or locate(note["doc_id"], (out.get("context") or "")[:60])
        )
        pending.append((hid, tid, relation, chunk_id, note["doc_id"], "wikilink"))
        added += 1
    db.insert_relations_bulk(pending)



    desc_items = []
    for note in all_notes:
        first = chunks.get(note["doc_id"], [])[:1]
        if first:
            excerpt = _plain_excerpt(first[0][1])
            eid = eid_of(note["title"])
            if excerpt and eid:
                desc_items.append((eid, excerpt))
    db.set_entity_descriptions_if_empty(desc_items)
    return added




def _titles_of(doc_ids) -> dict:
    return {d: (db.get_note_meta(d) or {}).get("title", "") for d in doc_ids}


def backlink_context(doc_id: int, limit: int = 5, scope=None) -> str:

    rows = db.note_backlinks(doc_id, limit=limit, scope=scope)
    if not rows:
        return ""
    lines = []
    for r in rows:
        anchor = f"（锚点：{r['anchor']}）" if r.get("anchor") else ""
        quote = (r.get("context") or "").strip()
        if quote:
            lines.append(f"- 《{r['title']}》{anchor}提到：{quote[:160]}")
        else:
            lines.append(f"- 《{r['title']}》{anchor}链接到本笔记")
    return "【反向链接：引用本笔记的其他笔记】\n" + "\n".join(lines)


def note_context(doc_id: int, backlink_limit: int = 5, scope=None) -> str:

    from . import authz
    s = authz.resolve_scope(scope)
    if not db.doc_visible(doc_id, s):
        return ""
    meta = db.get_note_meta(doc_id)
    if not meta or not meta.get("title"):
        return ""
    parts = [f"笔记：《{meta['title']}》"]
    if meta.get("aliases"):
        parts.append("别名：" + "、".join(meta["aliases"]))
    if meta.get("tags"):
        parts.append("标签：" + "、".join("#" + t for t in meta["tags"]))
    outs = [o for o in db.note_outlinks(doc_id, limit=20, scope=s) if o.get("dst_doc_id")]
    if outs:

        titles, seen = [], set()
        for o in outs:
            t = o.get("dst_doc_title") or o["dst_title"]
            if t and t not in seen:
                seen.add(t)
                titles.append(f"《{t}》")
        parts.append("本文链接到：" + "、".join(titles))
    blk = backlink_context(doc_id, limit=backlink_limit, scope=s)
    if blk:
        parts.append(blk)
    return "\n".join(parts)


def context_for_chunks(chunks, kb_id: int = None, max_notes: int = 3, scope=None) -> str:

    from . import authz
    s = authz.narrow_scope(scope, kb_id)
    doc_ids = []
    for c in chunks or []:
        did = c.get("doc_id")
        if did and did not in doc_ids and db.doc_visible(did, s):
            doc_ids.append(did)
        if len(doc_ids) >= max_notes:
            break
    blocks = [note_context(d, backlink_limit=4, scope=s) for d in doc_ids]
    return "\n\n".join(b for b in blocks if b)[:2500]


def graph_notes_summary(kb_id: int = None, limit: int = 12, scope=None) -> str:

    from . import authz
    s = authz.narrow_scope(scope, kb_id)
    notes = db.notes_in_kb(scope=s)[:limit]
    stats = db.note_link_stats(scope=s)
    if not stats["notes"]:
        return ""
    lines = [
        f"共 {stats['notes']} 篇笔记、{stats['links']} 条双链（已解析 {stats['resolved']} 条）。"
    ]
    hubs = [n for n in notes if n["inlinks"] or n["outlinks"]][:8]
    if hubs:
        lines.append("连接度最高的笔记：")
        for n in hubs:
            lines.append(f"- 《{n['title']}》入链 {n['inlinks']} / 出链 {n['outlinks']}")
    unresolved = db.unresolved_links(scope=s, limit=6)
    if unresolved:
        lines.append("尚未创建的链接目标（知识缺口）：" + "、".join(
            f"《{u['dst_title']}》" for u in unresolved
        ))
    return "【笔记网络】\n" + "\n".join(lines)