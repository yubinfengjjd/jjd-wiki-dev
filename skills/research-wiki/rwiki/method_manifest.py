"""Load and validate per-workflow computational method intake manifests (`method-manifest.yaml`)."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

from .aliases import resolve_page_ref
from .confine import confined
from .config import Config
from .errors import WikiError
from .method_implementations import implementation_status
from .pages import read_page
from .panel_manifest import MANIFEST_FILENAME as PANEL_MANIFEST_FILENAME

METHOD_MANIFEST_FILENAME = "method-manifest.yaml"
VALID_METHOD_DISPOSITIONS = frozenset({"method_impl", "reuse_impl", "paper_specific_only"})
_SAFE_STEP_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_NUMBERED_STEP_SCRIPT_RE = re.compile(r"^[0-9]{2}[A-Za-z]?_.*\.(?:r|py)$", re.I)


def method_manifest_path_for(config: Config, method_path: Path | str) -> Path:
    """Resolve the `method-manifest.yaml` path for a workflow method page or ID."""
    if isinstance(method_path, Path):
        p = method_path if method_path.is_absolute() else (config.wiki_root / method_path)
    else:
        text = str(method_path).strip()
        if "/" in text or "\\" in text or text.endswith(".md"):
            p = config.wiki_root / text
        else:
            p = config.wiki_root / "methods" / text
    asset_dir = p.with_suffix("") if p.suffix == ".md" else p
    return asset_dir / METHOD_MANIFEST_FILENAME


def _validate_nonempty_str(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _is_safe_relative_path(value: str) -> bool:
    if not value or value.startswith("/") or "\\" in value or ":" in value:
        return False
    if any(ord(ch) < 32 for ch in value):
        return False
    parts = value.split("/")
    return all(part not in ("", ".", "..") and part == part.rstrip(" .") for part in parts)


def _is_exempt_step_helper(filename: str) -> bool:
    """Shared/helper scripts under `code/` exempt from manifest declaration."""
    name = Path(filename).name.lower()
    if name == "__init__.py" or name.startswith("_"):
        return True
    stem = Path(filename).stem.lower()
    if stem.endswith(("_helpers", "_helper", "_utils", "_common")):
        return True
    return stem.startswith(("theme_", "compose_"))


def method_script_coverage_errors(
    declared_step_scripts: set[str],
    available_code_paths: set[str],
) -> list[str]:
    """Check that every non-helper `.R`/`.py` step script under `code/steps/` or `code/NN_*.{R,py}` is declared."""
    disk_step_scripts: set[str] = set()
    for rel in available_code_paths:
        norm = rel.replace("\\", "/").lstrip("/")
        parts = norm.split("/")
        if len(parts) < 2 or parts[0] != "code" or "__pycache__" in parts:
            continue
        name = parts[-1]
        if _is_exempt_step_helper(name):
            continue
        if len(parts) >= 3 and parts[1] == "steps":
            if Path(name).suffix.lower() in (".r", ".py"):
                disk_step_scripts.add(norm)
        elif len(parts) == 2 and _NUMBERED_STEP_SCRIPT_RE.match(name):
            disk_step_scripts.add(norm)
    return [
        f"method-manifest.yaml 未登账的孤儿分析步骤脚本: {rel}"
        "（请补充至 method-manifest.yaml steps[].script_path；磁盘扫描覆盖 .R/.py 脚本）"
        for rel in sorted(disk_step_scripts - declared_step_scripts)
    ]


def candidate_method_manifest_errors(
    config: Config,
    pdir: Path,
    workflow_id: str,
    planned_code_paths: set[str] | None = None,
) -> list[str]:
    """Validate existing workflow `method-manifest.yaml` or workspace candidate against planned archival scripts."""
    wf_dir = config.wiki_root / "methods" / workflow_id
    wf_manifest = wf_dir / METHOD_MANIFEST_FILENAME
    if wf_manifest.is_file():
        return method_manifest_errors(config, workflow_id)
    found_candidate = False
    errors: list[str] = []
    for cand in (pdir / "review" / METHOD_MANIFEST_FILENAME, pdir / "src" / METHOD_MANIFEST_FILENAME):
        if not cand.is_file():
            continue
        found_candidate = True
        try:
            data = yaml.safe_load(cand.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
            errors.append(f"候选 {cand.relative_to(pdir).as_posix()} 读取失败: {exc}")
            continue
        if not isinstance(data, dict) or not isinstance(data.get("steps"), list):
            errors.append(f"候选 {cand.relative_to(pdir).as_posix()} 格式非法（缺少 steps 列表）")
            continue
        raw_schema = data.get("schema_version")
        is_v2_plus = isinstance(raw_schema, int) and not isinstance(raw_schema, bool) and raw_schema >= 2
        if is_v2_plus:
            declared_step_scripts: set[str] = set()
            for idx, step in enumerate(data["steps"]):
                if not isinstance(step, dict):
                    continue
                sp = step.get("script_path")
                if not _validate_nonempty_str(sp) or not _is_safe_relative_path(sp.strip()):
                    errors.append(f"候选 method-manifest.yaml steps[{idx}].script_path 缺失或不是安全的相对路径")
                else:
                    norm_sp = sp.strip()
                    declared_step_scripts.add(norm_sp)
                    if planned_code_paths is not None and norm_sp not in planned_code_paths:
                        errors.append(
                            f"候选 method-manifest.yaml steps[{idx}].script_path 声明的脚本缺失或无法归档: {norm_sp}"
                        )
            if planned_code_paths is not None:
                errors.extend(method_script_coverage_errors(declared_step_scripts, planned_code_paths))
        break
    if not found_candidate:
        if _panel_manifest_requires_method_manifest(wf_dir):
            return method_manifest_errors(config, workflow_id)
        if any(_panel_manifest_requires_method_manifest(d) for d in (pdir / "review", pdir / "src")):
            return [
                f"panel-manifest.yaml 为 schema_version >= 2，必须同时提供 {METHOD_MANIFEST_FILENAME}"
                "（逐计算步骤声明方法入库处置 method_disposition）"
            ]
    return errors


def _panel_manifest_requires_method_manifest(asset_dir: Path) -> bool:
    panel_path = asset_dir / PANEL_MANIFEST_FILENAME
    if not panel_path.is_file():
        return False
    try:
        data = yaml.safe_load(panel_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError):
        return False
    if not isinstance(data, dict):
        return False
    raw_schema = data.get("schema_version")
    return isinstance(raw_schema, int) and not isinstance(raw_schema, bool) and raw_schema >= 2


def load_method_manifest(path: Path) -> dict[str, Any]:
    """Load and structurally parse `method-manifest.yaml`, raising `WikiError` if malformed."""
    try:
        raw = path.read_text(encoding="utf-8")
        data = yaml.safe_load(raw)
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise WikiError(f"method-manifest.yaml 读取失败: {exc}") from exc
    if not isinstance(data, dict):
        raise WikiError("method-manifest.yaml 根节点必须为映射对象")
    steps = data.get("steps")
    if not isinstance(steps, list):
        raise WikiError("method-manifest.yaml 的 steps 必须为列表")
    return data


def _resolve_verified_impl(
    config: Config,
    method_id: str,
    impl_id: str,
    prefix: str,
    *,
    require_slot_fields: bool,
) -> list[str]:
    errors: list[str] = []
    target = resolve_page_ref(config.wiki_root, method_id, expected_type="method")
    if target is None:
        return [f"{prefix}.method_id 引用的方法页不存在: {method_id}"]
    try:
        method_meta, _ = read_page(target)
    except WikiError as exc:
        return [f"{prefix}.method_id 引用的方法页不可读: {method_id} ({exc})"]
    if method_meta.get("type") != "method":
        return [f"{prefix}.method_id 必须指向 method 页: {method_id}"]
    if method_meta.get("status") == "archived":
        return [f"{prefix}.method_id 引用的方法页已归档: {method_id}"]
    if method_meta.get("method_kind") != "analysis":
        kind = method_meta.get("method_kind") or "未分类"
        return [f"{prefix}.method_id 必须指向 method_kind=analysis 的方法页（当前为 {kind}）: {method_id}"]

    implementations = method_meta.get("implementations")
    if not isinstance(implementations, list):
        return [f"{prefix}.implementation_id ({impl_id}) 在方法 {method_id} 中不存在（未声明 implementations）"]
    matched = next(
        (item for item in implementations if isinstance(item, dict) and item.get("id") == impl_id),
        None,
    )
    if matched is None:
        return [f"{prefix}.implementation_id ({impl_id}) 在方法 {method_id} 的 implementations 中不存在"]

    if require_slot_fields:
        if matched.get("impl_tier") not in ("default", "variant"):
            errors.append(
                f"{prefix}.implementation_id ({method_id}/{impl_id}) 在 method_impl 下 impl_tier 必须为 default 或 variant"
                f"（当前为 {matched.get('impl_tier')!r}）"
            )
        if not _validate_nonempty_str(matched.get("modality")):
            errors.append(
                f"{prefix}.implementation_id ({method_id}/{impl_id}) 在 method_impl 下必须声明非空 modality"
            )

    statuses = implementation_status(target, method_meta)
    status_item = next((st for st in statuses if st.get("id") == impl_id), None)
    actual_state = status_item.get("state") if isinstance(status_item, dict) else "not_run"
    if actual_state != "verified":
        errors.append(
            f"{prefix}.implementation_id ({method_id}/{impl_id}) 实测验证状态必须为 verified"
            f"（当前为 {actual_state!r}，请运行 rwiki verify-method {target.stem} --impl {impl_id}）"
        )
    return errors


def method_manifest_errors(config: Config, method_path: Path | str) -> list[str]:
    """Return validation error messages for a workflow's `method-manifest.yaml`."""
    mpath = method_manifest_path_for(config, method_path)
    asset_dir = mpath.parent
    if not mpath.is_file():
        if _panel_manifest_requires_method_manifest(asset_dir):
            return [
                f"panel-manifest.yaml 为 schema_version >= 2，必须同时提供 {METHOD_MANIFEST_FILENAME}"
                "（逐计算步骤声明方法入库处置 method_disposition）"
            ]
        return []

    try:
        data = load_method_manifest(mpath)
    except WikiError as exc:
        return [str(exc)]

    errors: list[str] = []
    raw_schema = data.get("schema_version")
    if not isinstance(raw_schema, int) or isinstance(raw_schema, bool) or raw_schema < 1:
        errors.append("method-manifest.yaml 字段 schema_version 必须为大于等于 1 的整数")
    is_v2_plus = isinstance(raw_schema, int) and not isinstance(raw_schema, bool) and raw_schema >= 2
    for field in ("paper_id", "workflow_id"):
        if not _validate_nonempty_str(data.get(field)):
            errors.append(f"method-manifest.yaml 字段 {field} 必须为非空字符串")
    wf_val = data.get("workflow_id")
    if _validate_nonempty_str(wf_val) and wf_val.strip() != asset_dir.name:
        errors.append(
            f"method-manifest.yaml 字段 workflow_id ({wf_val.strip()}) 与当前方法页 ID ({asset_dir.name}) 不一致"
        )
    if not data["steps"]:
        errors.append("method-manifest.yaml 的 steps 至少需包含 1 条计算步骤")

    seen_step_ids: set[str] = set()
    declared_step_scripts: set[str] = set()
    for idx, step in enumerate(data["steps"]):
        prefix = f"method-manifest.yaml steps[{idx}]"
        if not isinstance(step, dict):
            errors.append(f"{prefix} 必须为对象")
            continue

        step_id = step.get("step_id")
        if not _validate_nonempty_str(step_id) or not _SAFE_STEP_ID.fullmatch(step_id.strip()):
            errors.append(f"{prefix}.step_id 必须为非空安全标识（字母数字开头，仅含字母数字与 ._-）")
        else:
            sid = step_id.strip()
            if sid in seen_step_ids:
                errors.append(f"{prefix} 存在重复 step_id: {sid}")
            seen_step_ids.add(sid)

        if not _validate_nonempty_str(step.get("title")):
            errors.append(f"{prefix}.title 必须为非空字符串")

        script_path = step.get("script_path")
        if not _validate_nonempty_str(script_path) or not _is_safe_relative_path(script_path.strip()):
            errors.append(f"{prefix}.script_path 必须为安全的相对路径")
        else:
            declared_step_scripts.add(script_path.strip())
            candidate = asset_dir / script_path.strip()
            if not confined(candidate, asset_dir, config.wiki_root) or not candidate.is_file():
                errors.append(f"{prefix}.script_path 指向的脚本文件不存在或越界: {script_path.strip()}")

        disp = step.get("method_disposition")
        if not isinstance(disp, str) or disp not in VALID_METHOD_DISPOSITIONS:
            errors.append(
                f"{prefix}.method_disposition 缺失或非法: {disp!r}"
                f"（必须为 {', '.join(sorted(VALID_METHOD_DISPOSITIONS))}）"
            )
            continue

        mid = step.get("method_id")
        impl_id = step.get("implementation_id")

        if disp == "method_impl":
            if not _validate_nonempty_str(mid):
                errors.append(f"{prefix} method_disposition=method_impl 时必须声明非空 method_id")
            if not _validate_nonempty_str(impl_id):
                errors.append(f"{prefix} method_disposition=method_impl 时必须声明非空 implementation_id")
            if _validate_nonempty_str(mid) and _validate_nonempty_str(impl_id):
                errors.extend(
                    _resolve_verified_impl(
                        config,
                        mid.strip(),
                        impl_id.strip(),
                        prefix,
                        require_slot_fields=True,
                    )
                )
        elif disp == "reuse_impl":
            if not _validate_nonempty_str(mid):
                errors.append(f"{prefix} method_disposition=reuse_impl 时必须声明非空 method_id")
            if not _validate_nonempty_str(impl_id):
                errors.append(f"{prefix} method_disposition=reuse_impl 时必须声明非空 implementation_id")
            if not _validate_nonempty_str(step.get("disposition_note")):
                errors.append(f"{prefix} method_disposition=reuse_impl 时必须声明非空字符串 disposition_note")
            if _validate_nonempty_str(mid) and _validate_nonempty_str(impl_id):
                errors.extend(
                    _resolve_verified_impl(
                        config,
                        mid.strip(),
                        impl_id.strip(),
                        prefix,
                        require_slot_fields=False,
                    )
                )
        elif disp == "paper_specific_only":
            if mid is not None:
                errors.append(f"{prefix} method_disposition=paper_specific_only 时 method_id 必须为 None")
            if impl_id is not None:
                errors.append(f"{prefix} method_disposition=paper_specific_only 时 implementation_id 必须为 None")
            if not _validate_nonempty_str(step.get("disposition_note")):
                errors.append(f"{prefix} method_disposition=paper_specific_only 时必须声明非空字符串 disposition_note")

    if is_v2_plus:
        code_dir = asset_dir / "code"
        available_code_paths: set[str] = set()
        steps_dir = code_dir / "steps"
        if steps_dir.is_dir():
            available_code_paths.update(
                script.relative_to(asset_dir).as_posix()
                for script in steps_dir.rglob("*")
                if script.is_file()
            )
        if code_dir.is_dir():
            available_code_paths.update(
                script.relative_to(asset_dir).as_posix()
                for script in code_dir.iterdir()
                if script.is_file()
            )
        errors.extend(method_script_coverage_errors(declared_step_scripts, available_code_paths))

    return errors
