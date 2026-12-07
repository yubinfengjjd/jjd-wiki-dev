"""Static dependency extraction and multi-environment `deps_check` for paper replication."""
from __future__ import annotations

import ast
import json
import os
import re
import shutil
import subprocess
from pathlib import Path, PurePosixPath
from typing import Any

from .adapters import BASE_PACKAGES as R_BASE_PACKAGES
from .confine import confined
from .config import Config, python_subprocess_env, read_declared_python_env, resolve_python_env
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
    cadd_py_from_rt: set[str] = set()
    top_python_env: str | None = None
    bio_hint = False
    cadd_hint = False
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
        _PY_RT_KEYS = ("python", "py", "python_packages")
        _CADD_RT_KEYS = ("cadd-python", "cadd_python")

        def _package_list(vals: Any, context: str) -> list[str]:
            if not isinstance(vals, list) or any(not isinstance(x, str) or not x.strip() for x in vals):
                raise WikiError(f"{context} 必须为非空字符串列表")
            return [x.strip() for x in vals]

        def _ingest_req(
            req_obj: Any,
            default_lang: str = "",
            *,
            context: str = "src/runtime.json",
            force_cadd: bool = False,
        ) -> bool:
            nonlocal cadd_hint
            declared_any = False
            if isinstance(req_obj, dict):
                declared_any = True
                for k, vals in req_obj.items():
                    kl = str(k).strip().lower()
                    if kl not in ("r", "r_packages", *_PY_RT_KEYS, *_CADD_RT_KEYS):
                        raise WikiError(
                            f"{context} required_packages 包含不支持的语言键: {k!r}（仅允许 R / Python / cadd-python）"
                        )
                    for package in _package_list(vals, f"{context} required_packages.{k}"):
                        if kl in ("r", "r_packages"):
                            r_from_rt.add(package)
                        elif kl in _CADD_RT_KEYS:
                            cadd_py_from_rt.add(package)
                            cadd_hint = True
                        elif force_cadd:
                            cadd_py_from_rt.add(package)
                        else:
                            py_from_rt.add(package)
                    if kl in _CADD_RT_KEYS:
                        cadd_hint = True
            elif isinstance(req_obj, list):
                # C11: List-form required_packages MUST declare a valid canonical language (never silently fall back to R!)
                canon_lang = _RUNTIME_LANG_MAP.get(default_lang.strip().lower())
                if not canon_lang:
                    raise WikiError(
                        f"{context} 使用列表形式 required_packages 时必须声明合法 language（仅允许 R / Python，收到: {default_lang!r}）"
                    )
                declared_any = True
                for package in _package_list(req_obj, f"{context} required_packages"):
                    if canon_lang == "python":
                        (cadd_py_from_rt if force_cadd else py_from_rt).add(package)
                    else:
                        r_from_rt.add(package)
            elif req_obj is not None:
                raise WikiError(f"{context} required_packages 必须为对象或列表")
            return declared_any

        top_lang = str(rt.get("language") or "").strip()
        top_python_env = read_declared_python_env(rt)
        top_is_cadd = top_python_env == "cadd-python"
        if top_is_cadd:
            cadd_hint = True
        elif top_python_env == "bio-python":
            bio_hint = True
        if "required_packages" in rt:
            has_runtime_ssot = _ingest_req(
                rt.get("required_packages"),
                top_lang,
                context="src/runtime.json",
                force_cadd=top_is_cadd,
            ) or has_runtime_ssot
        if "r_packages" in rt:
            r_from_rt.update(_package_list(rt["r_packages"], "src/runtime.json r_packages"))
            has_runtime_ssot = True
        if "python_packages" in rt:
            target_py_set = cadd_py_from_rt if top_is_cadd else py_from_rt
            target_py_set.update(_package_list(rt["python_packages"], "src/runtime.json python_packages"))
            has_runtime_ssot = True
        if "cadd_python_packages" in rt:
            cadd_py_from_rt.update(_package_list(rt["cadd_python_packages"], "src/runtime.json cadd_python_packages"))
            cadd_hint = True
            has_runtime_ssot = True
        if "python_envs" in rt:
            envs = rt["python_envs"]
            if not isinstance(envs, dict):
                raise WikiError("src/runtime.json python_envs 必须为环境名到包列表的对象")
            for env_key, vals in envs.items():
                clean_key = str(env_key).strip().lower().replace("_", "-")
                if clean_key not in ("bio-python", "cadd-python"):
                    raise WikiError(f"src/runtime.json python_envs 包含不支持的环境键: {env_key!r}")
                packages = _package_list(vals, f"src/runtime.json python_envs.{env_key}")
                if clean_key == "cadd-python":
                    cadd_py_from_rt.update(packages)
                    cadd_hint = True
                else:
                    py_from_rt.update(packages)
                    bio_hint = True
            has_runtime_ssot = True
        if "implementations" in rt:
            if not isinstance(rt["implementations"], list):
                raise WikiError("src/runtime.json implementations 必须为列表")
            for idx, impl in enumerate(rt["implementations"]):
                if not isinstance(impl, dict):
                    raise WikiError(f"src/runtime.json implementations[{idx}] 必须为对象")
                impl_env = read_declared_python_env(impl)
                impl_is_cadd = impl_env == "cadd-python"
                if impl_is_cadd:
                    cadd_hint = True
                elif impl_env == "bio-python":
                    bio_hint = True
                if "required_packages" in impl:
                    impl_lang = str(impl.get("language") or "").strip()
                    has_runtime_ssot = _ingest_req(
                        impl.get("required_packages"),
                        impl_lang,
                        context=f"src/runtime.json implementations[{idx}]",
                        force_cadd=impl_is_cadd,
                    ) or has_runtime_ssot
        sources_meta.append({"source": "src/runtime.json", "priority": "1_ssot"})

    # Priority 2: Static scan of src/ and upstream_repo/
    r_static_src: set[str] = set()
    py_static_src: set[str] = set()
    cadd_py_static_src: set[str] = set()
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
            is_cadd_dir = PurePosixPath(rel).parts[:2] == ("src", "cadd")
            is_cadd_src = is_cadd_dir or (base_name == "src" and top_python_env == "cadd-python")
            if is_cadd_src:
                cadd_hint = True
            found_py = {m for m in _extract_py_imports_static(text) if m not in local_py_stems}
            if found_py:
                if is_cadd_src:
                    cadd_py_static_src.update(found_py)
                    sources_meta.append({"source": rel, "priority": "2_static_py", "env": "cadd-python"})
                else:
                    (py_static_src if base_name == "src" else py_static_up).update(found_py)
                    sources_meta.append({"source": rel, "priority": "2_static_py"})

    # Honor SSOT priority:
    # - When src/runtime.json declares required packages, it + local src/ are authoritative;
    #   extra upstream_repo/ packages become optional_static_hints (do NOT block publish).
    # - When src/runtime.json does NOT declare packages, src/ + upstream_repo/ static scan are required.
    paper_meta_path = pdir / "paper.json"
    if paper_meta_path.is_file() and confined(paper_meta_path, pdir, pdir):
        try:
            paper_meta = json.loads(paper_meta_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError):
            paper_meta = {}
        if isinstance(paper_meta, dict):
            if paper_meta.get("cadd_python"):
                cadd_hint = True
            cadd_env = paper_meta.get("cadd_env")
            if isinstance(cadd_env, str) and cadd_env.strip().lower().replace("_", "-") == "cadd-python":
                cadd_hint = True
            if "python_env" in paper_meta:
                meta_py_env = read_declared_python_env({"python_env": paper_meta.get("python_env")})
                if meta_py_env == "cadd-python":
                    cadd_hint = True
                elif meta_py_env == "bio-python":
                    bio_hint = True
            meta_envs = paper_meta.get("python_envs")
            if isinstance(meta_envs, dict):
                for key in meta_envs:
                    clean_meta_env = str(key).strip().lower().replace("_", "-")
                    if clean_meta_env == "cadd-python":
                        cadd_hint = True
                    elif clean_meta_env == "bio-python":
                        bio_hint = True

    optional_static_hints: dict[str, list[str]] = {"r": [], "python": []}
    if has_runtime_ssot:
        r_required = r_from_rt | r_static_src
        bio_python_required = py_from_rt | py_static_src
        optional_static_hints["r"] = sorted((r_static_up | r_optional_static) - r_required - R_BASE_PACKAGES)
    else:
        r_required = r_static_src | r_static_up
        bio_python_required = py_static_src | py_static_up
        optional_static_hints["r"] = sorted(r_optional_static - r_required - R_BASE_PACKAGES)
    cadd_python_required = cadd_py_from_rt | cadd_py_static_src
    python_required = bio_python_required | cadd_python_required
    if has_runtime_ssot:
        optional_static_hints["python"] = sorted(py_static_up - python_required)
    uses_bio_python = bool(bio_python_required or bio_hint)
    uses_cadd_python = bool(cadd_python_required or cadd_hint)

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
    digest_payload = {
        "has_runtime_ssot": has_runtime_ssot,
        "input_hashes": input_hashes,
        "r_required": sorted(r_required),
        "python_required": sorted(python_required),
    }
    if uses_cadd_python or bio_hint:
        digest_payload["bio_python_required"] = sorted(bio_python_required)
        digest_payload["cadd_python_required"] = sorted(cadd_python_required)
        digest_payload["uses_bio_python"] = uses_bio_python
        digest_payload["uses_cadd_python"] = uses_cadd_python
    deps_inputs_digest = canonical_digest(digest_payload)
    return {
        "has_runtime_ssot": has_runtime_ssot,
        "r_required": sorted(r_required),
        "python_required": sorted(python_required),
        "bio_python_required": sorted(bio_python_required),
        "cadd_python_required": sorted(cadd_python_required),
        "uses_bio_python": uses_bio_python,
        "uses_cadd_python": uses_cadd_python,
        "optional_static_hints": optional_static_hints,
        "sources": sources_meta,
        "mentions": sorted(set(mentions)),
        "deps_inputs_digest": deps_inputs_digest,
    }


def _empty_python_probe(error: str = "") -> dict[str, Any]:
    return {
        "ok": not error,
        "error": error,
        "version": "",
        "stdlib": set(),
        "packages_distributions": {},
        "distributions": {},
        "specs": {},
    }


def _python_probe_label(env_label: str) -> str:
    return "<python_exe>" if env_label == "bio-python" else f"<{env_label}>"


def _probe_python_env(
    config: Config,
    required_mods: list[str] | None = None,
    *,
    executable=None,
    env_label: str = "bio-python",
    sub_env=None,
) -> dict[str, Any]:
    """Query one Python environment in isolated mode (-I) with find_spec + packages_distributions."""
    exe = config.python_exe if executable is None else executable
    label = _python_probe_label(env_label)
    if not exe or not Path(exe).is_file():
        result = _empty_python_probe(f"{label} 不可用或不存在")
        result["ok"] = False
        return result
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
            env=sub_env,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        result = _empty_python_probe(_sanitize_text(f"{label} 探测失败: {exc}"))
        result["ok"] = False
        return result
    if proc.returncode != 0 or not proc.stdout.strip():
        result = _empty_python_probe(
            _sanitize_text(f"{label} 探测返回非零 ({proc.returncode}): {proc.stderr.strip()[:200]}")
        )
        result["ok"] = False
        return result
    try:
        data = json.loads(proc.stdout)
    except ValueError as exc:
        result = _empty_python_probe(_sanitize_text(f"{label} 探测输出非合法 JSON: {exc}"))
        result["ok"] = False
        return result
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


def _classify_py_mod(mod: str, py_env: dict[str, Any], source_label: str, env_name: str) -> tuple[str, dict[str, Any]]:
    """Classify one Python module against one already probed interpreter."""
    key = f"python:{mod}"
    if not py_env["ok"]:
        return "unknown", {
            "ecosystem": "python",
            "name": mod,
            "key": key,
            "env": env_name,
            "reason": py_env["error"] or f"{source_label} 探测失败",
        }

    def installed_entry(dist: str, version: str) -> dict[str, Any]:
        return {
            "ecosystem": "python",
            "name": mod,
            "env": env_name,
            "dist": dist,
            "version": version,
            "source": source_label,
        }

    def missing_entry() -> dict[str, Any]:
        return {"ecosystem": "python", "name": mod, "key": key, "env": env_name}

    specs = py_env.get("specs") or {}
    spec_found = specs.get(mod)
    if mod in py_env["stdlib"] and spec_found is not False:
        return "installed", installed_entry("stdlib", py_env["version"])
    # Require actual importable spec (prevents orphaned .dist-info false positives)
    if spec_found is False:
        return "missing", missing_entry()
    mapped_dists = py_env["packages_distributions"].get(mod) or []
    if mapped_dists:
        dname = mapped_dists[0]
        dinfo = py_env["distributions"].get(dname.lower()) or {}
        return "installed", installed_entry(dinfo.get("name") or dname, dinfo.get("version") or "")
    direct = py_env["distributions"].get(mod.lower()) or py_env["distributions"].get(mod.lower().replace("_", "-"))
    if direct or spec_found is True:
        return "installed", installed_entry(
            direct.get("name") if direct else mod,
            direct.get("version") if direct else "",
        )
    return "missing", missing_entry()


def deps_check(config: Config, paper_id: str, *, record: bool = False) -> dict[str, Any]:
    """Check paper R/Python dependencies read-only across configured Wiki runtime environments."""
    from .paper_workflow import _atomic_write_text, _now_iso, canonical_digest

    pdir, _meta = _load_paper(config, paper_id)
    collected = _collect_paper_dependencies(pdir)
    bio_required = list(collected["bio_python_required"])
    cadd_required = list(collected["cadd_python_required"])
    uses_bio_python = bool(collected["uses_bio_python"])
    uses_cadd_python = bool(collected["uses_cadd_python"])

    r_env = _probe_r_env_static(config) if collected["r_required"] else {
        "ok": True,
        "runner_ok": True,
        "error": "",
        "lib_errors": [],
        "installed": {},
        "scanned_libs": [],
    }

    python_environments: dict[str, dict[str, Any]] = {}

    bio_exe: Path | None = None
    bio_resolve_error = ""
    bio_probed = False
    bio_env = _empty_python_probe()
    if uses_bio_python:
        try:
            bio_exe, _ = resolve_python_env(config, "bio-python")
        except WikiError as exc:
            bio_resolve_error = _sanitize_text(str(exc))
        if bio_exe is not None and not bio_resolve_error:
            bio_env = _probe_python_env(
                config,
                sorted(bio_required),
                executable=bio_exe,
                env_label="bio-python",
                sub_env=python_subprocess_env(bio_exe, "bio-python"),
            )
            bio_probed = True
        python_environments["bio-python"] = {
            "available": bool(bio_exe is not None and Path(bio_exe).is_file()) and not bio_resolve_error,
            "probe_ok": bio_env["ok"] if bio_probed else False,
            "probe_error": (
                (bio_env["error"] or None) if bio_probed else (bio_resolve_error or "<python_exe> 不可用或不存在")
            ),
            "version": bio_env.get("version") or "",
            "installed": [],
            "missing": [],
            "unknown": [],
        }

    cadd_exe: Path | None = None
    cadd_resolve_error = ""
    cadd_probed = False
    cadd_env = _empty_python_probe()
    if uses_cadd_python:
        try:
            cadd_exe, _ = resolve_python_env(config, "cadd-python")
        except WikiError as exc:
            cadd_resolve_error = _sanitize_text(str(exc))
        if cadd_exe is not None and not cadd_resolve_error:
            cadd_env = _probe_python_env(
                config,
                sorted(cadd_required),
                executable=cadd_exe,
                env_label="cadd-python",
                sub_env=python_subprocess_env(cadd_exe, "cadd-python"),
            )
            cadd_probed = True
        python_environments["cadd-python"] = {
            "available": bool(cadd_exe is not None and Path(cadd_exe).is_file()) and not cadd_resolve_error,
            "probe_ok": cadd_env["ok"] if cadd_probed else False,
            "probe_error": (
                (cadd_env["error"] or None) if cadd_probed else (cadd_resolve_error or "<cadd-python> 未安装")
            ),
            "version": cadd_env.get("version") or "",
            "installed": [],
            "missing": [],
            "unknown": [],
        }

    installed: list[dict[str, Any]] = []
    missing: list[dict[str, Any]] = []
    unknown: list[dict[str, Any]] = []

    def add_global(status: str, entry: dict[str, Any]) -> None:
        target = {"installed": installed, "missing": missing, "unknown": unknown}[status]
        if not any(
            item.get("ecosystem") == entry.get("ecosystem")
            and item.get("name") == entry.get("name")
            and item.get("env") == entry.get("env")
            for item in target
        ):
            target.append(entry)

    def add_env_entry(env_name: str, status: str, entry: dict[str, Any]) -> None:
        env_report = python_environments.get(env_name)
        if env_report is None:
            return
        target = env_report[status]
        if not any(item.get("name") == entry.get("name") for item in target):
            target.append(dict(entry))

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

    def _record_python_env_results(
        env_name: str,
        source_label: str,
        required_mods: list[str],
        used: bool,
        probed: bool,
        py_env: dict[str, Any],
        resolve_error: str,
    ) -> None:
        if not used:
            return
        env_error = resolve_error or (
            "" if (probed and py_env["ok"]) else (py_env["error"] or f"{source_label} 不可用或探测失败")
        )
        if env_error:
            if required_mods:
                for mod in required_mods:
                    entry = {
                        "ecosystem": "python",
                        "name": mod,
                        "key": f"python:{mod}",
                        "env": env_name,
                        "reason": env_error,
                    }
                    add_global("unknown", entry)
                    add_env_entry(env_name, "unknown", entry)
            else:
                entry = {
                    "ecosystem": "python",
                    "name": env_name,
                    "key": f"python-env:{env_name}",
                    "env": env_name,
                    "reason": env_error,
                }
                add_global("unknown", entry)
                add_env_entry(env_name, "unknown", entry)
            return
        for mod in required_mods:
            status, entry = _classify_py_mod(mod, py_env, source_label, env_name)
            add_global(status, entry)
            add_env_entry(env_name, status, entry)

    _record_python_env_results("bio-python", "<python_exe>", bio_required, uses_bio_python, bio_probed, bio_env, bio_resolve_error)
    _record_python_env_results("cadd-python", "<cadd-python>", cadd_required, uses_cadd_python, cadd_probed, cadd_env, cadd_resolve_error)

    probed_envs = ([bio_env] if bio_probed else []) + ([cadd_env] if cadd_probed else [])
    probe_errors: list[str] = []
    for err in (bio_resolve_error, cadd_resolve_error, *(env["error"] for env in probed_envs)):
        if err and err not in probe_errors:
            probe_errors.append(err)
    python_probe_ok = not probe_errors and all(env["ok"] for env in probed_envs)
    python_probe_error = "；".join(probe_errors) or None

    env_digest_payload = {
        "python_version": bio_env.get("version") or "",
        "r_runner_ok": r_env["runner_ok"],
        "r_libs": r_env["scanned_libs"],
        "installed": sorted(
            f"{item['ecosystem']}:{item.get('env', '')}:{item['name']}={item.get('version', '')}"
            if item.get("env") else f"{item['ecosystem']}:{item['name']}={item.get('version', '')}"
            for item in installed
        ),
        "missing": sorted(
            f"{item['key']}@{item['env']}" if item.get("env") else item["key"]
            for item in missing
        ),
        "unknown": sorted(
            f"{item['key']}@{item['env']}" if item.get("env") else item["key"]
            for item in unknown
        ),
    }
    if uses_cadd_python:
        env_digest_payload["cadd_python_version"] = cadd_env.get("version") or ""
    env_digest = canonical_digest(env_digest_payload)

    # M2: Approval digest binds BOTH inputs AND exact missing package batch!
    approval_payload = {
        "deps_inputs_digest": collected["deps_inputs_digest"],
        "missing": sorted(
            f"{item['key']}@{item['env']}" if item.get("env") else item["key"]
            for item in missing
        ),
        "r_runner_ok": r_env["runner_ok"],
        "python_version": bio_env.get("version") or "",
    }
    if uses_cadd_python:
        approval_payload["cadd_python_version"] = cadd_env.get("version") or ""
    approval_digest = canonical_digest(approval_payload)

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
        "python_probe_ok": python_probe_ok,
        "python_probe_error": python_probe_error,
        "python_environments": python_environments,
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
