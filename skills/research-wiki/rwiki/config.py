import json
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

from .errors import WikiError


@dataclass(frozen=True)
class Config:
    wiki_root: Path
    gallery_root: Path
    taxonomy: Path
    python_exe: Path
    rscript_exe: Path
    port: int
    function_defaults: dict = field(default_factory=dict)
    single_panel_only: bool = False
    push_guard: dict = field(default_factory=dict)
    github: dict = field(default_factory=dict)
    # v2: upstream snapshots, run work dirs and the Wiki-only R libraries live outside the Wiki.
    sources_root: Path | None = None
    work_root: Path | None = None
    r_libs: tuple[Path, ...] = ()
    cran_mirror: str = "https://cloud.r-project.org/"
    # 运行入口准备的进程环境：{"vars": {...}, "path_prepend": [...]}，见 prepare_env。
    env: dict = field(default_factory=dict)


PYTHON_ENV_OVERRIDES = {"bio-python": "RWIKI_BIO_PYTHON", "cadd-python": "RWIKI_CADD_PYTHON", "wiki-python": "RWIKI_WIKI_PYTHON"}
ALLOWED_PYTHON_ENVS = tuple(PYTHON_ENV_OVERRIDES.keys())


def _unsupported_python_env(raw: object) -> WikiError:
    return WikiError(f"不支持的 python_env: {raw!r}（仅支持 {', '.join(ALLOWED_PYTHON_ENVS)}）")


def _normalize_python_env_name(value: str) -> str:
    raw = value
    normalized = value.strip().lower()
    if normalized not in ALLOWED_PYTHON_ENVS:
        raise _unsupported_python_env(raw)
    return normalized


def read_declared_python_env(manifest_or_dir: Path | dict | None) -> str | None:
    """Read an optional logical Python environment declaration from runtime.json or one implementation.

    Missing runtime.json returns None (preserving legacy defaults). An existing runtime.json
    with invalid JSON, non-object root, or malformed python_env fails closed with WikiError.
    """
    if manifest_or_dir is None:
        return None
    data: dict | None = None
    if isinstance(manifest_or_dir, dict):
        data = manifest_or_dir
    elif isinstance(manifest_or_dir, Path):
        path = manifest_or_dir / "runtime.json" if manifest_or_dir.is_dir() else manifest_or_dir
        if path.name == "runtime.json" and os.path.lexists(path):
            if not path.is_file():
                raise WikiError(f"runtime.json 不可读或不是普通文件: {path.name}")
            try:
                parsed = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise WikiError(f"runtime.json 无法解析: {type(exc).__name__}") from exc
            if not isinstance(parsed, dict):
                raise WikiError("runtime.json 根节点必须为 JSON 对象")
            data = parsed
    if not isinstance(data, dict):
        return None
    py_env: str | None = None
    if "python_env" in data:
        value = data["python_env"]
        if not isinstance(value, str) or not value.strip():
            raise _unsupported_python_env(value)
        py_env = _normalize_python_env_name(value)
    if "env" in data:
        candidate = data["env"]
        if not isinstance(candidate, dict):
            if not isinstance(candidate, str) or not candidate.strip():
                raise _unsupported_python_env(candidate)
            alias_env = _normalize_python_env_name(candidate)
            if py_env is None:
                py_env = alias_env
    return py_env


def find_python_env(config: Config, env_name: str, *, environ=None) -> Path | None:
    """Find a sibling isolated Python environment without resolving venv launcher symlinks."""
    environ = os.environ if environ is None else environ
    env_name = _normalize_python_env_name(str(env_name))
    var = PYTHON_ENV_OVERRIDES[env_name]
    raw = environ.get(var, "").strip()
    if raw:
        candidate = Path(raw).expanduser()
        if candidate.is_file():
            return Path(os.path.abspath(str(candidate)))
        raise WikiError(f"环境变量 {var} 指向的 Python 解释器不存在")

    if env_name == "bio-python":
        return config.python_exe if config.python_exe and Path(config.python_exe).is_file() else None

    py_path = Path(os.path.abspath(str(config.python_exe)))
    current_env_dir = py_path.parent.parent if py_path.parent.name.lower() in ("scripts", "bin") else py_path.parent
    roots = [current_env_dir.parent]
    for base in (config.sources_root, config.work_root):
        if base is not None:
            roots.append(Path(os.path.abspath(str(base))).parent)

    seen = set()
    for root in roots:
        key = os.path.normcase(os.path.normpath(str(root)))
        if key in seen:
            continue
        seen.add(key)
        for rel in ("python.exe", "Scripts/python.exe", "bin/python", "bin/python3"):
            candidate = root / env_name / rel
            if candidate.is_file():
                return candidate
    return None


def resolve_python_env(config: Config, env_name: str | None = None, *, environ=None) -> tuple[Path, str]:
    """Resolve a declared logical environment, failing closed when it is unavailable."""
    environ = os.environ if environ is None else environ
    target_env = (env_name or "bio-python").strip().lower()
    if target_env not in ALLOWED_PYTHON_ENVS:
        raise _unsupported_python_env(env_name)
    if target_env == "bio-python" and not environ.get("RWIKI_BIO_PYTHON", "").strip():
        return config.python_exe, normalize_executable_label(config.python_exe, env_name="bio-python")
    executable = find_python_env(config, target_env, environ=environ)
    if executable is None:
        raise WikiError(
            f"未找到隔离 Python 环境 {target_env}（可设置 {PYTHON_ENV_OVERRIDES[target_env]} 或在同级环境目录准备 {target_env}）"
        )
    return executable, target_env


def python_subprocess_env(executable: Path, env_name: str = "bio-python", *, base_env=None) -> dict[str, str]:
    """Build a child environment with the isolated env's runtime libraries ahead of PATH."""
    env = dict(os.environ if base_env is None else base_env)
    env["PYTHONUTF8"] = "1"
    py_path = Path(os.path.abspath(str(executable)))
    env_prefix = py_path.parent.parent if py_path.parent.name.lower() in ("scripts", "bin") else py_path.parent
    candidates = (
        env_prefix / "Library" / "bin",
        env_prefix / "Library" / "mingw-w64" / "bin",
        env_prefix / "Library" / "usr" / "bin",
        env_prefix / "Scripts",
        env_prefix / "bin",
        env_prefix,
    )
    front: list[str] = []
    seen: set[str] = set()
    for candidate in candidates:
        if not candidate.is_dir():
            continue
        key = os.path.normcase(os.path.normpath(str(candidate)))
        if key in seen:
            continue
        seen.add(key)
        front.append(str(candidate))
    tail: list[str] = []
    for item in env.get("PATH", "").split(os.pathsep):
        if not item:
            continue
        key = os.path.normcase(os.path.normpath(item))
        if key in seen:
            continue
        seen.add(key)
        tail.append(item)
    env["PATH"] = os.pathsep.join(front + tail)
    if env_name == "cadd-python":
        env["QT_QPA_PLATFORM"] = "offscreen"
    return env


def normalize_executable_label(executable: Path | str | None, *, env_name: str | None = None) -> str:
    """Return a portable logical executable label with no local path separators or drive letters."""
    label = str(env_name or "").strip()
    if label and not any(sep in label for sep in ("/", "\\", ":")):
        lowered = label.lower()
        if lowered in ALLOWED_PYTHON_ENVS:
            return lowered
        if lowered in ("rscript", "rscript.exe"):
            return "Rscript"
        if lowered.startswith("python"):
            return "python3"
        return label

    raw = str(executable or sys.executable).strip()
    parts = [part for part in re.split(r"[\\/]+", raw) if part]
    base = parts[-1].lower() if parts else ""
    if base in ("rscript", "rscript.exe"):
        return "Rscript"
    for part in reversed(parts):
        lowered = part.lower()
        if lowered in ALLOWED_PYTHON_ENVS:
            return lowered
    if base.startswith("python"):
        return "python3"
    if raw and not any(sep in raw for sep in ("/", "\\", ":")):
        return raw
    if parts:
        return Path(parts[-1]).stem or "unknown"
    return "unknown"


# 只在环境与 config.env.vars 都没给时补；git 身份不在此列，避免掩盖用户真实身份。
DEFAULT_ENV = {"GH_PROMPT_DISABLED": "1"}
# 这些变量决定写入身份、目标仓库或 guard 的范围，只能由调用方显式设置，不能写进共享配置。
FORBIDDEN_ENV = {"RWIKI_AGENT", "RWIKI_WIKI_ROOT", "RWIKI_BOOTSTRAP", "RWIKI_DEPLOYED_SKILL", "RWIKI_VAULT_ROOT",
                 "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY", "PATH"}


def _check_env(env) -> dict:
    if not isinstance(env, dict) or env.keys() - {"vars", "path_prepend"}:
        raise WikiError("env 只允许 vars 与 path_prepend")
    names = env.get("vars", {})
    if not isinstance(names, dict) or any(not isinstance(value, str) for value in names.values()):
        raise WikiError("env.vars 必须是 名称→字符串 的对象")
    forbidden = sorted(name for name in names if name.upper() in FORBIDDEN_ENV)
    if forbidden:
        raise WikiError("env.vars 不能设置 " + "、".join(forbidden) + "：它们决定写入身份、目标仓库或 guard 范围，"
                        "只能由调用方显式设置（PATH 用 env.path_prepend）")
    dirs = env.get("path_prepend", [])
    if not isinstance(dirs, list) or any(not isinstance(item, str) or not item for item in dirs):
        raise WikiError("env.path_prepend 必须是目录字符串列表")
    return {key: value for key, value in (("vars", dict(names)), ("path_prepend", list(dirs))) if value}


def prepare_env(config: Config, environ=None) -> None:
    """合并进程环境：已有环境变量 > config.env.vars > DEFAULT_ENV；不改 git config。

    path_prepend 中存在的目录按顺序放到 PATH 最前，已在 PATH 中的不重复添加。
    """
    environ = os.environ if environ is None else environ
    for key, value in {**DEFAULT_ENV, **config.env.get("vars", {})}.items():
        environ.setdefault(key, value)
    parts = [item for item in environ.get("PATH", "").split(os.pathsep) if item]
    seen = {os.path.normcase(os.path.normpath(item)) for item in parts}
    front = []
    for item in config.env.get("path_prepend", []):
        key = os.path.normcase(os.path.normpath(item))
        if key not in seen and Path(item).is_dir():
            seen.add(key)
            front.append(item)
    if front:
        environ["PATH"] = os.pathsep.join(front + parts)


def read_json(path: Path) -> dict:
    if not path.is_file():
        raise WikiError(f"JSON 文件不存在: {path}")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise WikiError(f"JSON 无法解析 {path}: {error}") from error


def load_config(path: Path, wiki_root: Path | None = None) -> Config:
    """wiki_root 覆盖顺序：参数（--wiki-root）> 环境变量 RWIKI_WIKI_ROOT > 配置文件。"""
    values = read_json(path)
    override = wiki_root or os.environ.get("RWIKI_WIKI_ROOT")
    if override:
        values["wiki_root"] = str(override)
    required = ("wiki_root", "gallery_root", "taxonomy", "python_exe", "rscript_exe")
    missing = [key for key in (*required, "port") if key not in values]
    if missing:
        raise WikiError(f"配置缺少: {', '.join(missing)}")
    single_only = values.get("single_panel_only", False)
    if not isinstance(single_only, bool):
        raise WikiError("single_panel_only 必须是布尔值")
    defaults = values.get("function_defaults", {})
    if not isinstance(defaults, dict) or defaults.keys() - {"sizing"}:
        raise WikiError("function_defaults 只允许 sizing 对象")
    if defaults:
        from .sizing import validate_policy
        try:
            defaults = {"sizing": validate_policy(defaults.get("sizing"))}
        except ValueError as error:
            raise WikiError(str(error)) from error
    libs = values.get("r_libs", [])
    if not isinstance(libs, list) or any(not isinstance(item, str) or not item for item in libs):
        raise WikiError("r_libs 必须是路径字符串列表")
    optional = {key: Path(values[key]).resolve() for key in ("sources_root", "work_root") if values.get(key)}
    return Config(*(Path(values[key]).resolve() for key in required), port=values["port"],
                  function_defaults=defaults, single_panel_only=single_only,
                  push_guard=values.get("push_guard", {}), github=values.get("github", {}),
                  r_libs=tuple(Path(item).resolve() for item in libs),
                  cran_mirror=values.get("cran_mirror", "https://cloud.r-project.org/"),
                  env=_check_env(values.get("env", {})), **optional)


def load_taxonomy(path: Path) -> dict:
    return read_json(path)["scenarios"]
