"""Static dependency extraction and multi-environment `deps_check` for paper replication."""
from __future__ import annotations

import ast
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from .adapters import BASE_PACKAGES as R_BASE_PACKAGES
from .confine import confined
from .config import Config
from .errors import WikiError
from .method_verify import _assert_no_reparse_in_chain, _sanitize_text
from .paper import _load_paper, _paper_lock

_R_EXTS = frozenset({".r", ".rmd", ".qmd"})
_PY_EXTS = frozenset({".py"})
_KNOWN_MENTION_PKGS = (
    "Seurat", "Scanpy", "WGCNA", "hdWGCNA", "DESeq2", "edgeR", "limma", "clusterProfiler",
    "CellChat", "CellPhoneDB", "NicheNet", "Monocle", "Monocle2", "Monocle3", "slingshot",
    "scVelo", "Harmony", "RCTD", "cell2location", "SPOTlight", "PROGENy", "scMetabolism",
    "AUCell", "ComplexHeatmap", "circlize", "patchwork", "ggplot2", "GseaVis", "ggradar",
    "UpSetR", "ggVennDiagram", "ggtern", "ggh4x", "scRNAtoolVis", "ggridges", "irGSEA",
)

_PY_PROBE_SCRIPT = (
    "import importlib.metadata as md, importlib.util as iu, json, sys\n"
    "req = json.loads(sys.stdin.read() or '[]')\n"
    "dists = {}\n"
    "for d in md.distributions():\n"
    "    name = d.metadata['Name'] if d.metadata and 'Name' in d.metadata else None\n"
    "    if name:\n"
    "        dists[name.lower()] = {'name': name, 'version': d.version or ''}\n"
    "pkg_map = {k: list(v) for k, v in md.packages_distributions().items()}\n"
    "specs = {}\n"
    "for mod in req:\n"
    "    try:\n"
    "        specs[mod] = iu.find_spec(mod) is not None\n"
    "    except Exception:\n"
    "        specs[mod] = False\n"
    "out = {\n"
    "    'version': sys.version.splitlines()[0],\n"
    "    'stdlib': sorted(getattr(sys, 'stdlib_module_names', set())),\n"
    "    'packages_distributions': pkg_map,\n"
    "    'distributions': dists,\n"
    "    'specs': specs,\n"
    "}\n"
    "print(json.dumps(out, ensure_ascii=False))\n"
)


def _tokenize_r_code(text: str) -> list[tuple[str, str]]:
    """Minimal R lexer yielding ('ident'|'str'|'sym', value) while completely ignoring # comments."""
    tokens: list[tuple[str, str]] = []
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if ch == "#":
            while i < n and text[i] != "\n":
                i += 1
            continue
        if ch.isspace():
            i += 1
            continue
        if ch in ('"', "'"):
            q = ch
            i += 1
            buf: list[str] = []
            while i < n and text[i] != q:
                if text[i] == "\\" and i + 1 < n:
                    buf.append(text[i + 1])
                    i += 2
                else:
                    buf.append(text[i])
                    i += 1
            if i < n:
                i += 1
            tokens.append(("str", "".join(buf)))
            continue
        if ch.isalpha() or ch == ".":
            start = i
            while i < n and (text[i].isalnum() or text[i] in (".", "_")):
                i += 1
            tokens.append(("ident", text[start:i]))
            continue
        if text.startswith(":::", i):
            tokens.append(("sym", ":::"))
            i += 3
            continue
        if text.startswith("::", i):
            tokens.append(("sym", "::"))
            i += 2
            continue
        if text.startswith("<-", i):
            tokens.append(("sym", "<-"))
            i += 2
            continue
        tokens.append(("sym", ch))
        i += 1
    return tokens


def _parse_r_call_args(toks: list[tuple[str, str]], open_idx: int) -> list[list[tuple[str, str]]]:
    """Split top-level comma-separated arguments inside a `(...)` call starting at `open_idx`."""
    args: list[list[tuple[str, str]]] = []
    cur: list[tuple[str, str]] = []
    depth = 1
    j = open_idx + 1
    n = len(toks)
    while j < n and depth > 0:
        tok = toks[j]
        if tok == ("sym", "("):
            depth += 1
            cur.append(tok)
        elif tok == ("sym", ")"):
            depth -= 1
            if depth == 0:
                if cur:
                    args.append(cur)
                break
            cur.append(tok)
        elif tok == ("sym", ",") and depth == 1:
            args.append(cur)
            cur = []
        else:
            cur.append(tok)
        j += 1
    return args


def _extract_r_packages_static_split(text: str) -> tuple[set[str], set[str]]:
    """Token-aware R dependency extraction returning `(required_pkgs, optional_pkgs)`.

    `requireNamespace("pkg", quietly = TRUE)` (or `quietly = T`) is classified as an optional
    hint rather than a mandatory requirement, while `library(pkg)`, `require(pkg)`, `pkg::fn`,
    and `requireNamespace("pkg")` without `quietly=TRUE` remain mandatory.
    """
    pkgs: set[str] = set()
    optional: set[str] = set()
    toks = _tokenize_r_code(text)
    n = len(toks)
    for i, (kind, val) in enumerate(toks):
        # 1. library(pkg) / require("pkg") / requireNamespace("pkg", ...) — ONLY real code-level call sites!
        if kind == "ident" and val in ("library", "require", "requireNamespace"):
            if i + 1 < n and toks[i + 1] == ("sym", "("):
                pkg_name: str | None = None
                is_quiet = False
                for arg in _parse_r_call_args(toks, i + 1):
                    if not arg:
                        continue
                    if len(arg) >= 3 and arg[0] == ("ident", "package") and arg[1] == ("sym", "="):
                        if arg[2][0] in ("ident", "str") and re.fullmatch(r"[A-Za-z][A-Za-z0-9.]*", arg[2][1]):
                            pkg_name = arg[2][1]
                    elif len(arg) >= 3 and arg[0] == ("ident", "quietly") and arg[1] == ("sym", "="):
                        if arg[2] in (("ident", "TRUE"), ("ident", "T")):
                            is_quiet = True
                    elif pkg_name is None and not (len(arg) >= 2 and arg[1] == ("sym", "=")):
                        if arg[0][0] in ("ident", "str") and re.fullmatch(r"[A-Za-z][A-Za-z0-9.]*", arg[0][1]):
                            pkg_name = arg[0][1]
                if pkg_name:
                    if val == "requireNamespace" and is_quiet:
                        optional.add(pkg_name)
                    else:
                        pkgs.add(pkg_name)
        # 2. pkg::func / pkg:::func — ONLY code-level ident :: ident!
        elif kind == "sym" and val in ("::", ":::") and i >= 1 and i + 1 < n:
            prev_k, prev_v = toks[i - 1]
            next_k, _ = toks[i + 1]
            if prev_k == "ident" and next_k == "ident" and re.fullmatch(r"[A-Za-z][A-Za-z0-9.]*", prev_v):
                pkgs.add(prev_v)
        # 3. *_packages <- c("pkg1", "pkg2")
        elif kind == "ident" and val.endswith("_packages") and i + 4 < n:
            if toks[i + 1] == ("sym", "<-") and toks[i + 2] == ("ident", "c") and toks[i + 3] == ("sym", "("):
                j = i + 4
                depth = 1
                while j < n and depth > 0:
                    if toks[j] == ("sym", "("):
                        depth += 1
                    elif toks[j] == ("sym", ")"):
                        depth -= 1
                    elif depth == 1 and toks[j][0] == "str":
                        tok = toks[j][1].strip()
                        if "/" in tok:
                            tok = tok.rsplit("/", 1)[-1]
                        if re.fullmatch(r"[A-Za-z][A-Za-z0-9.]+", tok):
                            pkgs.add(tok)
                    j += 1
    req_clean = {p for p in pkgs if p and p not in R_BASE_PACKAGES}
    opt_clean = {p for p in optional if p and p not in R_BASE_PACKAGES and p not in req_clean}
    return req_clean, opt_clean


def _extract_r_packages_static(text: str) -> set[str]:
    """Return mandatory static R package dependencies (backward-compatible single-set API)."""
    return _extract_r_packages_static_split(text)[0]


def _extract_py_imports_static(text: str) -> set[str]:
    mods: set[str] = set()
    try:
        tree = ast.parse(text)
    except SyntaxError:
        for m in re.finditer(r"^\s*(?:import|from)\s+([A-Za-z_][A-Za-z0-9_]*)", text, re.M):
            mods.add(m.group(1))
        return mods
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = (alias.name or "").split(".", 1)[0].strip()
                if top:
                    mods.add(top)
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module:
                top = node.module.split(".", 1)[0].strip()
                if top:
                    mods.add(top)
    return mods


def _collect_paper_dependencies(pdir: Path) -> dict[str, Any]:
    """Collect dependencies with true SSOT priority: src/runtime.json > src/ & upstream_repo/ static > mentions."""
    from .paper_workflow import canonical_digest, sha256_bytes_strict

    r_from_rt: set[str] = set()
    py_from_rt: set[str] = set()
    has_runtime_ssot = False
    sources_meta: list[dict[str, str]] = []
    input_hashes: dict[str, str] = {}

    # Priority 1: src/runtime.json (strict schema validation!)
    rt_path = pdir / "src" / "runtime.json"
    if os.path.lexists(rt_path):
        _assert_no_reparse_in_chain(rt_path, pdir, "src/runtime.json")
        if not confined(rt_path, pdir, pdir) or not rt_path.is_file():
            raise WikiError("src/runtime.json 非法或越界")
        input_hashes["src/runtime.json"] = sha256_bytes_strict(rt_path)
        try:
            rt = json.loads(rt_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            raise WikiError(f"src/runtime.json 解析失败: {type(exc).__name__}") from exc
        if not isinstance(rt, dict):
            raise WikiError("src/runtime.json 根节点必须为 JSON 对象")

        _RUNTIME_LANG_MAP = {"r": "r", "python": "python", "py": "python"}

        def _ingest_req(req_obj: Any, default_lang: str = "", *, context: str = "src/runtime.json") -> bool:
            declared_any = False
            if isinstance(req_obj, dict):
                declared_any = True
                for k, vals in req_obj.items():
                    kl = str(k).strip().lower()
                    if kl not in ("r", "r_packages", "python", "py", "python_packages"):
                        raise WikiError(
                            f"{context} required_packages 包含不支持的语言键: {k!r}（仅允许 R / Python）"
                        )
                    if not isinstance(vals, list):
                        raise WikiError(f"{context} required_packages.{k} 必须为字符串列表")
                    for p in vals:
                        if not isinstance(p, str) or not p.strip():
                            raise WikiError(f"{context} required_packages.{k} 包含非法包名")
                        if kl in ("r", "r_packages"):
                            r_from_rt.add(p.strip())
                        else:
                            py_from_rt.add(p.strip())
            elif isinstance(req_obj, list):
                # C11: List-form required_packages MUST declare a valid canonical language (never silently fall back to R!)
                canon_lang = _RUNTIME_LANG_MAP.get(default_lang.strip().lower())
                if not canon_lang:
                    raise WikiError(
                        f"{context} 使用列表形式 required_packages 时必须声明合法 language（仅允许 R / Python，收到: {default_lang!r}）"
                    )
                declared_any = True
                for p in req_obj:
                    if not isinstance(p, str) or not p.strip():
                        raise WikiError(f"{context} required_packages 包含非法包名")
                    if canon_lang == "python":
                        py_from_rt.add(p.strip())
                    else:
                        r_from_rt.add(p.strip())
            elif req_obj is not None:
                raise WikiError(f"{context} required_packages 必须为对象或列表")
            return declared_any

        top_lang = str(rt.get("language") or "").strip()
        if "required_packages" in rt:
            has_runtime_ssot = _ingest_req(rt.get("required_packages"), top_lang, context="src/runtime.json") or has_runtime_ssot
        for key, target_set in (("r_packages", r_from_rt), ("python_packages", py_from_rt)):
            if key in rt:
                vals = rt[key]
                if not isinstance(vals, list) or any(not isinstance(x, str) or not x.strip() for x in vals):
                    raise WikiError(f"src/runtime.json {key} 必须为非空字符串列表")
                target_set.update(x.strip() for x in vals)
                has_runtime_ssot = True
        if "implementations" in rt:
            if not isinstance(rt["implementations"], list):
                raise WikiError("src/runtime.json implementations 必须为列表")
            for idx, impl in enumerate(rt["implementations"]):
                if not isinstance(impl, dict):
                    raise WikiError(f"src/runtime.json implementations[{idx}] 必须为对象")
                if "required_packages" in impl:
                    impl_lang = str(impl.get("language") or "").strip()
                    has_runtime_ssot = _ingest_req(
                        impl.get("required_packages"),
                        impl_lang,
                        context=f"src/runtime.json implementations[{idx}]",
                    ) or has_runtime_ssot
        sources_meta.append({"source": "src/runtime.json", "priority": "1_ssot"})

    # Priority 2: Static scan of src/ and upstream_repo/
    r_static_src: set[str] = set()
    py_static_src: set[str] = set()
    r_static_up: set[str] = set()
    py_static_up: set[str] = set()
    r_optional_static: set[str] = set()
    local_py_stems: set[str] = set()
    code_files: list[tuple[str, str, Path]] = []

    for base_name in ("src", "upstream_repo"):
        base_dir = pdir / base_name
        if not base_dir.is_dir():
            continue
        for fp in sorted(base_dir.rglob("*")):
            if not fp.is_file() or ".git" in fp.parts:
                continue
            if not confined(fp, pdir, pdir):
                continue
            ext = fp.suffix.lower()
            if ext in _R_EXTS or ext in _PY_EXTS:
                rel = fp.relative_to(pdir).as_posix()
                code_files.append((base_name, rel, fp))
                if ext in _PY_EXTS:
                    local_py_stems.add(fp.stem)

    for base_name, rel, fp in code_files:
        input_hashes[rel] = sha256_bytes_strict(fp)
        text = fp.read_text(encoding="utf-8", errors="replace")
        ext = fp.suffix.lower()
        if ext in _R_EXTS:
            found_r, opt_r = _extract_r_packages_static_split(text)
            if found_r:
                (r_static_src if base_name == "src" else r_static_up).update(found_r)
            if opt_r:
                r_optional_static.update(opt_r)
            if found_r or opt_r:
                sources_meta.append({"source": rel, "priority": "2_static_r"})
        elif ext in _PY_EXTS:
            found_py = {m for m in _extract_py_imports_static(text) if m not in local_py_stems}
            if found_py:
                (py_static_src if base_name == "src" else py_static_up).update(found_py)
                sources_meta.append({"source": rel, "priority": "2_static_py"})

    # Honor SSOT priority:
    # - When src/runtime.json declares required packages, it + local src/ are authoritative;
    #   extra upstream_repo/ packages become optional_static_hints (do NOT block publish).
    # - When src/runtime.json does NOT declare packages, src/ + upstream_repo/ static scan are required.
    optional_static_hints: dict[str, list[str]] = {"r": [], "python": []}
    if has_runtime_ssot:
        r_required = r_from_rt | r_static_src
        py_required = py_from_rt | py_static_src
        optional_static_hints["r"] = sorted((r_static_up | r_optional_static) - r_required - R_BASE_PACKAGES)
        optional_static_hints["python"] = sorted(py_static_up - py_required)
    else:
        r_required = r_static_src | r_static_up
        py_required = py_static_src | py_static_up
        optional_static_hints["r"] = sorted(r_optional_static - r_required - R_BASE_PACKAGES)

    # Priority 3: Prose mentions (low-confidence informational only; NEVER triggers Gate 2)
    mentions: list[str] = []
    comp_path = pdir / "extracted" / "methods_computational.md"
    if comp_path.is_file() and confined(comp_path, pdir, pdir):
        comp_text = comp_path.read_text(encoding="utf-8", errors="replace")
        low = comp_text.casefold()
        for pkg in _KNOWN_MENTION_PKGS:
            if re.search(r"(?<![a-z0-9])" + re.escape(pkg.casefold()) + r"(?![a-z0-9])", low):
                mentions.append(pkg)

    r_required = {p for p in r_required if p and p not in R_BASE_PACKAGES}
    deps_inputs_digest = canonical_digest({
        "has_runtime_ssot": has_runtime_ssot,
        "input_hashes": input_hashes,
        "r_required": sorted(r_required),
        "python_required": sorted(py_required),
    })
    return {
        "has_runtime_ssot": has_runtime_ssot,
        "r_required": sorted(r_required),
        "python_required": sorted(py_required),
        "optional_static_hints": optional_static_hints,
        "sources": sources_meta,
        "mentions": sorted(set(mentions)),
        "deps_inputs_digest": deps_inputs_digest,
    }


def _probe_python_env(config: Config, required_mods: list[str] | None = None) -> dict[str, Any]:
    """Query bio/template Python environment in isolated mode (-I) with find_spec + packages_distributions."""
    exe = config.python_exe
    if not exe or not Path(exe).is_file():
        return {"ok": False, "error": "<python_exe> 不可用或不存在", "version": "", "stdlib": set(), "packages_distributions": {}, "distributions": {}, "specs": {}}
    try:
        proc = subprocess.run(
            [str(exe), "-I", "-c", _PY_PROBE_SCRIPT],
            input=json.dumps(list(required_mods or []), ensure_ascii=False),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            shell=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {"ok": False, "error": _sanitize_text(f"<python_exe> 探测失败: {exc}"), "version": "", "stdlib": set(), "packages_distributions": {}, "distributions": {}, "specs": {}}
    if proc.returncode != 0 or not proc.stdout.strip():
        return {
            "ok": False,
            "error": _sanitize_text(f"<python_exe> 探测返回非零 ({proc.returncode}): {proc.stderr.strip()[:200]}"),
            "version": "",
            "stdlib": set(),
            "packages_distributions": {},
            "distributions": {},
            "specs": {},
        }
    try:
        data = json.loads(proc.stdout)
    except ValueError as exc:
        return {"ok": False, "error": f"<python_exe> 探测输出非合法 JSON: {exc}", "version": "", "stdlib": set(), "packages_distributions": {}, "distributions": {}, "specs": {}}
    return {
        "ok": True,
        "error": "",
        "version": _sanitize_text(str(data.get("version") or "")),
        "stdlib": set(data.get("stdlib") or []),
        "packages_distributions": data.get("packages_distributions") or {},
        "distributions": data.get("distributions") or {},
        "specs": data.get("specs") or {},
    }


def _parse_r_description(desc_path: Path) -> tuple[str, str] | None:
    try:
        text = desc_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    pkg = ""
    ver = ""
    for line in text.splitlines():
        if line.startswith("Package:"):
            pkg = line.split(":", 1)[1].strip()
        elif line.startswith("Version:"):
            ver = line.split(":", 1)[1].strip()
        if pkg and ver:
            break
    return (pkg, ver) if (pkg and ver) else None


def _resolve_rscript_exe(config: Config) -> Path | None:
    raw = config.rscript_exe
    if raw is None:
        return None
    p = Path(raw)
    if p.is_file():
        return p
    found = shutil.which(str(raw))
    return Path(found) if found and Path(found).is_file() else None


def _probe_r_env_static(config: Config) -> dict[str, Any]:
    """Pure static read-only R package probe: validates R runner + BASE_PACKAGES + installed DESCRIPTION/Meta."""
    rscript = _resolve_rscript_exe(config)
    runner_ok = rscript is not None
    installed: dict[str, dict[str, str]] = {
        pkg: {"version": "base", "lib": "r_base"} for pkg in sorted(R_BASE_PACKAGES)
    }
    scanned_libs: list[dict[str, Any]] = []
    lib_errors: list[str] = []

    candidate_dirs: list[tuple[str, Path]] = []
    if rscript is not None:
        seen_sys: set[str] = set()
        for parent_idx in (1, 2):
            if len(rscript.parents) > parent_idx:
                sys_lib = rscript.parents[parent_idx] / "library"
                norm = os.path.normcase(str(sys_lib))
                if sys_lib.is_dir() and norm not in seen_sys:
                    seen_sys.add(norm)
                    candidate_dirs.append(("<r_sys_lib>", sys_lib))

    for idx, lib_path in enumerate(config.r_libs or ()):
        lp = Path(lib_path)
        tag = f"<r_lib{idx}>"
        if lp.is_dir():
            candidate_dirs.append((tag, lp))
        else:
            lib_errors.append(f"{tag} 目录不存在")

    for tag, lib_dir in candidate_dirs:
        pkg_count = 0
        try:
            entries = sorted(lib_dir.iterdir())
        except OSError as exc:
            lib_errors.append(f"{tag} 不可读: {type(exc).__name__}")
            continue
        for entry in entries:
            if not entry.is_dir():
                continue
            desc = entry / "DESCRIPTION"
            if not desc.is_file():
                continue
            # B1: Require R CMD INSTALL installed-state artifact Meta/package.rds (rejects raw source trees!)
            if not (entry / "Meta" / "package.rds").is_file():
                continue
            parsed = _parse_r_description(desc)
            if parsed is None:
                continue
            pkg_name, pkg_ver = parsed
            installed[pkg_name] = {"version": pkg_ver, "lib": tag}
            pkg_count += 1
        scanned_libs.append({"tag": tag, "packages_found": pkg_count})

    return {
        "ok": runner_ok and not lib_errors,
        "runner_ok": runner_ok,
        "error": "" if runner_ok else "<rscript_exe> 不可用或未安装",
        "lib_errors": lib_errors,
        "installed": installed,
        "scanned_libs": scanned_libs,
    }


def deps_check(config: Config, paper_id: str, *, record: bool = False) -> dict[str, Any]:
    """Check paper R/Python dependencies read-only across configured Wiki runtime environments."""
    from .paper_workflow import _atomic_write_text, _now_iso, canonical_digest

    pdir, _meta = _load_paper(config, paper_id)
    collected = _collect_paper_dependencies(pdir)

    r_env = _probe_r_env_static(config) if collected["r_required"] else {
        "ok": True,
        "runner_ok": True,
        "error": "",
        "lib_errors": [],
        "installed": {},
        "scanned_libs": [],
    }
    py_env = _probe_python_env(config, collected["python_required"]) if collected["python_required"] else {
        "ok": True,
        "error": "",
        "version": "",
        "stdlib": set(),
        "packages_distributions": {},
        "distributions": {},
        "specs": {},
    }

    installed: list[dict[str, Any]] = []
    missing: list[dict[str, Any]] = []
    unknown: list[dict[str, Any]] = []

    for pkg in collected["r_required"]:
        if not r_env["runner_ok"]:
            unknown.append({"ecosystem": "r", "name": pkg, "key": f"r:{pkg}", "reason": r_env["error"]})
            continue
        hit = r_env["installed"].get(pkg)
        if hit:
            installed.append({"ecosystem": "r", "name": pkg, "version": hit["version"], "source": hit["lib"]})
        elif r_env["lib_errors"]:
            unknown.append({"ecosystem": "r", "name": pkg, "key": f"r:{pkg}", "reason": "；".join(r_env["lib_errors"])})
        else:
            missing.append({"ecosystem": "r", "name": pkg, "key": f"r:{pkg}"})

    for mod in collected["python_required"]:
        if not py_env["ok"]:
            unknown.append({"ecosystem": "python", "name": mod, "key": f"python:{mod}", "reason": py_env["error"]})
            continue
        specs = py_env.get("specs") or {}
        spec_found = specs.get(mod)
        if mod in py_env["stdlib"] and spec_found is not False:
            installed.append({"ecosystem": "python", "name": mod, "dist": "stdlib", "version": py_env["version"], "source": "<python_exe>"})
            continue
        # Require actual importable spec (prevents orphaned .dist-info false positives)
        if spec_found is False:
            missing.append({"ecosystem": "python", "name": mod, "key": f"python:{mod}"})
            continue
        mapped_dists = py_env["packages_distributions"].get(mod) or []
        if mapped_dists:
            dname = mapped_dists[0]
            dinfo = py_env["distributions"].get(dname.lower()) or {}
            installed.append({
                "ecosystem": "python",
                "name": mod,
                "dist": dinfo.get("name") or dname,
                "version": dinfo.get("version") or "",
                "source": "<python_exe>",
            })
            continue
        direct = py_env["distributions"].get(mod.lower()) or py_env["distributions"].get(mod.lower().replace("_", "-"))
        if direct or spec_found is True:
            installed.append({
                "ecosystem": "python",
                "name": mod,
                "dist": (direct.get("name") if direct else mod),
                "version": (direct.get("version") if direct else ""),
                "source": "<python_exe>",
            })
        else:
            missing.append({"ecosystem": "python", "name": mod, "key": f"python:{mod}"})

    env_digest = canonical_digest({
        "python_version": py_env.get("version") or "",
        "r_runner_ok": r_env["runner_ok"],
        "r_libs": r_env["scanned_libs"],
        "installed": sorted(
            f"{item['ecosystem']}:{item['name']}={item.get('version', '')}" for item in installed
        ),
        "missing": sorted(item["key"] for item in missing),
        "unknown": sorted(item["key"] for item in unknown),
    })
    # M2: Approval digest binds BOTH inputs AND exact missing package batch!
    approval_digest = canonical_digest({
        "deps_inputs_digest": collected["deps_inputs_digest"],
        "missing": sorted(item["key"] for item in missing),
        "r_runner_ok": r_env["runner_ok"],
        "python_version": py_env.get("version") or "",
    })

    report = {
        "schema_version": 1,
        "paper_id": paper_id,
        "checked_at": _now_iso(),
        "has_runtime_ssot": collected["has_runtime_ssot"],
        "deps_inputs_digest": collected["deps_inputs_digest"],
        "approval_digest": approval_digest,
        "environment_digest": env_digest,
        "r_runner_ok": r_env["runner_ok"],
        "r_probe_error": r_env["error"] or None,
        "r_scanned_libs": r_env["scanned_libs"],
        "python_probe_ok": py_env["ok"],
        "python_probe_error": py_env["error"] or None,
        "sources": collected["sources"],
        "installed": installed,
        "missing": missing,
        "unknown": unknown,
        "optional_static_hints": collected["optional_static_hints"],
        "mentions": collected["mentions"],
        "mentions_note": "mentions 与 optional_static_hints 仅为辅助提示，不触发装包审批门禁。",
        "recorded_path": None,
    }
    if record:
        with _paper_lock(pdir):
            review_dir = pdir / "review"
            if os.path.lexists(review_dir):
                _assert_no_reparse_in_chain(review_dir, pdir, "review")
            out_path = review_dir / "deps_report.json"
            if os.path.lexists(out_path):
                _assert_no_reparse_in_chain(out_path, pdir, "review/deps_report.json")
            _atomic_write_text(out_path, json.dumps(report, ensure_ascii=False, indent=2) + "\n")
        report["recorded_path"] = "review/deps_report.json"
    return report
