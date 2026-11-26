import json
import re
from datetime import date
from pathlib import Path

from .config import Config
from .errors import WikiError
from .pages import read_page, section_bounds, section_text, visual_path, write_page
from .store import save
from .templates import ready_page


def append_record(body: str, title: str, line: str) -> str:
    _, end = section_bounds(body, title)
    return body[:end] + line + "\n\n" + body[end:]


def record_use(config: Config, entry_id: str, slug: str, title: str,
               output: str, note: str | None, method_id: str | None = None) -> None:
    if re.fullmatch(r"[a-z0-9-]+", slug) is None:
        raise WikiError("project slug 只允许 [a-z0-9-]，且不能为空")
    if method_id is not None:
        method_page = config.wiki_root / "methods" / f"{method_id}.md"
        method_meta, method_body = read_page(method_page)
        if method_meta["status"] != "ready":
            raise WikiError(f"方法必须为 ready: {method_id}")
    template_meta, template_body = ready_page(config, entry_id)
    page = visual_path(config.wiki_root, entry_id)
    kind = page.parent.name
    template_records = section_text(template_body, "使用记录")
    project = config.wiki_root / "projects" / f"{slug}.md"
    if project.exists():
        project_meta, project_body = read_page(project)
    else:
        project_meta = {"type": "project", "slug": slug, "title": title, "templates": []}
        project_body = f"# {title}\n\n## 使用的模板\n\n<!-- user:start -->\n<!-- user:end -->\n"
    project_records = section_text(project_body, "使用的模板")
    if entry_id not in project_meta["templates"]:
        project_meta["templates"].append(entry_id)
    if method_id is not None and method_id not in project_meta.setdefault("methods", []):
        project_meta["methods"].append(method_id)
    today = date.today().isoformat()
    prefix = rf"^- \d{{4}}-\d{{2}}-\d{{2}} \[\[{kind}/{re.escape(entry_id)}\|.*\]\]，输出 `{re.escape(output)}`"
    suffix = (f"；方法 [[methods/{method_id}|{method_meta['title']}]]"
              if method_id is not None else "")
    existing = re.search(prefix + re.escape(suffix) + r"(?:；(?!方法 \[\[methods/).*)?$", project_records, re.M)
    if existing is None:
        line = f"- {today} [[{kind}/{entry_id}|{template_meta['title']}]]，输出 `{output}`"
        line += suffix
        if note:
            line += f"；{note}"
        project_body = append_record(project_body, "使用的模板", line)
    linked_project = re.search(rf"^- \d{{4}}-\d{{2}}-\d{{2}} \[\[projects/{re.escape(slug)}\|.*\]\]$",
                               template_records, re.M)
    if linked_project is None:
        template_body = append_record(template_body, "使用记录", f"- {today} [[projects/{slug}|{title}]]")
    write_page(project, project_meta, project_body)
    write_page(page, template_meta, template_body)
    if method_id is not None:
        linked = re.search(rf"^- \d{{4}}-\d{{2}}-\d{{2}} \[\[projects/{re.escape(slug)}\|.*\]\]$",
                           section_text(method_body, "使用记录"), re.M)
        if linked is None:
            method_body = append_record(method_body, "使用记录", f"- {today} [[projects/{slug}|{title}]]")
        write_page(method_page, method_meta, method_body)
    save(config, f"use {entry_id} in {slug}")


_SAFE_RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_RECEIPT_PASS_STATES = frozenset({"completed", "success", "pass", "passed", "succeeded", "ok"})
_RECEIPT_FAIL_STATES = frozenset({
    "failed", "failure", "error", "errored", "running", "pending", "queued",
    "cancelled", "canceled", "aborted", "timeout", "timed_out", "in_progress",
    "started", "skipped", "not_run",
})


def _assert_receipt_succeeded(receipt: dict, clean_run: str) -> None:
    """Require explicit success evidence in the receipt (never default missing status to completed)."""
    raw_status = receipt.get("status") if "status" in receipt else receipt.get("state")
    status_norm = str(raw_status or "").strip().lower()
    if status_norm in _RECEIPT_PASS_STATES:
        return
    if status_norm in _RECEIPT_FAIL_STATES:
        raise WikiError(f"run {clean_run} 状态为 {raw_status}，不能登记为成功使用")
    exit_code = receipt.get("exit_code")
    if isinstance(exit_code, int) and not isinstance(exit_code, bool) and exit_code == 0:
        return
    if status_norm:
        raise WikiError(f"run {clean_run} 状态为 {raw_status}（非明确成功状态），不能登记为成功使用")
    raise WikiError(
        f"run {clean_run} 收据缺少明确成功状态"
        f"（status/state ∈ {sorted(_RECEIPT_PASS_STATES)} 或 exit_code=0），不能登记为成功使用"
    )


def _verified_current_run(project_root: Path, run_id: str) -> dict:
    """Verify run provenance via a real `01_analysis/runs/<run_id>/receipt.json` or legacy `wiki-use/_project/runs/<run_id>/receipt.json`.

    Both paths REQUIRE an existing receipt JSON file with an explicit success status;
    a missing/typo'd run_id raises WikiError (no silent project-directory fallback).
    """
    root = Path(project_root)
    if not root.is_dir():
        raise WikiError(f"课题目录不存在: {root}")
    clean_run = (run_id or "").strip()
    if not clean_run or not _SAFE_RUN_ID_RE.fullmatch(clean_run):
        raise WikiError(f"run_id 非法（仅允许字母、数字、点、连字符和下划线）: {run_id!r}")

    candidates = (
        ("01_analysis/runs", root / "01_analysis" / "runs" / clean_run / "receipt.json"),
        ("wiki-use/_project/runs", root / "wiki-use" / "_project" / "runs" / clean_run / "receipt.json"),
    )
    for source_kind, receipt_path in candidates:
        if not receipt_path.is_file():
            continue
        try:
            receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            raise WikiError(f"run {clean_run} 收据解析失败: {type(exc).__name__}") from exc
        if not isinstance(receipt, dict):
            raise WikiError(f"run {clean_run} 收据根节点必须为 JSON 对象")
        _assert_receipt_succeeded(receipt, clean_run)
        return {
            "has_receipt": True,
            "provenance_source": source_kind,
            "state": {"tasks": receipt.get("tasks") if isinstance(receipt.get("tasks"), dict) else {}},
            "run": {"task": str(receipt.get("task") or "")},
            "receipt": receipt,
            "project_id": str(receipt.get("project_id") or root.name),
            "revision": receipt.get("revision", 1),
        }

    raise WikiError(
        f"找不到 run {clean_run} 的执行收据（需 <课题>/01_analysis/runs/{clean_run}/receipt.json "
        f"或 <课题>/wiki-use/_project/runs/{clean_run}/receipt.json）；请核对 run id 是否拼写正确"
    )


def record_method_use(config: Config, method_id: str, slug: str, title: str, *,
                      project_root: Path, run_id: str, note: str | None = None) -> None:
    """Register a *successful analysis-only* method use — no figure is invented.

    Requires a real `<project>/01_analysis/runs/<run_id>/receipt.json` or legacy
    `<project>/wiki-use/_project/runs/<run_id>/receipt.json` with an explicit success
    status and method/implementation binding; missing/typo'd run ids are rejected.
    """
    if re.fullmatch(r"[a-z0-9-]+", slug) is None:
        raise WikiError("project slug 只允许 [a-z0-9-]，且不能为空")
    method_page = config.wiki_root / "methods" / f"{method_id}.md"
    if not method_page.is_file():
        raise WikiError(f"方法页不存在: {method_id}")
    method_meta, method_body = read_page(method_page)
    if method_meta["status"] != "ready":
        raise WikiError(f"方法必须为 ready: {method_id}")
    clean_run = (run_id or "").strip()
    proof = _verified_current_run(Path(project_root), clean_run)
    declared_impls = [
        impl.get("id")
        for impl in (method_meta.get("implementations") or [])
        if isinstance(impl, dict) and isinstance(impl.get("id"), str) and impl.get("id").strip()
    ]
    declared_set = set(declared_impls)

    receipt = proof["receipt"]
    task_name = proof["run"]["task"]
    task = (proof["state"]["tasks"].get(task_name) or {}) if task_name else {}
    fam_id = (task.get("family_id") or task.get("method_id")
              or receipt.get("family_id") or receipt.get("method_id"))
    if fam_id is None:
        raise WikiError(
            f"run {clean_run} 收据未绑定方法 ID（family_id / method_id 缺失），"
            "不据标题或臆测归属登记使用")
    if fam_id != method_id:
        raise WikiError(
            f'运行 {clean_run} 的任务绑定家族为 {fam_id}，'
            f'不是 {method_id}；不据标题或臆测归属登记使用')

    impl_id = task.get("implementation_id") or receipt.get("implementation_id")
    if declared_set:
        if impl_id is None:
            raise WikiError(
                f'run {clean_run} 收据未绑定 implementation_id，方法页声明了实现'
                f' {sorted(declared_set)}；缺少具体分支证据不登记')
        if impl_id not in declared_set:
            raise WikiError(
                f'运行 {clean_run} 绑定实现 {impl_id} 不在方法页声明的实现'
                f' {sorted(declared_set)} 中；缺少具体分支证据不登记')

    impl_label = impl_id or (declared_impls[0] if len(declared_impls) == 1 else "unspecified")
    project = config.wiki_root / "projects" / f"{slug}.md"
    if project.exists():
        project_meta, project_body = read_page(project)
    else:
        project_meta = {"type": "project", "slug": slug, "title": title,
                        "templates": [], "methods": []}
        project_body = (f"# {title}\n\n## 使用的模板\n\n## 使用的方法\n\n"
                        "<!-- user:start -->\n<!-- user:end -->\n")
    if "## 使用的方法" not in project_body:
        project_body = project_body.replace("<!-- user:start -->",
                                            "## 使用的方法\n\n<!-- user:start -->", 1)
    if method_id not in project_meta.setdefault("methods", []):
        project_meta["methods"].append(method_id)
    today = date.today().isoformat()
    records = section_text(project_body, "使用的方法")
    prov_detail = (
        f"收据 `{proof['provenance_source']}`"
        + (f"，任务 `{task_name}`" if task_name else "")
        + f"，实现 `{impl_label}`，{proof['project_id']}@r{proof['revision']}"
    )
    line = (f"- {today} [[methods/{method_id}|{method_meta['title']}]]，"
            f"分析运行 `{clean_run}`（{prov_detail}）；"
            "仅分析登记，无配图")
    if note:
        line += f"；{note}"
    exists = re.search(
        rf"^- \d{{4}}-\d{{2}}-\d{{2}} \[\[methods/{re.escape(method_id)}\|.*\]\]，"
        rf"分析运行 `{re.escape(clean_run)}`", records, re.M)
    if exists is None:
        project_body = append_record(project_body, "使用的方法", line)
    write_page(project, project_meta, project_body)
    linked = re.search(rf"^- \d{{4}}-\d{{2}}-\d{{2}} \[\[projects/{re.escape(slug)}\|.*\]\]（分析 `{re.escape(clean_run)}`）$",
                       section_text(method_body, "使用记录"), re.M)
    if linked is None:
        method_body = append_record(
            method_body, "使用记录",
            f"- {today} [[projects/{slug}|{title}]]（分析 `{clean_run}`）")
    write_page(method_page, method_meta, method_body)
    save(config, f"use method {method_id} in {slug} (run {clean_run})")
