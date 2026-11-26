"""Standard JSON-RPC 2.0 stdio MCP Server for Research Wiki & Bio-Template Studio."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from rwiki.agent_flow import list_playbooks, route_flow
from rwiki.config import Config, load_config, prepare_env
from rwiki.context_pack import build_context_pack
from rwiki.dream import consolidate_memory
from rwiki.errors import WikiError
from rwiki.finder import show as finder_show
from rwiki.method_verify import _sanitize_text
from rwiki.paper_workflow import paper_next
from rwiki.project_tracker import add_project_step
from rwiki.search import search as wiki_search
from rwiki.studio import dispatch_studio, render_studio_code
from rwiki.suggest import suggest_next_steps

SERVER_INFO = {"name": "research-wiki-mcp", "version": "3.0.0"}
PROTOCOL_VERSION = "2024-11-05"
_MAX_MCP_FRAME_BYTES = 16 * 1024 * 1024
_MAX_MCP_HEADER_LINE_BYTES = 16 * 1024
_MAX_JSON_DEPTH = 128

TOOLS: list[dict[str, Any]] = [
    {
        "name": "rwiki_next",
        "description": "查询生信方法/模板/接口的下一步分析分支、标准中间表与配套可视化模板。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "node_id": {"type": "string", "description": "当前方法、模板或接口 ID（如 cell-type-annotation）"},
                "query": {"type": "string", "description": "可选关键词过滤（如 拟时序、细胞比例）", "default": ""},
            },
            "required": ["node_id"],
        },
    },
    {
        "name": "rwiki_search",
        "description": "使用 SQLite FTS5 (BM25) 检索知识库页面、配方、模板与方法。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "检索关键词"},
                "kind": {"type": "string", "description": "可选类型过滤 (method/template/recipe/interface/scenario/project)"},
                "level": {"type": "string", "description": "可选级别过滤 (L0/L1/L2)"},
                "runnable": {"type": "boolean", "description": "仅返回可直接运行的条目", "default": False},
                "limit": {"type": "integer", "description": "最大返回条数", "default": 10},
                "scope": {"type": "string", "description": "knowledge 或 source", "default": "knowledge"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "rwiki_show",
        "description": "查看指定条目（模板、配方、方法、接口、场景或 L0 条目）的完整说明与输入输出。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "entry_id": {"type": "string", "description": "条目 ID 或 <source>:<item>"},
            },
            "required": ["entry_id"],
        },
    },
    {
        "name": "rwiki_render_code",
        "description": "根据课题数据路径、列名映射 bindings 与参数 parameters 实时渲染 R/Python 代码。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "id": {"type": "string", "description": "模板、配方或方法 ID"},
                "project_dir": {"type": "string", "default": ""},
                "data_file": {"type": "string", "default": ""},
                "bindings": {"type": "object", "default": {}},
                "parameters": {"type": "object", "default": {}},
            },
            "required": ["id"],
        },
    },
    {
        "name": "rwiki_dispatch",
        "description": "将渲染后的脚本、bindings.json 与最小资产闭包派发到目标课题目录 wiki-use/<id>/。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "id": {"type": "string", "description": "模板、配方或方法 ID"},
                "project_dir": {"type": "string", "description": "目标课题目录绝对路径"},
                "data_file": {"type": "string", "default": ""},
                "bindings": {"type": "object", "default": {}},
                "parameters": {"type": "object", "default": {}},
                "code": {"type": "string", "description": "可选的自定义覆盖代码"},
            },
            "required": ["id", "project_dir"],
        },
    },
    {
        "name": "rwiki_add_project_step",
        "description": "向 wiki/projects/<project_id>.md 追加一条 3 行课题步进记录（所用模版/观察结果与排坑/触发下一步）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_id": {"type": "string", "description": "课题 slug ID"},
                "title": {"type": "string", "description": "步骤标题"},
                "templates": {"type": "string", "default": "", "description": "所用分析或可视化模版"},
                "observation": {"type": "string", "default": "", "description": "观察结果与排坑"},
                "next_branch": {"type": "string", "default": "", "description": "触发下一步分支"},
                "project_title": {"type": "string", "description": "新建课题卡时的标题"},
            },
            "required": ["project_id", "title"],
        },
    },
    {
        "name": "rwiki_dream",
        "description": "运行只读离线记忆巩固（Dreaming），扫描近期日志、课题排坑、本地 lessons.jsonl / _project lessons、验证陈旧度与历史配方覆盖，返回行动提案。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "since_days": {"type": "integer", "default": 30, "minimum": 1, "maximum": 3650, "description": "回读近期日志窗口天数（1-3650）"},
                "project_roots": {"type": "array", "items": {"type": "string"}, "default": [], "description": "可选本机课题目录列表"},
            },
        },
    },
    {
        "name": "rwiki_pack",
        "description": "按课题、场景、方法、阶段或文献复刻角色装配一份受控字符预算的只读聚焦记忆包（Focused Context Pack），供子代理直接消费。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_id": {"type": "string", "description": "Wiki 课题卡 slug"},
                "scenario_id": {"type": "string", "description": "决策树场景 id"},
                "method_ids": {"type": "array", "items": {"type": "string"}, "default": [], "description": "目标分析方法 id 列表"},
                "stage": {"type": "string", "default": "", "description": "可选阶段过滤词"},
                "project_root": {"type": "string", "description": "可选本机课题目录（纳入 summary.md 与 accepted lessons）"},
                "paper_id": {"type": "string", "description": "可选文献工作区 paper_id（生成子代理窄任务卡）"},
                "role": {"type": "string", "enum": ["analysis", "figure"], "description": "配合 paper_id 使用的子代理角色"},
                "target": {"type": "string", "description": "配合 paper_id 使用的目标步骤 step_id 或图号（如 fig01）"},
                "max_chars": {"type": "integer", "default": 4000, "description": "Markdown 字符预算上限（最小 400）"},
            },
        },
    },
    {
        "name": "rwiki_paper_next",
        "description": "只读查询文献复刻工作区的实时 8 阶段状态机、Gate 1-4 门禁状态、失效原因与精确下一步 CLI 动作。",
        "inputSchema": {
            "type": "object",
            "properties": {"paper_id": {"type": "string", "description": "文献工作区 ID"}},
            "required": ["paper_id"],
        },
    },
    {
        "name": "rwiki_flow",
        "description": "只读 Agent 课题调用路由器（analyze / plot / closeout / auto），支持 <=64KB 流式脱敏 CSV/TSV 表头自动识别与防跳步确认清单。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "mode": {"type": "string", "enum": ["auto", "analyze", "plot", "closeout"], "default": "auto"},
                "intent": {"type": "string", "default": "", "description": "课题需求/分析问题/目标图型描述"},
                "data_path": {"type": "string", "description": "可选本机 CSV/TSV 数据表路径（仅脱敏嗅探表头与类型）"},
                "encoding": {"type": "string", "description": "可选编码（默认严格 utf-8-sig；旧中文表传 gb18030，禁用 latin-1）"},
                "has_header": {"type": "boolean", "description": "显式确认首行为表头行（默认自动检测标识符表头）"},
                "no_header": {"type": "boolean", "description": "显式声明数据表无表头行（强制使用合成列名 col_1..col_N）"},
                "project_id": {"type": "string", "description": "可选 Wiki 课题卡 slug"},
                "project_root": {"type": "string", "description": "可选本机课题目录"},
                "method_id": {"type": "string", "description": "可选聚焦分析方法 id"},
                "limit": {"type": "integer", "default": 3},
                "since_days": {"type": "integer", "default": 30},
                "list_playbooks": {"type": "boolean", "default": False, "description": "为 true 时仅返回全部剧本目录"},
            },
        },
    },
]


def _strict_int(value: Any, name: str, default: int) -> int:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int):
        raise WikiError(f"参数 {name} 必须为整数")
    return value


def _str_list(value: Any, name: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise WikiError(f"参数 {name} 必须为字符串列表")
    return [item.strip() for item in value if item.strip()]


def _opt_str(value: Any, name: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise WikiError(f"参数 {name} 必须为字符串")
    return value.strip() or None


def call_tool(config: Config, name: str, arguments: dict[str, Any] | None = None) -> Any:
    args = dict(arguments or {})
    if name == "rwiki_next":
        return suggest_next_steps(config, str(args["node_id"]), query=str(args.get("query") or ""))
    if name == "rwiki_search":
        return wiki_search(
            config,
            str(args["query"]),
            kind=args.get("kind"),
            level=args.get("level"),
            runnable=bool(args.get("runnable", False)),
            limit=_strict_int(args.get("limit"), "limit", 10),
            scope=str(args.get("scope") or "knowledge"),
        )
    if name == "rwiki_show":
        return finder_show(config, str(args["entry_id"]))
    if name == "rwiki_render_code":
        return render_studio_code(
            config,
            entry_id=str(args.get("id") or args.get("entry_id")),
            project_dir=str(args.get("project_dir") or ""),
            data_file=str(args.get("data_file") or ""),
            bindings=args.get("bindings") or {},
            parameters=args.get("parameters") or {},
        )
    if name == "rwiki_dispatch":
        return dispatch_studio(
            config,
            entry_id=str(args.get("id") or args.get("entry_id")),
            project_dir=str(args["project_dir"]),
            data_file=str(args.get("data_file") or ""),
            bindings=args.get("bindings") or {},
            parameters=args.get("parameters") or {},
            code=args.get("code"),
        )
    if name == "rwiki_add_project_step":
        return add_project_step(
            config,
            str(args["project_id"]),
            title=str(args["title"]),
            templates=args.get("templates") or "",
            observation=args.get("observation") or "",
            next_branch=args.get("next_branch") or "",
            project_title=args.get("project_title"),
            commit=True,
        )
    if name == "rwiki_dream":
        roots = [Path(p) for p in _str_list(args.get("project_roots"), "project_roots")]
        days = _strict_int(args.get("since_days"), "since_days", 30)
        if days < 1 or days > 3650:
            raise WikiError("参数 since_days 必须为 1 到 3650 之间的整数")
        return consolidate_memory(config, since_days=days, project_roots=roots or None)
    if name == "rwiki_pack":
        methods = _str_list(args.get("method_ids"), "method_ids")
        raw_proot = _opt_str(args.get("project_root"), "project_root")
        return build_context_pack(
            config,
            project_id=_opt_str(args.get("project_id"), "project_id"),
            scenario_id=_opt_str(args.get("scenario_id"), "scenario_id"),
            method_ids=methods or None,
            stage=_opt_str(args.get("stage"), "stage"),
            project_root=Path(raw_proot) if raw_proot else None,
            paper_id=_opt_str(args.get("paper_id"), "paper_id"),
            role=_opt_str(args.get("role"), "role"),
            target=_opt_str(args.get("target"), "target"),
            max_chars=_strict_int(args.get("max_chars"), "max_chars", 4000),
        )
    if name == "rwiki_paper_next":
        pid = _opt_str(args.get("paper_id"), "paper_id")
        if not pid:
            raise WikiError("参数 paper_id 必须为非空字符串")
        return paper_next(config, pid)
    if name == "rwiki_flow":
        raw_list = args.get("list_playbooks", False)
        if not isinstance(raw_list, bool):
            raise WikiError("参数 list_playbooks 必须为布尔值")
        if raw_list:
            return list_playbooks()
        has_hdr = args.get("has_header")
        no_hdr = args.get("no_header")
        if has_hdr is not None and not isinstance(has_hdr, bool):
            raise WikiError("参数 has_header 必须为布尔值")
        if no_hdr is not None and not isinstance(no_hdr, bool):
            raise WikiError("参数 no_header 必须为布尔值")
        if has_hdr is True and no_hdr is True:
            raise WikiError("参数 has_header 与 no_header 不能同时为 true")
        eff_hdr: bool | None = False if no_hdr is True else has_hdr
        raw_data = _opt_str(args.get("data_path"), "data_path")
        raw_proot = _opt_str(args.get("project_root"), "project_root")
        return route_flow(
            config,
            mode=_opt_str(args.get("mode"), "mode") or "auto",
            intent=_opt_str(args.get("intent"), "intent") or "",
            data_path=Path(raw_data) if raw_data else None,
            encoding=_opt_str(args.get("encoding"), "encoding"),
            has_header=eff_hdr,
            project_id=_opt_str(args.get("project_id"), "project_id"),
            project_root=Path(raw_proot) if raw_proot else None,
            method_id=_opt_str(args.get("method_id"), "method_id"),
            limit=_strict_int(args.get("limit"), "limit", 3),
            since_days=_strict_int(args.get("since_days"), "since_days", 30),
        )
    raise WikiError(f"未知 MCP 工具: {name}")


def _reject_json_constant(token: str) -> Any:
    raise ValueError(f"non-standard JSON constant: {token}")


def _check_json_scalars(value: Any, depth: int = 0) -> str | None:
    if depth > _MAX_JSON_DEPTH:
        return f"JSON nesting depth exceeds limit ({_MAX_JSON_DEPTH})"
    if isinstance(value, float) and (value != value or value in (float("inf"), float("-inf"))):
        return "non-finite JSON number (NaN/Infinity)"
    if isinstance(value, str):
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            return "invalid Unicode scalar (lone surrogate)"
    elif isinstance(value, list):
        for item in value:
            err = _check_json_scalars(item, depth + 1)
            if err:
                return err
    elif isinstance(value, dict):
        for k, v in value.items():
            err = _check_json_scalars(k, depth + 1) or _check_json_scalars(v, depth + 1)
            if err:
                return err
    return None


def dispatch_mcp_request(config: Config, message: dict[str, Any]) -> dict[str, Any] | None:
    """Handle one JSON-RPC 2.0 MCP request; return None ONLY for valid notifications."""
    if not isinstance(message, dict):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request: expected JSON object"}}
    scalar_err = _check_json_scalars(message)
    if scalar_err is not None:
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": f"Invalid Request: {scalar_err}"}}
    has_id = "id" in message
    msg_id = message.get("id")
    if has_id and msg_id is not None and (isinstance(msg_id, bool) or not isinstance(msg_id, (int, str))):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request: id must be string, integer, or null"}}
    if message.get("jsonrpc") != "2.0":
        return {"jsonrpc": "2.0", "id": msg_id if has_id else None, "error": {"code": -32600, "message": "Invalid Request: jsonrpc version must be '2.0'"}}
    raw_method = message.get("method")
    if not isinstance(raw_method, str) or not raw_method.strip():
        return {"jsonrpc": "2.0", "id": msg_id if has_id else None, "error": {"code": -32600, "message": "Invalid Request: missing or invalid method"}}
    method = raw_method.strip()
    raw_params = message.get("params")
    if raw_params is not None and not isinstance(raw_params, dict):
        return {"jsonrpc": "2.0", "id": msg_id if has_id else None, "error": {"code": -32602, "message": "Invalid params: expected JSON object"}}
    params = raw_params if isinstance(raw_params, dict) else {}
    if not has_id:
        return None

    try:
        if method == "initialize":
            result: Any = {"protocolVersion": PROTOCOL_VERSION, "capabilities": {"tools": {"listChanged": False}}, "serverInfo": SERVER_INFO}
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": TOOLS}
        elif method == "tools/call":
            tool_name = str(params.get("name") or "")
            raw_tool_args = params.get("arguments")
            if raw_tool_args is not None and not isinstance(raw_tool_args, dict):
                result = {"content": [{"type": "text", "text": "参数 arguments 必须为 JSON 对象"}], "isError": True}
            else:
                try:
                    payload = call_tool(config, tool_name, raw_tool_args or {})
                    result = {
                        "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False, indent=2)}],
                        "structuredContent": payload,
                        "isError": False,
                    }
                except (WikiError, KeyError, TypeError, ValueError, OSError, OverflowError) as exc:
                    msg = _sanitize_text(str(exc)) if isinstance(exc, WikiError) else _sanitize_text(f"{type(exc).__name__}: {exc}")
                    result = {"content": [{"type": "text", "text": msg}], "isError": True}
        else:
            return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": -32601, "message": f"Method not found: {method}"}}
        return {"jsonrpc": "2.0", "id": msg_id, "result": result}
    except Exception as exc:
        return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": -32603, "message": str(exc)}}


def _parse_strict_content_length(raw_len: bytes) -> int | None:
    """Parse ASCII decimal Content-Length within 16 MB cap."""
    if not raw_len or not raw_len.isascii() or not raw_len.isdigit():
        return None
    trimmed = raw_len.lstrip(b"0") or b"0"
    if len(trimmed) > 9:
        return None
    val = int(trimmed.decode("ascii"))
    return val if 0 <= val <= _MAX_MCP_FRAME_BYTES else None


def _write_mcp_response(out_buf, resp: dict[str, Any], *, framed: bool) -> None:
    try:
        encoded = json.dumps(resp, ensure_ascii=False).encode("utf-8")
    except UnicodeEncodeError:
        encoded = json.dumps(resp, ensure_ascii=True).encode("ascii")
    out_buf.write((f"Content-Length: {len(encoded)}\r\n\r\n".encode("ascii") + encoded) if framed else (encoded + b"\n"))
    out_buf.flush()


def serve_stdio(config: Config) -> int:
    """Serve JSON-RPC 2.0 over binary stdio supporting Content-Length framing and NDJSON (16 MB cap)."""
    in_buf = sys.stdin.buffer
    out_buf = sys.stdout.buffer
    err_req = lambda detail: {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": f"Invalid Request: {detail}"}}
    err_parse = lambda detail: {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": f"Parse error: {detail}"}}

    while True:
        first = in_buf.readline(_MAX_MCP_HEADER_LINE_BYTES + 3)
        if not first:
            break
        if not first.endswith(b"\n") and len(first) > _MAX_MCP_HEADER_LINE_BYTES:
            if first.lstrip().lower().startswith((b"content-length:", b"content-type:")):
                _write_mcp_response(out_buf, err_req("header line exceeds maximum allowed byte length"), framed=True)
                break
            rest = in_buf.readline(_MAX_MCP_FRAME_BYTES - len(first) + 3)
            full = first + rest
            if len(full.rstrip(b"\r\n")) > _MAX_MCP_FRAME_BYTES:
                while rest and not rest.endswith(b"\n"):
                    rest = in_buf.readline(65536)
                _write_mcp_response(out_buf, err_req("message exceeds maximum allowed byte length"), framed=False)
                continue
            first = full

        stripped = first.strip()
        if not stripped:
            continue
        if stripped.lower().startswith((b"content-length:", b"content-type:")):
            headers: dict[bytes, bytes] = {}
            cur: bytes | None = stripped
            bad = False
            while cur:
                if b":" not in cur:
                    bad = True
                else:
                    hk, hv = cur.split(b":", 1)
                    k_norm = hk.strip().lower()
                    if k_norm == b"content-length" and k_norm in headers:
                        bad = True
                    headers[k_norm] = hv.strip()
                nxt = in_buf.readline(_MAX_MCP_HEADER_LINE_BYTES + 3)
                if not nxt.endswith(b"\n") and len(nxt) > _MAX_MCP_HEADER_LINE_BYTES:
                    bad = True
                    break
                cur = nxt.strip() if nxt else b""
            length = None if bad or b"content-length" not in headers else _parse_strict_content_length(headers[b"content-length"])
            if length is None:
                _write_mcp_response(out_buf, err_req("invalid or out-of-range Content-Length header"), framed=True)
                break
            body = in_buf.read(length)
            if len(body) < length:
                _write_mcp_response(out_buf, err_parse("truncated frame"), framed=True)
                break
            framed = True
            raw_json = body
        else:
            if len(stripped) > _MAX_MCP_FRAME_BYTES:
                _write_mcp_response(out_buf, err_req("message exceeds maximum allowed byte length"), framed=False)
                continue
            framed = False
            raw_json = stripped

        try:
            req = json.loads(raw_json.decode("utf-8"), parse_constant=_reject_json_constant)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            _write_mcp_response(out_buf, err_parse(type(exc).__name__), framed=framed)
            continue
        except (RecursionError, ValueError, MemoryError):
            _write_mcp_response(out_buf, err_req("JSON limit or constant error"), framed=framed)
            continue
        resp = dispatch_mcp_request(config, req)
        if resp is not None:
            _write_mcp_response(out_buf, resp, framed=framed)
    return 0


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="Research Wiki MCP Server (stdio)")
    ap.add_argument("--config", type=Path, default=Path(__file__).resolve().parent / "config.json")
    ap.add_argument("--wiki-root", type=Path)
    args = ap.parse_args(argv)
    config = load_config(args.config, args.wiki_root)
    prepare_env(config)
    return serve_stdio(config)


if __name__ == "__main__":
    raise SystemExit(main())
