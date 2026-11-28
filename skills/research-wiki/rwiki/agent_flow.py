"""Read-only anti-skip agent workflow router (`rwiki flow route`) and privacy-safe table sniffer."""
from __future__ import annotations

import csv
import io
import os
import re
import sqlite3
from pathlib import Path
from typing import Any

from .acceptance import ready_for_use
from .adapters import CHART_RULES
from .aliases import resolve_page_ref
from .asset_checkout import assets_state, profile as checkout_profile
from .catalog import craft_tier_rank, readable_pages
from .confine import confined
from .config import Config
from .context_pack import _load_local_state, build_context_pack
from .discovery import discover_methods
from .dream import consolidate_memory
from .errors import WikiError
from .method_verify import (
    _UNC_PATH_RE,
    _UNIX_ABS_PATH_RE,
    _WIN_DRIVE_PATH_RE,
    _sanitize_text,
)
from .pages import read_page
from .project_tracker import get_project
from .read_cache import read_session, remember
from .search import search
from .spec import load_spec
from .suggest import column_score, suggest, suggest_methods
from .verification import replay_available

MAX_SNIFF_ROWS = 500
MAX_SNIFF_BYTES = 64 * 1024
MAX_SNIFF_COLS = 60
MAX_LIMIT = 100
MAX_SINCE_DAYS = 3650
_MAX_NUM_CELL_LEN = 64

_ALLOWED_ENCODINGS = {
    "utf-8-sig": "utf-8-sig",
    "utf8-sig": "utf-8-sig",
    "utf-8": "utf-8",
    "utf8": "utf-8",
    "gb18030": "gb18030",
    "gbk": "gbk",
}
_FORBIDDEN_ENCODINGS = frozenset({"latin-1", "latin1", "iso-8859-1", "iso8859-1", "cp1252", "windows-1252"})

# M6: Linear-time, zero-catastrophic-backtracking numeric regexes!
_INT_RE = re.compile(r"^[+-]?\d+$")
_FLOAT_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$")
_BOOL_VALS = frozenset({"true", "false", "t", "f", "yes", "no"})
_NULL_VALS = frozenset({"", "na", "n/a", "nan", "null", "none", "inf", "-inf"})
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")
_SUSPICIOUS_ID_RE = re.compile(r"^(?:[A-Z]{2,6}[-_]\d{4,}|GSM\d+|TCGA-[A-Z0-9-]+|PAT[-_]?\d+|SUBJ[-_]?\d+)$", re.I)

PLAYBOOKS: list[dict[str, Any]] = [
    {
        "mode": "analyze",
        "title": "课题分析选型与实现分支核查",
        "summary": "基于课题意图与可选数据表头（零样本泄漏），严格区分已验证可执行分析方法与未验证机会清单，输出作者确认闸门与真实可用 CLI 动作。",
        "principles": [
            "推荐前必核对适用/不适用与观测单位，等待作者选定方法与分支",
            "严格区分 verified 可执行方法与 not_run 机会，绝不混淆",
            "需要安装新包时先列缺失包清单并等作者按批次批准",
        ],
    },
    {
        "mode": "plot",
        "title": "课题出图模板与多画风匹配（含显式 bindings 草表）",
        "summary": "按图型/意图/表头聚合输出槽位（default + 多顶刊 variant 画风），仅对精确同名列生成 bindings 草表，未知列留 null，严禁猜列。",
        "principles": [
            "按 (primary_method, chart_types[0]) 槽位呈现主推 default 与可选 variant 画风，等作者挑选",
            "bindings 仅精确同名自动填充，未知列留 null，附量纲/单位核对提醒",
            "成图后必须目视检查，数据与成图保留在课题目录内",
        ],
    },
    {
        "mode": "closeout",
        "title": "课题收尾复盘与只读记忆巩固提案",
        "summary": "只读扫描课题本地 _project/、Wiki 课题步进卡与近期日志（复用 rwiki dream），输出待作者授权回写的清单（绝不自动修改正式 Wiki）。",
        "principles": [
            "严格只读，绝不自动写入正式 Wiki 页面或覆盖 <!-- user:start --> 区块",
            "仅在获得作者明确授权后，按清单执行 record-use / record-method-use / project add-step",
        ],
    },
]

_MULTI_STAGE_PATTERNS = (
    re.compile(r"先.{1,24}(?:再|然后|接着)"),
    re.compile(r"\bfirst\b.{1,30}\bthen\b", re.I),
    re.compile(r"\band\s+then\b", re.I),
)
_CLOSEOUT_KWS = (
    "收尾", "复盘", "总结", "回流", "沉淀", "巩固", "经验", "闭环",
    "closeout", "dream", "wrap up", "wrap-up", "summary", "lesson", "retrospective",
)
_PLOT_KWS = (
    "画图", "出图", "绘图", "作图", "画风", "风格", "配色", "模板", "可视化", "复刻图",
    "火山图", "热图", "箱线图", "小提琴", "气泡图", "点图", "柱状图", "桑基图", "弦图",
    "森林图", "生存曲线", "瀑布图", "雷达图", "韦恩", "维恩", "棒棒糖", "三元", "泳道",
    "volcano", "heatmap", "boxplot", "violin", "dotplot", "barplot", "sankey", "chord",
    "circos", "forest", "waterfall", "radar", "venn", "upset", "lollipop", "ridge",
    "plot", "figure", "chart", "visual", "template", "style", "journal",
)
_ANALYZE_KWS = (
    "分析", "差异", "富集", "聚类", "降维", "拟时序", "轨迹", "通讯", "反卷积", "共表达",
    "生存分析", "机器学习", "预处理", "质控", "批次", "注释", "还能做什么", "下一步", "方法",
    "seurat", "scanpy", "deseq2", "edger", "limma", "gsea", "gsva", "cellchat", "wgcna",
    "hdwgcna", "monocle", "slingshot", "rctd", "harmony", "progeny", "aucell",
    "analyze", "analysis", "method", "differential", "enrichment", "clustering",
    "trajectory", "deconvolution", "communication", "survival", "preprocess", "qc",
)


def list_playbooks() -> dict[str, Any]:
    return {
        "schema_version": 1,
        "read_only": True,
        "playbooks": PLAYBOOKS,
    }


def _normalize_encoding(encoding: str | None) -> str:
    if encoding is None or not str(encoding).strip():
        return "utf-8-sig"
    low = str(encoding).strip().lower()
    if low in _FORBIDDEN_ENCODINGS:
        raise WikiError(
            f"禁止使用 {encoding!r} 作为静默解码兜底（防止中文表头或字符静默乱码）；"
            "请使用 utf-8-sig / utf-8，旧版中文表请显式传 --encoding gb18030"
        )
    mapped = _ALLOWED_ENCODINGS.get(low)
    if not mapped:
        raise WikiError(
            f"不支持的编码 {encoding!r}；允许值：utf-8-sig、utf-8、gb18030、gbk"
        )
    return mapped


def _decode_bounded_prefix(raw: bytes, enc: str, *, bytes_truncated: bool) -> str:
    """Decode strictly; when byte-truncated, trim at most 4 trailing incomplete multibyte bytes (never uses latin-1)."""
    if not bytes_truncated:
        try:
            return raw.decode(enc, errors="strict")
        except UnicodeDecodeError as exc:
            raise WikiError(
                f"数据表按 {enc} 严格解码失败（字节位置 {exc.start}）；禁用 latin-1 静默兜底，"
                "若是旧版中文表请显式传入 --encoding gb18030"
            ) from exc
    for trim in range(0, min(5, len(raw))):
        chunk = raw[: len(raw) - trim] if trim else raw
        try:
            return chunk.decode(enc, errors="strict")
        except UnicodeDecodeError as exc:
            if exc.start >= len(chunk) - 4:
                continue
            raise WikiError(
                f"数据表按 {enc} 严格解码失败（字节位置 {exc.start}）；禁用 latin-1 静默兜底，"
                "若是旧版中文表请显式传入 --encoding gb18030"
            ) from exc
    raise WikiError(
        f"数据表按 {enc} 严格解码失败；禁用 latin-1 静默兜底，若是旧版中文表请显式传入 --encoding gb18030"
    )


def _extract_logical_records(
    text: str,
    delimiter: str,
    *,
    truncated: bool,
    max_records: int,
) -> tuple[list[list[str]], bool]:
    """Parse bounded CSV/TSV slice via stdlib csv.reader, discarding incomplete trailing line when byte-truncated."""
    slice_text = text
    rows_truncated = False
    if truncated:
        last_nl = max(slice_text.rfind("\n"), slice_text.rfind("\r"))
        if last_nl == -1:
            return [], True
        slice_text = slice_text[: last_nl + 1]
        rows_truncated = True
    records: list[list[str]] = []
    try:
        reader = csv.reader(io.StringIO(slice_text, newline=""), delimiter=delimiter, strict=True)
        for row in reader:
            if not any(cell.strip() for cell in row):
                continue
            records.append(row)
            if len(records) > max_records:
                return records[:max_records], True
    except csv.Error as exc:
        if truncated and records:
            return records, True
        raise WikiError(f"数据表 CSV/TSV 格式非法: {exc}") from exc
    return records, rows_truncated


def _detect_delimiter(text: str, suffix: str, *, truncated: bool) -> str:
    """Detect delimiter using full logical header records rather than raw physical lines."""
    candidates = ("\t", ",", ";")
    best_delim = "\t" if suffix.lower() in (".tsv", ".tab") else ","
    best_score = -1
    for delim in candidates:
        try:
            recs, _ = _extract_logical_records(text, delim, truncated=truncated, max_records=3)
        except WikiError:
            continue
        if not recs:
            continue
        c0 = len(recs[0])
        if c0 <= 1:
            continue
        consistent = sum(1 for r in recs[1:] if len(r) == c0)
        score = c0 * 10 + consistent * 5 + (2 if (delim == "\t" and suffix.lower() in (".tsv", ".tab")) else 0)
        if score > best_score:
            best_score = score
            best_delim = delim
    return best_delim


_EMBEDDED_POSIX_PATH_RE = re.compile(
    r"(?:^|[\s(\[{'\"=,:;])/[A-Za-z0-9_\u4e00-\u9fff][^\s<>|\"'*?]*"
)
_EMBEDDED_WIN_DRIVE_RE = re.compile(
    r"(?:^|[\s(\[{'\"=,:;])[A-Za-z]:[\\/][^<>|\"'*?\r\n]+"
)
_EMBEDDED_WIN_ROOT_RE = re.compile(
    r"(?:^|[\s(\[{'\"=,:;])\\[^\\/<>|\"'*?\r\n]+(?:[\\/][^<>|\"'*?\r\n]+|\.[A-Za-z0-9]{1,8})"
)


def _is_path_or_unsafe_header_cell(cell: str) -> bool:
    s = (cell or "").strip()
    if not s:
        return False
    if _WIN_DRIVE_PATH_RE.search(s) or _UNC_PATH_RE.search(s) or _UNIX_ABS_PATH_RE.search(s):
        return True
    # A8 & C10: Catch BOTH whole-cell AND embedded local paths (e.g. "Sample output /opt/project", "data C:/foo", "\dir\file")
    # while preserving legitimate bio ratio headers like "mg/mL", "Ro/e", "A/B_ratio", or "group / condition".
    if _EMBEDDED_POSIX_PATH_RE.search(s) or _EMBEDDED_WIN_DRIVE_RE.search(s) or _EMBEDDED_WIN_ROOT_RE.search(s):
        return True
    if s.startswith("/") and len(s) >= 2:
        return True
    if s.startswith("\\") and len(s) >= 2:
        return True
    if _CONTROL_CHARS_RE.search(s):
        return True
    return False


def _looks_headerless(row: list[str], *, explicit_header: bool = False) -> bool:
    """Heuristically detect headerless data rows (numeric cells or sample IDs); path headers are sanitized per-column when explicit."""
    if not row:
        return False
    for cell in row:
        s = (cell or "").strip()
        if not s:
            continue
        if len(s) <= _MAX_NUM_CELL_LEN and (_INT_RE.match(s) or _FLOAT_RE.match(s)):
            return True
        if not explicit_header and _is_path_or_unsafe_header_cell(s):
            return True
        if _SUSPICIOUS_ID_RE.match(s):
            return True
    return False


def _infer_col_type(type_flags: set[str], non_null: int) -> str:
    if non_null == 0:
        return "empty"
    if type_flags == {"integer"}:
        return "integer"
    if type_flags <= {"integer", "float"}:
        return "float"
    if type_flags == {"boolean"}:
        return "boolean"
    return "string"


_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")

# Well-known bioinformatics / clinical / tabular schema header tokens (normalized: lowercase, alnum only).
# Auto header detection trusts row 1 only when it matches this schema vocabulary OR shows a clear
# header-vs-data type contrast; arbitrary all-text data rows (e.g. a headerless patient list) never qualify.
_SCHEMA_HEADER_TOKENS = frozenset({
    # generic table keys
    "id", "name", "index", "key", "label", "symbol", "alias", "description", "term", "category", "type",
    "notes", "comment", "date", "year",
    # genes / features
    "gene", "geneid", "genename", "genesymbol", "genes", "transcript", "transcriptid",
    "ensembl", "ensemblid", "entrez", "entrezid", "uniprot", "refseq", "feature", "featureid",
    "probe", "probeid", "peak", "peakid", "snp", "rsid", "variant", "variantid", "mutation",
    # differential expression / statistics
    "log2fc", "logfc", "log2foldchange", "logfoldchange", "foldchange", "fc",
    "pvalue", "pval", "padj", "padjp", "adjp", "adjpval", "adjustedpvalue", "padjust", "padjusted",
    "qvalue", "qval", "fdr", "p", "q", "stat", "t", "b", "z", "zscore",
    "aveexpr", "basemean", "effectsize", "estimate", "stderr", "stderror", "se",
    "cilower", "ciupper", "oddsratio", "hr", "hazardratio",
    "auc", "sensitivity", "specificity", "precision", "recall", "accuracy",
    "correlation", "cor", "rho", "r", "rsquared",
    # counts / expression
    "count", "counts", "n", "expression", "expr", "tpm", "fpkm", "rpkm", "cpm",
    "reads", "coverage", "abundance", "frequency", "percent", "percentage", "proportion",
    "ratio", "rate", "score", "value", "x", "y", "weight",
    # samples / clinical
    "sample", "sampleid", "samplename", "subject", "subjectid", "patient", "patientid",
    "donor", "donorid", "case", "caseid", "individual", "barcode",
    "cell", "cellid", "cellbarcode", "group", "condition", "treatment", "cohort",
    "batch", "replicate", "arm", "class", "cluster", "celltype", "celltypemajor",
    "ident", "seuratclusters", "leiden", "louvain",
    # clinical outcome / survival
    "time", "status", "event", "survival", "survivaltime", "survivalstatus",
    "os", "ostime", "osstatus", "pfs", "pfstime", "pfsstatus", "dfs", "vitalstatus",
    "death", "recurrence", "age", "sex", "gender", "stage", "grade", "tnm",
    "diagnosis", "response", "outcome", "tumorstage", "tstage", "nstage", "mstage", "ajccstage",
    # enrichment / pathways
    "pathway", "pathwayid", "geneset", "gs", "nes", "es", "leadingedge", "size",
    "goid", "goterm", "keggid", "reactome", "msigdb", "ont", "namespace",
    "overlap", "hits", "genescount", "setsize", "combinedscore", "enrichment", "enrichmentscore",
    # genomic intervals / variants
    "chr", "chrom", "chromosome", "start", "end", "pos", "position", "strand",
    "ref", "alt", "region", "locus", "width", "length", "state",
    # misc analysis
    "pseudotime", "method", "source",
})

# Direct-identifier PHI header tokens (same normalization as _NON_ALNUM_RE).
# A header cell normalizing to one of these is NEVER a trusted schema token and
# is always degraded to a synthetic col_N name, even under --has-header.
# De-identified research cohort keys (patient_id/sample_id/donor_id/cell_id)
# stay allowed — interfaces such as binary-ml-predictions rely on them.
_PHI_HEADER_TOKENS = frozenset({
    "patientname", "mrn", "medicalrecordnumber", "medicalrecord", "recordnumber",
    "phone", "phonenumber", "mobile", "mobilephone", "cellphone", "telephone", "tel",
    "email", "emailaddress", "mail", "dob", "dateofbirth", "birthdate", "birthday",
    "born", "hospitalid", "hospitalno", "hospitalnumber", "inpatientid",
    "outpatientid", "admissionid", "idcard", "nationalid", "ssn",
    "socialsecuritynumber", "passport", "passportno", "driverlicense", "address",
    "homeaddress", "streetaddress", "zipcode", "postalcode", "fullname",
    "firstname", "lastname", "middlename", "surname", "givenname", "wechat",
    "wechatid", "qq", "ipaddress", "insuranceid", "patientphone", "patientemail",
    "patientaddress", "patientdob", "patientmrn",
})


def _normalize_header_token(cell: str) -> str:
    return _NON_ALNUM_RE.sub("", (cell or "").strip().lower())


def _load_interface_header_tokens(wiki_root: Path | None) -> frozenset[str]:
    """Trusted column tokens collected from live `interfaces/*.md` pages.

    Missing/unreadable interfaces directories and corrupt pages degrade to an
    empty allowlist; PHI-looking interface column names are never trusted.
    """
    if wiki_root is None:
        return frozenset()

    def _build() -> frozenset[str]:
        iface_dir = Path(wiki_root) / "interfaces"
        try:
            paths = sorted(iface_dir.glob("*.md"))
        except OSError:
            return frozenset()
        tokens: set[str] = set()
        for path in paths:
            try:
                meta, _ = read_page(path)
            except (WikiError, OSError, UnicodeDecodeError, ValueError, TypeError):
                continue
            if meta.get("type") != "interface" or meta.get("status") == "archived":
                continue
            cols = meta.get("columns")
            if not isinstance(cols, dict):
                continue
            for col in cols:
                if not isinstance(col, str) or not col.strip():
                    continue
                token = _normalize_header_token(col)
                if token and token not in _PHI_HEADER_TOKENS:
                    tokens.add(token)
        return frozenset(tokens)

    return remember(("interface-header-tokens", Path(wiki_root).resolve()), _build)


def _schema_token_columns(row: list[str], extra_tokens: frozenset[str] | set[str] | None = None) -> set[int]:
    """Column indices whose normalized cell text is a trusted schema header token."""
    allowed = (_SCHEMA_HEADER_TOKENS | (extra_tokens or frozenset())) - _PHI_HEADER_TOKENS
    return {
        i
        for i, c in enumerate(row)
        if _normalize_header_token(c) in allowed
    }


def sniff_table_safe(
    path: Path,
    *,
    encoding: str | None = None,
    max_rows: int = MAX_SNIFF_ROWS,
    max_bytes: int = MAX_SNIFF_BYTES,
    max_cols: int = MAX_SNIFF_COLS,
    project_root: Path | None = None,
    has_header: bool | None = None,
    wiki_root: Path | None = None,
) -> dict[str, Any]:
    """Bounded streaming CSV/TSV schema sniffer (<= 64 KB) with ZERO sample values and ZERO absolute paths.

    Auto-detects header row by default when `has_header=None`; pass `has_header=False` (`--no-header`)
    for headerless matrices or `has_header=True` (`--has-header`) to explicitly confirm row 1 is a header.
    When `wiki_root` is given, columns declared by live `interfaces/*.md` pages join the trusted
    schema allowlist; PHI/identity header tokens are degraded to col_N in every mode.
    """
    if isinstance(max_rows, bool) or not isinstance(max_rows, int) or max_rows < 1:
        raise WikiError("max_rows 必须为正整数")
    if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes < 256:
        raise WikiError("max_bytes 必须为 >= 256 的整数")
    if isinstance(max_cols, bool) or not isinstance(max_cols, int) or max_cols < 1:
        raise WikiError("max_cols 必须为正整数")
    if has_header is not None and not isinstance(has_header, bool):
        raise WikiError("has_header 必须为布尔值或 None")

    enc = _normalize_encoding(encoding)
    target = Path(path)
    if project_root is not None:
        proot = Path(project_root)
        if not confined(target, proot, proot):
            raise WikiError("数据表路径超出 --project-root 范围")

    try:
        is_reg = target.is_file()
    except OSError as exc:
        raise WikiError(f"无法读取数据表 {target.name}: {type(exc).__name__}") from exc
    if not is_reg:
        raise WikiError(f"数据表不存在或不是普通文件: {target.name}")

    try:
        with target.open("rb") as fh:
            raw = fh.read(max_bytes + 1)
    except OSError as exc:
        raise WikiError(f"无法读取数据表 {target.name}: {type(exc).__name__}") from exc

    bytes_truncated = len(raw) > max_bytes
    if bytes_truncated:
        raw = raw[:max_bytes]

    text = _decode_bounded_prefix(raw, enc, bytes_truncated=bytes_truncated)
    if not text.strip():
        raise WikiError(f"数据表内容为空: {target.name}")

    delim = _detect_delimiter(text, target.suffix, truncated=bytes_truncated)
    records, rows_truncated = _extract_logical_records(
        text, delim, truncated=bytes_truncated, max_records=max_rows + 1
    )
    if not records:
        if bytes_truncated:
            raise WikiError("数据表首条逻辑记录超过安全字节上限，无法安全嗅探")
        raise WikiError(f"数据表缺少可解析的完整记录: {target.name}")

    iface_tokens = _load_interface_header_tokens(wiki_root)

    header_warnings: list[str] = []
    first_row = records[0]
    auto_cols: set[int] = set()
    auto_degraded: set[int] = set()
    phi_degraded: set[int] = set()
    if has_header is False:
        treated_headerless = True
        header_warnings.append("已按 --no-header 无表头模式处理：使用合成列名 col_1..col_N，绝不透出首行文本")
    elif has_header is True:
        treated_headerless = _looks_headerless(first_row, explicit_header=True)
        if treated_headerless:
            header_warnings.append("首行疑似数据记录或含路径/样本标识，已降级使用合成列名 col_1..col_N（禁止自动绑定）")
    else:
        # Auto mode: only the per-column trusted-schema allowlist decides — typed data below
        # (e.g. `62` under `NA`) can NEVER promote an unrecognized row-1 string into a header.
        auto_cols = _schema_token_columns(first_row, extra_tokens=iface_tokens)
        treated_headerless = _looks_headerless(first_row, explicit_header=False) or not auto_cols
        if treated_headerless:
            header_warnings.append("首行疑似无表头数据或样本标识，已自动使用合成列名 col_1..col_N（绝不透出首行样本）")

    if treated_headerless:
        raw_header = [f"col_{i + 1}" for i in range(len(first_row))]
        data_rows = records[:max_rows]
        if len(records) > max_rows:
            rows_truncated = True
    else:
        raw_header = list(first_row)
        phi_degraded = {
            i for i, cell in enumerate(raw_header)
            if _normalize_header_token(cell) in _PHI_HEADER_TOKENS
        }
        if has_header is None:
            for i in range(len(raw_header)):
                if i not in auto_cols:
                    raw_header[i] = f"col_{i + 1}"
                    auto_degraded.add(i)
        else:
            # Even an explicitly confirmed header row must never leak PHI column names.
            for i in sorted(phi_degraded):
                raw_header[i] = f"col_{i + 1}"
                auto_degraded.add(i)
        data_rows = records[1 : max_rows + 1]
        if len(records) > max_rows + 1:
            rows_truncated = True

    total_columns = len(raw_header)
    if total_columns == 0:
        raise WikiError(f"数据表缺少表头列: {target.name}")

    columns_truncated = total_columns > max_cols
    inspected_raw = raw_header[:max_cols]

    # Collision-free deduplication & sanitization of column names; track ambiguous/synthetic columns
    used_names: set[str] = set()
    raw_counts: dict[str, int] = {}
    col_names: list[str] = []
    ambiguous_columns: set[str] = set()

    for idx, raw_name in enumerate(inspected_raw):
        cleaned = _CONTROL_CHARS_RE.sub("", (raw_name or "").strip())
        if not cleaned or _is_path_or_unsafe_header_cell(cleaned):
            synth = f"col_{idx + 1}"
            while synth in used_names:
                synth = f"{synth}_x"
            if not cleaned:
                header_warnings.append(f"第 {idx + 1} 列为空表头，已临时命名为 {synth}")
            else:
                header_warnings.append(f"第 {idx + 1} 列表头含路径或非法字符，已脱敏命名为 {synth}")
            used_names.add(synth)
            col_names.append(synth)
            ambiguous_columns.add(synth)
            continue

        cleaned = _sanitize_text(cleaned)
        raw_counts[cleaned] = raw_counts.get(cleaned, 0) + 1
        if cleaned not in used_names:
            used_names.add(cleaned)
            col_names.append(cleaned)
            if treated_headerless or idx in auto_degraded:
                ambiguous_columns.add(cleaned)
                if idx in phi_degraded:
                    header_warnings.append(
                        f"第 {idx + 1} 列表头疑似隐私/身份标识字段（PHI），已脱敏为 {cleaned}（禁止自动绑定）"
                    )
                elif idx in auto_degraded:
                    header_warnings.append(
                        f"第 {idx + 1} 列表头不在受信 schema 词表中，已脱敏为 {cleaned}（禁止自动绑定）"
                    )
        else:
            # Mark both the original and renamed columns ambiguous so auto-binding never guesses!
            ambiguous_columns.add(cleaned)
            dup_idx = 2
            while f"{cleaned}__dup{dup_idx}" in used_names:
                dup_idx += 1
            dedup_name = f"{cleaned}__dup{dup_idx}"
            header_warnings.append(f"存在重复或碰撞列名 {cleaned}，第 {idx + 1} 列记为 {dedup_name}（禁止自动绑定）")
            used_names.add(dedup_name)
            col_names.append(dedup_name)
            ambiguous_columns.add(dedup_name)

    n_cols = len(col_names)
    non_null = [0] * n_cols
    type_flags: list[set[str]] = [set() for _ in range(n_cols)]
    unique_hashes: list[set[int]] = [set() for _ in range(n_cols)]

    rows_scanned = 0
    for row in data_rows:
        rows_scanned += 1
        for i in range(min(n_cols, len(row))):
            val = row[i].strip()
            if val.lower() in _NULL_VALS:
                continue
            non_null[i] += 1
            if len(unique_hashes[i]) < max_rows + 1:
                unique_hashes[i].add(hash(val))
            if len(val) > _MAX_NUM_CELL_LEN:
                type_flags[i].add("string")
            elif _INT_RE.match(val):
                type_flags[i].add("integer")
            elif _FLOAT_RE.match(val):
                type_flags[i].add("float")
            elif val.lower() in _BOOL_VALS:
                type_flags[i].add("boolean")
            else:
                type_flags[i].add("string")

    columns_meta = [
        {
            "name": col_names[i],
            "inferred_type": _infer_col_type(type_flags[i], non_null[i]),
            "non_null_count": non_null[i],
            "unique_count": len(unique_hashes[i]),
            "bindable": col_names[i] not in ambiguous_columns,
        }
        for i in range(n_cols)
    ]

    return {
        "filename": target.name,
        "delimiter": delim,
        "encoding": enc,
        "has_header": not treated_headerless,
        "total_columns": total_columns,
        "inspected_columns": n_cols,
        "columns_truncated": columns_truncated,
        "rows_scanned": rows_scanned,
        "rows_truncated": rows_truncated,
        "bytes_truncated": bytes_truncated,
        "header_warnings": header_warnings,
        "columns": columns_meta,
    }


def _classify_intent(intent: str) -> tuple[str | None, dict[str, list[str]]]:
    low = (intent or "").strip().casefold()
    if not low:
        return None, {"analyze": [], "plot": [], "closeout": []}

    hits = {
        "closeout": [kw for kw in _CLOSEOUT_KWS if kw in low],
        "plot": [kw for kw in _PLOT_KWS if kw in low],
        "analyze": [kw for kw in _ANALYZE_KWS if kw in low],
    }
    active_modes = [m for m, ws in hits.items() if ws]
    if not active_modes:
        return None, hits

    # M8: Explicit multi-stage phrasing OR hitting >= 2 distinct workflows ALWAYS stops for clarification!
    if any(p.search(low) for p in _MULTI_STAGE_PATTERNS) and len(active_modes) >= 2:
        return None, hits
    if len(active_modes) >= 2:
        return None, hits
    return active_modes[0], hits


# Flow-router chart rules layered on top of adapters.CHART_RULES (kept intact).
_FLOW_CHART_RULES = (
    ("spatial-map", r"spatial|visium|空转|空间转录|空间热点|空间分布|空间图|hotspot"),
    ("beeswarm", r"beeswarm|蜂群"),
)
# Explicit density analysis terms that justify keeping "density" alongside spatial-map.
_DENSITY_INTENT_RE = re.compile(
    r"\bkde\b|nearest|最近邻|ridge|山脊|density.?scatter|密度散点", re.I
)


def _infer_chart_types_from_intent(intent: str) -> list[str]:
    low = (intent or "").casefold()
    matched: list[str] = []
    for slug, pattern in CHART_RULES:
        if re.search(pattern, low, re.I):
            matched.append(slug)
    for slug, pattern in _FLOW_CHART_RULES:
        if slug not in matched and re.search(pattern, low, re.I):
            matched.append(slug)
    # Anti-hijack: in spatial hotspot intents, 密度/"density" usually describes the
    # hotspot itself — generic density charts must not outrank spatial-map unless
    # the user explicitly asks for KDE/nearest-neighbor/ridge/density-scatter work.
    if "spatial-map" in matched:
        matched.remove("spatial-map")
        matched.insert(0, "spatial-map")
        if not _DENSITY_INTENT_RE.search(low):
            matched = [slug for slug in matched if slug != "density"]
    return matched


def _bm25_scores_by_id(config: Config, intent: str, *, kind: str, limit: int) -> dict[str, dict[str, Any]]:
    """Reuse the `rwiki find` BM25 index so flow routing shares the same retrieval engine.

    Empty intents and any index/search failure degrade to an empty pool so the
    legacy suggest-based ranking still applies.
    """
    if not (intent or "").strip():
        return {}
    try:
        resp = search(config, intent, kind=kind, limit=limit)
    except (WikiError, OSError, ValueError, sqlite3.Error):
        return {}
    return {str(r["id"]): r for r in resp.get("results") or [] if r.get("id")}


def _exact_bindings_draft(spec: dict[str, Any], sniffed: dict[str, Any]) -> dict[str, Any]:
    bindable_cols = {
        c["name"] for c in (sniffed.get("columns") or [])
        if isinstance(c, dict) and c.get("bindable", True)
    }
    tables_draft: dict[str, dict[str, Any]] = {}
    missing_required: list[str] = []
    matched_count = 0

    for tbl_name, tbl_spec in (spec.get("tables") or {}).items():
        if not isinstance(tbl_spec, dict):
            continue
        cols_spec = tbl_spec.get("columns") or {}
        col_map: dict[str, str | None] = {}
        for field_name, field_info in cols_spec.items():
            is_required = True if not isinstance(field_info, dict) else bool(field_info.get("required", True))
            if field_name in bindable_cols:
                col_map[field_name] = field_name
                matched_count += 1
            else:
                col_map[field_name] = None
                if is_required:
                    missing_required.append(f"{tbl_name}.{field_name}")
        tables_draft[tbl_name] = {
            "interface": tbl_spec.get("interface"),
            "columns": col_map,
        }

    return {
        "requires_author_confirmation": True,
        "exact_matches_only": True,
        "matched_columns_count": matched_count,
        "unmatched_required_columns": missing_required,
        "unit_granularity_reminder": (
            "请作者逐列核对字段含义、每行观测单位与量纲（如 log2FC vs foldChange、padj vs p_val），"
            "严禁按列名相似猜列、换算单位或静默聚合；未匹配或重复/无表头的必需列保持 null 待作者显式填写。"
        ),
        "tables": tables_draft,
    }


def _evidence_state_for_page(config: Config, page: Path, prof: str, *, verified_ok: bool) -> str:
    if prof == "light":
        st = assets_state(config, page)
        if st.get("state") == "not_downloaded":
            return "not_checked_in_light_checkout"
    return "verified" if verified_ok else "not_verified"


def _intent_tokens(intent: str) -> set[str]:
    return {tok for tok in re.findall(r"[a-z0-9]+|[\u4e00-\u9fff]+", (intent or "").casefold()) if len(tok) >= 2}


def _collect_scenario_preconditions(
    config: Config,
    candidate_method_ids: list[str],
    intent: str,
) -> tuple[dict[str, list[str]], list[dict[str, Any]]]:
    """Collect `scenarios/*.md` `steps[].preconditions` scoped to intent-matched scenarios.

    When one or more scenarios match `intent` (by title/keywords/summary/step), preconditions
    are strictly scoped to those relevant scenarios so unrelated scenarios sharing a broad
    `method_id` never bleed across topics. Falls back to `candidate_method_ids` matching only
    when no scenario matches `intent`.
    """
    candidate_set = {str(mid) for mid in candidate_method_ids if mid}
    intent_cf = (intent or "").casefold().strip()
    tokens = _intent_tokens(intent)
    relevant_by_method: dict[str, list[str]] = {}
    relevant_direct: list[dict[str, Any]] = []
    relevant_other: list[dict[str, Any]] = []
    fallback_by_method: dict[str, list[str]] = {}
    fallback_entries: list[dict[str, Any]] = []

    def _haystack(*parts: Any) -> str:
        return " ".join(str(p) for p in parts if p).casefold()

    def _add_by_method(target: dict[str, list[str]], mid: str, items: list[str]) -> None:
        bucket = target.setdefault(mid, [])
        for item in items:
            if item not in bucket:
                bucket.append(item)

    for spath, smeta in readable_pages(config.wiki_root):
        if smeta.get("type") != "scenario" or smeta.get("status") == "archived":
            continue
        steps = smeta.get("steps")
        if not isinstance(steps, list):
            continue
        scenario_terms = [
            str(term).strip().casefold()
            for term in [spath.stem, smeta.get("title"), *(smeta.get("keywords") or [])]
            if isinstance(term, str) and len(term.strip()) >= 2
        ]
        scenario_text = _haystack(
            spath.stem, smeta.get("title"), smeta.get("summary"),
            " ".join(smeta.get("keywords") or []),
        )
        scenario_hit = bool(tokens) and (
            any(tok in scenario_text for tok in tokens)
            or any(term in intent_cf for term in scenario_terms)
        )

        step_rows: list[tuple[dict[str, Any], str | None, list[str], bool, bool]] = []
        any_step_hit = False
        for st in steps:
            if not isinstance(st, dict):
                continue
            raw_pre = st.get("preconditions")
            if not isinstance(raw_pre, list):
                continue
            clean_pre = [str(p).strip() for p in raw_pre if isinstance(p, str) and p.strip()]
            if not clean_pre:
                continue
            canonical_mid: str | None = None
            raw_mid = st.get("method_id")
            if isinstance(raw_mid, str) and raw_mid.strip():
                mpage = resolve_page_ref(config.wiki_root, raw_mid.strip(), expected_type="method")
                canonical_mid = mpage.stem if mpage is not None else raw_mid.strip()
            direct = canonical_mid is not None and canonical_mid in candidate_set
            step_text = _haystack(st.get("id"), st.get("title"), st.get("when"))
            step_hit = bool(tokens) and any(tok in step_text for tok in tokens)
            if step_hit:
                any_step_hit = True
            step_rows.append((st, canonical_mid, clean_pre, direct, step_hit))

        if not step_rows:
            continue
        scenario_relevant = scenario_hit or any_step_hit
        for st, canonical_mid, clean_pre, direct, step_hit in step_rows:
            entry = {
                "scenario": spath.stem,
                "scenario_title": smeta.get("title") or spath.stem,
                "step_id": str(st.get("id") or st.get("step") or ""),
                "step_title": str(st.get("title") or ""),
                "method_id": canonical_mid,
                "preconditions": clean_pre,
            }
            if scenario_relevant:
                if scenario_hit or step_hit:
                    if direct and canonical_mid:
                        _add_by_method(relevant_by_method, canonical_mid, clean_pre)
                        relevant_direct.append(entry)
                    else:
                        relevant_other.append(entry)
            elif direct and canonical_mid:
                _add_by_method(fallback_by_method, canonical_mid, clean_pre)
                fallback_entries.append(entry)

    if relevant_direct or relevant_other:
        return relevant_by_method, (relevant_direct + relevant_other)[:8]
    return fallback_by_method, fallback_entries[:8]


def _route_analyze(
    config: Config,
    *,
    intent: str,
    sniffed: dict[str, Any] | None,
    project_id: str | None,
    project_root: Path | None,
    method_id: str | None,
    limit: int,
    prof: str,
) -> dict[str, Any]:
    col_csv = ",".join(c["name"] for c in sniffed["columns"] if c.get("bindable", True)) if sniffed else None
    # Score the full ready-method pool before slicing so BM25 re-ranking sees every hit.
    verified_raw = suggest_methods(config, query=intent, columns=col_csv or None, limit=max(limit * 10, 100))
    disc_raw = discover_methods(config, query=intent, limit=max(limit * 10, 100))
    bm25_by_id = _bm25_scores_by_id(config, intent, kind="method", limit=max(limit * 10, 100))

    verified_candidates: list[dict[str, Any]] = []
    verified_ids: set[str] = set()
    for item in verified_raw:
        mid = str(item.get("id") or "")
        verified_ids.add(mid)
        mpage = config.wiki_root / str(item.get("page") or f"methods/{mid}.md")
        impls = item.get("implementations") or []
        ev_state = _evidence_state_for_page(config, mpage, prof, verified_ok=bool(impls))
        score = item.get("score")
        reasons = list(item.get("reasons") or [])
        bm25_rec = bm25_by_id.get(mid)
        bm25_score = float(bm25_rec.get("score") or 0.0) if bm25_rec else 0.0
        if bm25_score > 0:
            col_points = 0.0
            if col_csv:
                try:
                    col_points = float(column_score(item.get("input_requirements") or {}, col_csv)[0])
                except (WikiError, TypeError, KeyError, AttributeError):
                    col_points = 0.0
            score = round(bm25_score + col_points, 4)
            merged: list[str] = []
            for why in (bm25_rec.get("why") or []) + reasons:
                if why not in merged:
                    merged.append(why)
            reasons = merged
        verified_candidates.append({
            "id": mid,
            "title": item.get("title"),
            "page": item.get("page"),
            "status": item.get("status"),
            "score": score,
            "reasons": reasons,
            "method_kind": item.get("method_kind"),
            "applicable": item.get("applicable") or "",
            "not_applicable": item.get("not_applicable") or "",
            "inputs": item.get("inputs") or [],
            "outputs": item.get("outputs") or [],
            "verified_implementations": [im.get("id") for im in impls if isinstance(im, dict)],
            "evidence_state": ev_state,
            "executable": ev_state == "verified" or (prof == "full" and item.get("status") == "ready"),
        })

    # Analysis families outrank workflow/technical context pages at equal relevance.
    verified_candidates.sort(key=lambda cand: (
        cand.get("method_kind") in ("workflow", "technical"),
        -float(cand.get("score") or 0.0),
        str(cand.get("title") or ""),
        str(cand.get("id") or ""),
    ))
    verified_candidates = verified_candidates[:limit]

    candidate_ids = [c["id"] for c in verified_candidates] + ([method_id] if method_id else [])
    by_method, matched_entries = _collect_scenario_preconditions(config, candidate_ids, intent)
    for cand in verified_candidates:
        cand["preconditions"] = by_method.get(cand["id"], [])

    scored_opportunity: list[tuple[float, dict[str, Any]]] = []
    for cand in disc_raw.get("candidates") or []:
        cid = str(cand.get("id") or "")
        if cid in verified_ids and cand.get("executable"):
            continue
        reasons = list(cand.get("reasons") or [])
        bm25_rec = bm25_by_id.get(cid)
        bm25_score = float(bm25_rec.get("score") or 0.0) if bm25_rec else 0.0
        if bm25_score > 0:
            merged = []
            for why in (bm25_rec.get("why") or []) + reasons:
                if why not in merged:
                    merged.append(why)
            reasons = merged
        score = bm25_score if bm25_score > 0 else float(cand.get("score") or 0.0)
        scored_opportunity.append((score, {
            "id": cid,
            "title": cand.get("title"),
            "page": cand.get("page"),
            "status": cand.get("status"),
            "executable": False,
            "evidence_state": "not_checked_in_light_checkout" if prof == "light" else "opportunity_only",
            "gaps": cand.get("gaps") or [],
            "reasons": reasons,
        }))
    scored_opportunity.sort(key=lambda pair: (
        -pair[0], str(pair[1].get("title") or ""), str(pair[1].get("id") or "")))
    opportunity_candidates = [cand for _, cand in scored_opportunity[:limit]]

    context_pack_summary = None
    pack_methods = [method_id] if method_id else ([verified_candidates[0]["id"]] if verified_candidates else None)
    if any((project_id, pack_methods, project_root)):
        try:
            pack = build_context_pack(
                config,
                project_id=project_id,
                method_ids=pack_methods,
                project_root=project_root,
                max_chars=2400,
            )
            context_pack_summary = {
                "included": pack["included"],
                "char_count": pack["char_count"],
                "truncated": pack["truncated"],
                "markdown": pack["markdown"],
            }
        except WikiError:
            context_pack_summary = None

    actions: list[dict[str, Any]] = []
    for cand in verified_candidates[:limit]:
        cid = cand["id"]
        actions.append({"label": f"查看方法详情与适用边界 ({cid})", "argv": ["rwiki", "show", cid], "requires_author_choice": False})
        if cand["evidence_state"] == "not_checked_in_light_checkout":
            actions.append({"label": f"轻量检出需先拉取条目资产 ({cid})", "argv": ["rwiki", "assets", "fetch", cid], "requires_author_choice": True})
        actions.append({"label": f"作者选定后复制到课题目录 ({cid})", "argv": ["rwiki", "use", cid, "--project", "<课题目录>"], "requires_author_choice": True})
    if project_id:
        actions.append({
            "label": "获得作者授权后登记课题步进卡",
            "argv": ["rwiki", "project", "add-step", project_id, "--title", "<步骤标题>"],
            "requires_author_choice": True,
        })

    return {
        "verified_candidates": verified_candidates,
        "opportunity_candidates": opportunity_candidates,
        "opportunity_note": "opportunity_candidates 仅为未验证/缺分支研究机会，不可直接当作可执行推荐。",
        "scenario_preconditions": matched_entries,
        "context_pack": context_pack_summary,
        "author_gates": [
            "推荐前必核对方法页的「适用 / 不适用 / 输入」与课题数据观测单位、量纲和统计前提",
            "请作者在 verified_candidates 与实现分支中选定 1 套方案，再执行 rwiki use",
            "若涉及新装 R/Python 包，先整理缺失包清单交作者按批次批准后再安装至 Wiki 专用环境",
        ],
        "actions": actions,
    }


def _route_plot(
    config: Config,
    *,
    intent: str,
    sniffed: dict[str, Any] | None,
    method_id: str | None,
    limit: int,
    prof: str,
) -> dict[str, Any]:
    col_names = [c["name"] for c in sniffed["columns"] if c.get("bindable", True)] if sniffed else []
    col_csv = ",".join(col_names) if col_names else None
    chart_types = _infer_chart_types_from_intent(intent)

    raw_hits = suggest(config, chart_types, col_csv, intent, max(limit * 5, 25))
    hit_by_id = {str(h.get("id") or ""): h for h in raw_hits if h.get("kind") == "template"}
    bm25_by_id = _bm25_scores_by_id(config, intent, kind="template", limit=max(limit * 10, 60))

    slot_members: dict[tuple[str, str], list[dict[str, Any]]] = {}
    tpl_meta_by_id: dict[str, tuple[Path, dict[str, Any]]] = {}
    for path, meta in readable_pages(config.wiki_root):
        if meta.get("type") != "template" or meta.get("status") == "archived":
            continue
        tid = str(meta.get("id") or path.stem)
        tpl_meta_by_id[tid] = (path, meta)
        pm = str(meta.get("primary_method") or "").strip()
        cts = meta.get("chart_types") if isinstance(meta.get("chart_types"), list) else []
        ct0 = str(cts[0]).strip() if cts else ""
        if pm and ct0:
            is_ready = ready_for_use(config, path, meta)
            slot_members.setdefault((pm, ct0), []).append({
                "id": tid,
                "title": meta.get("title") or tid,
                "status": meta.get("status"),
                "ready_for_use": is_ready,
                "style_tier": str(meta.get("style_tier") or "default"),
                "journal_style": str(meta.get("journal_style") or ""),
                "craft_tier": str(meta.get("craft_tier") or "standard"),
                "evidence_state": _evidence_state_for_page(
                    config, path, prof, verified_ok=replay_available(path.with_suffix(""))
                ),
            })

    for members in slot_members.values():
        members.sort(
            key=lambda m: (
                m["style_tier"] != "default",
                not m["ready_for_use"],
                craft_tier_rank(m.get("craft_tier")),
                m["id"],
            )
        )

    canonical_method: str | None = None
    if method_id:
        mpage = resolve_page_ref(config.wiki_root, method_id, expected_type="method")
        canonical_method = mpage.stem if mpage is not None else method_id

    # Unified candidate pool: suggest template hits UNION bm25 template hits.
    candidate_ids: list[str] = []
    seen_tid: set[str] = set()
    for hit in raw_hits:
        if hit.get("kind") != "template":
            continue
        tid = str(hit.get("id") or "")
        if tid and tid not in seen_tid and tid in tpl_meta_by_id:
            seen_tid.add(tid)
            candidate_ids.append(tid)
    for tid in bm25_by_id:
        if tid in seen_tid or tid not in tpl_meta_by_id:
            continue
        bpath, bmeta = tpl_meta_by_id[tid]
        try:
            if not ready_for_use(config, bpath, bmeta):
                continue
        except (WikiError, OSError):
            continue
        seen_tid.add(tid)
        candidate_ids.append(tid)

    def _tables_for(tid: str, tpage: Path, suggest_hit: dict[str, Any] | None) -> dict[str, Any] | None:
        tables = suggest_hit.get("tables") if isinstance(suggest_hit, dict) else None
        if isinstance(tables, dict):
            return tables
        try:
            return load_spec(tpage.with_suffix(""))["tables"]
        except WikiError:
            return None

    scored_candidates: list[dict[str, Any]] = []
    for tid in candidate_ids:
        tpage, tmeta = tpl_meta_by_id[tid]
        suggest_hit = hit_by_id.get(tid)
        bm25_rec = bm25_by_id.get(tid)
        bm25_score = float(bm25_rec.get("score") or 0.0) if bm25_rec else 0.0
        t_chart = tmeta.get("chart_types") if isinstance(tmeta.get("chart_types"), list) else []
        matched_cts = [ct for ct in dict.fromkeys(t_chart) if ct in set(chart_types)]
        chart_bonus = min(4.5, 3.0 * len(matched_cts))
        col_bonus = 0.0
        col_reasons: list[str] = []
        if col_csv:
            tables = _tables_for(tid, tpage, suggest_hit)
            if isinstance(tables, dict):
                try:
                    points, col_reasons = column_score(tables, col_csv)
                    col_bonus = float(points) * 1.5
                except WikiError:
                    col_bonus, col_reasons = 0.0, []
        if bm25_score > 0:
            base_relevance = bm25_score + chart_bonus + col_bonus
        else:
            # Empty-intent/data-only routing and monkeypatched-suggest tests keep legacy scores.
            base_relevance = float(suggest_hit.get("score") or 0.0) if suggest_hit else 0.0
        craft_tier = str(tmeta.get("craft_tier") or "standard").strip()
        style_tier = str(tmeta.get("style_tier") or "default")
        final_score = float(base_relevance)
        if base_relevance > 0:
            craft_mult = {"gold": 1.12, "standard": 1.0, "legacy": 0.90}.get(craft_tier, 1.0)
            style_mult = 1.03 if style_tier == "default" else 1.0
            final_score = round(base_relevance * craft_mult * style_mult, 4)
        reasons: list[str] = []
        if bm25_rec:
            reasons.extend(bm25_rec.get("why") or [])
        reasons.extend(f"图型匹配：{ct}" for ct in matched_cts)
        if suggest_hit:
            reasons.extend(suggest_hit.get("reasons") or [])
        reasons.extend(col_reasons)
        if craft_tier == "gold":
            reasons.append(f"工艺分级：{craft_tier}")
        reasons = list(dict.fromkeys(reasons))
        scored_candidates.append({
            "id": tid, "page": tpage, "meta": tmeta,
            "final_score": final_score, "reasons": reasons,
        })

    scored_candidates.sort(key=lambda cand: (
        -cand["final_score"],
        str(cand["meta"].get("status") or "") != "ready",
        str(cand["meta"].get("style_tier") or "default") != "default",
        craft_tier_rank(cand["meta"].get("craft_tier")),
        cand["id"],
    ))
    cand_by_id = {cand["id"]: cand for cand in scored_candidates}

    slots: list[dict[str, Any]] = []
    seen_slots: set[str] = set()
    actions: list[dict[str, Any]] = []

    for cand in scored_candidates:
        tid = cand["id"]
        tpage, tmeta = cand["page"], cand["meta"]
        pm = str(tmeta.get("primary_method") or "").strip()
        if canonical_method and pm and pm != canonical_method:
            continue
        cts = tmeta.get("chart_types") if isinstance(tmeta.get("chart_types"), list) else []
        ct0 = str(cts[0]).strip() if cts else ""
        slot_key = f"{pm or 'unmapped'}::{ct0 or tid}"
        if slot_key in seen_slots:
            continue
        seen_slots.add(slot_key)

        members = slot_members.get((pm, ct0), []) if (pm and ct0) else []
        # M7: Promote default member ONLY if it ALSO passed ready_for_use! Never downgrade a ready hit to draft!
        eligible_default = next(
            (m for m in members if m["style_tier"] == "default" and m["ready_for_use"]),
            None,
        )
        lead_id = eligible_default["id"] if eligible_default else tid
        lead_page, lead_meta = tpl_meta_by_id.get(lead_id, (tpage, tmeta))
        lead_cand = cand_by_id.get(lead_id)
        if lead_cand is not None:
            lead_score, lead_reasons = lead_cand["final_score"], lead_cand["reasons"]
        elif hit_by_id.get(lead_id) is not None:
            lead_suggest = hit_by_id[lead_id]
            lead_score, lead_reasons = lead_suggest.get("score"), lead_suggest.get("reasons") or []
        else:
            lead_score, lead_reasons = cand["final_score"], cand["reasons"]
        variants = sorted(
            (m for m in members if m["id"] != lead_id),
            key=lambda m: (not m["ready_for_use"], craft_tier_rank(m.get("craft_tier")), m["id"]),
        )

        lead_ev = _evidence_state_for_page(
            config, lead_page, prof, verified_ok=replay_available(lead_page.with_suffix(""))
        )
        bindings_draft = None
        try:
            spec = load_spec(lead_page.with_suffix(""))
            if sniffed is not None:
                bindings_draft = _exact_bindings_draft(spec, sniffed)
        except WikiError:
            bindings_draft = None

        slots.append({
            "slot": slot_key,
            "primary_method": pm or None,
            "chart_type": ct0 or None,
            "default_template": {
                "id": lead_id,
                "title": lead_meta.get("title") or lead_id,
                "status": lead_meta.get("status"),
                "page": f"templates/{lead_id}.md",
                "preview": f"templates/{lead_id}/preview.png",
                "journal_style": str(lead_meta.get("journal_style") or ""),
                "style_tier": str(lead_meta.get("style_tier") or "default"),
                "craft_tier": str(lead_meta.get("craft_tier") or "standard"),
                "evidence_state": lead_ev,
                "score": lead_score,
                "reasons": lead_reasons,
            },
            "variants_count": len(variants),
            "variants": variants,
            "bindings_draft": bindings_draft,
        })

        actions.append({"label": f"查看主推模板说明与输入契约 ({lead_id})", "argv": ["rwiki", "show", lead_id], "requires_author_choice": False})
        if lead_ev == "not_checked_in_light_checkout":
            actions.append({"label": f"轻量检出需先拉取模板资产 ({lead_id})", "argv": ["rwiki", "assets", "fetch", lead_id], "requires_author_choice": True})
        else:
            actions.append({"label": f"作者选定画风后复制到课题目录 ({lead_id})", "argv": ["rwiki", "use", lead_id, "--project", "<课题目录>"], "requires_author_choice": True})
            actions.append({
                "label": f"作者确认 bindings.json 后渲染出图 ({lead_id})",
                "argv": ["rwiki", "render", lead_id, "--data", "<数据目录>", "--out", "<输出目录>", "--bindings", "<bindings.json>"],
                "requires_author_choice": True,
            })
        if len(slots) >= limit:
            break

    return {
        "inferred_chart_types": chart_types,
        "slots": slots,
        "author_gates": [
            "请作者在 default 与可选顶刊 variant 画风中确认目标模板",
            "请作者逐列核对 bindings_draft（精确同名仅作初稿，未知或重复/无表头列为 null），确认单位、量纲与每行粒度，严禁猜列",
            "渲染成图后必须目视检查标签、图例与坐标轴无截断碰撞",
        ],
        "actions": actions,
    }


def _route_closeout(
    config: Config,
    *,
    project_id: str | None,
    project_root: Path | None,
    since_days: int,
) -> dict[str, Any]:
    local_state = None
    if project_root is not None:
        local_state = _load_local_state(Path(project_root))

    wiki_project = None
    project_warning = None
    if project_id:
        try:
            proj = get_project(config, project_id)
            wiki_project = {
                "id": proj["id"],
                "title": proj["title"],
                "steps_count": len(proj.get("steps") or []),
            }
        except WikiError as exc:
            project_warning = str(exc)

    dream_report = consolidate_memory(
        config,
        since_days=since_days,
        project_roots=[Path(project_root)] if project_root is not None else None,
    )

    # L1: Preserve --project-root placeholder when local project_root was scanned
    dream_argv = ["rwiki", "dream", "--since-days", str(since_days)]
    if project_root is not None:
        dream_argv.extend(["--project-root", "<课题目录>"])

    actions: list[dict[str, Any]] = [
        {"label": "查看离线记忆巩固提案（只读）", "argv": dream_argv, "requires_author_choice": False},
    ]
    if project_id:
        actions.append({
            "label": "经作者授权后向课题步进卡追加总结步骤",
            "argv": ["rwiki", "project", "add-step", project_id, "--title", "<阶段收尾标题>"],
            "requires_author_choice": True,
        })
    actions.append({
        "label": "经作者授权后登记绘图模板使用记录",
        "argv": ["rwiki", "record-use", "<模板id>", "--project", project_id or "<课题slug>", "--title", "<标题>", "--output", "<成图路径>"],
        "requires_author_choice": True,
    })
    actions.append({
        "label": "经作者授权后登记分析方法使用记录",
        "argv": ["rwiki", "record-method-use", "--method", "<方法id>", "--project", project_id or "<课题slug>", "--title", "<标题>", "--project-root", "<课题目录>", "--run", "<run_id>"],
        "requires_author_choice": True,
    })

    return {
        "wiki_project": wiki_project,
        "project_warning": project_warning,
        "local_state_summary": {
            "has_summary": bool(local_state and local_state.get("summary")),
            "accepted_lessons_count": len((local_state or {}).get("accepted_lessons") or []),
            "warnings": (local_state or {}).get("warnings") or [],
        } if local_state is not None else None,
        "dream_summary": {
            "since_days": since_days,
            "proposals_count": len(dream_report.get("proposals") or []),
            "proposals": (dream_report.get("proposals") or [])[:8],
            "metrics": dream_report.get("metrics") or {},
        },
        "author_authorization_checklist": [
            "本路由严格只读，绝不自动写入正式 Wiki 或修改 <!-- user:start --> 作者区块",
            "请作者审阅上述提案与本地 _project/lessons，明确授权需要回写正式 Wiki 的条目",
            "仅对作者批准的条目依次运行 record-use / record-method-use / project add-step 并 save",
        ],
        "actions": actions,
    }


def route_flow(
    config: Config,
    *,
    mode: str = "auto",
    intent: str = "",
    data_path: Path | None = None,
    encoding: str | None = None,
    has_header: bool | None = None,
    project_id: str | None = None,
    project_root: Path | None = None,
    method_id: str | None = None,
    limit: int = 3,
    since_days: int = 30,
) -> dict[str, Any]:
    """Strictly read-only anti-skip agent workflow router compatible with light & full checkouts."""
    clean_mode = (mode or "auto").strip().lower()
    if clean_mode not in ("auto", "analyze", "plot", "closeout"):
        raise WikiError(f"--mode 必须为 auto / analyze / plot / closeout（收到: {mode!r}）")
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1 or limit > MAX_LIMIT:
        raise WikiError(f"--limit 必须为 1 到 {MAX_LIMIT} 之间的整数")
    if isinstance(since_days, bool) or not isinstance(since_days, int) or since_days < 1 or since_days > MAX_SINCE_DAYS:
        raise WikiError(f"--since-days 必须为 1 到 {MAX_SINCE_DAYS} 之间的整数")

    clean_intent = (intent or "").strip()
    clean_project_id = project_id.strip() if isinstance(project_id, str) and project_id.strip() else None
    clean_method_id = method_id.strip() if isinstance(method_id, str) and method_id.strip() else None

    # M8: Classify intent FIRST before reading data_path so ambiguous/empty requests stop cleanly without touching disk!
    resolved_mode: str | None = clean_mode
    intent_hits: dict[str, list[str]] = {}
    if clean_mode == "auto":
        resolved_mode, intent_hits = _classify_intent(clean_intent)
        if resolved_mode is None:
            return {
                "schema_version": 1,
                "read_only": True,
                "checkout_profile": checkout_profile(config),
                "requested_mode": "auto",
                "resolved_mode": None,
                "needs_clarification": True,
                "clarification_question": (
                    "当前需求意图不够明确或同时涵盖多种工作流（分析选型 / 出图套模 / 课题收尾），"
                    "请明确选择一种模式：analyze（选分析方法）、plot（选绘图模板与画风）或 closeout（课题收尾复盘）。"
                ),
                "intent_signals": intent_hits,
                "table_schema": None,
                "actions": [],
            }

    prof = checkout_profile(config)
    with read_session():
        sniffed: dict[str, Any] | None = None
        if data_path is not None:
            sniffed = sniff_table_safe(
                Path(data_path),
                encoding=encoding,
                project_root=project_root,
                has_header=has_header,
                wiki_root=config.wiki_root,
            )

        if resolved_mode == "analyze":
            payload = _route_analyze(
                config,
                intent=clean_intent,
                sniffed=sniffed,
                project_id=clean_project_id,
                project_root=project_root,
                method_id=clean_method_id,
                limit=limit,
                prof=prof,
            )
        elif resolved_mode == "plot":
            payload = _route_plot(
                config,
                intent=clean_intent,
                sniffed=sniffed,
                method_id=clean_method_id,
                limit=limit,
                prof=prof,
            )
        else:
            payload = _route_closeout(
                config,
                project_id=clean_project_id,
                project_root=project_root,
                since_days=since_days,
            )

    return {
        "schema_version": 1,
        "read_only": True,
        "checkout_profile": prof,
        "requested_mode": clean_mode,
        "resolved_mode": resolved_mode,
        "needs_clarification": False,
        "project_id": clean_project_id,
        "project_root_name": (Path(project_root).name or "project") if project_root is not None else None,
        "table_schema": sniffed,
        **payload,
    }
