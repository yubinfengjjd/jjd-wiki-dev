"""Offline derivative section BM25 index. Never caches executable/scientific truth.

The index is disposable, outside the vault under config.work_root/search. Only
agent-written knowledge and explicitly requested downloaded source text enter it.
"""
from __future__ import annotations
import contextlib
import hashlib
import json
import math
import re
import sqlite3
import tempfile
import time
import os
import subprocess
from collections import Counter
from pathlib import Path, PurePosixPath
from threading import RLock

from .catalog import craft_tier_rank
from .config import Config
from .errors import WikiError
from .pages import read_page

SCHEMA_VERSION = 1
INDEX_VERSION = 8
LOCK = RLock()
PAGE_DIRS = ("methods", "recipes", "templates", "scenarios", "interfaces", "chart-types", "projects", "sources", "layouts")
SOURCE_EXTENSIONS = {".py", ".r", ".rmd", ".qmd", ".md", ".jl", ".sql", ".sh", ".js", ".ts", ".c", ".cpp", ".h"}
SKIP_DIRS = {"data", "datasets", "raw", "logs", "log", "runs", "rwiki-runs", "outputs", "output", "results", "cache", "__pycache__", "node_modules", "venv", ".venv", "env", "renv", "packrat", "site-packages", "verification", "verify", "gallery_compress"}
MAX_SOURCE_BYTES = 2 * 1024 * 1024
# Domain vocabulary, not query-specific rewrite rules. ASCII aliases always use
# word boundaries: PR must never match coexpression or approximation.
ALIASES = [
    ["差异表达", "差异基因", "differential expression", "DE", "DEG", "FindMarkers"],
    ["细胞类型注释", "细胞注释", "单细胞注释", "cell type annotation", "cell annotation"],
    ["批次整合", "批次校正", "batch integration", "batch correction"],
    ["双细胞", "doublet"],
    ["质量控制", "质控", "quality control", "QC"],
    ["基因集富集", "通路富集", "gene set enrichment", "pathway enrichment"],
    ["基因集打分", "基因集评分", "gene set scoring", "module score"],
    ["拟时序", "pseudotime"],
    ["轨迹推断", "trajectory inference"],
    ["速度分析", "RNA velocity"],
    ["降维", "dimensionality reduction"],
    ["聚类", "clustering"],
    ["生存曲线", "Kaplan Meier", "KM"],
    ["火山图", "volcano"],
    ["森林图", "forest plot"],
    ["桑基图", "sankey"],
    ["热图", "heatmap"],
    ["小提琴图", "violin plot"],
    ["气泡图", "气泡点图", "dotplot", "bubble plot"],
    ["蜂群图", "beeswarm"],
    ["精确率召回率", "precision recall", "PR"],
    ["共表达", "coexpression", "co-expression"],
    ["堆积", "堆叠"],
]
QUERY_ALIASES = [list(group) for group in ALIASES]
# Broad topic phrases expand queries to the task; documents mentioning a cell
# type do not thereby claim to perform annotation.
QUERY_ALIASES[1] += ["细胞类型", "cell type"]
STOPWORDS = ["请帮我", "每一个", "能不能", "请问", "我想", "我需要", "想要", "如何", "怎么", "怎样",
             "可以", "是否", "能否", "应该", "判断", "每个", "属于", "什么", "哪个", "哪些", "的", "给", "做", "一下"]
RANKING = {"k1": 1.2, "b": .75, "title_weight": 4, "metadata_weight": 2,
           "section_weight": 1, "secondary_cap": .05, "phrase_weight": .5, "phrase_limit": 4, "phrase_max_length": 120}
BLOCK = re.compile(r"<!--\s*(user|facts):start\s*-->.*?(?:<!--\s*\1:end\s*-->|\Z)", re.S | re.I)
WORDS = re.compile(r"[a-z0-9]+|[\u3400-\u9fff]+", re.I)


def clean_body(body: str) -> str:
    return BLOCK.sub("", body)


def _alias_present(text: str, alias: str) -> bool:
    if re.search(r"[\u3400-\u9fff]", alias):
        return alias.lower() in text
    return bool(re.search(r"(?<![a-z0-9])" + re.escape(alias.lower()) + r"(?![a-z0-9])", text))


def tokenize(text: str, aliases=None, stopwords=None) -> list[str]:
    text = str(text).lower()
    for word in sorted(STOPWORDS if stopwords is None else stopwords, key=len, reverse=True):
        text = text.replace(word, "")
    tokens = []
    for match in WORDS.finditer(text):
        word = match.group()
        if re.fullmatch(r"[\u3400-\u9fff]+", word):
            tokens.extend(word[i:i+2] for i in range(len(word)-1))
            if len(word) == 1:
                tokens.append(word)
        else:
            tokens.append(word)
    for i, names in enumerate(ALIASES if aliases is None else aliases):
        if any(_alias_present(text, name) for name in names):
            tokens.append(f"@{i}")
    return tokens


def _plain(text: str) -> str:
    # Keep code and tables as text, but remove decorative Markdown punctuation.
    return re.sub(r"\s+", " ", re.sub(r"<!--.*?-->", "", text, flags=re.S)).strip()


def _sections(body: str) -> list[dict]:
    body = clean_body(body)
    result, title, lines = [], "正文", []
    for line in body.splitlines():
        heading = re.match(r"^#{1,6}\s+(.+?)\s*#*\s*$", line)
        if heading:
            text = _plain("\n".join(lines))
            if text:
                result.append({"title": title, "text": text})
            title, lines = heading[1], []
        else:
            lines.append(line)
    text = _plain("\n".join(lines))
    if text:
        result.append({"title": title, "text": text})
    return result or [{"title": "正文", "text": ""}]


def _metadata(meta: dict) -> str:
    # Explicit knowledge fields only; no author notes or generated verification facts.
    keys = ("summary", "keywords", "tags", "purposes", "chart_types", "inputs", "outputs", "data_contract")
    parts = [json.dumps(meta[k], ensure_ascii=False) for k in keys if meta.get(k)]
    implementations = meta.get("implementations")
    if isinstance(implementations, list):
        impl_fields = ("id", "title", "modality", "language", "source_paper", "entrypoint")
        for item in implementations:
            if not isinstance(item, dict):
                continue
            for field in impl_fields:
                value = item.get(field)
                if isinstance(value, str) and value.strip():
                    parts.append(value.strip())
    return " ".join(parts)


def _record(path: Path, meta: dict, body: str, config: Config) -> dict:
    kind = meta["type"]
    identity = str(meta.get("id") or meta.get("slug") or path.stem)
    sections = _sections(body)
    section_map = {s["title"]: s["text"] for s in sections}
    source = meta.get("source") or {}
    result = {"id": identity, "kind": kind, "level": {"recipe":"L1", "template":"L2", "method":"note"}.get(kind,"-"),
              "title": meta["title"], "status": meta.get("status"),
              "summary": str(meta.get("summary") or section_map.get("用途") or section_map.get("适用") or section_map.get("什么时候用") or "")[:240],
              "not_for": section_map.get("不适用", "")[:240],
              "page": path.relative_to(config.wiki_root).as_posix(),
              "use": f"wiki.py {'use' if kind in ('recipe','template') else 'show'} {identity}" + (" --project <课题目录>" if kind in ('recipe','template') else ""),
              "license": meta.get("license", ""),
              **{k:meta.get(k) or [] for k in ("chart_types", "tags", "keywords", "purposes", "inputs", "outputs")}}
    if isinstance(source, dict) and source.get("id") and source.get("item"):
        result["source_identity"] = f"{source['id']}:{source['item']}"
    if kind == "method":
        result["method_kind"] = meta.get("method_kind")
    if kind == "template":
        if meta.get("style_tier"):
            result["style_tier"] = meta["style_tier"]
        if meta.get("journal_style"):
            result["journal_style"] = meta["journal_style"]
        if meta.get("craft_tier"):
            result["craft_tier"] = meta["craft_tier"]
    if kind == 'layout':
        result['reference_only'] = True
    if kind == "scenario":
        result["picks"] = meta.get("picks") or []
    if kind == "recipe":
        from .adapters import required_packages
        result.update(source=f"{source.get('id')}:{source.get('item')}", language=meta.get("language"),
                      scenario=section_map.get("适用", "")[:240], requires=required_packages(meta.get("packages") or {}),
                      inputs=[entry.get("file", "") for entry in meta.get("inputs") or [] if isinstance(entry,dict)])
    return result


def _document(record: dict, body: str, metadata: str = "") -> dict:
    title_tokens = Counter(tokenize(record["id"] + " " + record["title"]))
    meta_tokens = Counter(tokenize(metadata))
    sections = _sections(body)
    for section in sections:
        tf = Counter({k:v*RANKING["title_weight"] for k,v in title_tokens.items()})
        tf.update({k:v*RANKING["metadata_weight"] for k,v in meta_tokens.items()})
        tf.update(tokenize(section["title"] + " " + section["text"]))
        section.update(tf=dict(tf), length=sum(tf.values()))
    return {"record": record, "sections": sections}


def _cache_path(config: Config, scope: str) -> Path:
    base = config.work_root or (config.wiki_root.parent / ".rwiki-work")
    # Never put a derivative index in the tracked knowledge tree.
    base = Path(base).resolve()
    if base.is_relative_to(config.wiki_root.resolve()):
        raise WikiError("搜索缓存 work_root 必须位于知识库之外")
    return base / "search" / f"{scope}.json"


def _fts5_path(config: Config, scope: str) -> Path:
    return _cache_path(config, scope).with_suffix(".sqlite3")


def _atomic_replace(src: Path, dst: Path, *, attempts: int = 8) -> bool:
    """Best-effort atomic replace tolerant of transient Windows reader locks."""
    delay = 0.01
    for attempt in range(attempts):
        try:
            os.replace(src, dst)
            return True
        except PermissionError:
            if attempt + 1 >= attempts:
                return False
            time.sleep(delay)
            delay = min(delay * 1.6, 0.1)
        except OSError:
            return False
    return False


def _entries_fingerprint(entries: dict) -> str:
    """Stable SHA-256 fingerprint over sorted entry keys, signatures, and doc IDs."""
    payload = [
        INDEX_VERSION,
        [
            [k, v.get("signature"), ((v.get("document") or {}).get("record") or {}).get("id")]
            for k, v in sorted(entries.items())
        ],
    ]
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _read_fts5_fingerprint(db_path: Path) -> str | None:
    """Return the fingerprint stored in `fts_meta`, or None if missing/unreadable."""
    if not db_path.is_file():
        return None
    try:
        with contextlib.closing(sqlite3.connect(db_path, timeout=1.0)) as conn:
            row = conn.execute("SELECT value FROM fts_meta WHERE key = 'fingerprint'").fetchone()
            return str(row[0]) if row and row[0] is not None else None
    except (sqlite3.Error, OSError):
        return None


def _sync_fts5(db_path: Path, documents: list[dict], fingerprint: str = "") -> bool:
    """Atomically build and swap a disposable SQLite FTS5 index (BM25) over tokenized sections.

    Returns True iff the new fingerprint-stamped SQLite file was atomically installed.
    """
    db_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=db_path.parent,
            prefix=f"{db_path.stem}-{os.getpid()}-",
            suffix=".sqlite3.tmp",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
        # Build into an isolated per-process temp DB so concurrent cold-cache
        # processes never DROP/CREATE sections_fts on top of one another.
        # contextlib.closing ensures Windows releases the file handle before replace.
        with contextlib.closing(sqlite3.connect(tmp_path, timeout=5.0)) as conn:
            conn.execute("CREATE TABLE fts_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            conn.execute(
                "INSERT INTO fts_meta (key, value) VALUES ('fingerprint', ?)",
                (str(fingerprint),),
            )
            conn.execute(
                "CREATE VIRTUAL TABLE sections_fts USING fts5("
                "doc_id UNINDEXED, section_title UNINDEXED, token_stream, tokenize='unicode61')"
            )
            rows = []
            for doc in documents:
                doc_id = str(doc["record"]["id"])
                for sec in doc.get("sections", []):
                    # Expand weighted token counts into FTS5 stream (capped for compact size).
                    words = []
                    for tok, freq in sec.get("tf", {}).items():
                        safe_tok = tok.replace("@", "alias_")
                        words.extend([safe_tok] * min(int(freq), 8))
                    rows.append((doc_id, sec.get("title", ""), " ".join(words)))
            conn.executemany(
                "INSERT INTO sections_fts (doc_id, section_title, token_stream) VALUES (?, ?, ?)",
                rows,
            )
            conn.commit()
        return _atomic_replace(tmp_path, db_path)
    except (sqlite3.Error, OSError):
        # Disposable derivative cache: callers always have full in-memory documents
        # for rank_export fallback if another process holds the cache file.
        return False
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def fts5_bm25_candidates(
    config: Config,
    query: str,
    scope: str = "knowledge",
    limit: int = 200,
    *,
    expected_fingerprint: str | None = None,
) -> dict[str, float]:
    """Query the SQLite FTS5 virtual table using built-in bm25() ranking."""
    db_path = _fts5_path(config, scope)
    if not db_path.is_file():
        return {}
    tokens = [tok.replace("@", "alias_") for tok in dict.fromkeys(tokenize(query, QUERY_ALIASES, STOPWORDS))]
    safe_terms = [f'"{t}"' for t in tokens if re.fullmatch(r"[a-z0-9_\u3400-\u9fff]+", t)]
    if not safe_terms or len(safe_terms) > 128:
        # Over 128 distinct query terms: fall back to full in-memory rank_export
        # rather than silently dropping late tokens in long bilingual queries.
        return {}
    match_expr = " OR ".join(safe_terms[:128])
    scores: dict[str, float] = {}
    try:
        with contextlib.closing(sqlite3.connect(db_path, timeout=2.0)) as conn:
            if expected_fingerprint is not None:
                meta_row = conn.execute(
                    "SELECT value FROM fts_meta WHERE key = 'fingerprint'"
                ).fetchone()
                if not meta_row or str(meta_row[0]) != expected_fingerprint:
                    return {}
            rows = conn.execute(
                "SELECT doc_id, -bm25(sections_fts) AS score "
                "FROM sections_fts WHERE sections_fts MATCH ? "
                "ORDER BY bm25(sections_fts) LIMIT ?",
                (match_expr, max(1000, int(limit) * 5)),
            ).fetchall()
            for doc_id, score in rows:
                val = float(score)
                if doc_id not in scores or val > scores[doc_id]:
                    scores[doc_id] = val
                    if len(scores) >= max(1, int(limit)):
                        break
    except (sqlite3.Error, OSError):
        return {}
    return scores


def _load_cache(path: Path, config: Config) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        if value.get("version") == INDEX_VERSION and value.get("root") == str(config.wiki_root.resolve()):
            entries = value.get("entries", {})
            return entries if isinstance(entries, dict) else {}
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    return {}


def _signature(path: Path) -> list[int]:
    stat = path.stat()
    return [stat.st_mtime_ns, stat.st_size]


def _write_cache(path: Path, config: Config, entries: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    value = {"version": INDEX_VERSION, "root": str(config.wiki_root.resolve()), "entries": entries}
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, prefix=path.stem+"-", suffix=".tmp", delete=False) as stream:
        temporary = Path(stream.name)
        json.dump(value, stream, ensure_ascii=False, separators=(",", ":"))
    try:
        _atomic_replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _module_parts(value) -> tuple[str, ...]:
    """Adapter item paths are exact relative directories, never slug substrings."""
    path = PurePosixPath(str(value or "").replace("\\", "/"))
    if not str(value or "") or path.is_absolute() or any(p in ("..", ".") or p.startswith(".") for p in path.parts):
        return ()
    return path.parts


def _blocked_modules(config: Config) -> dict[str, set[tuple[str, ...]]]:
    from .curation import excluded_paths, removed_ids
    from .catalog import readable_pages
    from .read_cache import remember
    def collect():
        blocked = {}
        for identity in removed_ids(config):
            if ":" in identity:
                source_id, module = identity.split(":", 1)
                parts = _module_parts(module)
                if parts:
                    blocked.setdefault(source_id, set()).add(parts)
        hidden = excluded_paths(config)
        for path, meta in readable_pages(config.wiki_root):
            if meta.get("type") != "recipe" or not (meta.get("status") == "archived" or path.relative_to(config.wiki_root).as_posix() in hidden):
                continue
            source = meta.get("source") or {}
            if isinstance(source, dict) and source.get("id") and source.get("item"):
                parts = _module_parts(source["item"])
                if parts:
                    blocked.setdefault(str(source["id"]), set()).add(parts)
        return blocked
    return remember(("search-blocked-modules", config.wiki_root), collect)


def _hidden_path(relative: str, blocked: set[tuple[str, ...]]) -> bool:
    parts = PurePosixPath(relative).parts
    return any(parts[:len(module)] == module for module in blocked)


def _hidden_identity(identity, blocked) -> bool:
    if not identity or ":" not in identity:
        return False
    source_id, module = identity.split(":", 1)
    return _hidden_path(module, blocked.get(source_id, set()))


def _page_entries(config: Config, cache: dict, scope: str):
    from .curation import excluded_paths, removed_ids
    blocked, removed = excluded_paths(config), removed_ids(config)
    hidden_modules = _blocked_modules(config)
    entries, pages, coverage = {}, [], {"pages":0, "catalog_items":0, "source_files":0, "excluded":0, "unreadable":0, "not_downloaded":0}
    reused = updated = 0
    for folder in PAGE_DIRS:
        for path in sorted((config.wiki_root / folder).glob("*.md")):
            relative = path.relative_to(config.wiki_root).as_posix()
            if relative in blocked or not path.resolve().is_relative_to(config.wiki_root.resolve()):
                coverage["excluded"] += 1
                continue
            try:
                sig = _signature(path)
                old = cache.get(relative)
                if old and old.get("signature") == sig:
                    entry = old
                    reused += 1
                else:
                    meta, body = read_page(path)
                    if meta.get("status") == "archived" or not isinstance(meta.get("title"),str) or meta.get("type") not in {"method","recipe","template","scenario","interface","chart-type","project","source","layout"}:
                        coverage["excluded"] += 1
                        continue
                    record = _record(path, meta, clean_body(body), config)
                    entry = {"signature":sig, "document":_document(record,body,_metadata(meta))}
                    updated += 1
                record = entry["document"]["record"]
                if record["id"] in removed or record.get("source") in removed or _hidden_identity(record.get("source_identity"), hidden_modules):
                    coverage["excluded"] += 1
                    continue
                pages.append((path, record))
                if scope == "knowledge":
                    entries[relative] = entry
                    coverage["pages"] += 1
            except (WikiError, OSError, ValueError, TypeError, KeyError, UnicodeError):
                coverage["unreadable"] += 1
    return entries, pages, coverage, reused, updated


def _catalog_entries(config: Config, entries: dict, cache: dict, coverage: dict):
    # L0 follows the fresh source inventory; promoted entries are represented by
    # their recipe page instead. Catalog statuses are not executable evidence.
    from .finder import _item_record
    from .sources import read_items
    from .curation import removed_ids
    promoted = {v["document"]["record"].get("source") for v in entries.values()}
    removed = removed_ids(config)
    hidden_modules = _blocked_modules(config)
    for key, entry in list(entries.items()):
        record = entry["document"]["record"]
        if record["kind"] != "source":
            continue
        try:
            meta = read_page(config.wiki_root / record["page"])[0]
            for item in read_items(config, record["id"]):
                if item["id"] in promoted or item["id"] in removed or _hidden_identity(item["id"], hidden_modules):
                    continue
                rec = _item_record(item,meta)
                for field in ("usable","run","missing_packages"):
                    rec.pop(field,None)
                signature = hashlib.sha256(json.dumps(item,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
                cache_key = "item:"+rec["id"]
                old = cache.get(cache_key)
                entries[cache_key] = old if old and old.get("signature")==signature else {
                    "signature":signature, "document":_document(rec,rec["summary"]+"\n"+rec.get("scenario", ""),_metadata(item))}
                coverage["catalog_items"] += 1
        except (WikiError,OSError,TypeError,ValueError,KeyError):
            coverage["unreadable"] += 1


def _source_entries(config: Config, pages: list, cache: dict, coverage: dict):
    from .sources import snapshot_dir
    entries, seen = {}, set()
    hidden_modules = _blocked_modules(config)
    for page_path, record in pages:
        roots = [(page_path.with_suffix("") / folder, set()) for folder in ("source", "code")]
        if record["kind"] == "source" and config.sources_root:
            try:
                roots.append((snapshot_dir(config,read_page(page_path)[0]), hidden_modules.get(record["id"], set())))
            except (WikiError,KeyError,TypeError):
                pass
        if not any(root.is_dir() for root, _ in roots):
            coverage["not_downloaded"] += 1
        for root, module_blocks in roots:
            if not root.is_dir():
                continue
            base = root.resolve()
            # Prune data/cache trees before traversal, not only after reading.
            for walk_root, dirs, names in os.walk(root, followlinks=False):
                dirs[:] = sorted(d for d in dirs if d.lower() not in SKIP_DIRS and not d.startswith(".")
                                 and not _hidden_path((Path(walk_root) / d).relative_to(root).as_posix(), module_blocks))
                for name in sorted(names):
                    path = Path(walk_root) / name
                    relative = path.relative_to(root).as_posix()
                    if _hidden_path(relative, module_blocks):
                        continue
                    if (path.suffix.lower() not in SOURCE_EXTENSIONS or name.startswith(".") or
                            not path.resolve().is_relative_to(base) or path.stat().st_size > MAX_SOURCE_BYTES):
                        continue
                    key = str(path.resolve())
                    if key in seen:
                        continue
                    seen.add(key)
                    try:
                        signature = _signature(path)
                        old = cache.get(key)
                        source_path = (record["page"].removesuffix(".md")+"/"+root.name+"/"+relative if root.parent==page_path.with_suffix("") else record["id"]+"/"+relative)
                        source_record = {**record,"source_path":source_path,"source_scope":True}
                        source_record["id"] = record["id"] + "::" + source_path
                        source_record["parent_id"] = record["id"]
                        source_record["asset_id"] = record["id"]
                        if old and old.get("signature")==signature and old["document"]["record"]==source_record:
                            entry=old
                        else:
                            text=path.read_text(encoding="utf-8-sig")
                            if "\x00" in text:
                                continue
                            entry={"signature":signature,"document":_document(source_record,text,source_path)}
                        entries[key]=entry
                        coverage["source_files"]+=1
                    except (OSError,UnicodeError):
                        coverage["unreadable"]+=1
    return entries


def _build_index(config: Config, scope: str) -> tuple[dict, str, bool]:
    if scope not in ("knowledge","source"):
        raise WikiError("scope 必须是 knowledge 或 source")
    path = _cache_path(config, scope)
    with LOCK:
        cache = _load_cache(path,config)
        # Source cache keys are files; page metadata uses the knowledge cache.
        page_cache = cache if scope=="knowledge" else _load_cache(_cache_path(config,"knowledge"),config)
        entries,pages,coverage,reused,updated = _page_entries(config,page_cache,scope)
        if scope=="knowledge":
            _catalog_entries(config,entries,cache,coverage)
        else:
            entries=_source_entries(config,pages,cache,coverage)
            reused=sum(1 for k,v in entries.items() if cache.get(k)==v)
            updated=len(entries)-reused
        if entries != cache:
            _write_cache(path,config,entries)
    documents=[v["document"] for _,v in sorted(entries.items())]
    fingerprint = _entries_fingerprint(entries)
    fts_path = _fts5_path(config, scope)
    fts_ready = _read_fts5_fingerprint(fts_path) == fingerprint
    if entries != cache or not fts_ready:
        try:
            fts_ready = bool(_sync_fts5(fts_path, documents, fingerprint))
        except (sqlite3.Error, OSError):
            fts_ready = False
    frequencies=Counter()
    lengths=[]
    for doc in documents:
        for section in doc["sections"]:
            frequencies.update(section["tf"].keys())
            lengths.append(section["length"])
    payload = {"schema_version":SCHEMA_VERSION,
            "tokenizer":{"version":2,"aliases":QUERY_ALIASES,"alias_scope":"query","stopwords":STOPWORDS,"cjk_ngrams":[2],"english_pattern":"[a-z0-9]+"},
            "ranking":RANKING,"documents":documents,
            "statistics":{"document_count":len(lengths),"average_length":sum(lengths)/max(1,len(lengths)),"df":dict(frequencies)},
            "coverage":{**coverage,"scope":scope,"source_search":"downloaded-code-only" if scope=="source" else "explicit-source-scope-required"},
            "index":{"version":INDEX_VERSION,"scope":scope,"engine":"sqlite3-fts5","reused":reused,"updated":updated,"documents":len(documents),"cache":"derivative"}}
    return payload, fingerprint, fts_ready


def _index(config: Config, scope: str) -> dict:
    return _build_index(config, scope)[0]


def _snippet(text: str, tokens: set[str]) -> str:
    text=_plain(text)
    positions=[text.lower().find(t) for t in tokens if not t.startswith("@") and t in text.lower()]
    start=max(0,min(positions)-60) if positions else 0
    return ("…" if start else "")+text[start:start+220]+("…" if len(text)>start+220 else "")


def _normalized_phrase(text: str, tokenizer: dict) -> str:
    # Exact phrases preserve internal words/order. Token stopwords may not
    # concatenate formerly separated words into a spurious exact match.
    return _plain(str(text)).lower()


def query_phrases(query: str, tokenizer: dict, ranking: dict) -> list[str]:
    """Bounded ordered phrases; quotes preserve the user's requested grouping.

    Otherwise the normalized full query is a phrase only when it contains at
    least two ASCII words or four CJK characters. No question-specific rewrites.
    """
    quoted = [m[0] or m[1] for m in re.findall(r'"([^"\n]+)"|“([^”\n]+)”', query)]
    values = quoted or [query]
    result = []
    for value in values:
        phrase = _normalized_phrase(value, tokenizer)
        if not quoted:
            # Natural instruction prefixes may precede a literal search phrase;
            # internal Chinese words remain intact, and quoted text is literal.
            prefixes = sorted(tokenizer.get("stopwords", []), key=len, reverse=True)
            while phrase:
                prefix = next((p for p in prefixes if p and phrase.startswith(p)), None)
                if prefix is None:
                    break
                phrase = phrase[len(prefix):].lstrip()
        if len(phrase) > ranking.get("phrase_max_length", 120):
            continue
        if len(re.findall(r"[a-z0-9]+", phrase)) < 2 and len(re.findall(r"[\u3400-\u9fff]", phrase)) < 4:
            continue
        if phrase and phrase not in result:
            result.append(phrase)
        if len(result) >= ranking.get("phrase_limit", 4):
            break
    return result


def _matched_phrases(record: dict, section: dict, phrases: list[str], tokenizer: dict) -> list[str]:
    fields = [_normalized_phrase(str(value), tokenizer) for value in
              (record.get("title", ""), record.get("summary", ""), section["title"], section["text"])]
    matched = []
    for phrase in phrases:
        pattern = (r"(?<![a-z0-9])" if re.match(r"[a-z0-9]", phrase) else "") + re.escape(phrase)
        if re.search(r"[a-z0-9]$", phrase):
            pattern += r"(?![a-z0-9])"
        if any(re.search(pattern, field) for field in fields):
            matched.append(phrase)
    return matched


def rank_export(index: dict, query: str, kind=None, level=None, runnable=False, limit=10, scope="knowledge") -> list[dict]:
    """Pure ranking contract shared with the static JavaScript frontend.

    Static `usable`/`run` flags, if supplied by export_index, are dated snapshots.
    Live search always rechecks current files before applying runnable filtering.
    """
    if not str(query).strip() or index.get("coverage",{}).get("scope","knowledge")!=scope:
        return []
    tokens=set(tokenize(query,index.get("tokenizer",{}).get("aliases",ALIASES),index.get("tokenizer",{}).get("stopwords",[])))
    phrases=query_phrases(query,index.get("tokenizer",{}),index["ranking"])
    phrase_weight=max(0,min(.5,float(index["ranking"].get("phrase_weight",0))))
    stats=index["statistics"]
    n,avg=stats["document_count"],max(1,stats["average_length"])
    k1,b=index["ranking"]["k1"],index["ranking"]["b"]
    results=[]
    for doc in index["documents"]:
        record=doc["record"]
        if (kind and record["kind"]!=kind) or (level and record["level"]!=level):
            continue
        if runnable and not (record.get("usable") or record.get("run")=="pass"):
            continue
        best_score,best,best_phrases=0.0,None,[]
        for section in doc["sections"]:
            score=0.0
            for token in sorted(tokens):
                tf=section["tf"].get(token,0)
                if not tf:
                    continue
                df=stats["df"].get(token,0)
                idf=math.log(1+(n-df+.5)/(df+.5))
                score+=idf*tf*(k1+1)/(tf+k1*(1-b+b*section["length"]/avg))
            matched=_matched_phrases(record,section,phrases,index.get("tokenizer",{})) if phrases and phrase_weight else []
            score *= 1 + phrase_weight * len(matched) / max(1,len(phrases))
            if score>best_score:
                best_score,best,best_phrases=score,section,matched
        if best is not None:
            results.append({**record,"score":round(best_score,6),"why":["正文 BM25 · "+best["title"]]+(["精确短语 · "+"；".join(best_phrases)] if best_phrases else []),
                            "match_section":best["title"],"snippet":_snippet(best["text"],tokens)})
    results.sort(
        key=lambda r: (
            -r["score"],
            r.get("status") != "ready",
            r.get("style_tier") != "default",
            craft_tier_rank(r.get("craft_tier")),
            r["id"],
        )
    )
    return results[:max(0,min(int(limit),1000))]


def _availability(config: Config, page_path: Path) -> dict:
    try:
        from .asset_checkout import assets_state
        return assets_state(config,page_path)
    except ImportError:
        return {"state":"available" if page_path.with_suffix("").is_dir() else "not_downloaded",
                "profile":"full","missing":[]}


def _snapshot_inventory(snapshot: Path) -> dict[str, str]:
    """Read the local Git index only; never lazy-fetch missing upstream blobs."""
    from .read_cache import remember
    def read():
        if not snapshot.is_dir():
            return {}
        env = {**os.environ, "GIT_TERMINAL_PROMPT":"0", "GIT_NO_LAZY_FETCH":"1"}
        result = subprocess.run(["git", "--no-optional-locks", "-C", str(snapshot), "ls-files", "-t", "-z"],
                                capture_output=True, text=True, encoding="utf-8", env=env)
        return {line[2:]:line[0] for line in result.stdout.split("\0") if len(line)>2} if result.returncode==0 else {}
    return remember(("search-snapshot-index", snapshot), read)


def _item_availability(config: Config, meta: dict, record: dict) -> dict:
    from .sources import snapshot_dir, find_item
    page_state = _availability(config,config.wiki_root / record["page"])
    details = {"state":"not_downloaded", "profile":page_state.get("profile","full"),
               "missing":[], "reason":"upstream_not_downloaded"}
    if not config.sources_root or not meta.get("snapshot"):
        details["reason"] = "upstream_location_unknown"
        return details
    identity = record.get("source") or record["id"]
    source_id, item_name = identity.split(":",1)
    item = find_item(config,source_id,item_name)
    parts = _module_parts(item.get("item"))
    if not parts:
        details["reason"] = "invalid_item_path"
        return details
    snapshot = snapshot_dir(config,meta).resolve()
    module = snapshot.joinpath(*parts).resolve()
    if not snapshot.is_relative_to(config.sources_root.resolve()) or not module.is_relative_to(snapshot):
        details["reason"] = "invalid_item_path"
        return details
    inventory = _snapshot_inventory(snapshot)
    expected = [(name,tag) for name,tag in inventory.items() if _hidden_path(name,{parts})]
    missing = [(name,tag) for name,tag in expected if not (snapshot / name).is_file()]
    details["expected_files"] = len(expected)
    details["missing"] = [name for name,_ in missing]
    if missing:
        details["state"] = "not_downloaded" if all(tag=="S" for _,tag in missing) else "missing"
        details["reason"] = "sparse_upstream_omission" if details["state"]=="not_downloaded" else "tracked_upstream_missing"
    elif module.is_dir() and any(p.is_file() for p in module.rglob("*")):
        details.update(state="available",reason="downloaded_item")
    return details


def _fresh(config: Config, record: dict) -> dict | None:
    from .finder import _recipe_record,_template_record,_method_record
    path=config.wiki_root / record["page"]
    try:
        meta,body=read_page(path)
        if meta.get("status")=="archived":
            return None
        current={**record}
        kind=record["kind"]
        builder={"recipe":_recipe_record,"template":_template_record,"method":_method_record}.get(kind)
        if builder:
            current.update(builder(config,path,meta,body))
            if kind == "recipe" and current.get("run_scope") != "as-is":
                current["run"] = "none"
            if record.get("source_scope"):
                current.update(id=record["id"],parent_id=record["parent_id"])
        elif kind=="item":
            current.update(usable=False,run="none")
        elif kind == 'layout':
            current.update(usable=False, run='none', reference_only=True)
        availability=_item_availability(config,meta,record) if kind=="item" else _availability(config,path)
        current["asset_availability"]=availability.get("state", "missing")
        current["asset_details"]=availability
        if availability.get("state")!="available":
            current["usable"]=False
            if kind=="recipe":
                current["run"]="none"
        current["evidence_state"]=("current" if current.get("usable") or current.get("run")=="pass" else
                                   "not_downloaded" if availability.get("state")=="not_downloaded" else "unverified")
        return current
    except (WikiError,OSError,ValueError,TypeError,KeyError):
        return None


def search(config: Config, query: str, kind=None, level=None, runnable=False, limit=10, scope="knowledge") -> dict:
    from .read_cache import read_session
    if not str(query).strip():
        raise WikiError("给出关键词，例如：find 差异表达")
    # read_session is request-local: no verification/status survives a new query.
    with read_session():
        index, fts_fingerprint, fts_ready = _build_index(config, scope)
        if fts_ready:
            try:
                fts_hits = fts5_bm25_candidates(
                    config,
                    query,
                    scope=scope,
                    expected_fingerprint=fts_fingerprint,
                )
            except (sqlite3.Error, OSError):
                fts_hits = {}
        else:
            fts_hits = {}
        if fts_hits:
            filtered_docs = [doc for doc in index["documents"] if str(doc["record"]["id"]) in fts_hits]
            candidate_index = {**index, "documents": filtered_docs}
        else:
            candidate_index = index
        ranked=rank_export(candidate_index,query,kind=kind,limit=1000,scope=scope)
        results=[]
        if int(limit) <= 0:
            return {"results": [], "coverage": index["coverage"], "index": index["index"]}
        for record in ranked:
            fresh=_fresh(config,record)
            if fresh is None or (level and fresh["level"]!=level):
                continue
            if runnable and not (fresh.get("usable") or fresh.get("run")=="pass"):
                continue
            results.append(fresh)
            if len(results)>=max(0,min(int(limit),1000)):
                break
        return {"results":results,"coverage":index["coverage"],"index":index["index"]}


def export_index(config: Config) -> dict:
    """Export knowledge text/tokens and explicitly dated evidence snapshots.

    No raw code is copied into static search; source scope is online/CLI only.
    """
    from datetime import datetime,timezone
    from .read_cache import read_session
    with read_session():
        index=_index(config,"knowledge")
        # Copy before adding evidence: never mutate the persistent derivative cache.
        index=json.loads(json.dumps(index,ensure_ascii=False))
        for doc in index["documents"]:
            fresh=_fresh(config,doc["record"])
            if fresh:
                doc["record"]=fresh
        index["coverage"].update(evidence="export_snapshot",source_available=False,
                                  exported_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))
        return index
