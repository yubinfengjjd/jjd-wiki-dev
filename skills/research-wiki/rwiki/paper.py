"""Literature computational replication workflow (trace -> fetch -> parse -> plan -> publish)."""
from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import xml.etree.ElementTree as ET
import zipfile
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath, PureWindowsPath
from threading import RLock

from .aliases import resolve_page_ref
from .asset_checkout import assert_writable
from .confine import confined
from .config import Config
from .dedup import assert_no_high_duplicate, check_duplicates
from .errors import WikiError
from .method_implementations import implementation_status
from .method_verify import _assert_no_reparse_in_chain, _sanitize_text
from .naming import title_hygiene_issues, validate_new_id
from .pages import read_page, write_page
from .panel_manifest import panel_manifest_errors
from .push_guard import find_abs_paths
from .store import guarded, save, vault_write_lock

_DOI_RE = re.compile(r"\b10\.\d{4,9}/[-._;()/:A-Za-z0-9]+\b")
_PMID_RE = re.compile(r"(?:\bPMID[:\s]*|pubmed\.ncbi\.nlm\.nih\.gov/)(\d{6,9})\b", re.I)
_PMCID_RE = re.compile(r"\b(PMC\d{5,9})\b", re.I)
_REPO_RE = re.compile(
    r"https?://(?:github\.com|gitlab\.com|bitbucket\.org|zenodo\.org|figshare\.com)/[A-Za-z0-9_.-]+(?:/[A-Za-z0-9.-]+[A-Za-z0-9])*",
    re.I,
)
_DATA_ACC_RE = re.compile(
    r"\b(?:GSE\d{4,8}|GSM\d{5,9}|PRJNA\d{4,8}|E-MTAB-\d{3,7}|TCGA-[A-Z]{2,6}|EGAS\d{6,11}|HRA\d{4,8}|OMIX\d{4,8}|CNP\d{4,8})\b"
)

_WET_LAB_TERMS = (
    "mice", "mouse", "xenograft", "intraperitoneal", "subcutaneous", "euthanized",
    "western blot", "immunoblot", "immunohistochemistry", "ihc", "immunofluorescence",
    "hek293", "dmem", "fetal bovine serum", "fbs", "transfection", "sirna", "shrna",
    "cck-8", "cck8", "transwell", "flow cytometry", "elisa", "animal care", "ethics committee",
    "co-culture", "4t1", "q-pcr", "qpcr", "rt-pcr", "edu assay", "colony formation",
    "动物", "小鼠", "裸鼠", "细胞培养", "转染", "免疫组化", "蛋白免疫印迹", "免疫荧光", "流式细胞", "伦理", "造模", "共培养",
)
_COMP_TERMS = (
    "seurat", "scanpy", "wgcna", "hdwgcna", "deseq2", "edger", "limma", "gsea", "gsva",
    "cellchat", "cellphonedb", "nichenet", "monocle", "monocle2", "monocle3", "slingshot",
    "scvelo", "diffusion map", "pseudotime", "harmony", "umap", "tsne", "pca",
    "rctd", "cell2location", "spotlight", "spatial", "visium", "deconvolution",
    "progeny", "scmetabolism", "aucell", "ro/e", "roe",
    "cox", "kaplan-meier", "roc", "auc", "lasso", "xgboost", "random forest",
    "shap", "ggplot2", "igraph", "single-cell", "rna-seq", "transcriptome", "differential",
    "enrichment", "clustering", "regression", "p-value", "fdr", "benjamini",
    "单细胞", "空转", "空间转录组", "反卷积", "拟时序", "差异表达", "富集", "降维", "聚类", "共表达", "生存分析", "回归", "机器学习",
)

_SECTION_HEADING_RE = re.compile(
    r"^(?:Materials\s+and\s+Methods|Methods|Bioinformatics\s+Analysis|Statistical\s+Analysis|"
    r"Data\s+(?:and\s+Code\s+)?Availability|Code\s+Availability|Data\s+Availability|"
    r"Supplementary\s+(?:Methods|Notes?|Information|Materials?))\b",
    re.I,
)
_CAPTION_RE = re.compile(
    r"^((?:(?:Supplementary|Extended\s+Data)\s+)?Fig(?:ure)?\.?\s*S?\d+[A-Za-z]?|S\d+\s+Fig(?:ure)?)\s*[.:\uFF1A|]\s*([^\n].*)",
    re.I,
)
_CODE_EXTS = frozenset({".r", ".rmd", ".qmd", ".py", ".ipynb", ".sh", ".m", ".pl"})


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (value or "").lower()).strip("-")
    return slug[:64].strip("-") or "paper"


def _papers_root(config: Config) -> Path:
    base = config.sources_root if config.sources_root is not None else (config.work_root / "sources")
    return base / "papers"


def _paper_dir(config: Config, paper_id: str) -> Path:
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", paper_id or ""):
        raise WikiError(f"paper_id 只允许小写字母、数字和连字符: {paper_id}")
    return _papers_root(config) / paper_id


def _ensure_paper_scaffold(pdir: Path) -> None:
    """Create canonical local replication workspace subdirectories."""
    for rel in ("intake", "intake/supp", "extracted", "extracted/pages", "upstream_repo", "src", "src/figures", "data_small", "runs", "review"):
        (pdir / rel).mkdir(parents=True, exist_ok=True)
    readme = pdir / "src" / "README.md"
    if not readme.exists():
        readme.write_text(
            "# 本机复现工程源码目录 (`src/`)\n\n"
            "- `00_sample_data.R / .py`：小规模数据抽样脚本（固定 `seed = 42`）\n"
            "- `01_<step_slug>.R / .py`：按编号排序的分步生信分析脚本（严禁无编号散落调试文件）\n"
            "- `figures/figXX_panelY.R / .py`：单面板 1:1 复刻源码\n"
            "- `figures/compose_figXX.R / .py`：整图拼图脚本\n"
            "- `runtime.json`：本机最小运行依赖声明\n",
            encoding="utf-8",
            newline="\n",
        )


def _resolve_main_pdf(pdir: Path, meta: dict) -> Path:
    for cand in (
        Path(meta.get("pdf_path")) if meta.get("pdf_path") else None,
        pdir / "intake" / "paper.pdf",
        pdir / "pdf" / "paper.pdf",
    ):
        if cand is not None and cand.is_file():
            return cand
    return pdir / "intake" / "paper.pdf"


def validate_pdf_file(path: Path, label: str, *, skip_raster_check: bool = False) -> None:
    """Verify PDF output is non-empty and structurally valid; repaired or mid-truncated PDFs are rejected."""
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise WikiError(f"{label} 无法读取内容: {type(exc).__name__}") from exc
    if not raw:
        raise WikiError(f"{label} 为空 PDF 文件（0 字节）")
    if not raw.startswith(b"%PDF-"):
        raise WikiError(f"{label} 不是有效的 PDF 文件（缺少 %PDF- 文件头）")
    if b"%%EOF" not in raw[-4096:]:
        raise WikiError(f"{label} PDF 缺少 %%EOF 结尾标记，文件可能截断")
    try:
        import pymupdf
    except ImportError:
        pymupdf = None  # type: ignore[assignment]
    if pymupdf is None:
        if not skip_raster_check:
            raise WikiError(
                f"{label} 需使用 PyMuPDF 真实解析验证 PDF 结构，当前 Python 环境缺少 pymupdf，拒绝落账纯 PDF 产物"
            )
        from .paper_workflow import _walk_pdf_xref  # lazy: paper_workflow already imports paper

        _walk_pdf_xref(raw, label)
        return
    try:
        with pymupdf.open(str(path)) as doc:
            if getattr(doc, "is_repaired", False):
                raise WikiError(f"{label} PDF 结构损坏或经修复重构，拒绝残缺/截断 PDF")
            if doc.page_count < 1:
                raise WikiError(f"{label} PDF 不包含任何页面（page_count=0）")
            rect = doc[0].rect
            if rect.width <= 0 or rect.height <= 0:
                raise WikiError(f"{label} PDF 首页尺寸非法: {rect.width}x{rect.height}")
            if not skip_raster_check:
                pix = doc[0].get_pixmap(dpi=12)
                if pix.width < 1 or pix.height < 1:
                    raise WikiError(f"{label} PDF 首页无法正常栅格化")
    except WikiError:
        raise
    except Exception as exc:
        raise WikiError(f"{label} PDF 解析失败或已损坏（拒绝伪造/残缺 PDF）: {type(exc).__name__}") from exc


_PAPER_LOCKS_GUARD = RLock()
_PAPER_THREAD_LOCKS: dict[str, RLock] = {}
_PAPER_LOCK_DEPTH: dict[str, int] = {}


def _paper_thread_lock(pdir: Path) -> tuple[str, RLock]:
    key = os.path.normcase(os.path.abspath(str(pdir)))
    with _PAPER_LOCKS_GUARD:
        lock = _PAPER_THREAD_LOCKS.get(key)
        if lock is None:
            lock = RLock()
            _PAPER_THREAD_LOCKS[key] = lock
        return key, lock


@contextmanager
def _paper_lock(pdir: Path):
    """Cross-process + intra-process exclusive lock for one paper workspace."""
    pdir.mkdir(parents=True, exist_ok=True)
    lock_path = pdir / ".paper.lock"
    key, tlock = _paper_thread_lock(pdir)
    with tlock:
        depth = _PAPER_LOCK_DEPTH.get(key, 0)
        if depth > 0:
            _PAPER_LOCK_DEPTH[key] = depth + 1
            try:
                yield
            finally:
                _PAPER_LOCK_DEPTH[key] = depth
            return
        with lock_path.open("a+b") as stream:
            if stream.tell() == 0:
                stream.write(b"\0")
                stream.flush()
            stream.seek(0)
            if os.name == "nt":
                import msvcrt

                deadline = time.monotonic() + 30.0
                while True:
                    try:
                        msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                        break
                    except OSError:
                        if time.monotonic() >= deadline:
                            raise WikiError(f"文献工作区正被另一进程写入，请稍后重试: {pdir.name}")
                        time.sleep(0.05)
            else:
                import fcntl

                fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
            _PAPER_LOCK_DEPTH[key] = 1
            try:
                yield
            finally:
                _PAPER_LOCK_DEPTH[key] = 0
                stream.seek(0)
                if os.name == "nt":
                    msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def _load_paper_strict(pdir: Path, *, allow_missing: bool = False) -> dict | None:
    meta_path = pdir / "paper.json"
    if not os.path.lexists(meta_path):
        if allow_missing:
            return None
        raise WikiError(f"文献工作区不存在: {pdir.name}")
    _assert_no_reparse_in_chain(meta_path, pdir, "paper.json")
    if not confined(meta_path, pdir, pdir) or not meta_path.is_file():
        raise WikiError(f"paper.json 非法或指向工作区外: {pdir.name}")
    try:
        raw = meta_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise WikiError(f"paper.json 无法读取或编码损坏（已中止，未覆盖原文件）: {pdir.name} ({type(exc).__name__})") from exc
    try:
        parsed = json.loads(raw)
    except ValueError as exc:
        raise WikiError(f"paper.json JSON 损坏（已中止，未覆盖原文件；如需重置请显式 --force-reinit）: {pdir.name}") from exc
    if not isinstance(parsed, dict):
        raise WikiError(f"paper.json 根节点不是 JSON 对象（已中止，未覆盖原文件）: {pdir.name}")
    return parsed


def _load_paper(config: Config, paper_id: str) -> tuple[Path, dict]:
    pdir = _paper_dir(config, paper_id)
    meta = _load_paper_strict(pdir, allow_missing=False)
    assert meta is not None
    return pdir, meta


def _atomic_replace_file(src: Path, dst: Path) -> None:
    last_err: OSError | None = None
    for attempt in range(8):
        try:
            os.replace(src, dst)
            return
        except PermissionError as exc:
            last_err = exc
            time.sleep(0.03 * (attempt + 1))
    if last_err is not None:
        raise WikiError(f"原子替换文件失败（文件被占用）: {dst.name}") from last_err


def _write_json_atomic(pdir: Path, meta_path: Path, payload: dict) -> None:
    serialized = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", newline="\n", dir=pdir, prefix=".paper.json.", suffix=".tmp", delete=False
        ) as fh:
            tmp_path = Path(fh.name)
            fh.write(serialized)
            fh.flush()
            os.fsync(fh.fileno())
        _atomic_replace_file(tmp_path, meta_path)
        tmp_path = None
    finally:
        if tmp_path is not None and tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


def _save_paper(pdir: Path, payload: dict, *, expected_revision: int | None = None) -> dict:
    with _paper_lock(pdir):
        meta_path = pdir / "paper.json"
        current_rev = 0
        if os.path.lexists(meta_path):
            existing = _load_paper_strict(pdir, allow_missing=False)
            assert existing is not None
            if isinstance(existing.get("revision"), int) and not isinstance(existing.get("revision"), bool):
                current_rev = existing["revision"]
        if expected_revision is not None and current_rev != expected_revision:
            raise WikiError(
                f"paper.json 并发版本冲突（期望 revision={expected_revision}，当前磁盘为 {current_rev}）；请刷新状态后重试"
            )
        payload_rev = (
            payload.get("revision")
            if isinstance(payload.get("revision"), int) and not isinstance(payload.get("revision"), bool)
            else 0
        )
        payload["revision"] = max(current_rev, payload_rev) + 1
        payload["updated_at"] = _now_iso()
        _write_json_atomic(pdir, meta_path, payload)
        return payload


def _strip_html_to_text(raw: str) -> str:
    clean = re.sub(r"<script[\s\S]*?</script>|<style[\s\S]*?</style>", " ", raw or "", flags=re.I)
    clean = re.sub(r"<[^>]+>", "\n", clean)
    clean = re.sub(r"&nbsp;", " ", clean, flags=re.I)
    clean = re.sub(r"\n{2,}", "\n", clean)
    return "\n".join(line.strip() for line in clean.splitlines() if line.strip())


def extract_identifiers(text: str) -> dict:
    """Extract DOI, PMID, PMCID, open-source repo URLs, and GEO/TCGA/GSA accessions from text."""
    clean = text or ""
    dois = [
        m.rstrip(".,;)]}")
        for m in _DOI_RE.findall(clean)
        if not m.lower().startswith("10.1000/") and "qq.com" not in m.lower()
    ]
    return {
        "dois": list(dict.fromkeys(dois)),
        "pmids": list(dict.fromkeys(_PMID_RE.findall(clean))),
        "pmcids": list(dict.fromkeys(m.upper() for m in _PMCID_RE.findall(clean))),
        "repo_urls": list(dict.fromkeys(m.rstrip(".,;)]}") for m in _REPO_RE.findall(clean))),
        "data_accessions": list(dict.fromkeys(m.upper() for m in _DATA_ACC_RE.findall(clean))),
    }


def _http_get_json(url: str, timeout: int = 15) -> dict | None:
    import requests

    try:
        resp = requests.get(url, headers={"User-Agent": "research-wiki/1.0"}, timeout=timeout)
        if resp.status_code == 200:
            return resp.json()
    except Exception:
        return None
    return None


def _lookup_europepmc(query: str) -> dict | None:
    from urllib.parse import quote

    data = _http_get_json(
        f"https://www.ebi.ac.uk/europepmc/webservices/rest/search?query={quote(query)}&resultType=core&format=json&pageSize=3",
        timeout=10,
    )
    results = (((data or {}).get("resultList") or {}).get("result")) or []
    return results[0] if results else None


def _lookup_openalex(doi: str) -> dict | None:
    from urllib.parse import quote

    if not doi:
        return None
    return _http_get_json(f"https://api.openalex.org/works/{quote(f'https://doi.org/{doi}', safe='/:')}", timeout=10)


def _lookup_ncbi_idconv(identifier: str) -> dict | None:
    from urllib.parse import quote

    if not identifier:
        return None
    data = _http_get_json(
        f"https://www.ncbi.nlm.nih.gov/pmc/utils/idconv/v1.0/?ids={quote(identifier)}&format=json&tool=research-wiki&email=noreply@example.org",
        timeout=10,
    )
    records = (data or {}).get("records") or []
    return records[0] if records and not records[0].get("errmsg") else None


def _lookup_crossref(doi_or_query: str, *, is_doi: bool) -> dict | None:
    from urllib.parse import quote

    if is_doi:
        data = _http_get_json(f"https://api.crossref.org/works/{quote(doi_or_query, safe='')}")
        return (data or {}).get("message")
    data = _http_get_json(f"https://api.crossref.org/works?query.bibliographic={quote(doi_or_query)}&rows=2")
    items = (((data or {}).get("message") or {}).get("items")) or []
    return items[0] if items else None


def trace_paper(
    config: Config,
    *,
    paper_id: str = "",
    query: str = "",
    doi: str = "",
    pmid: str = "",
    pmcid: str = "",
    source_url: str = "",
    source_text_path: Path | None = None,
    repo_url: str = "",
    offline: bool = False,
    force_reinit: bool = False,
) -> dict:
    """Trace an original paper from secondary text/identifiers and initialize its local paper workspace."""
    text_chunks = [query, doi, pmid, pmcid, source_url, repo_url]
    post_raw = ""
    post_clean_text = ""
    if source_text_path is not None:
        src = Path(source_text_path)
        if not src.is_file():
            raise WikiError(f"来源文本不存在: {src}")
        post_raw = src.read_text(encoding="utf-8", errors="replace")
        if src.suffix.lower() in (".html", ".htm"):
            no_scripts = re.sub(r"<script[\s\S]*?</script>|<style[\s\S]*?</style>", " ", post_raw, flags=re.I)
            post_clean_text = _strip_html_to_text(no_scripts)
            hrefs = "\n".join(re.findall(r'https?://[^\s"\'<>]+', no_scripts))
            text_chunks.extend([post_clean_text, hrefs])
        else:
            post_clean_text = post_raw
            text_chunks.append(post_raw)
    extracted = extract_identifiers("\n".join(c for c in text_chunks if c))

    resolved_doi = doi.strip() or (extracted["dois"][0] if extracted["dois"] else "")
    resolved_pmid = pmid.strip() or (extracted["pmids"][0] if extracted["pmids"] else "")
    resolved_pmcid = pmcid.strip().upper() or (extracted["pmcids"][0] if extracted["pmcids"] else "")
    title = query.strip() if query.strip() and not resolved_doi else ""
    journal, year, abstract = "", "", ""
    authors: list[str] = []
    oa_pdf_urls: list[str] = []
    is_oa = False

    if not offline:
        epmc_query = (
            f"PMCID:{resolved_pmcid}"
            if resolved_pmcid
            else (f"EXT_ID:{resolved_pmid}" if resolved_pmid else (f'DOI:"{resolved_doi}"' if resolved_doi else query.strip()))
        )
        epmc = _lookup_europepmc(epmc_query) if epmc_query else None
        if epmc:
            title = str(epmc.get("title") or title).strip().rstrip(".")
            resolved_doi = str(epmc.get("doi") or resolved_doi).strip()
            resolved_pmid = str(epmc.get("pmid") or resolved_pmid).strip()
            resolved_pmcid = str(epmc.get("pmcid") or resolved_pmcid).strip().upper()
            journal = str(epmc.get("journalTitle") or "").strip()
            year = str(epmc.get("pubYear") or "").strip()
            abstract = str(epmc.get("abstractText") or "").strip()
            is_oa = str(epmc.get("isOpenAccess") or "").upper() == "Y"
            if epmc.get("authorString"):
                authors = [a.strip() for a in str(epmc["authorString"]).split(",") if a.strip()][:8]
            for ft in ((epmc.get("fullTextUrlList") or {}).get("fullTextUrl") or []):
                if isinstance(ft, dict) and str(ft.get("documentStyle") or "").lower() == "pdf" and ft.get("url"):
                    oa_pdf_urls.append(str(ft["url"]))
            if resolved_pmcid:
                oa_pdf_urls.append(f"https://europepmc.org/backend/ptpmcrender.fcgi?accid={resolved_pmcid}&blobtype=pdf")

        if (not title or not resolved_doi) and (resolved_doi or query.strip()):
            cr = _lookup_crossref(resolved_doi or query.strip(), is_doi=bool(resolved_doi))
            if cr:
                if not resolved_doi and cr.get("DOI"):
                    resolved_doi = str(cr["DOI"]).strip()
                if not title and cr.get("title"):
                    tlist = cr["title"]
                    title = str(tlist[0] if isinstance(tlist, list) else tlist).strip()
                if not journal and cr.get("container-title"):
                    jlist = cr["container-title"]
                    journal = str(jlist[0] if isinstance(jlist, list) else jlist).strip()
                if not year:
                    parts = (((cr.get("published") or {}).get("date-parts")) or [[""]])[0]
                    if parts and parts[0]:
                        year = str(parts[0])
                for link in cr.get("link") or []:
                    if isinstance(link, dict) and "pdf" in str(link.get("content-type") or "").lower() and link.get("URL"):
                        oa_pdf_urls.append(str(link["URL"]))

        if resolved_doi:
            oa_data = _lookup_openalex(resolved_doi)
            if oa_data:
                is_oa = is_oa or bool(((oa_data.get("open_access") or {}).get("is_oa")))
                if not title and oa_data.get("title"):
                    title = str(oa_data["title"]).strip()
                if not year and oa_data.get("publication_year"):
                    year = str(oa_data["publication_year"])
                for loc in oa_data.get("locations") or []:
                    if isinstance(loc, dict) and loc.get("pdf_url"):
                        oa_pdf_urls.append(str(loc["pdf_url"]))
            idrec = _lookup_ncbi_idconv(resolved_doi)
            if idrec:
                if not resolved_pmcid and idrec.get("pmcid"):
                    resolved_pmcid = str(idrec["pmcid"]).upper()
                if not resolved_pmid and idrec.get("pmid"):
                    resolved_pmid = str(idrec["pmid"])
        if resolved_pmcid:
            oa_pdf_urls.extend([
                f"https://pmc.ncbi.nlm.nih.gov/articles/{resolved_pmcid}/pdf/",
                f"https://europepmc.org/backend/ptpmcrender.fcgi?accid={resolved_pmcid}&blobtype=pdf",
            ])
        if resolved_doi.lower().startswith("10.1038/") and is_oa:
            oa_pdf_urls.append(f"https://www.nature.com/articles/{resolved_doi.split('/', 1)[1]}.pdf")

    extra_ids = extract_identifiers(abstract)
    repo_urls = list(dict.fromkeys([*extracted["repo_urls"], *extra_ids["repo_urls"]]))
    data_accs = list(dict.fromkeys([*extracted["data_accessions"], *extra_ids["data_accessions"]]))
    oa_pdf_urls = list(dict.fromkeys(oa_pdf_urls))

    pid = paper_id.strip() if paper_id.strip() else _slugify(
        resolved_pmcid or resolved_pmid or (f"{year}-{title[:32]}" if year and title else title or resolved_doi or "paper")
    )
    pdir = _paper_dir(config, pid)
    _ensure_paper_scaffold(pdir)

    with _paper_lock(pdir):
        meta_path = pdir / "paper.json"
        meta_exists = os.path.lexists(meta_path)
        existing_meta: dict | None = None
        if meta_exists and not force_reinit:
            existing_meta = _load_paper_strict(pdir, allow_missing=False)
            assert existing_meta is not None

        backup_name = ""
        prev_rev = 0
        prev_gen = 1
        if meta_exists and force_reinit:
            _assert_no_reparse_in_chain(meta_path, pdir, "paper.json")
            if not confined(meta_path, pdir, pdir) or not meta_path.is_file():
                raise WikiError(f"paper.json 非法或指向工作区外，无法备份重置: {pid}")
            raw_old_bytes = meta_path.read_bytes()
            old_sha = hashlib.sha256(raw_old_bytes).hexdigest()
            try:
                old_parsed = json.loads(raw_old_bytes.decode("utf-8"))
                if isinstance(old_parsed, dict):
                    if isinstance(old_parsed.get("revision"), int) and not isinstance(old_parsed.get("revision"), bool):
                        prev_rev = old_parsed["revision"]
                    if isinstance(old_parsed.get("generation"), int) and not isinstance(old_parsed.get("generation"), bool):
                        prev_gen = old_parsed["generation"]
            except (UnicodeDecodeError, ValueError):
                pass
            ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            idx = 0
            while True:
                cand_name = f"paper.json.bak.{ts}" if idx == 0 else f"paper.json.bak.{ts}.{idx}"
                bak_path = pdir / cand_name
                try:
                    fd = os.open(str(bak_path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                except FileExistsError:
                    idx += 1
                    continue
                try:
                    with os.fdopen(fd, "wb") as bfh:
                        bfh.write(raw_old_bytes)
                        bfh.flush()
                        os.fsync(bfh.fileno())
                except Exception:
                    bak_path.unlink(missing_ok=True)
                    raise
                if hashlib.sha256(bak_path.read_bytes()).hexdigest() != old_sha:
                    raise WikiError(f"paper.json 备份校验失败，已中止重置: {cand_name}")
                backup_name = cand_name
                break
            stale_plan = pdir / "plan.md"
            if stale_plan.is_file() and confined(stale_plan, pdir, pdir):
                stale_plan.replace(pdir / f"{backup_name}.plan.md")

        if source_text_path is not None and post_clean_text:
            (pdir / "intake" / "post.txt").write_text(post_clean_text + "\n", encoding="utf-8", newline="\n")
            if Path(source_text_path).suffix.lower() in (".html", ".htm"):
                stripped_html = re.sub(r"<script[\s\S]*?</script>", "", post_raw, flags=re.I)
                (pdir / "intake" / "post.html").write_text(stripped_html, encoding="utf-8", errors="replace")

        if existing_meta is not None and not force_reinit:
            merged = dict(existing_meta)
            old_title = str(existing_meta.get("title") or "").strip()
            merged["title"] = title if (title and (not old_title or old_title == pid)) else (old_title or pid)
            for key, new_val in (
                ("doi", resolved_doi), ("pmid", resolved_pmid), ("pmcid", resolved_pmcid),
                ("journal", journal), ("year", year), ("abstract", abstract), ("source_post_url", source_url),
            ):
                if new_val and not merged.get(key):
                    merged[key] = new_val
            if authors and not merged.get("authors"):
                merged["authors"] = authors
            merged["oa_pdf_urls"] = list(dict.fromkeys([*(existing_meta.get("oa_pdf_urls") or []), *oa_pdf_urls]))
            merged["repo_urls"] = list(dict.fromkeys([*(existing_meta.get("repo_urls") or []), *repo_urls]))
            merged["data_accessions"] = list(dict.fromkeys([*(existing_meta.get("data_accessions") or []), *data_accs]))
            merged["is_open_access"] = bool(existing_meta.get("is_open_access")) or is_oa or bool(merged["oa_pdf_urls"])
            for k, dflt in (("schema_version", 2), ("paper_id", pid), ("status", "traced"), ("steps", []), ("figures", []), ("supp_files", []), ("cloned_repos", []), ("created_at", _now_iso())):
                merged.setdefault(k, dflt)
            expected_rev = existing_meta.get("revision") if isinstance(existing_meta.get("revision"), int) else 0
            return _save_paper(pdir, merged, expected_revision=expected_rev)

        payload = {
            "schema_version": 2,
            "generation": (prev_gen + 1) if backup_name else 1,
            "paper_id": pid,
            "title": title or pid,
            "doi": resolved_doi,
            "pmid": resolved_pmid,
            "pmcid": resolved_pmcid,
            "journal": journal,
            "year": year,
            "authors": authors,
            "abstract": abstract,
            "source_post_url": source_url,
            "is_open_access": is_oa or bool(oa_pdf_urls),
            "oa_pdf_urls": oa_pdf_urls,
            "repo_urls": repo_urls,
            "data_accessions": data_accs,
            "pdf_path": "",
            "pdf_sha256": "",
            "supp_files": [],
            "cloned_repos": [],
            "status": "traced",
            "steps": [],
            "figures": [],
            "created_at": _now_iso(),
            "updated_at": _now_iso(),
        }
        if backup_name:
            payload["reinit_backup"] = backup_name
            payload["revision"] = max(prev_rev, 0) + 1
            _write_json_atomic(pdir, meta_path, payload)
            return payload
        return _save_paper(pdir, payload)


def _clone_author_repo(repo_url: str, dest_dir: Path) -> dict:
    repo_name = _slugify(repo_url.rstrip("/").split("/")[-1].removesuffix(".git"))
    target = dest_dir / repo_name
    if target.exists() and not (target / ".git").exists():
        shutil.rmtree(target, ignore_errors=True)
    if not (target / ".git").exists():
        dest_dir.mkdir(parents=True, exist_ok=True)
        proc = subprocess.run(
            ["git", "clone", "--depth", "1", "--filter=blob:none", "--sparse", repo_url, str(target)],
            capture_output=True, text=True, timeout=90,
        )
        if proc.returncode != 0:
            shutil.rmtree(target, ignore_errors=True)
            raise WikiError(f"作者开源仓库克隆失败 ({repo_url}): {proc.stderr.strip() or proc.stdout.strip()}")
        subprocess.run(
            ["git", "-C", str(target), "sparse-checkout", "set", "--no-cone",
             "/*.md", "/*.txt", "/LICENSE*", "/DESCRIPTION", "/NAMESPACE",
             "**/*.R", "**/*.r", "**/*.py", "**/*.Rmd", "**/*.qmd", "**/*.ipynb", "**/*.sh", "**/*.m", "**/*.pl"],
            capture_output=True, text=True, timeout=60,
        )
    commit = subprocess.check_output(["git", "-C", str(target), "rev-parse", "HEAD"], text=True).strip()
    licenses = [p.name for p in target.iterdir() if p.is_file() and p.name.upper().startswith("LICENSE")]
    scripts = sorted(
        p.relative_to(target).as_posix()
        for p in target.rglob("*")
        if p.is_file() and p.suffix.lower() in _CODE_EXTS and ".git" not in p.parts
    )
    info = {
        "url": repo_url, "repo_name": repo_name, "local_dir": str(target), "commit": commit,
        "license_files": licenses, "script_count": len(scripts), "scripts": scripts,
    }
    (dest_dir / f"{repo_name}.manifest.json").write_text(
        json.dumps(info, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n"
    )
    return {**info, "scripts": scripts[:80]}


def _register_supp_files(pdir: Path, supp_paths: list[Path], existing: list[dict]) -> list[dict]:
    supp_dir = pdir / "intake" / "supp"
    supp_dir.mkdir(parents=True, exist_ok=True)
    records = {item["filename"]: item for item in existing if isinstance(item, dict) and item.get("filename")}
    files_to_copy: list[Path] = []
    for raw_path in supp_paths:
        src = Path(raw_path)
        if not src.exists():
            raise WikiError(f"提供的附加材料路径不存在: {src}")
        files_to_copy.extend(sorted(p for p in src.rglob("*") if p.is_file()) if src.is_dir() else [src])
    for src in files_to_copy:
        data = src.read_bytes()
        dest = supp_dir / src.name
        dest.write_bytes(data)
        records[src.name] = {
            "filename": src.name, "path": str(dest), "ext": src.suffix.lower(),
            "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(),
        }
    return [records[k] for k in sorted(records)]


def fetch_paper(
    config: Config,
    paper_id: str,
    *,
    pdf_path: Path | None = None,
    supp_paths: list[Path] | None = None,
    repo_url: str = "",
    clone_repo: bool = True,
) -> dict:
    """Download OA PDF or register local PDF + supplementary files, and shallow-clone author code repos."""
    pdir = _paper_dir(config, paper_id)
    with _paper_lock(pdir):
        meta = _load_paper_strict(pdir, allow_missing=False)
        assert meta is not None
        expected_rev = meta.get("revision") if isinstance(meta.get("revision"), int) else 0
        _ensure_paper_scaffold(pdir)
        dest_pdf = pdir / "intake" / "paper.pdf"

        if pdf_path is not None:
            src = Path(pdf_path)
            if not src.is_file():
                raise WikiError(f"提供的本地 PDF 不存在: {src}")
            raw = src.read_bytes()
            if not raw.startswith(b"%PDF-"):
                raise WikiError(f"文件不是有效的 PDF（缺少 %PDF- 文件头）: {src}")
            dest_pdf.write_bytes(raw)
            meta["pdf_path"] = str(dest_pdf)
            meta["pdf_sha256"] = hashlib.sha256(raw).hexdigest()
            meta["pdf_source"] = "local_user_pdf"
            meta["status"] = "fetched"
        elif not (_resolve_main_pdf(pdir, meta).is_file()):
            import requests

            downloaded = False
            failures: list[str] = []
            for url in meta.get("oa_pdf_urls") or []:
                try:
                    resp = requests.get(url, headers={"User-Agent": "research-wiki/1.0"}, timeout=30, allow_redirects=True)
                    if resp.status_code == 200 and resp.content.startswith(b"%PDF-"):
                        dest_pdf.write_bytes(resp.content)
                        meta["pdf_path"] = str(dest_pdf)
                        meta["pdf_sha256"] = hashlib.sha256(resp.content).hexdigest()
                        meta["pdf_source"] = url
                        meta["status"] = "fetched"
                        downloaded = True
                        break
                    failures.append(f"{url} -> HTTP {resp.status_code} ({resp.headers.get('Content-Type', '')})")
                except Exception as error:
                    failures.append(f"{url} -> {error}")
            if not downloaded:
                meta["status"] = "blocked_paywall"
                meta["fetch_failures"] = failures
                _save_paper(pdir, meta, expected_revision=expected_rev)
                raise WikiError(
                    f"无法直接下载公开 OA PDF（可能存在付费墙或反爬验证，按规则不绕过）。请手动下载 PDF 后运行：\n"
                    f"rwiki paper fetch {paper_id} --pdf <本地PDF路径>"
                )

        if supp_paths:
            meta["supp_files"] = _register_supp_files(pdir, supp_paths, meta.get("supp_files") or [])
        if repo_url.strip() and repo_url.strip() not in (meta.get("repo_urls") or []):
            meta.setdefault("repo_urls", []).append(repo_url.strip())
        if clone_repo and meta.get("repo_urls"):
            cloned: list[dict] = list(meta.get("cloned_repos") or [])
            existing_urls = {c.get("url") for c in cloned}
            for rurl in meta["repo_urls"]:
                if rurl not in existing_urls and any(host in rurl.lower() for host in ("github.com", "gitlab.com", "bitbucket.org")):
                    try:
                        cloned.append(_clone_author_repo(rurl, pdir / "upstream_repo"))
                    except (WikiError, subprocess.TimeoutExpired, OSError) as error:
                        meta.setdefault("repo_errors", []).append(str(error))
            meta["cloned_repos"] = cloned

        manifest = {
            "paper_id": paper_id, "pdf_path": meta.get("pdf_path"), "pdf_sha256": meta.get("pdf_sha256"),
            "pdf_source": meta.get("pdf_source"), "supp_files": meta.get("supp_files") or [], "updated_at": _now_iso(),
        }
        (pdir / "intake" / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n"
        )
        meta["fetch_generation"] = meta.get("generation", 1)
        return _save_paper(pdir, meta, expected_revision=expected_rev)


def _term_in_text(term: str, low_text: str) -> bool:
    if re.search(r"[\u4e00-\u9fff]", term):
        return term in low_text
    return bool(re.search(r"(?<![a-z0-9])" + re.escape(term) + r"(?![a-z0-9])", low_text))


def _classify_paragraph(text: str) -> str:
    low = text.casefold()
    wet_hits = sum(1 for tok in _WET_LAB_TERMS if _term_in_text(tok, low))
    comp_hits = sum(1 for tok in _COMP_TERMS if _term_in_text(tok, low))
    if (wet_hits > 0 and comp_hits == 0) or (wet_hits >= 2 and wet_hits > comp_hits):
        return "wet_lab"
    return "computational"


def _extract_docx_text(path: Path) -> str:
    try:
        with zipfile.ZipFile(path) as zf:
            root = ET.fromstring(zf.read("word/document.xml"))
        paras = ["".join(t.text for t in p.iter() if t.tag.endswith("}t") and t.text) for p in root.iter() if p.tag.endswith("}p")]
        return "\n".join(x for x in paras if x)
    except Exception:
        return ""


def _extract_supp_file(path: Path, pages_dir: Path, *, render_pages: bool, max_render_pages: int) -> dict:
    ext = path.suffix.lower()
    stem_slug = _slugify(path.stem)
    summary = {"filename": path.name, "ext": ext, "text": "", "tables": [], "rendered_pages": []}
    if ext == ".pdf":
        import pymupdf

        doc = pymupdf.open(str(path))
        pages_txt: list[str] = []
        for idx, page in enumerate(doc, start=1):
            txt = page.get_text("text") or ""
            pages_txt.append(f"### {path.name} · Page {idx}\n\n{txt.strip()}\n")
            if render_pages and idx <= max_render_pages:
                out_img = pages_dir / f"supp_{stem_slug}_p{idx:02d}.png"
                page.get_pixmap(dpi=150).save(str(out_img))
                summary["rendered_pages"].append(str(out_img))
        doc.close()
        summary["text"] = "\n".join(pages_txt)
    elif ext == ".docx":
        summary["text"] = _extract_docx_text(path)
    elif ext in (".csv", ".tsv", ".txt", ".md"):
        summary["text"] = "\n".join(path.read_text(encoding="utf-8", errors="replace").splitlines()[:15])
        summary["tables"] = [path.name]
    elif ext in (".xlsx", ".xls"):
        try:
            with zipfile.ZipFile(path) as zf:
                if "xl/workbook.xml" in zf.namelist():
                    wb = ET.fromstring(zf.read("xl/workbook.xml"))
                    sheets = [el.attrib.get("name", "") for el in wb.iter() if el.tag.endswith("}sheet") and el.attrib.get("name")]
                    summary["tables"] = sheets
                    summary["text"] = "Sheets: " + ", ".join(sheets)
        except Exception:
            pass
    return summary


def _infer_step_hits(text: str) -> list[dict]:
    low = text.casefold()
    step_rules = (
        ("quality-control-preprocessing", "质控与标准化预处理", ("seurat", "qc", "quality control", "mitochondri", "normalize", "preprocessing")),
        ("batch-integration", "多样本整合与批次校正", ("harmony", "integrate", "batch", "mnn")),
        ("dimensionality-reduction-clustering", "降维（PCA/UMAP）与细胞聚类", ("pca", "umap", "tsne", "findclusters", "clustering", "leiden")),
        ("differential-expression", "差异表达分析", ("differential", "deg", "findallmarkers", "deseq2", "limma", "edger", "volcano")),
        ("gene-set-enrichment", "功能通路富集与活性评分（GO/KEGG/GSEA/PROGENy/scMetabolism）", ("enrichment", "enrichr", "gsea", "gsva", "progeny", "scmetabolism", "pathway", "kegg", "go ")),
        ("coexpression-ppi-network", "共表达网络（WGCNA/hdWGCNA）与互作分析", ("hdwgcna", "wgcna", "co-expression", "coexpression", "ppi", "string")),
        ("spatial-deconvolution", "空间转录组反卷积与邻域定位", ("rctd", "cell2location", "spotlight", "visium", "deconvolution", "spatial")),
        ("cell-cell-communication", "细胞通讯分析", ("cellchat", "cellphonedb", "nichenet", "cell-cell communication", "ligand-receptor")),
        ("trajectory-inference", "拟时序/细胞轨迹分析（Monocle2/3/DiffusionMap）", ("monocle", "monocle2", "monocle3", "slingshot", "diffusion map", "trajectory", "pseudotime", "rna velocity", "scvelo")),
        ("cell-proportion-composition", "细胞比例与组织偏好分析（Ro/e）", ("ro/e", "roe", "proportion", "composition", "chi-square", "odds ratio")),
        ("survival-prognosis-analysis", "生存分析与预后建模（KM/Cox/Nomogram）", ("kaplan-meier", "cox", "survival", "hazard ratio", "nomogram", "prognos")),
        ("ml-feature-selection-eval", "机器学习特征筛选与模型评价", ("lasso", "random forest", "xgboost", "svm", "roc", "auc", "shap")),
    )
    steps: list[dict] = []
    for slug, title, kws in step_rules:
        matched = [kw.strip() for kw in kws if _term_in_text(kw.strip(), low)]
        if matched:
            steps.append({"step_id": slug, "title": title, "matched_terms": matched, "role": "analysis-subagent"})
    return steps


def _extract_captions(lines: list[str], *, source_kind: str, source_file: str, source_sha256: str = "") -> list[dict]:
    captions: list[dict] = []
    seen_figs: set[str] = set()
    for line in lines:
        if not line or line.startswith("## Page ") or line.startswith("### "):
            continue
        cmatch = _CAPTION_RE.match(line)
        if cmatch:
            fig_label = re.sub(r"\s+", " ", cmatch.group(1).strip())
            key = f"{source_kind}:{source_file}:{fig_label.lower()}"
            if key in seen_figs:
                continue
            seen_figs.add(key)
            is_supp = source_kind == "supplementary" or any(
                tok in fig_label.lower() for tok in ("supp", "extended", "s1", "s2", "s3", "s4", "s5", "s6", "s7", "s8", "s9")
            ) or bool(re.search(r"\bS\d+\b", fig_label))
            captions.append({
                "figure": fig_label,
                "kind": "supplementary" if is_supp else "main",
                "source_file": source_file,
                "source_sha256": source_sha256,
                "text": cmatch.group(0).strip(),
            })
    return captions


def parse_paper_pdf(
    config: Config,
    paper_id: str,
    *,
    render_pages: bool = True,
    max_render_pages: int = 80,
) -> dict:
    """Extract main PDF + supplementary materials under full workspace lock."""
    import pymupdf
    from .paper_workflow import compute_intake_digest, compute_parse_digest, sha256_bytes_strict

    pdir = _paper_dir(config, paper_id)
    with _paper_lock(pdir):
        meta = _load_paper_strict(pdir, allow_missing=False)
        assert meta is not None
        expected_rev = meta.get("revision") if isinstance(meta.get("revision"), int) else 0
        _ensure_paper_scaffold(pdir)
        pdf_path = _resolve_main_pdf(pdir, meta)
        if not pdf_path.is_file():
            raise WikiError(f"文献尚未下载或提供本地 PDF: {paper_id}")
        intake_digest_before = compute_intake_digest(pdir, meta) or ""
        main_pdf_sha256 = sha256_bytes_strict(pdf_path)

        ext_dir = pdir / "extracted"
        pages_dir = ext_dir / "pages"
        ext_dir.mkdir(parents=True, exist_ok=True)
        if render_pages:
            pages_dir.mkdir(parents=True, exist_ok=True)

        doc = pymupdf.open(str(pdf_path))
        full_pages: list[str] = []
        rendered_pages: list[str] = []
        for idx, page in enumerate(doc, start=1):
            txt = page.get_text("text") or ""
            full_pages.append(f"## Page {idx}\n\n{txt.strip()}\n")
            if render_pages and idx <= max_render_pages:
                out_img = pages_dir / f"main_p{idx:02d}.png"
                page.get_pixmap(dpi=150).save(str(out_img))
                rendered_pages.append(str(out_img))
        page_count = len(doc)
        doc.close()

        full_text = "\n".join(full_pages)
        (ext_dir / "full_text.md").write_text(full_text, encoding="utf-8", newline="\n")

        supp_dir = pdir / "intake" / "supp"
        supp_summaries: list[dict] = []
        supp_text_blocks: list[str] = []
        supp_captions: list[dict] = []
        if supp_dir.is_dir():
            for sp in sorted(p for p in supp_dir.iterdir() if p.is_file()):
                parsed_supp = _extract_supp_file(sp, pages_dir, render_pages=render_pages, max_render_pages=max_render_pages)
                supp_summaries.append(parsed_supp)
                rendered_pages.extend(parsed_supp["rendered_pages"])
                if parsed_supp["text"]:
                    supp_text_blocks.append(f"## {sp.name}\n\n{parsed_supp['text']}\n")
                    sp_lines = [ln.strip() for ln in parsed_supp["text"].splitlines()]
                    sp_sha = sha256_bytes_strict(sp)
                    supp_captions.extend(_extract_captions(sp_lines, source_kind="supplementary", source_file=sp.name, source_sha256=sp_sha))

        supp_full_text = "\n".join(supp_text_blocks)
        (ext_dir / "supp_full_text.md").write_text(
            supp_full_text or "# 无本地附加材料文本（请通过 `rwiki paper fetch <id> --supp <路径>` 补充）\n",
            encoding="utf-8", newline="\n",
        )
        supp_index_lines = ["# 附加材料解析索引（Supplementary Materials Index）\n"]
        if supp_summaries:
            for item in supp_summaries:
                tbls = f" | Sheets/Tables: {', '.join(item['tables'])}" if item["tables"] else ""
                supp_index_lines.append(f"- **{item['filename']}** (`{item['ext']}`{tbls})")
        else:
            supp_index_lines.append("- 暂未挂载本地附加材料文件。")
        (ext_dir / "supp_index.md").write_text("\n".join(supp_index_lines) + "\n", encoding="utf-8", newline="\n")

        found_ids = extract_identifiers(full_text + "\n" + supp_full_text)
        meta["repo_urls"] = list(dict.fromkeys([*(meta.get("repo_urls") or []), *found_ids["repo_urls"]]))
        meta["data_accessions"] = list(dict.fromkeys([*(meta.get("data_accessions") or []), *found_ids["data_accessions"]]))

        lines = [line.strip() for line in full_text.splitlines()]
        in_methods = False
        methods_buf: list[str] = []
        for line in lines:
            if not line or line.startswith("## Page "):
                continue
            if _SECTION_HEADING_RE.match(line) and len(line) < 90:
                in_methods = True
                methods_buf.append(f"### {line}")
                continue
            if in_methods and re.match(r"^(?:References|Acknowledgements|Author\s+Contributions|Funding)\b", line, re.I) and len(line) < 60:
                in_methods = False
            if in_methods:
                methods_buf.append(line)

        raw_methods = "\n".join(methods_buf) if methods_buf else full_text
        chunks = [c.strip() for c in re.split(r"(?:\n\s*\n|(?<=[.。])\s+(?=[A-Z\u4e00-\u9fff]))", raw_methods) if c.strip()]
        comp_chunks = [c for c in chunks if _classify_paragraph(c) != "wet_lab"]
        wet_chunks = [c for c in chunks if _classify_paragraph(c) == "wet_lab"]

        (ext_dir / "methods_computational.md").write_text(
            "# Computational & Bioinformatics Methods\n\n" + "\n\n".join(f"- {c}" for c in comp_chunks) + "\n",
            encoding="utf-8", newline="\n",
        )
        (ext_dir / "excluded_wet_lab.md").write_text(
            "# Excluded Wet-Lab / Animal / Cell Experiments\n\n" + ("\n\n".join(f"- {c}" for c in wet_chunks) or "- 无显式湿实验段落。") + "\n",
            encoding="utf-8", newline="\n",
        )

        main_captions = _extract_captions(lines, source_kind="main", source_file=pdf_path.name, source_sha256=main_pdf_sha256)
        captions = main_captions + supp_captions
        (ext_dir / "captions.json").write_text(json.dumps(captions, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        repo_scripts = [s for repo in (meta.get("cloned_repos") or []) for s in (repo.get("scripts") or [])]
        detected_steps = _infer_step_hits("\n".join(comp_chunks) + "\n" + supp_full_text + "\n" + meta.get("abstract", ""))
        supp_paras = [p.strip() for p in re.split(r"\n\s*\n", supp_full_text) if p.strip()]
        step_supp_map = [
            {
                "step_id": st["step_id"],
                "title": st["title"],
                "matched_terms": st["matched_terms"],
                "main_methods_excerpts": [c[:200] for c in comp_chunks if any(_term_in_text(t, c.casefold()) for t in st["matched_terms"])][:3],
                "supp_excerpts": [p[:200] for p in supp_paras if any(_term_in_text(t, p.casefold()) for t in st["matched_terms"])][:3],
                "repo_scripts": [s for s in repo_scripts if any(t.replace(" ", "") in s.casefold() for t in st["matched_terms"])][:6],
                "related_figures": [c["figure"] for c in captions if any(_term_in_text(t, c["text"].casefold()) for t in st["matched_terms"])],
            }
            for st in detected_steps
        ]
        (ext_dir / "step_supp_map.json").write_text(
            json.dumps(step_supp_map, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n"
        )

        meta["page_count"] = page_count
        meta["parsed_summary"] = {
            "computational_chunks": len(comp_chunks), "excluded_wet_lab_chunks": len(wet_chunks),
            "captions_found": len(captions), "main_captions_found": len(main_captions),
            "supp_captions_found": len(supp_captions), "supp_files_parsed": len(supp_summaries),
            "rendered_pages": len(rendered_pages),
        }
        meta["parse_generation"] = meta.get("generation", 1)
        meta["parse_intake_digest"] = intake_digest_before
        meta["parse_digest"] = compute_parse_digest(pdir) or ""
        meta["status"] = "parsed"
        return _save_paper(pdir, meta, expected_revision=expected_rev)


def build_plan(
    config: Config,
    paper_id: str,
    *,
    max_cells: int = 2500,
    max_samples: int = 120,
    include_supp: bool = True,
) -> dict:
    """Generate structured replication plan covering step-supp alignment, dedup hits, and full figure targets."""
    from .paper_workflow import (
        build_plan_projection, compute_figure_identity_digest, compute_intake_digest,
        compute_parse_digest, extract_plan_decision_sha256, make_paper_fig_id, sha256_bytes_strict,
    )

    pdir = _paper_dir(config, paper_id)
    with _paper_lock(pdir):
        meta = _load_paper_strict(pdir, allow_missing=False)
        assert meta is not None
        expected_rev = meta.get("revision") if isinstance(meta.get("revision"), int) else 0
        _ensure_paper_scaffold(pdir)
        cur_gen = meta.get("generation", 1)
        if cur_gen > 1 and meta.get("fetch_generation") != cur_gen:
            raise WikiError(f"工作区已重置，请先针对当前代重新执行 `rwiki paper fetch {paper_id}`")
        if cur_gen > 1 and meta.get("parse_generation") != cur_gen:
            raise WikiError(f"工作区已重置，请先针对当前代重新执行 `rwiki paper parse {paper_id}`")

        comp_path = pdir / "extracted" / "methods_computational.md"
        cap_path = pdir / "extracted" / "captions.json"
        map_path = pdir / "extracted" / "step_supp_map.json"
        if not comp_path.is_file():
            raise WikiError(f"请先运行 `rwiki paper parse {paper_id}` 解析 PDF")

        live_intake = compute_intake_digest(pdir, meta) or ""
        recorded_parse_intake = str(meta.get("parse_intake_digest") or "")
        if recorded_parse_intake and live_intake and recorded_parse_intake != live_intake:
            raise WikiError(f"原文 PDF 或附加材料已在 parse 后变更，请先重跑 `rwiki paper parse {paper_id}` 再生成计划")

        live_parse = compute_parse_digest(pdir)
        if not live_parse:
            raise WikiError(
                f"解析产物不完整（缺少 extracted/methods_computational.md、captions.json、step_supp_map.json 或 excluded_wet_lab.md），"
                f"请重跑 `rwiki paper parse {paper_id}`"
            )
        recorded_parse = str(meta.get("parse_digest") or "")
        if recorded_parse and live_parse != recorded_parse:
            raise WikiError(f"解析产物与 parse 记录的字节摘要不一致（疑似文件缺失或被修改），请重跑 `rwiki paper parse {paper_id}`")

        comp_text = comp_path.read_text(encoding="utf-8")
        try:
            captions = json.loads(cap_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            raise WikiError(f"extracted/captions.json 解析失败，请重跑 `rwiki paper parse {paper_id}`: {type(exc).__name__}") from exc
        if not isinstance(captions, list):
            raise WikiError(f"extracted/captions.json 必须为列表，请重跑 `rwiki paper parse {paper_id}`")
        try:
            supp_map = json.loads(map_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            raise WikiError(f"extracted/step_supp_map.json 解析失败，请重跑 `rwiki paper parse {paper_id}`: {type(exc).__name__}") from exc
        if not isinstance(supp_map, list):
            raise WikiError(f"extracted/step_supp_map.json 必须为列表，请重跑 `rwiki paper parse {paper_id}`")
        supp_by_step = {item["step_id"]: item for item in supp_map if isinstance(item, dict) and item.get("step_id")}

        detected_steps = _infer_step_hits(comp_text + "\n" + meta.get("abstract", ""))
        enriched_steps: list[dict] = []
        for idx, step in enumerate(detected_steps, start=1):
            dup = check_duplicates(config, kind="method", entry_id=step["step_id"], title=step["title"], keywords=step["matched_terms"], limit=3)
            mapped = supp_by_step.get(step["step_id"], {})
            enriched_steps.append({
                "order": idx, **step,
                "supp_excerpts": mapped.get("supp_excerpts") or [],
                "repo_scripts": mapped.get("repo_scripts") or [],
                "related_figures": mapped.get("related_figures") or [],
                "existing_methods": [{"id": c["id"], "title": c["title"], "score": c["score"], "severity": c["severity"]} for c in dup.get("candidates", [])],
            })

        main_pdf = _resolve_main_pdf(pdir, meta)
        main_pdf_name = main_pdf.name
        main_pdf_sha = sha256_bytes_strict(main_pdf) if main_pdf.is_file() else ""
        target_figures: list[dict] = []
        used_fig_ids: dict[str, int] = {}
        for cap in captions:
            fig_name = cap["figure"]
            is_supp = cap.get("kind") == "supplementary" or "supp" in fig_name.lower()
            if (not include_supp and is_supp) or _classify_paragraph(cap["text"]) == "wet_lab":
                continue
            kind = "supplementary" if is_supp else "main"
            src_file = str(cap.get("source_file") or "")
            src_sha = str(cap.get("source_sha256") or "")
            if not src_sha:
                supp_cand = pdir / "intake" / "supp" / src_file
                src_sha = sha256_bytes_strict(supp_cand) if (src_file and src_file != main_pdf_name and supp_cand.is_file()) else main_pdf_sha
            base_fid = make_paper_fig_id(fig_name, kind, source_file=src_file, main_pdf_name=main_pdf_name)
            count = used_fig_ids.get(base_fid, 0) + 1
            used_fig_ids[base_fid] = count
            fg_entry = {
                "fig_id": base_fid if count == 1 else f"{base_fid}-{count}",
                "figure": fig_name, "kind": kind, "source_file": src_file, "source_sha256": src_sha,
                "legend_excerpt": cap["text"][:260], "role": "figure-subagent",
                "strategy": "拆解全量可复刻面板入库短 slug 原生模板，并生成 patchwork/matplotlib 整图拼图脚本",
            }
            fg_entry["identity_digest"] = compute_figure_identity_digest(fg_entry)
            target_figures.append(fg_entry)

        scale_strategy = {
            "max_cells": max_cells, "max_samples": max_samples, "include_supp_figures": include_supp,
            "priority": [
                "1. 优先从原文公开 GEO/Zenodo/作者仓库抽样小规模真实子集（按分组分层抽样 <= max_cells 或单癌种队列）",
                "2. 若无公开原始数据或受限，停止并由作者决定使用公开同类小样本还是合成视觉近似数据",
            ],
            "seed": 42,
        }

        lines = [
            f"# 文献复刻计划：{meta['title']} (`{paper_id}`)", "",
            "## 1. 文献溯源、附加材料与开源代码资产",
            f"- **DOI**：{meta.get('doi') or '待核'} | **PMID**：{meta.get('pmid') or '无'} | **PMCID**：{meta.get('pmcid') or '无'}",
            f"- **期刊 / 年份**：{meta.get('journal') or '未知'} ({meta.get('year') or '未知'})",
            f"- **数据编号**：{', '.join(meta.get('data_accessions') or []) or '未自动检出'}",
            f"- **作者开源仓库**：{', '.join(meta.get('repo_urls') or []) or '未检测到（将严格按 Methods 重建）'}",
            f"- **附加材料文件**：{', '.join(f['filename'] for f in (meta.get('supp_files') or [])) or '未挂载（可用 --supp 补充）'}", "",
            "## 2. 本机源码目录与边界声明",
            f"- **本地复刻源码固定位置**：`<sources_root>/papers/{paper_id}/src/`（`00_sample_data.*`, `01_<step>.*`, `src/figures/*`），严禁散落临时脚本。",
            "- **明确剔除**：动物造模、细胞培养/转染、WB/IHC/CCK-8/免疫荧光/流式等湿实验部分不复刻（见 `extracted/excluded_wet_lab.md`）。",
            f"- **算力降维**：单细胞抽样上限 `{max_cells}` cells、队列抽样上限 `{max_samples}` samples，固定随机种子 `{scale_strategy['seed']}`；所有复刻方法页与模板须诚实标注抽样/缩放边界。", "",
            "## 3. 正文步骤 ↔ 附加材料 ↔ 脚本 ↔ 图表关系映射（Analysis Subagents）",
        ]
        if enriched_steps:
            for st in enriched_steps:
                reuse = ", ".join(f"{m['id']}(score={m['score']})" for m in st["existing_methods"]) or "无高相似已有方法（评估新建或归并分支）"
                figs = ", ".join(st["related_figures"]) or "待按图注细分"
                scripts = ", ".join(st["repo_scripts"]) or "按 Methods 重建"
                supp_note = f"命中 {len(st['supp_excerpts'])} 段附加说明" if st["supp_excerpts"] else "正文主导"
                lines.append(
                    f"{st['order']}. **{st['title']}** (`{st['step_id']}`) — 关键词: `{', '.join(st['matched_terms'])}` | "
                    f"附加材料: {supp_note} | 参考脚本: `{scripts}` | 关联图: `{figs}` | 查重: {reuse}"
                )
        else:
            lines.append("- 未自动匹配到预设生信关键词，请结合 `extracted/methods_computational.md` 与 `extracted/supp_index.md` 手动拆分计算步骤。")

        lines.extend(["", f"## 4. 全量目标数据图清单（含 {'Main + Supplementary' if include_supp else '仅 Main'} 生信图，分发 Figure Subagents）"])
        if target_figures:
            for fg in target_figures:
                tag = "附图" if fg["kind"] == "supplementary" else "主图"
                lines.append(f"- **[{tag}] {fg['figure']} (`{fg['fig_id']}`)**：{fg['legend_excerpt']}")
        else:
            lines.append("- 未从文本自动识别出生物信息图注，请结合 `extracted/pages/` 图像人工列出全部 Figure 1–N & Supp Fig S1–Sn。")

        lines.extend([
            "", "## 5. 主协调者自审验收清单（Coordinator Review Gate）",
            "- [ ] 确认本地 `src/` 与 `upstream_repo/` 已按规范分目录整理，无散落临时测试文件",
            "- [ ] 确认每个计算步骤与附加材料对照一致，严格忠于原文 Methods 或作者开源代码",
            "- [ ] 运行 `rwiki check-dup` 确保不产生重复方法家族或冗余同型模板",
            "- [ ] 每张复刻图经过 `sci-figure-replica` 并排视觉对比（`side_by_side.png` + `qa_report.md`）及各单 panel 原生模板 `verify-template`",
            "- [ ] 发布时已将作者源码与分步复刻代码分别固化至 `wiki/methods/<workflow-id>/{source,code,verification}/` 并通过 `rwiki check-entry` 与 `rwiki lint`（0 ERROR）", "",
        ])

        plan_text = "\n".join(lines)
        plan_path = pdir / "plan.md"
        plan_path.write_text(plan_text, encoding="utf-8", newline="\n")

        meta["steps"] = enriched_steps
        meta["figures"] = target_figures
        meta["scale_down_strategy"] = scale_strategy
        meta["plan_path"] = str(plan_path)
        meta["plan_generation"] = meta.get("generation", 1)
        meta["plan_intake_digest"] = live_intake
        meta["plan_parse_digest"] = live_parse
        meta["plan_decision_block_sha256"] = extract_plan_decision_sha256(plan_text)
        meta["plan_projection"] = build_plan_projection(pdir, meta)
        meta["status"] = "planned"
        return _save_paper(pdir, meta, expected_revision=expected_rev)


_SCALE_ANCHOR_RES = {
    # prefer backticked value (may contain `old -> new`), fall back to a bare token
    "max_cells": re.compile(r"单细胞抽样上限\s*(?:`([^`]*)`|([^\s`，、；（）()]+))"),
    "max_samples": re.compile(r"队列抽样上限\s*(?:`([^`]*)`|([^\s`，、；（）()]+))"),
    "seed": re.compile(r"固定随机种子\s*(?:`([^`]*)`|([^\s`，、；（）()]+))"),
}
_SCALE_KEY_RES = {
    "max_cells": re.compile(r"(?im)^\s*[-*]?\s*`?max_cells`?\s*[:=：]\s*([^`，、；\n]+)"),
    "max_samples": re.compile(r"(?im)^\s*[-*]?\s*`?max_samples`?\s*[:=：]\s*([^`，、；\n]+)"),
    "seed": re.compile(r"(?im)^\s*[-*]?\s*`?seed`?\s*[:=：]\s*([^`，、；\n]+)"),
    "include_supp_figures": re.compile(r"(?im)^\s*[-*]?\s*`?include_supp(?:_figures)?`?\s*[:=：]\s*([^\s`，、；]+)"),
}
_SCALE_BOOL_TRUE = {"true", "yes", "1", "y", "on", "是", "含", "include", "included"}
_SCALE_BOOL_FALSE = {"false", "no", "0", "n", "off", "否", "不含", "exclude", "excluded"}


def _scale_int_value(key: str, raw: str) -> int:
    """Parse an int scale value, honoring manual `old -> new` arrow edits; invalid values raise."""
    tail = raw.split("->")[-1] if "->" in raw else raw
    tail = tail.strip().strip("`").strip()
    if not re.fullmatch(r"-?\d+", tail):
        raise WikiError(
            f"plan.md 中 {key} 的值非法: {raw.strip()!r}（请就地修正为整数，例如 `{key}: 1500`）"
        )
    val = int(tail)
    if val < (0 if key == "seed" else 1):
        bound = "非负整数" if key == "seed" else "正整数"
        raise WikiError(f"plan.md 中 {key} 必须为{bound}: {val}（请就地修正，例如 `{key}: 1500`）")
    return val


def _scale_bool_value(key: str, raw: str) -> bool:
    tail = raw.split("->")[-1] if "->" in raw else raw
    t = tail.strip().strip("`").strip().lower()
    if t in _SCALE_BOOL_TRUE:
        return True
    if t in _SCALE_BOOL_FALSE:
        return False
    raise WikiError(
        f"plan.md 中 {key} 的值非法: {raw.strip()!r}（请就地修正为 true/false）"
    )


def parse_plan_scale_strategy(plan_text: str) -> dict:
    """Extract structured scale_down_strategy fields manually edited into plan.md Sections 1-4.

    Supports the rendered `单细胞抽样上限 `N` cells` anchors, Section-4 `仅 Main`/`Supplementary`
    header wording, and explicit line-level `key: value` / `key = value` / `old -> new` forms.
    Declared-but-invalid values (e.g. `max_cells: abc`, `0`) raise WikiError.
    """
    marker = "\n## 5."
    idx = plan_text.find(marker)
    decision_part = plan_text[:idx] if idx != -1 else plan_text
    parsed: dict = {}
    for key in ("max_cells", "max_samples", "seed"):
        m = _SCALE_KEY_RES[key].search(decision_part)
        if m is not None:
            parsed[key] = _scale_int_value(key, m.group(1))
        else:
            m = _SCALE_ANCHOR_RES[key].search(decision_part)
            if m is not None:
                parsed[key] = _scale_int_value(key, m.group(1) or m.group(2) or "")
    km = _SCALE_KEY_RES["include_supp_figures"].search(decision_part)
    if km is not None:
        parsed["include_supp_figures"] = _scale_bool_value("include_supp_figures", km.group(1))
    else:
        hm = re.search(r"(?m)^##\s*4\.[^\n]*", decision_part)
        if hm is not None:
            hline = hm.group(0)
            if "supplementary" in hline.lower():
                parsed["include_supp_figures"] = True
            elif "仅" in hline and "main" in hline.lower():
                parsed["include_supp_figures"] = False
    return parsed


_FIG_SLUG_REF_RE = re.compile(r"(?:^|[^a-z0-9])(s?fig\d+|supp-[a-z0-9-]+)")
_SHARED_HELPER_STEM_TOKENS = (
    "theme", "util", "utils", "helper", "common", "palette", "style", "shared",
    "base", "lib", "setup", "config", "constants", "defaults", "colors", "colours",
    "fonts", "aesthetic", "aes",
)
_FIG_SCRIPT_EXTS = frozenset({".r", ".rmd", ".qmd", ".py", ".ipynb", ".sh", ".m", ".pl"})


def _stem_has_fig_token(stem: str, token: str) -> bool:
    return bool(token and re.search(rf"(?:^|[^a-z0-9]){re.escape(token)}(?:$|[^a-z0-9])", stem))

def _short_fig_prefix(fig_slug: str, target_entries: list | None) -> tuple[str | None, list[str]]:
    slug = fig_slug.lower()
    base = next((str(e.get("base_slug") or "").lower() for e in (target_entries or []) if str(e.get("fig_id") or "").lower() == slug), "")
    base = base or (m.group(1) if (m := re.match(r"^(s?fig\d+)-", slug)) else "")
    if not base or base == slug:
        return None, []
    conflicts = [str(e.get("fig_id") or "") for e in (target_entries or []) if (fid := str(e.get("fig_id") or "").lower()) != slug and (fid == base or str(e.get("base_slug") or "").lower() == base or fid.startswith(base + "-"))]
    return base, conflicts

def _figure_script_matcher(fig_slug: str, target_entries: list | None, all_entries: list | None = None):
    slug = fig_slug.lower()
    known = all_entries if all_entries is not None else (target_entries or [])
    other_ids = sorted({fid for e in known if (fid := str(e.get("fig_id") or "").lower()) and fid != slug})
    short_prefix, conflicts = _short_fig_prefix(slug, target_entries)
    allowed_short = short_prefix if (short_prefix and not conflicts) else None
    def _matches(s: str) -> bool:
        if _stem_has_fig_token(s, slug) and not any(len(o) > len(slug) and _stem_has_fig_token(s, o) for o in other_ids):
            return True
        return bool(allowed_short) and _stem_has_fig_token(s, allowed_short) and not any(_stem_has_fig_token(s, o) for o in other_ids)
    return _matches, other_ids, short_prefix, conflicts

def figure_script_binding_error(pdir: Path, fig_slug: str, script_rels: list, *, target_entries: list | None = None, all_entries: list | None = None) -> str | None:
    """Verify bound --scripts include a real plotting entrypoint for the target figure."""
    slug = fig_slug.lower()
    stems = [PurePosixPath(rel).stem.lower() for rel in script_rels]
    matches, other_ids, short_prefix, conflicts = _figure_script_matcher(slug, target_entries, all_entries)
    if any(matches(s) for s in stems):
        return None
    other_hits = sorted({o for s in stems for o in other_ids if _stem_has_fig_token(s, o) and (len(o) > len(slug) or not _stem_has_fig_token(s, slug))})
    if other_hits:
        return f"--scripts 绑定的脚本指向其他目标图（{', '.join(other_hits)}），缺少图 {fig_slug} 的实际绘图入口脚本"
    if short_prefix and conflicts and any(_stem_has_fig_token(s, short_prefix) for s in stems):
        peers = ", ".join(sorted([fig_slug, *conflicts]))
        return f"--scripts 绑定的通用短前缀脚本（{short_prefix}）在多张同前缀目标图间存在歧义（{peers}），请为图 {fig_slug} 使用显式消歧命名脚本"
    other_refs = sorted({m.group(1).lower() for s in stems for m in _FIG_SLUG_REF_RE.finditer(s)} - {slug})
    if other_refs:
        return f"--scripts 绑定的脚本指向其他目标图（{', '.join(other_refs)}），缺少图 {fig_slug} 的实际绘图入口脚本"
    fig_dir = pdir / "src" / "figures"
    dedicated = [fp.relative_to(pdir).as_posix() for fp in (sorted(fig_dir.iterdir()) if fig_dir.is_dir() else ()) if fp.is_file() and confined(fp, fig_dir, pdir) and fp.suffix.lower() in _FIG_SCRIPT_EXTS and matches(fp.stem.lower())]
    if dedicated:
        return f"检测到目标图专属绘图脚本 {dedicated[0]}，--scripts 必须绑定匹配 {fig_slug} 的绘图入口脚本（不能只绑定共享主题/辅助脚本或其他脚本）"
    if all(any(tok in stem for tok in _SHARED_HELPER_STEM_TOKENS) for stem in stems):
        return f"--scripts 仅绑定共享主题/辅助工具脚本（{', '.join(script_rels)}），缺少图 {fig_slug} 的实际绘图入口脚本"
    return None


def _collect_archival_plan(pdir: Path, meta: dict, *, max_file_mb: float = 4.5) -> dict:
    """Validate and snapshot all upstream_repo/ and src/ files under strict path & reparse confinement."""
    limit_bytes = int(max_file_mb * 1024 * 1024)
    upstream_root = pdir / "upstream_repo"
    upstream_items: list[dict] = []
    skipped_upstream: list[dict] = []

    for repo in meta.get("cloned_repos") or []:
        raw_dir = str(repo.get("local_dir") or "").strip()
        if not raw_dir:
            raise WikiError("cloned_repos 包含空的 local_dir，拒绝归档")
        rdir = Path(raw_dir)
        if not confined(rdir, upstream_root, upstream_root):
            raise WikiError(f"cloned_repos.local_dir 越出 upstream_repo 目录: {repo.get('repo_name') or 'repo'}")
        _assert_no_reparse_in_chain(rdir, pdir, f"upstream_repo/{rdir.name}")
        if not rdir.is_dir():
            continue
        rname = _slugify(rdir.name)
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", rname):
            raise WikiError(f"upstream_repo 目录名非法: {rdir.name}")
        for f in sorted(rdir.rglob("*")):
            if ".git" in f.parts:
                continue
            if os.path.lexists(f) and (os.path.islink(f) or (hasattr(os.path, "isjunction") and os.path.isjunction(f))):
                raise WikiError(f"upstream_repo 内禁止符号链接或目录联接: {rname}/{f.name}")
            if not f.is_file():
                continue
            _assert_no_reparse_in_chain(f, pdir, f"upstream_repo/{rname}/{f.name}")
            if not confined(f, rdir, pdir):
                raise WikiError(f"upstream_repo 文件越界: {rname}/{f.name}")
            rel = f.relative_to(rdir)
            if any(part in ("", ".", "..") or ":" in part or "\\" in part for part in rel.parts):
                raise WikiError(f"upstream_repo 相对路径包含非法分段: {rel.as_posix()}")
            if f.suffix.lower() not in _CODE_EXTS and not f.name.upper().startswith(("README", "LICENSE", "DESCRIPTION", "NAMESPACE")):
                continue
            size = f.stat().st_size
            if size > limit_bytes:
                skipped_upstream.append({"repo": repo.get("url"), "file": rel.as_posix(), "bytes": size, "reason": "exceeds_size_limit"})
                continue
            data = f.read_bytes()
            upstream_items.append({
                "repo": repo.get("url"), "commit": repo.get("commit"), "dest_rel": f"{rname}/{rel.as_posix()}",
                "bytes": size, "sha256": hashlib.sha256(data).hexdigest(), "data": data,
            })

    local_src = pdir / "src"
    code_items: list[dict] = []
    if os.path.lexists(local_src):
        _assert_no_reparse_in_chain(local_src, pdir, "src")
    if local_src.is_dir():
        for f in sorted(local_src.rglob("*")):
            if os.path.lexists(f) and (os.path.islink(f) or (hasattr(os.path, "isjunction") and os.path.isjunction(f))):
                raise WikiError(f"src/ 内禁止符号链接或目录联接: {f.relative_to(local_src).as_posix()}")
            if not f.is_file():
                continue
            _assert_no_reparse_in_chain(f, pdir, f"src/{f.relative_to(local_src).as_posix()}")
            if not confined(f, local_src, pdir):
                raise WikiError(f"src/ 文件越界: {f.name}")
            if f.suffix.lower() not in _CODE_EXTS and f.name not in ("README.md", "runtime.json"):
                continue
            if f.stat().st_size > limit_bytes:
                continue
            data = f.read_bytes()
            code_items.append({
                "dest_rel": f.relative_to(local_src).as_posix(), "bytes": len(data),
                "sha256": hashlib.sha256(data).hexdigest(), "data": data,
            })

    return {
        "upstream_items": upstream_items,
        "skipped_upstream": skipped_upstream,
        "code_items": code_items,
        "archival_digest": hashlib.sha256(
            json.dumps(
                {"upstream": [(x["dest_rel"], x["sha256"]) for x in upstream_items], "code": [(x["dest_rel"], x["sha256"]) for x in code_items]},
                ensure_ascii=False, sort_keys=True,
            ).encode("utf-8")
        ).hexdigest(),
    }


def _assert_safe_target_tree(wiki_root: Path, method_asset_dir: Path) -> None:
    """Reject symlinks/junctions anywhere in target methods/<workflow_id>/{source,code,verification}."""
    methods_root = wiki_root / "methods"
    if not confined(method_asset_dir, methods_root, wiki_root):
        raise WikiError(f"目标资产目录越界: {method_asset_dir.name}")
    _assert_no_reparse_in_chain(method_asset_dir, methods_root, f"methods/{method_asset_dir.name}")
    if method_asset_dir.is_dir():
        for sub_name in ("source", "code", "verification"):
            sub = method_asset_dir / sub_name
            if os.path.lexists(sub):
                _assert_no_reparse_in_chain(sub, methods_root, f"methods/{method_asset_dir.name}/{sub_name}")
                if not confined(sub, method_asset_dir, wiki_root):
                    raise WikiError(f"目标子目录越界: methods/{method_asset_dir.name}/{sub_name}")
                if sub.is_dir():
                    for item in sub.rglob("*"):
                        if os.path.islink(item) or (hasattr(os.path, "isjunction") and os.path.isjunction(item)):
                            raise WikiError(f"目标目录内禁止符号链接或目录联接: {item.name}")


def _git_cat_file_batch(repo_cwd: str | Path, specs: list[str]) -> dict[str, bytes]:
    """Read Git blobs in a single `git cat-file --batch` subprocess."""
    if not specs:
        return {}
    proc = subprocess.run(
        ["git", "--no-optional-locks", "-C", str(repo_cwd), "-c", "core.quotePath=false", "cat-file", "--batch"],
        input=("\n".join(specs) + "\n").encode("utf-8"),
        capture_output=True,
        timeout=60,
    )
    if proc.returncode != 0:
        return {}
    buf, out, pos, total = proc.stdout, {}, 0, len(proc.stdout)
    for spec in specs:
        nl = buf.find(b"\n", pos)
        if nl == -1:
            break
        parts = buf[pos:nl].decode("utf-8", errors="replace").split(" ")
        pos = nl + 1
        if len(parts) >= 3 and parts[1] == "blob":
            size = int(parts[2])
            if pos + size > total:
                break
            out[spec] = buf[pos : pos + size]
            pos += size + (1 if pos + size < total and buf[pos + size : pos + size + 1] == b"\n" else 0)
    return out


def _expected_file_evidence(raw_by_rel: dict[str, bytes]) -> tuple[dict[str, str], dict[str, list[str]]]:
    """Compute raw SHA-256 and LF/CRLF-normalized SHA-256 allowances for recovery verification."""
    raw_shas: dict[str, str] = {}
    allowed_shas: dict[str, list[str]] = {}
    for rel, data in sorted(raw_by_rel.items()):
        r_sha = hashlib.sha256(data).hexdigest()
        lf = data.replace(b"\r\n", b"\n")
        lf_sha = hashlib.sha256(lf).hexdigest()
        crlf_sha = hashlib.sha256(lf.replace(b"\n", b"\r\n")).hexdigest()
        raw_shas[rel] = r_sha
        allowed_shas[rel] = list(dict.fromkeys([r_sha, lf_sha, crlf_sha]))
    return raw_shas, allowed_shas


def _sync_code_assets_to_wiki(
    pdir: Path,
    meta: dict,
    method_asset_dir: Path,
    *,
    wiki_root: Path | None = None,
    plan: dict | None = None,
    max_file_mb: float = 4.5,
    tx_root: Path | None = None,
    tx_state: dict | None = None,
) -> dict:
    """Persist validated archival plan into source/ and code/ using out-of-Wiki staging & backup."""
    from .paper_workflow import _target_figure_slugs

    if wiki_root is not None:
        _assert_safe_target_tree(wiki_root, method_asset_dir)
    archival = plan if plan is not None else _collect_archival_plan(pdir, meta, max_file_mb=max_file_mb)

    method_asset_dir.mkdir(parents=True, exist_ok=True)
    src_archive = method_asset_dir / "source"
    code_archive = method_asset_dir / "code"
    (method_asset_dir / "verification").mkdir(parents=True, exist_ok=True)

    owns_tx = tx_root is None
    eff_tx = tx_root if tx_root is not None else Path(tempfile.mkdtemp(prefix=".publish-tx-", dir=pdir))
    stage_root = eff_tx / "stage"
    backup_root = eff_tx / "backup"
    stage_src = stage_root / "source"
    stage_code = stage_root / "code"
    stage_src.mkdir(parents=True, exist_ok=True)
    stage_code.mkdir(parents=True, exist_ok=True)
    backup_root.mkdir(parents=True, exist_ok=True)

    archived_upstream: list[dict] = []
    archived_code: list[str] = []
    expected_files: dict[str, str] = {}
    expected_raw_bytes: dict[str, bytes] = {}
    try:
        stage_src_res = stage_src.resolve()
        for item in archival["upstream_items"]:
            out = stage_src / item["dest_rel"]
            if not confined(out, stage_src, stage_src):
                raise WikiError(f"归档目标路径越界: source/{item['dest_rel']}")
            out.parent.mkdir(parents=True, exist_ok=True)
            try:
                with out.open("xb") as fh:
                    fh.write(item["data"])
            except FileExistsError as exc:
                raise WikiError(f"归档目标路径发生大小写或重名碰撞: source/{item['dest_rel']}") from exc
            if out.resolve().relative_to(stage_src_res).as_posix() != item["dest_rel"]:
                raise WikiError(f"归档目录大小写碰撞导致落盘路径不一致: source/{item['dest_rel']}")
            expected_files[f"source/{item['dest_rel']}"] = item["sha256"]
            expected_raw_bytes[f"source/{item['dest_rel']}"] = item["data"]
            archived_upstream.append({
                "repo": item["repo"], "commit": item["commit"], "file": item["dest_rel"],
                "bytes": item["bytes"], "sha256": item["sha256"],
            })

        stage_code_res = stage_code.resolve()
        for item in archival["code_items"]:
            out = stage_code / item["dest_rel"]
            if not confined(out, stage_code, stage_code):
                raise WikiError(f"归档目标路径越界: code/{item['dest_rel']}")
            out.parent.mkdir(parents=True, exist_ok=True)
            try:
                with out.open("xb") as fh:
                    fh.write(item["data"])
            except FileExistsError as exc:
                raise WikiError(f"归档目标路径发生大小写或重名碰撞: code/{item['dest_rel']}") from exc
            if out.resolve().relative_to(stage_code_res).as_posix() != item["dest_rel"]:
                raise WikiError(f"归档目录大小写碰撞导致落盘路径不一致: code/{item['dest_rel']}")
            expected_files[f"code/{item['dest_rel']}"] = item["sha256"]
            expected_raw_bytes[f"code/{item['dest_rel']}"] = item["data"]
            archived_code.append(item["dest_rel"])

        wf_dict = meta.get("workflow") if isinstance(meta.get("workflow"), dict) else {}
        tfigs = _target_figure_slugs(meta)
        manifest = {
            "schema_version": 2,
            "paper_id": meta.get("paper_id"),
            "local_workspace": f"<sources_root>/papers/{meta.get('paper_id')}",
            "archival_digest": archival["archival_digest"],
            "target_figures": tfigs,
            "empty_figures_signoff": bool(wf_dict.get("empty_figures_signoff")) if not tfigs else False,
            "upstream_repos": [
                {"url": r.get("url"), "commit": r.get("commit"), "license_files": r.get("license_files") or []}
                for r in (meta.get("cloned_repos") or [])
            ],
            "archived_upstream_files": archived_upstream,
            "skipped_upstream_files": archival["skipped_upstream"],
            "archived_code_files": archived_code,
        }
        manifest_bytes = (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        (stage_src / "source-manifest.json").write_bytes(manifest_bytes)
        manifest_sha = hashlib.sha256(manifest_bytes).hexdigest()
        expected_files["source/source-manifest.json"] = manifest_sha
        expected_raw_bytes["source/source-manifest.json"] = manifest_bytes

        for name, staged, dest in (("source", stage_src, src_archive), ("code", stage_code, code_archive)):
            if dest.exists():
                shutil.move(str(dest), str(backup_root / name))
                if tx_state is not None:
                    tx_state["backed_up"].add(name)
            shutil.move(str(staged), str(dest))
            if tx_state is not None:
                tx_state["installed"].add(name)
    finally:
        if stage_root.exists():
            shutil.rmtree(stage_root, ignore_errors=True)
        if owns_tx and eff_tx.exists():
            shutil.rmtree(eff_tx, ignore_errors=True)

    return {
        "upstream_files": len(archived_upstream),
        "skipped_upstream": len(archival["skipped_upstream"]),
        "code_files": len(archived_code),
        "archival_digest": archival["archival_digest"],
        "expected_files": expected_files,
        "expected_raw_bytes": expected_raw_bytes,
    }


_STRAY_PROBE_RE = re.compile(r"^(?:chk|tmp|temp|debug|test|scratch|a|b|foo|bar)[0-9_.-]*\.(?:r|py|sh|rmd|qmd)$", re.I)
_QUOTED_STR_RE = re.compile(r"""(?:"([^"\n\\]*(?:\\.[^"\n\\]*)*)"|'([^'\n\\]*(?:\\.[^'\n\\]*)*)')""")
_URL_SCHEME_RE = re.compile(r"^(?:https?|ftp|doi|mailto|s3|gs):", re.I)
_POSIX_ABS_ROOT_RE = re.compile(r"^/(?:mnt|data|Users|home|tmp|var|opt|etc|srv|root|private|Volumes|proc|sys|dev|usr|bin|lib)(?:/|$)")
_POSIX_FILE_EXT_RE = re.compile(r"\.[A-Za-z0-9]{1,8}$")


def _is_local_abs_path_literal(value: str) -> bool:
    s = (value or "").strip()
    if not s or _URL_SCHEME_RE.match(s) or s in ("/", "\\"):
        return False
    if s.lower().startswith("file://") or re.match(r"^[A-Za-z]:[\\/]", s) or s.startswith("\\\\"):
        return True
    if s.startswith("\\") and len(s) >= 3 and "\n" not in s:
        if re.match(r"^\\[A-Za-z0-9_\u4e00-\u9fff][^\r\n<>|\"'*?:]*$", s):
            return True
    if _POSIX_ABS_ROOT_RE.match(s):
        return True
    if s.startswith("/") and not s.startswith("//") and len(s) >= 3 and "\n" not in s:
        if s.startswith("/<") or s.endswith(">") or re.fullmatch(r"/[^/\s]+/[gimsuy]+", s):
            return False
        parts = PurePosixPath(s).parts
        if len(parts) >= 3 and all(seg and seg not in (".", "..") and not any(c in seg for c in "<>|\"'*?") for seg in parts[1:]):
            return True
        if len(parts) == 2 and parts[1] not in (".", ".."):
            seg = parts[1]
            if (_POSIX_FILE_EXT_RE.search(seg) and not any(c in seg for c in "<>|\"'*?")) or re.fullmatch(
                r"[A-Za-z0-9_\u4e00-\u9fff][A-Za-z0-9._\u4e00-\u9fff-]{1,}", seg
            ):
                return True
    return False


def _extract_code_string_literals(path: Path, text: str) -> list[str]:
    if path.suffix.lower() == ".py":
        try:
            return [node.value for node in ast.walk(ast.parse(text)) if isinstance(node, ast.Constant) and isinstance(node.value, str)]
        except SyntaxError:
            pass
    return [m.group(1) if m.group(1) is not None else (m.group(2) or "") for m in _QUOTED_STR_RE.finditer(text)]


def _src_hygiene_errors(pdir: Path) -> list[str]:
    """Check <paper_id>/src/ for stray probes, symlinks/junctions, unreadable files, or hardcoded absolute paths."""
    errors: list[str] = []
    local_src = pdir / "src"
    if os.path.lexists(local_src):
        try:
            _assert_no_reparse_in_chain(local_src, pdir, "src")
        except WikiError as exc:
            return [str(exc)]
    if not local_src.is_dir():
        return errors
    for f in sorted(local_src.rglob("*")):
        rel = f.relative_to(local_src).as_posix()
        if os.path.islink(f) or (hasattr(os.path, "isjunction") and os.path.isjunction(f)):
            errors.append(f"src/ 内禁止符号链接或目录联接: src/{rel}")
            continue
        if not f.is_file():
            continue
        if not confined(f, local_src, pdir):
            errors.append(f"src/ 文件路径越界: src/{rel}")
            continue
        if _STRAY_PROBE_RE.match(f.name):
            errors.append(f"src/ 存在散落探针/临时脚本，请清理或规范编号: src/{rel}")
        if f.suffix.lower() in _CODE_EXTS or f.name == "runtime.json":
            try:
                text = f.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                errors.append(f"src/{rel} 无法按 UTF-8 读取（{type(exc).__name__}）")
                continue
            lits = _extract_code_string_literals(f, text)
            if find_abs_paths(text) or any(_is_local_abs_path_literal(lit) for lit in lits):
                errors.append(f"src/{rel} 包含硬编码本机绝对路径或盘根路径，请改用相对路径或配置参数")
    return errors


def _candidate_panel_manifest_errors(config: Config, pdir: Path, workflow_id: str) -> list[str]:
    """Validate existing workflow panel-manifest.yaml or candidate manifest in paper workspace."""
    import yaml

    wf_manifest = config.wiki_root / "methods" / workflow_id / "panel-manifest.yaml"
    if wf_manifest.is_file():
        return panel_manifest_errors(config, workflow_id)
    errors: list[str] = []
    for cand in (pdir / "review" / "panel-manifest.yaml", pdir / "src" / "panel-manifest.yaml"):
        if not cand.is_file():
            continue
        try:
            data = yaml.safe_load(cand.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
            errors.append(f"候选 {cand.relative_to(pdir).as_posix()} 读取失败: {exc}")
            continue
        if not isinstance(data, dict) or not isinstance(data.get("panels"), list):
            errors.append(f"候选 {cand.relative_to(pdir).as_posix()} 格式非法（缺少 panels 列表）")
            continue
        for idx, item in enumerate(data["panels"]):
            if isinstance(item, dict) and item.get("template_disposition") == "paper_variant":
                tid = item.get("template_id")
                if not isinstance(tid, str) or not tid.strip():
                    errors.append(f"候选 panel-manifest panels[{idx}] paper_variant 缺少 template_id")
                    continue
                tpage = resolve_page_ref(config.wiki_root, tid.strip(), expected_type="template")
                if tpage is None:
                    errors.append(f"候选 panel-manifest panels[{idx}] 引用的 paper_variant 模板不存在: {tid}")
                    continue
                tmeta, _ = read_page(tpage)
                if tmeta.get("status") != "ready":
                    errors.append(
                        f"候选 panel-manifest panels[{idx}] 引用的 paper_variant 模板尚未 ready: {tid}（当前 {tmeta.get('status')!r}），"
                        f"请先完成 verify-template 并由作者 rwiki mark-ready {tid}"
                    )
        break
    return errors


def _compute_publish_payload_digest(
    paper_id: str, workflow_id: str, title: str, tags: list[str] | None, data_domains: list[str] | None,
    derived_methods: list[str] | None, derived_templates: list[str] | None,
    scale_down_note: str, dedup_note: str, sync_code: bool, archival_digest: str,
) -> str:
    return hashlib.sha256(
        json.dumps(
            {
                "paper_id": paper_id, "workflow_id": workflow_id, "title": title.strip(),
                "tags": sorted(tags or ["single-cell"]), "data_domains": sorted(data_domains or ["single-cell"]),
                "derived_methods": sorted(derived_methods or []), "derived_templates": sorted(derived_templates or []),
                "scale_down_note": scale_down_note.strip(), "dedup_note": dedup_note.strip(),
                "sync_code": sync_code, "archival_digest": archival_digest,
            },
            ensure_ascii=False, sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()


def _canonical_page_content_digest(meta: dict, body: str) -> str:
    from .pages import block_error, set_block

    norm_body = (set_block(body, "facts", "\n") if block_error(body, "facts") is None else body).replace("\r\n", "\n")
    return hashlib.sha256(json.dumps({"meta": meta, "body": norm_body}, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def _assert_publish_topology_safe(config: Config, pdir: Path) -> None:
    wiki_res = config.wiki_root.resolve()
    pdir_res = pdir.resolve()
    if pdir_res == wiki_res or pdir_res.is_relative_to(wiki_res) or wiki_res.is_relative_to(pdir_res):
        raise WikiError("不支持的目录拓扑：文献工作区不能位于 wiki_root 内部或与 wiki_root 重叠，否则事务备份会进入 Git 提交范围")
    if config.sources_root is not None:
        src_res = config.sources_root.resolve()
        if src_res == wiki_res or src_res.is_relative_to(wiki_res):
            raise WikiError("不支持的目录拓扑：sources_root 不能位于 wiki_root 内部，否则事务备份与锁文件会进入 Git 提交范围")
    if config.work_root is not None:
        wrk_res = config.work_root.resolve()
        if wrk_res == wiki_res or wrk_res.is_relative_to(wiki_res):
            raise WikiError("不支持的目录拓扑：work_root 不能位于 wiki_root 内部")


def _planned_workflow_paths(workflow_id: str, *, sync_code: bool, archival_plan: dict | None = None) -> list[str]:
    paths = [f"methods/{workflow_id}.md", f"methods/{workflow_id}/verification/workflow-publish-receipt.json"]
    if sync_code:
        paths.append(f"methods/{workflow_id}/source/source-manifest.json")
        if isinstance(archival_plan, dict):
            for item in archival_plan.get("upstream_items") or []:
                if isinstance(item, dict) and item.get("dest_rel"):
                    paths.append(f"methods/{workflow_id}/source/{item['dest_rel']}")
            for item in archival_plan.get("code_items") or []:
                if isinstance(item, dict) and item.get("dest_rel"):
                    paths.append(f"methods/{workflow_id}/code/{item['dest_rel']}")
    return paths


def _git_ignored_publish_paths(wiki_root: Path, workflow_id: str, *, sync_code: bool, archival_plan: dict | None = None) -> list[str]:
    """Return planned publish paths ignored by Git (excluding already-tracked paths)."""
    candidates = _planned_workflow_paths(workflow_id, sync_code=sync_code, archival_plan=archival_plan)
    try:
        ls_proc = subprocess.run(
            ["git", "--no-optional-locks", "-C", str(wiki_root), "-c", "core.quotePath=false", "ls-files", "-z", "--", f"methods/{workflow_id}.md", f"methods/{workflow_id}"],
            capture_output=True, timeout=15,
        )
        tracked = {p.decode("utf-8", errors="surrogateescape") for p in ls_proc.stdout.split(b"\x00") if p} if ls_proc.returncode == 0 else set()
        untracked = [p for p in candidates if p not in tracked]
        if not untracked:
            return []
        proc = subprocess.run(
            ["git", "--no-optional-locks", "-C", str(wiki_root), "-c", "core.quotePath=false", "check-ignore", "--no-index", "--stdin", "-z"],
            input=b"\x00".join(p.encode("utf-8") for p in untracked) + b"\x00",
            capture_output=True, timeout=15,
        )
        if proc.returncode == 0 and proc.stdout:
            return [p.decode("utf-8", errors="surrogateescape") for p in proc.stdout.split(b"\x00") if p]
    except (OSError, subprocess.SubprocessError) as exc:
        raise WikiError(f"无法检查 Git ignore 规则（{type(exc).__name__}）") from exc
    return []


def _git_suppressed_index_paths(wiki_root: Path, workflow_id: str) -> list[str]:
    """Detect `skip-worktree` / `assume-unchanged` index suppression on target workflow paths."""
    try:
        proc = subprocess.run(
            ["git", "--no-optional-locks", "-C", str(wiki_root), "-c", "core.quotePath=false", "ls-files", "-v", "-z", "--", f"methods/{workflow_id}.md", f"methods/{workflow_id}"],
            capture_output=True, timeout=15,
        )
        if proc.returncode != 0 or not proc.stdout:
            return []
        return [
            ent[2:].decode("utf-8", errors="surrogateescape")
            for ent in proc.stdout.split(b"\x00")
            if len(ent) >= 3 and ent[:2] != b"H "
        ]
    except (OSError, subprocess.SubprocessError) as exc:
        raise WikiError(f"无法检查 Git 索引抑制标记（{type(exc).__name__}）") from exc


def _destination_collisions_and_staged_conflicts(
    wiki_root: Path, workflow_id: str, *, sync_code: bool = True, archival_plan: dict | None = None
) -> list[str]:
    """Check straightforward case-insensitive destination collisions and uncommitted staged index diffs."""
    planned = _planned_workflow_paths(workflow_id, sync_code=sync_code, archival_plan=archival_plan)
    conflicts: set[str] = set()
    by_cf: dict[str, set[str]] = {}
    dirs_by_cf: dict[str, set[str]] = {}
    for rel in planned:
        by_cf.setdefault(rel.casefold(), set()).add(rel)
        cur = ""
        for seg in PurePosixPath(rel).parts[:-1]:
            cur = f"{cur}/{seg}" if cur else seg
            dirs_by_cf.setdefault(cur.casefold(), set()).add(cur)
    for grp in (*by_cf.values(), *dirs_by_cf.values()):
        if len(grp) > 1:
            ordered = sorted(grp)
            conflicts.add(f"{ordered[0]} <-> {ordered[1]}")

    if os.name == "nt":
        checked: set[str] = set()
        for rel in planned:
            cur_rel, cur_path = "", wiki_root
            for seg in PurePosixPath(rel).parts:
                cur_rel = f"{cur_rel}/{seg}" if cur_rel else seg
                cur_path = cur_path / seg
                if cur_rel in checked:
                    if not cur_path.exists():
                        break
                    continue
                checked.add(cur_rel)
                if not cur_path.exists():
                    break
                try:
                    actual_name = cur_path.resolve().name
                    if actual_name != seg:
                        conflicts.add(f"{cur_rel} (实际磁盘拼写: {actual_name})")
                except OSError:
                    pass

    proc = subprocess.run(
        ["git", "--no-optional-locks", "-C", str(wiki_root), "-c", "core.quotePath=false", "diff", "--cached", "--name-only", "-z", "--", f"methods/{workflow_id}.md", f"methods/{workflow_id}"],
        capture_output=True, timeout=15,
    )
    if proc.returncode == 0 and proc.stdout:
        for p in proc.stdout.split(b"\x00"):
            if p:
                conflicts.add(p.decode("utf-8", errors="surrogateescape"))
    return sorted(conflicts)


def _cleanup_orphan_receipt_tmps(asset_dir: Path) -> None:
    vdir = asset_dir / "verification"
    if not vdir.is_dir():
        return
    for pattern in (".workflow-publish-receipt.*.tmp", ".workflow-publish-receipt-restore.*.tmp"):
        for fp in sorted(vdir.glob(pattern)):
            if fp.is_file():
                try:
                    fp.unlink()
                except OSError as exc:
                    raise WikiError(
                        f"无法清理残留事务临时文件 {fp.name}（文件可能正被占用：{type(exc).__name__}），已中止提交以避免临时文件进入 Git HEAD"
                    ) from exc


def _install_receipt_bytes_atomic(staged_path: Path, receipt_path: Path, receipt_bytes: bytes) -> None:
    import errno

    staged_path.parent.mkdir(parents=True, exist_ok=True)
    with staged_path.open("wb") as sfh:
        sfh.write(receipt_bytes)
        sfh.flush()
        os.fsync(sfh.fileno())
    try:
        _atomic_replace_file(staged_path, receipt_path)
        return
    except OSError as exc:
        if getattr(exc, "errno", None) != errno.EXDEV and getattr(exc, "winerror", None) != 17:
            raise
    tmp_rec: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(mode="wb", dir=receipt_path.parent, prefix=".workflow-publish-receipt.", suffix=".tmp", delete=False) as rfh:
            tmp_rec = Path(rfh.name)
            rfh.write(receipt_bytes)
            rfh.flush()
            os.fsync(rfh.fileno())
        _atomic_replace_file(tmp_rec, receipt_path)
        tmp_rec = None
    finally:
        if tmp_rec is not None and tmp_rec.exists():
            tmp_rec.unlink(missing_ok=True)


def _git_head_has_committed_publish(
    wiki_root: Path,
    workflow_id: str,
    expected_files: dict[str, str],
    *,
    expected_worktree_shas: dict[str, list[str]] | None = None,
    expected_page_content_digest: str = "",
) -> bool:
    """Verify target page & all expected files are cleanly committed in Git HEAD."""
    from .pages import parse_page

    page_rel = f"methods/{workflow_id}.md"
    asset_rel = f"methods/{workflow_id}"
    needed = {page_rel} | {f"{asset_rel}/{rel}" for rel in expected_files.keys()}
    wt_allow = expected_worktree_shas if isinstance(expected_worktree_shas, dict) else {}
    try:
        if subprocess.run(["git", "-C", str(wiki_root), "rev-parse", "--verify", "HEAD"], capture_output=True, timeout=15).returncode != 0:
            return False
        if _git_suppressed_index_paths(wiki_root, workflow_id):
            return False
        prefix_proc = subprocess.run(
            ["git", "-C", str(wiki_root), "-c", "core.quotePath=false", "rev-parse", "--show-prefix"],
            capture_output=True, text=True, encoding="utf-8", timeout=15,
        )
        if prefix_proc.returncode != 0:
            return False
        repo_prefix = prefix_proc.stdout.rstrip("\r\n")
        ls_proc = subprocess.run(
            ["git", "-C", str(wiki_root), "-c", "core.quotePath=false", "ls-tree", "-r", "-z", "--name-only", "HEAD", "--", page_rel, asset_rel],
            capture_output=True, timeout=15,
        )
        if ls_proc.returncode != 0:
            return False
        committed_set = {part.decode("utf-8", errors="surrogateescape") for part in ls_proc.stdout.split(b"\x00") if part}
        if not needed.issubset(committed_set):
            return False
        for cpath in committed_set:
            if Path(cpath).name.startswith((".workflow-publish-receipt.", ".workflow-publish-receipt-restore.", ".publish-tx-", ".backup-sync-", ".stage-sync-")):
                return False
        st_proc = subprocess.run(
            ["git", "-C", str(wiki_root), "-c", "core.quotePath=false", "status", "--porcelain", "-z", "--", page_rel, asset_rel],
            capture_output=True, timeout=15,
        )
        if st_proc.returncode != 0 or bool(st_proc.stdout):
            return False

        blob_specs = [f"HEAD:{repo_prefix}{asset_rel}/{rel}" for rel in expected_files.keys()]
        page_spec = f"HEAD:{repo_prefix}{page_rel}"
        head_blobs = _git_cat_file_batch(wiki_root, [*blob_specs, page_spec] if expected_page_content_digest else blob_specs)
        for rel, want_raw_sha in expected_files.items():
            spec = f"HEAD:{repo_prefix}{asset_rel}/{rel}"
            if spec not in head_blobs:
                return False
            actual_sha = hashlib.sha256(head_blobs[spec]).hexdigest()
            allowed = wt_allow.get(rel) or [want_raw_sha]
            if actual_sha not in allowed and actual_sha != want_raw_sha:
                return False
        if expected_page_content_digest:
            if page_spec not in head_blobs:
                return False
            pmeta, pbody, perr = parse_page(head_blobs[page_spec].decode("utf-8", errors="strict"))
            if perr is not None or _canonical_page_content_digest(pmeta, pbody) != expected_page_content_digest:
                return False
        return True
    except (OSError, UnicodeDecodeError, subprocess.SubprocessError, WikiError):
        return False


def _inspect_publish_recovery(
    config: Config, meta: dict, paper_id: str, workflow_id: str, title: str,
    tags: list[str] | None, data_domains: list[str] | None,
    payload_digest: str, sync_code: bool, archival_digest: str,
) -> tuple[bool, bool]:
    """Return (worktree_reconcilable, git_head_committed) for an interrupted publish snapshot."""
    wf = meta.get("workflow") if isinstance(meta.get("workflow"), dict) else {}
    rec = wf.get("publish_recovery") if isinstance(wf.get("publish_recovery"), dict) else {}
    if rec.get("status") != "in_progress" or rec.get("workflow_id") != workflow_id or rec.get("payload_digest") != payload_digest:
        return False, False
    expected_page_digest = rec.get("expected_page_content_digest")
    target = config.wiki_root / "methods" / f"{workflow_id}.md"
    if not isinstance(expected_page_digest, str) or not expected_page_digest or not target.is_file():
        return False, False
    try:
        wmeta, wbody = read_page(target)
    except WikiError:
        return False, False
    if (
        wmeta.get("type") != "method"
        or wmeta.get("method_kind") != "workflow"
        or str(wmeta.get("title") or "").strip() != title.strip()
        or sorted(wmeta.get("tags") or []) != sorted(tags or ["single-cell"])
        or sorted(wmeta.get("data_domains") or []) != sorted(data_domains or ["single-cell"])
        or _canonical_page_content_digest(wmeta, wbody) != expected_page_digest
    ):
        return False, False

    asset_dir = config.wiki_root / "methods" / workflow_id
    expected_files = rec.get("expected_files")
    expected_worktree_shas = rec.get("expected_worktree_shas") if isinstance(rec.get("expected_worktree_shas"), dict) else {}
    if not isinstance(expected_files, dict) or not expected_files:
        return False, False
    for rel, want_sha in expected_files.items():
        fp = asset_dir / rel
        if not confined(fp, asset_dir, config.wiki_root) or not fp.is_file():
            return False, False
        try:
            actual_disk_sha = hashlib.sha256(fp.read_bytes()).hexdigest()
        except OSError:
            return False, False
        allowed_wt = expected_worktree_shas.get(rel)
        if isinstance(allowed_wt, list) and allowed_wt:
            if actual_disk_sha not in allowed_wt:
                return False, False
        elif actual_disk_sha != want_sha:
            return False, False
    if sync_code:
        sm_path = asset_dir / "source" / "source-manifest.json"
        if not sm_path.is_file():
            return False, False
        try:
            sm = json.loads(sm_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False, False
        if sm.get("paper_id") != paper_id or sm.get("archival_digest") != archival_digest:
            return False, False
        actual_rels = {
            f.relative_to(asset_dir).as_posix()
            for sub in ("source", "code")
            if (asset_dir / sub).is_dir()
            for f in (asset_dir / sub).rglob("*")
            if f.is_file()
        }
        if actual_rels != {k for k in expected_files.keys() if k.startswith(("source/", "code/"))}:
            return False, False
    git_committed = _git_head_has_committed_publish(
        config.wiki_root, workflow_id, expected_files,
        expected_worktree_shas=expected_worktree_shas, expected_page_content_digest=expected_page_digest,
    )
    return True, git_committed


def check_publish_readiness(
    config: Config,
    paper_id: str,
    *,
    workflow_id: str,
    title: str,
    tags: list[str] | None = None,
    data_domains: list[str] | None = None,
    derived_methods: list[str] | None = None,
    derived_templates: list[str] | None = None,
    scale_down_note: str = "",
    dedup_note: str = "",
    force: bool = False,
    sync_code: bool = True,
) -> dict:
    """Strictly read-only pre-publish validation shared by `publish --check-only` and `publish`."""
    from .paper_workflow import evaluate_publish_gates

    errors: list[str] = []
    warnings: list[str] = []
    errors.extend(validate_new_id("method", workflow_id))
    errors.extend(title_hygiene_issues(title, entry_id=workflow_id, strict_content_name=False))

    pdir, meta = _load_paper(config, paper_id)
    try:
        _assert_publish_topology_safe(config, pdir)
    except WikiError as exc:
        errors.append(str(exc))

    archival: dict | None = None
    archival_digest = ""
    if sync_code:
        try:
            archival = _collect_archival_plan(pdir, meta)
            archival_digest = archival["archival_digest"]
        except WikiError as exc:
            errors.append(str(exc))
    payload_digest = _compute_publish_payload_digest(
        paper_id, workflow_id, title, tags, data_domains, derived_methods, derived_templates,
        scale_down_note, dedup_note, sync_code, archival_digest,
    )

    target = config.wiki_root / "methods" / f"{workflow_id}.md"
    reconcilable, recovery_git_committed = _inspect_publish_recovery(
        config, meta, paper_id, workflow_id, title, tags, data_domains, payload_digest, sync_code, archival_digest
    )
    if target.exists() and not reconcilable:
        errors.append(f"workflow 方法页已存在: {workflow_id}")

    asset_dir = config.wiki_root / "methods" / workflow_id
    for chk_fn in (
        lambda: _assert_safe_target_tree(config.wiki_root, asset_dir),
    ):
        try:
            chk_fn()
        except WikiError as exc:
            errors.append(str(exc))

    try:
        ignored_paths = _git_ignored_publish_paths(config.wiki_root, workflow_id, sync_code=sync_code, archival_plan=archival)
        if ignored_paths:
            errors.append(f"目标 workflow 发布路径被 Git ignore/exclude 规则忽略，无法进入正式 HEAD 提交: {', '.join(ignored_paths)}")
    except WikiError as exc:
        errors.append(str(exc))

    try:
        suppressed_paths = _git_suppressed_index_paths(config.wiki_root, workflow_id)
        if suppressed_paths:
            errors.append(f"目标 workflow 路径存在 Git 索引抑制标记（skip-worktree / assume-unchanged），拒绝发布: {', '.join(suppressed_paths)}")
    except WikiError as exc:
        errors.append(str(exc))

    if not reconcilable:
        try:
            staged_conflicts = _destination_collisions_and_staged_conflicts(config.wiki_root, workflow_id, sync_code=sync_code, archival_plan=archival)
            if staged_conflicts:
                errors.append(
                    f"目标 workflow 路径存在未提交的 Git 暂存变更或大小写别名冲突，请先清理后再发布: {', '.join(staged_conflicts)}"
                )
        except WikiError as exc:
            errors.append(str(exc))

    for rel_json, label in (
        ("source/source-manifest.json", f"目标目录 methods/{workflow_id}/source/"),
        ("verification/workflow-publish-receipt.json", f"目标目录 methods/{workflow_id}/verification/workflow-publish-receipt.json"),
    ):
        jpath = asset_dir / rel_json
        if jpath.is_file():
            try:
                parsed_j = json.loads(jpath.read_text(encoding="utf-8"))
                owner_pid = parsed_j.get("paper_id") if isinstance(parsed_j, dict) else None
                if owner_pid and owner_pid != paper_id:
                    errors.append(f"{label} 已归属另一文献 ({owner_pid})，禁止覆盖")
            except (OSError, ValueError):
                warnings.append(f"目标目录 methods/{workflow_id}/{rel_json} 无法解析")

    for mid in derived_methods or []:
        mpage = resolve_page_ref(config.wiki_root, mid, expected_type="method")
        if mpage is None:
            errors.append(f"引用的分析方法不存在: {mid}")
            continue
        mmeta, _ = read_page(mpage)
        impls = mmeta.get("implementations")
        if mmeta.get("method_kind") == "analysis" and isinstance(impls, list) and impls:
            if not any(st.get("state") == "verified" for st in implementation_status(mpage, mmeta)):
                errors.append(f"引用的分析方法 {mid} 声明了实现分支但尚无 verified 收据，请先运行 rwiki verify-method")

    for tid in derived_templates or []:
        tpage = resolve_page_ref(config.wiki_root, tid, expected_type="template")
        if tpage is None:
            errors.append(f"引用的衍生模板不存在: {tid}")
            continue
        tmeta, _ = read_page(tpage)
        if tmeta.get("status") != "ready":
            errors.append(f"引用的衍生模板 {tid} 尚未 ready（当前 {tmeta.get('status')!r}），请先运行 verify-template 并由作者执行 rwiki mark-ready {tid}")

    errors.extend(_candidate_panel_manifest_errors(config, pdir, workflow_id))
    if sync_code:
        errors.extend(_src_hygiene_errors(pdir))

    high_dups: list[dict] = []
    if not reconcilable:
        dup = check_duplicates(config, kind="method", entry_id=workflow_id, title=title, summary=f"文献复刻流程：{meta.get('title', paper_id)}", keywords=[paper_id])
        high_dups = [c for c in dup.get("candidates", []) if c.get("severity") == "high"]
        if high_dups and not force and not dedup_note.strip():
            desc = "；".join(f"{c['kind']}/{c['id']}(score={c['score']})" for c in high_dups[:3])
            errors.append(f"发现高相似既有条目：{desc}；请复用或提供 --dedup-note 说明差异（--force 仅可跳过查重，不可跳过 Gates 1-3）")

    gate_eval = evaluate_publish_gates(config, paper_id)
    errors.extend(gate_eval["errors"])
    warnings.extend(gate_eval["warnings"])

    return {
        "ok": not errors, "paper_id": paper_id, "workflow_id": workflow_id,
        "reconcilable_recovery": reconcilable, "recovery_git_committed": recovery_git_committed,
        "archival_digest": archival_digest, "payload_digest": payload_digest,
        "errors": errors, "warnings": warnings, "gates": gate_eval["gates"],
        "dup_candidates": high_dups, "check_only": True,
    }


def _rollback_publish_assets(
    asset_dir: Path, tx_root: Path, backup_root: Path, receipt_path: Path, receipt_backup_path: Path,
    tx_state: dict, *, existed_before: bool, verify_existed_before: bool,
) -> list[str]:
    rollback_errors: list[str] = []
    for sub_name in ("source", "code"):
        dest_sub = asset_dir / sub_name
        if sub_name in tx_state["installed"] and dest_sub.exists():
            try:
                shutil.rmtree(dest_sub)
            except OSError as rb_exc:
                rollback_errors.append(f"清理新写入的 {sub_name}/ 失败: {type(rb_exc).__name__}")
                continue
        if sub_name in tx_state["backed_up"] and (backup_root / sub_name).exists():
            try:
                shutil.move(str(backup_root / sub_name), str(dest_sub))
            except OSError as rb_exc:
                rollback_errors.append(f"恢复原 {sub_name}/ 失败（备份保留在 {tx_root.name}/backup/{sub_name}）: {type(rb_exc).__name__}")
    if tx_state["receipt_started"] or tx_state["receipt_backed_up"]:
        try:
            if tx_state["receipt_backed_up"] and receipt_backup_path.is_file():
                _install_receipt_bytes_atomic(tx_root / "restore_receipt.json", receipt_path, receipt_backup_path.read_bytes())
            elif not tx_state["receipt_backed_up"]:
                receipt_path.unlink(missing_ok=True)
        except (OSError, WikiError) as rb_exc:
            rollback_errors.append(f"回滚发布凭证失败（备份保留在 {tx_root.name}/backup/workflow-publish-receipt.json）: {type(rb_exc).__name__}")
    if not verify_existed_before:
        vdir = asset_dir / "verification"
        try:
            if vdir.is_dir() and not any(vdir.iterdir()):
                vdir.rmdir()
        except OSError:
            pass
    if not existed_before and asset_dir.is_dir():
        try:
            if not any(asset_dir.iterdir()):
                asset_dir.rmdir()
        except OSError:
            pass
    return rollback_errors


def publish_paper_workflow(
    config: Config,
    paper_id: str,
    *,
    workflow_id: str,
    title: str,
    tags: list[str] | None = None,
    data_domains: list[str] | None = None,
    derived_methods: list[str] | None = None,
    derived_templates: list[str] | None = None,
    scale_down_note: str = "",
    dedup_note: str = "",
    sync_code: bool = True,
    force: bool = False,
    check_only: bool = False,
) -> str | dict:
    """Publish a literature replication summary as a Wiki `method_kind=workflow` page with transactional recovery."""
    kw = dict(
        workflow_id=workflow_id, title=title, tags=tags, data_domains=data_domains,
        derived_methods=derived_methods, derived_templates=derived_templates,
        scale_down_note=scale_down_note, dedup_note=dedup_note, force=force, sync_code=sync_code,
    )
    if check_only:
        return check_publish_readiness(config, paper_id, **kw)

    pdir = _paper_dir(config, paper_id)
    _assert_publish_topology_safe(config, pdir)
    assert_writable(config)

    with _paper_lock(pdir), vault_write_lock(config.wiki_root):
        report = check_publish_readiness(config, paper_id, **kw)
        if not report["ok"]:
            raise WikiError("发布前门禁检查未通过：\n- " + "\n- ".join(report["errors"]))

        meta = _load_paper_strict(pdir, allow_missing=False)
        assert meta is not None
        expected_rev = meta.get("revision") if isinstance(meta.get("revision"), int) else 0
        payload_digest = report["payload_digest"]
        archival_digest = report["archival_digest"]

        if report.get("reconcilable_recovery"):
            old_rec = dict((meta.get("workflow") or {}).get("publish_recovery") or {})
            _cleanup_orphan_receipt_tmps(config.wiki_root / "methods" / workflow_id)
            if not report.get("recovery_git_committed"):
                save(config, f"publish paper workflow {workflow_id} from {paper_id}")
                if not _git_head_has_committed_publish(
                    config.wiki_root, workflow_id, old_rec.get("expected_files") or {},
                    expected_worktree_shas=old_rec.get("expected_worktree_shas") or {},
                    expected_page_content_digest=str(old_rec.get("expected_page_content_digest") or ""),
                ):
                    raise WikiError(f"发布恢复补提交后未在 Git HEAD 检测到 workflow {workflow_id} 与全部一致的凭证/归档文件，拒绝记为 committed")
            meta["published_workflow_id"] = workflow_id
            meta["status"] = "published"
            meta.setdefault("workflow", {"schema_version": 1})["publish_recovery"] = {
                **old_rec, "workflow_id": workflow_id, "status": "committed",
                "payload_digest": payload_digest, "archival_digest": archival_digest, "committed_at": _now_iso(),
            }
            _save_paper(pdir, meta, expected_revision=expected_rev)
            return workflow_id

        target = config.wiki_root / "methods" / f"{workflow_id}.md"
        asset_dir = config.wiki_root / "methods" / workflow_id
        archival_plan = _collect_archival_plan(pdir, meta) if sync_code else None
        if archival_plan is not None and archival_plan["archival_digest"] != archival_digest:
            raise WikiError("发布期间源码快照发生变化，请重新执行预检")

        assert_no_high_duplicate(
            config, kind="method", entry_id=workflow_id, title=title,
            summary=f"文献复刻流程：{meta.get('title', paper_id)}", keywords=[paper_id],
            dedup_note=dedup_note, force=force,
        )

        wf_state = meta.setdefault("workflow", {"schema_version": 1})
        if not isinstance(wf_state, dict):
            wf_state = {"schema_version": 1}
            meta["workflow"] = wf_state
        wf_state["publish_recovery"] = {
            "workflow_id": workflow_id, "status": "in_progress", "payload_digest": payload_digest,
            "archival_digest": archival_digest, "expected_files": {}, "expected_page_content_digest": "", "started_at": _now_iso(),
        }
        meta = _save_paper(pdir, meta, expected_revision=expected_rev)
        rev_after_start = meta["revision"]

        from .paper_workflow import _target_figure_entries

        existed_before = asset_dir.exists()
        verify_existed_before = (asset_dir / "verification").exists()
        tx_root = Path(tempfile.mkdtemp(prefix=".publish-tx-", dir=pdir))
        if tx_root.resolve().is_relative_to(config.wiki_root.resolve()):
            shutil.rmtree(tx_root, ignore_errors=True)
            raise WikiError("事务备份目录落在 wiki_root 内部，已拒绝写入")
        backup_root = tx_root / "backup"
        tx_state: dict = {"backed_up": set(), "installed": set(), "receipt_started": False, "receipt_backed_up": False}
        sync_summary: dict = {"upstream_files": 0, "skipped_upstream": 0, "code_files": 0, "expected_files": {}, "expected_raw_bytes": {}}
        committed_to_wiki = False
        can_cleanup_tx = False
        receipt_path = asset_dir / "verification" / "workflow-publish-receipt.json"
        receipt_backup_path = backup_root / "workflow-publish-receipt.json"
        expected_page_content_digest = ""
        try:
            if sync_code:
                sync_summary = _sync_code_assets_to_wiki(
                    pdir, meta, asset_dir, wiki_root=config.wiki_root, plan=archival_plan, tx_root=tx_root, tx_state=tx_state
                )

            _assert_safe_target_tree(config.wiki_root, asset_dir)
            (asset_dir / "verification").mkdir(parents=True, exist_ok=True)
            _cleanup_orphan_receipt_tmps(asset_dir)
            backup_root.mkdir(parents=True, exist_ok=True)
            if receipt_path.is_file():
                receipt_backup_path.write_bytes(receipt_path.read_bytes())
                tx_state["receipt_backed_up"] = True

            tgt_entries = _target_figure_entries(meta)
            empty_signoff = wf_state.get("empty_figures_signoff") if isinstance(wf_state.get("empty_figures_signoff"), dict) else None
            receipt_payload = {
                "schema_version": 1, "paper_id": paper_id, "workflow_id": workflow_id, "sync_code": sync_code,
                "target_figures": [{"fig_id": e["fig_id"], "figure": e["figure"], "kind": e["kind"], "base_slug": e["base_slug"]} for e in tgt_entries],
                "empty_figures_signoff": (
                    {"reason": str(empty_signoff.get("reason") or ""), "by": str(empty_signoff.get("by") or ""), "plan_digest": str(empty_signoff.get("plan_digest") or "")}
                    if (not tgt_entries and empty_signoff) else None
                ),
                "published_at": _now_iso(),
            }
            receipt_bytes = (json.dumps(receipt_payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
            tx_state["receipt_started"] = True
            _install_receipt_bytes_atomic(tx_root / "stage" / "workflow-publish-receipt.json", receipt_path, receipt_bytes)
            receipt_sha = hashlib.sha256(receipt_bytes).hexdigest()
            sync_summary.setdefault("expected_files", {})["verification/workflow-publish-receipt.json"] = receipt_sha
            sync_summary.setdefault("expected_raw_bytes", {})["verification/workflow-publish-receipt.json"] = receipt_bytes
            expected_raw_shas, expected_worktree_shas = _expected_file_evidence(sync_summary.get("expected_raw_bytes") or {})

            cite_entry = f"{meta.get('title', paper_id)} ({meta.get('journal') or 'Literature'}, {meta.get('year') or 'N/A'})"
            if meta.get("doi"):
                cite_entry += f" DOI: {meta['doi']}"
            repo_list = meta.get("repo_urls") or []
            acc_list = meta.get("data_accessions") or []
            supp_list = [f["filename"] for f in (meta.get("supp_files") or [])]

            step_rows = []
            for s in meta.get("steps") or []:
                supp_flag = f"{len(s.get('supp_excerpts') or [])} 段补充说明" if s.get("supp_excerpts") else "正文主导"
                step_rows.append(
                    f"- **步骤 {s.get('order', '?')} · {s.get('title')}**：关键词 `{', '.join(s.get('matched_terms') or [])}`"
                    f" ｜ 附加材料：{supp_flag} ｜ 参考脚本：`{', '.join(s.get('repo_scripts') or []) or '重建脚本'}`"
                    f" ｜ 关联图：`{', '.join(s.get('related_figures') or []) or '见图表清单'}`"
                )
            step_lines = "\n".join(step_rows) or "- 详见文献复刻计划。"
            method_links = "、".join(f"[[methods/{m}]]" for m in (derived_methods or [])) or "待补充"
            template_links = "、".join(f"[[templates/{t}]]" for t in (derived_templates or [])) or "待补充"
            scale_text = scale_down_note.strip() or (
                f"受本机算力限制，采用小规模抽样/降维子集验证算法链路与出图模板"
                f"（{json.dumps(meta.get('scale_down_strategy') or {}, ensure_ascii=False)}），不冒充原论文全队列统计检验。"
            )

            page_meta = {
                "type": "method", "id": workflow_id, "title": title.strip(), "status": "draft", "method_kind": "workflow",
                "tags": tags or ["single-cell"], "data_domains": data_domains or ["single-cell"], "inputs": [], "outputs": [],
                "source": {"kind": "written"}, "license": "LicenseRef-Literature-Workflow", "cite": [cite_entry], "favorite": False,
                "summary": f"文献《{meta.get('title', paper_id)[:40]}》纯生信方法拆解与复刻组合流程（已剔除湿实验，含正文-附加材料映射与双份代码存档）。",
                "keywords": ["文献复刻", *(acc_list[:4])],
                "data_contract": {
                    "input": f"原始数据/抽样子集（{', '.join(acc_list) or '小规模输入'}）与文献 Methods/附加材料流程。",
                    "output": f"复用方法分支（{', '.join(derived_methods or []) or '待关联'}）、本地 `src/` 与 Wiki `methods/{workflow_id}/code/` 源码及复刻可视化模板。",
                },
                "derived_methods": list(derived_methods or []),
                "derived_templates": list(derived_templates or []),
            }
            body = (
                f"# {page_meta['title']}\n\n<!-- facts:start -->\n<!-- facts:end -->\n\n"
                f"## 用途\n\n复刻文献《{meta.get('title', paper_id)}》的纯生信分析链路与全量可复刻发表级图表；已明确剔除动物/细胞湿实验部分。\n\n"
                f"## 适用\n\n- 原文开源代码仓库：{', '.join(repo_list) or '无（按 Methods 重建）'}\n"
                f"- 关联数据编号：{', '.join(acc_list) or '见原文'}\n- 附加材料：{', '.join(supp_list) or '见正文/补充引用'}\n\n"
                f"## 不适用\n\n- {scale_text}\n\n## 输入\n\n详见各关联分析方法与衍生模板数据契约。\n\n## 怎么做\n\n{step_lines}\n\n"
                f"## 代码\n\n- **本地工程工作区**：`<sources_root>/papers/{paper_id}/`（`upstream_repo/` 原始镜像 + `src/` 分步源码）\n"
                f"- **Wiki 固定代码存档**：`methods/{workflow_id}/source/`（已归档原文脚本 {sync_summary['upstream_files']} 个，见 `source-manifest.json`）与 `methods/{workflow_id}/code/`（已归档复刻脚本 {sync_summary['code_files']} 个）\n"
                f"- 关联分析家族：{method_links}\n- 衍生可视化模板：{template_links}\n\n"
                f"## 输出\n\n各阶段分析中间表与复刻图表产物。\n\n## 知识关联检查\n\n"
                + (f"查重说明：{dedup_note.strip()} " if dedup_note.strip() else "")
                + f"workflow 页仅记录跨方法串联流程，不声明 `figure_relations` 主记录；已挂载衍生方法：{method_links}；衍生模板：{template_links}。\n\n"
                "## 使用记录\n\n<!-- user:start -->\n<!-- user:end -->\n"
            )
            expected_page_content_digest = _canonical_page_content_digest(page_meta, body)
            meta["workflow"]["publish_recovery"].update({
                "expected_files": expected_raw_shas,
                "expected_worktree_shas": expected_worktree_shas,
                "expected_page_content_digest": expected_page_content_digest,
            })
            meta = _save_paper(pdir, meta, expected_revision=rev_after_start)
            rev_after_start = meta["revision"]

            with guarded(config, target):
                write_page(target, page_meta, body)
                save(config, f"publish paper workflow {workflow_id} from {paper_id}")
                if not _git_head_has_committed_publish(
                    config.wiki_root, workflow_id, expected_raw_shas,
                    expected_worktree_shas=expected_worktree_shas, expected_page_content_digest=expected_page_content_digest,
                ):
                    raise WikiError(f"Wiki save 后未在 Git HEAD 检测到与本次发布一致的 workflow {workflow_id} 及全部凭证/归档文件，拒绝记为 committed")
            committed_to_wiki = True
            can_cleanup_tx = True
        except Exception as exc:
            rollback_errors: list[str] = []
            if not committed_to_wiki and not target.exists():
                rollback_errors = _rollback_publish_assets(
                    asset_dir, tx_root, backup_root, receipt_path, receipt_backup_path, tx_state,
                    existed_before=existed_before, verify_existed_before=verify_existed_before,
                )
                if not rollback_errors:
                    can_cleanup_tx = True
            elif not tx_state["backed_up"] and not tx_state["receipt_backed_up"]:
                can_cleanup_tx = True

            if target.exists() and not committed_to_wiki:
                rec_out = dict(meta["workflow"].get("publish_recovery") or {})
                rec_out.update({"status": "in_progress", "last_error": _sanitize_text(str(exc)), "failed_at": _now_iso()})
            else:
                rec_out = {
                    "workflow_id": workflow_id, "status": "failed", "payload_digest": payload_digest,
                    "archival_digest": archival_digest, "error": _sanitize_text(str(exc)), "failed_at": _now_iso(),
                }
            if rollback_errors:
                rec_out.update({"rollback_incomplete": True, "preserved_backup_dir": tx_root.name, "rollback_errors": rollback_errors})
            meta["workflow"]["publish_recovery"] = rec_out
            _save_paper(pdir, meta, expected_revision=rev_after_start)
            raise
        finally:
            if can_cleanup_tx and tx_root.exists():
                shutil.rmtree(tx_root, ignore_errors=True)

        meta["published_workflow_id"] = workflow_id
        meta["status"] = "published"
        meta["workflow"]["publish_recovery"] = {
            "workflow_id": workflow_id, "status": "committed", "payload_digest": payload_digest, "archival_digest": archival_digest,
            "expected_files": expected_raw_shas, "expected_worktree_shas": expected_worktree_shas,
            "expected_page_content_digest": expected_page_content_digest, "committed_at": _now_iso(),
        }
        _save_paper(pdir, meta, expected_revision=rev_after_start)
        return workflow_id


def paper_status(config: Config, paper_id: str = "") -> dict:
    """List all tracked paper workspaces or return details of one paper workspace."""
    if paper_id.strip():
        return _load_paper(config, paper_id.strip())[1]
    root = _papers_root(config)
    items: list[dict] = []
    if root.is_dir():
        for pjson in sorted(root.glob("*/paper.json")):
            try:
                m = json.loads(pjson.read_text(encoding="utf-8"))
                items.append({
                    "paper_id": m.get("paper_id"), "title": m.get("title"), "doi": m.get("doi"), "status": m.get("status"),
                    "steps_count": len(m.get("steps") or []), "figures_count": len(m.get("figures") or []),
                    "supp_count": len(m.get("supp_files") or []), "repo_urls": m.get("repo_urls") or [], "updated_at": m.get("updated_at"),
                })
            except Exception:
                continue
    return {"papers": items, "total": len(items)}
