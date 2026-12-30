
import networkx as nx

from . import db
from . import graph as kg
from .providers import ProviderError

MAX_NARRATIVE_CHARS = 3200
MAX_TRIPLES = 40
MAX_PATHS = 8
MAX_ENTITIES = 18
MAX_COMMUNITIES = 4


def _load_entities(ids) -> dict:

    if not ids:
        return {}
    marks = ",".join("?" * len(ids))
    rows = db.get_conn().execute(
        f"SELECT id,name,type,description,mention_count FROM entities WHERE id IN ({marks})",
        tuple(ids),
    ).fetchall()
    return {r["id"]: dict(r) for r in rows}


def _fetch_subgraph(seed_ids, scope, hops: int):

    from . import authz
    s = authz.resolve_scope(scope)
    if not s.kb_ids or not seed_ids:
        return [], set()
    conn = db.get_conn()
    rjoin, cond, params = authz.relation_join_sql(s, "r", "d")
    frontier = set(seed_ids)
    visited = set(seed_ids)
    edges, node_ids = [], set(seed_ids)
    for _ in range(max(1, min(hops, 3))):
        if not frontier:
            break
        marks = ",".join("?" * len(frontier))
        args = tuple(frontier) * 2 + tuple(params)
        rows = conn.execute(
            f"SELECT r.head_id,r.tail_id,r.relation,r.chunk_id,r.kind,r.inferred "
            f"FROM relations r {rjoin} "
            f"WHERE (r.head_id IN ({marks}) OR r.tail_id IN ({marks})) AND {cond} LIMIT 1200",
            args,
        ).fetchall()
        next_frontier = set()
        for r in rows:
            edges.append(dict(r))
            for eid in (r["head_id"], r["tail_id"]):
                node_ids.add(eid)
                if eid not in visited:
                    next_frontier.add(eid)
        visited |= next_frontier
        frontier = next_frontier
    return edges, node_ids


def _build_digraph(edges) -> nx.DiGraph:
    G = nx.DiGraph()
    for e in edges:
        h, t = e["head_id"], e["tail_id"]
        if h == t:
            continue
        if G.has_edge(h, t):
            bucket = G[h][t].setdefault("relations", [])
            if e["relation"] not in bucket:
                bucket.append(e["relation"])
            if e.get("chunk_id") and e["chunk_id"] not in G[h][t].setdefault("chunks", []):
                G[h][t]["chunks"].append(e["chunk_id"])
            continue
        G.add_edge(
            h, t,
            relations=[e["relation"]],
            kind=e.get("kind") or "extracted",
            chunks=[e["chunk_id"]] if e.get("chunk_id") else [],
        )
    return G


def _chain_text(chain, names: dict) -> str:

    if not chain:
        return ""
    parts = [names.get(chain[0][0], "?")]
    for _src, rel, dst in chain:
        parts.append(f"--{rel}-->")
        parts.append(names.get(dst, "?"))
    return " ".join(parts)


def _relation_paths(G: nx.DiGraph, seeds, names: dict, max_paths: int = MAX_PATHS,
                    max_len: int = 3) -> list:

    paths, seen = [], set()
    for s in seeds:
        if s not in G:
            continue
        stack = [(s, [], frozenset([s]))]
        while stack and len(paths) < max_paths:
            node, chain, visited = stack.pop()
            succs = [(n, d) for _u, n, d in G.out_edges(node, data=True) if n not in visited]
            if not succs or len(chain) >= max_len:
                text = _chain_text(chain, names)
                key = text
                if text and key not in seen:
                    seen.add(key)
                    paths.append({"text": text, "hops": len(chain), "nodes": [c[0] for c in chain] + ([chain[-1][2]] if chain else [])})
                continue

            succs.sort(key=lambda x: G.out_degree(x[0]))
            for n, d in succs[-3:]:
                rels = d.get("relations") or ["关联"]
                stack.append((n, chain + [(node, rels[0], n)], visited | {n}))
    paths.sort(key=lambda p: -p["hops"])
    return paths[:max_paths]


def _communities(G: nx.DiGraph, names: dict, seeds: set) -> list:

    UG = nx.Graph(G)
    if UG.number_of_nodes() < 6:
        return []
    try:
        raw = list(nx.community.greedy_modularity_communities(UG))
    except Exception:
        return []
    raw.sort(key=lambda c: -len(c))
    out = []
    for comm in raw[:MAX_COMMUNITIES]:
        members = list(comm)
        if not any(m in seeds for m in members) and seeds:

            continue
        core = sorted(members, key=lambda n: -UG.degree(n))[:3]
        out.append({
            "size": len(members),
            "core": [names.get(n, "?") for n in core],
            "members": [names.get(n, "?") for n in members[:10]],
            "related": any(m in seeds for m in members),
        })
    return out


def _render(seed_names, cards, paths, communities, note_block, stats) -> str:

    if not cards and not paths:
        return ""
    lines = ["【知识图谱解读】"]
    if seed_names:
        lines.append("问题直接涉及的实体：" + "、".join(seed_names[:8]) + "。")
    if cards:
        lines.append("◆ 实体档案")
        for c in cards[:MAX_ENTITIES]:
            desc = (c.get("description") or "").strip()
            line = f"- {c['name']}（{c['type'] or '未分类'}，关联 {c['degree']} 条关系）"
            if desc:
                line += f"：{desc}"
            if c.get("aliases"):
                line += f"（别名：{'、'.join(c['aliases'][:3])}）"
            lines.append(line)
    if paths:
        lines.append("◆ 可推理的关系路径")
        for p in paths:
            lines.append(f"- {p['text']}" + ("（多跳）" if p["hops"] > 1 else ""))
    if communities:
        lines.append("◆ 概念社群")
        for i, c in enumerate(communities, 1):
            lines.append(
                f"- 社群{i}（{c['size']} 个实体，核心：{'、'.join(c['core'])}）："
                f"{'、'.join(c['members'])}"
            )
    if note_block:
        lines.append(note_block)
    if stats:
        lines.append(
            f"（图谱规模：{stats.get('entities', 0)} 个实体 / {stats.get('relations', 0)} 条关系）"
        )
    text = "\n".join(lines)
    return text[:MAX_NARRATIVE_CHARS]


def _fallback_seeds(query: str, scope):

    hits = []
    for kw in [query.strip()[:20]]:
        if kw:
            hits.extend(db.search_entities(kw, limit=8, scope=scope))
    uniq = {}
    for h in hits:
        uniq[h["id"]] = h
    return list(uniq.values())


async def read_graph(query: str = "", kb_id: int = None, hops: int = 2,
                     max_chunks: int = 6, scope=None) -> dict:

    from . import authz
    s = authz.narrow_scope(scope, kb_id)
    empty = {
        "chunks": [], "triples": [], "entities": [], "paths": [],
        "communities": [], "cards": [], "narrative": "",
        "stats": {"entities": 0, "relations": 0}, "usage": None,
    }
    if not s.kb_ids:
        return empty
    usage = None
    ents = []
    if query:
        try:
            ents, usage = await kg.link_entities(query, scope=s)
        except ProviderError:
            ents = _fallback_seeds(query, s)
    if not ents and query:
        ents = _fallback_seeds(query, s)

    seed_ids = [e["id"] for e in ents]
    if not seed_ids:


        seed_ids = db.top_entity_ids(limit=5, scope=s)
    edges, node_ids = _fetch_subgraph(seed_ids, s, hops)
    if not edges:
        return {
            "chunks": [], "triples": [], "entities": [], "paths": [],
            "communities": [], "cards": [], "narrative": "",
            "stats": {"entities": 0, "relations": 0}, "usage": usage,
        }

    G = _build_digraph(edges)
    UG = nx.Graph(G)
    ent_map = _load_entities(node_ids)
    names = {i: e["name"] for i, e in ent_map.items()}


    degree = dict(UG.degree())
    ordered = sorted(G.nodes(), key=lambda n: (-degree.get(n, 0), n))
    focus = [n for n in seed_ids if n in G] or ordered
    card_ids = []
    for n in focus + ordered:
        if n not in card_ids and n in ent_map:
            card_ids.append(n)
        if len(card_ids) >= MAX_ENTITIES:
            break

    cards = []
    for n in card_ids:
        e = ent_map[n]
        cards.append({
            "id": n,
            "name": e["name"],
            "type": e.get("type") or "",
            "description": e.get("description") or "",
            "degree": degree.get(n, 0),
            "aliases": db.entity_aliases_list(n),
        })

    paths = _relation_paths(G, focus, names, max_paths=MAX_PATHS)
    communities = _communities(G, names, set(focus))

    triples = []
    for h, t, d in G.edges(data=True):
        if len(triples) >= MAX_TRIPLES:
            break
        rel = (d.get("relations") or ["关联"])[0]
        suffix = "（推断）" if d.get("kind") == "inferred" else ""
        if d.get("kind") == "wikilink":
            suffix = "（笔记双链）"
        triples.append(f"{names.get(h, '?')} --{rel}--> {names.get(t, '?')}{suffix}")


    chunk_ids, seen = [], set()
    for n in focus:
        for _u, _v, d in list(G.out_edges(n, data=True)) + list(G.in_edges(n, data=True)):
            for cid in d.get("chunks") or []:
                if cid not in seen:
                    seen.add(cid)
                    chunk_ids.append(cid)
    chunks = []
    if chunk_ids:
        cjoin, ccond, cparams = authz.chunk_join_sql(s, "c", "d")
        marks = ",".join("?" * len(chunk_ids[:max_chunks]))
        rows = db.get_conn().execute(
            "SELECT c.id,c.doc_id,c.text FROM chunks c " + cjoin +
            f" WHERE c.id IN ({marks}) AND " + ccond,
            tuple(chunk_ids[:max_chunks]) + tuple(cparams),
        ).fetchall()
        row_map = {r["id"]: r for r in rows}
        for rank, cid in enumerate(chunk_ids[:max_chunks]):
            r = row_map.get(cid)
            if r:
                chunks.append({
                    "chunk_id": r["id"], "doc_id": r["doc_id"],
                    "text": r["text"], "score": float(max_chunks - rank),
                })

    from . import notes as note_mod
    note_block = note_mod.graph_notes_summary(scope=s, limit=8)
    stats = db.graph_stats(scope=s)
    seed_names = [ent_map[i]["name"] for i in [e["id"] for e in ents] if i in ent_map]
    narrative = _render(seed_names, cards, paths, communities, note_block, stats)
    return {
        "chunks": chunks,
        "triples": triples,
        "entities": seed_names,
        "paths": paths,
        "communities": communities,
        "cards": cards,
        "narrative": narrative,
        "stats": stats,
        "usage": usage,
    }


def render_subgraph_brief(edges, node_ids, kb_id=None, scope=None, max_chars: int = 1200) -> str:

    G = _build_digraph(edges)
    if not G.number_of_nodes():
        return ""
    ent_map = _load_entities(set(node_ids))
    names = {i: e["name"] for i, e in ent_map.items()}
    UG = nx.Graph(G)
    degree = dict(UG.degree())
    ordered = sorted(G.nodes(), key=lambda n: -degree.get(n, 0))[:8]
    cards = [
        {
            "name": ent_map[n]["name"],
            "type": ent_map[n].get("type") or "",
            "description": ent_map[n].get("description") or "",
            "degree": degree.get(n, 0),
            "aliases": db.entity_aliases_list(n),
        }
        for n in ordered if n in ent_map
    ]
    paths = _relation_paths(G, ordered[:3], names, max_paths=5)
    return _render([], cards, paths, [], "", None)[:max_chars]