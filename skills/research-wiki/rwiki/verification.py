import json
import hashlib
import os
import shutil
import sys
from collections import OrderedDict
from datetime import datetime, timezone
from pathlib import Path
from threading import RLock

from PIL import Image, ImageChops, ImageStat
from .confine import confined
from .config import normalize_executable_label, read_declared_python_env
from .errors import WikiError

_DIGEST_CACHE_MAX = 8192
_DIGEST_CACHE: OrderedDict[tuple[str, int, int], str] = OrderedDict()
_DIGEST_LOCK = RLock()


def clear_digest_cache() -> None:
    """Clear the process-level SHA-256 digest cache."""
    with _DIGEST_LOCK:
        _DIGEST_CACHE.clear()


def digest(path: Path) -> str:
    """Return SHA-256 hex digest with thread-safe (path, mtime_ns, size) caching."""
    resolved = path.resolve()
    st = resolved.stat()
    key = (str(resolved), st.st_mtime_ns, st.st_size)
    with _DIGEST_LOCK:
        cached = _DIGEST_CACHE.get(key)
        if cached is not None:
            _DIGEST_CACHE.move_to_end(key)
            return cached
    h = hashlib.sha256()
    with resolved.open("rb") as fh:
        while True:
            chunk = fh.read(1048576)
            if not chunk:
                break
            h.update(chunk)
    value = h.hexdigest()
    with _DIGEST_LOCK:
        _DIGEST_CACHE[key] = value
        _DIGEST_CACHE.move_to_end(key)
        while len(_DIGEST_CACHE) > _DIGEST_CACHE_MAX:
            _DIGEST_CACHE.popitem(last=False)
    return value


def replay_inputs(target: Path) -> dict:
    """Execution inputs, excluding generated output and author notes."""
    root = target.parents[1]
    files = {}

    def add(path):
        if not confined(path, root, root) or not path.is_file():
            raise WikiError(f'回放输入不存在或越出 Wiki: {path}')
        files[path.relative_to(root).as_posix()] = digest(path)

    def template(folder):
        add(folder / 'spec.json')
        runtime_path = folder / 'runtime.json'
        if os.path.lexists(runtime_path):
            add(runtime_path)
        spec = json.loads((folder / 'spec.json').read_text(encoding='utf-8'))
        for key in ('entry', 'panel'):
            if key in spec:
                add(folder / spec[key])
        for p in sorted((folder / 'code').rglob('*')):
            if p.is_file() and '__pycache__' not in p.parts and p.suffix not in ('.pyc', '.pyo'):
                add(p)
        for tname, table in spec.get('tables', {}).items():
            slug = str(table.get('interface') or '').strip()
            if slug:
                from .interfaces import load_interface
                definition = load_interface(root, slug)
                # Only the table contract affects execution, not generated facts or notes.
                files[f'interfaces/{slug}#columns'] = hashlib.sha256(json.dumps(
                    definition['columns'], ensure_ascii=False, sort_keys=True).encode()).hexdigest()
            else:
                files[f'inline/{tname}#columns'] = hashlib.sha256(json.dumps(
                    table.get('columns') or {}, ensure_ascii=False, sort_keys=True).encode()).hexdigest()

    if target.parent.name == 'templates':
        template(target)
    else:
        add(target / 'layout.json')
        layout = json.loads((target / 'layout.json').read_text(encoding='utf-8'))
        for tid in sorted({p['template'] for p in layout['panels']}):
            template(root / 'templates' / tid)
    for p in sorted((target / 'example').rglob('*')):
        if p.is_file() and '__pycache__' not in p.parts:
            add(p)
    return files


def start_replay(target: Path) -> dict:
    out = target / 'verify'
    out.mkdir(exist_ok=True)
    receipt = out / 'verify.json'
    if receipt.is_file():
        history = out / 'history'
        history.mkdir(exist_ok=True)
        shutil.copyfile(receipt, history / (datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%f') + '.json'))
    receipt.write_text(json.dumps({'schema_version': 2, 'exit_code': 1,
        'timestamp': datetime.now(timezone.utc).isoformat(), 'state': 'not_completed'}), encoding='utf-8')
    return replay_inputs(target)


def _receipt_matches_template_env(target: Path, receipt: dict) -> bool:
    """Ensure a template/layout receipt matches the currently declared runtime environment."""
    root = target.parents[1]
    if target.parent.name == 'templates':
        spec = json.loads((target / 'spec.json').read_text(encoding='utf-8'))
        env_info = receipt.get('environment')
        if not isinstance(env_info, dict):
            return False
        if spec.get('language') == 'python':
            declared = read_declared_python_env(target)
            expected_env = declared or 'bio-python'
            recorded_py_env = env_info.get('python_env')
            if recorded_py_env is not None:
                if not isinstance(recorded_py_env, str) or normalize_executable_label(recorded_py_env, env_name=recorded_py_env) != expected_env:
                    return False
            recorded_exec = env_info.get('executable')
            if not isinstance(recorded_exec, str) or not recorded_exec.strip():
                return False
            norm_exec = normalize_executable_label(recorded_exec)
            if declared is not None:
                return norm_exec == expected_env
            return norm_exec not in ('cadd-python', 'Rscript')
        recorded_exec = env_info.get('executable')
        if not isinstance(recorded_exec, str) or not recorded_exec.strip():
            return False
        return normalize_executable_label(recorded_exec) == 'Rscript'

    layout = json.loads((target / 'layout.json').read_text(encoding='utf-8'))
    for tid in sorted({p['template'] for p in layout['panels']}):
        read_declared_python_env(root / 'templates' / tid)
    return True


def _inputs_match_receipt(target: Path, receipt: dict, current_inputs: dict) -> bool:
    """Compare receipt inputs against current replay_inputs with legacy runtime.json compatibility.

    Pre-item220 receipts do not list `templates/<id>/runtime.json` in `inputs`. Allow that omission
    ONLY when every omitted key is a template `runtime.json` whose declared python_env is absent
    (None, valid JSON) and the receipt itself records no non-default python_env.
    """
    recorded_inputs = receipt.get('inputs')
    if not isinstance(recorded_inputs, dict):
        return False
    if recorded_inputs == current_inputs:
        return True
    if not recorded_inputs.keys() <= current_inputs.keys():
        return False
    if any(recorded_inputs[key] != current_inputs[key] for key in recorded_inputs):
        return False

    env_info = receipt.get('environment')
    if not isinstance(env_info, dict):
        return False
    recorded_py_env = env_info.get('python_env')
    if recorded_py_env is not None:
        if (
            not isinstance(recorded_py_env, str)
            or normalize_executable_label(recorded_py_env, env_name=recorded_py_env) != 'bio-python'
        ):
            return False
    recorded_exec = env_info.get('executable')
    if isinstance(recorded_exec, str) and normalize_executable_label(recorded_exec) == 'cadd-python':
        return False

    root = target.parents[1]
    extra_keys = current_inputs.keys() - recorded_inputs.keys()
    for key in extra_keys:
        parts = key.split('/')
        if len(parts) != 3 or parts[0] != 'templates' or parts[2] != 'runtime.json':
            return False
        if read_declared_python_env(root / 'templates' / parts[1]) is not None:
            return False
    return True


def replay_available(target: Path) -> bool:
    from .read_cache import remember
    def build() -> bool:
        try:
            receipt = json.loads((target / 'verify/verify.json').read_text(encoding='utf-8'))
            if receipt.get('schema_version') != 2 or receipt.get('exit_code') != 0:
                return False
            if not _inputs_match_receipt(target, receipt, replay_inputs(target)):
                return False
            if not _receipt_matches_template_env(target, receipt):
                return False
            outputs = {ext: digest(target / f'verify/figure.{ext}') for ext in ('png', 'pdf', 'svg')
                       if (target / f'verify/figure.{ext}').stat().st_size > 0}
            return (len(outputs) == 3 and outputs == receipt.get('outputs')
                    and digest(target / 'preview.png') == outputs['png'])
        except (OSError, ValueError, AttributeError, KeyError, TypeError, WikiError, RecursionError):
            return False
    return remember(('replay-available', str(target)), build)


def record_preview(target: Path, mean: float | None = None, *, inputs: dict | None = None,
                   executable=None, python_env: str | None = None) -> None:
    current = replay_inputs(target)
    if inputs is not None and current != inputs:
        raise WikiError('回放期间输入发生变化，请重新回放')
    outputs = {ext: digest(target / f'verify/figure.{ext}') for ext in ('png', 'pdf', 'svg')}
    env_payload = {
        'executable': normalize_executable_label(executable, env_name=python_env),
        'controller_python': sys.version,
        'scope': '当前代码与示例的执行证据；不证明科学有效或任意数据适用',
    }
    if python_env:
        env_payload['python_env'] = normalize_executable_label(python_env, env_name=python_env)
    record = {"schema_version": 2, "timestamp": datetime.now(timezone.utc).isoformat(),
              "exit_code": 0, 'inputs': current, 'outputs': outputs,
              'environment': env_payload}
    if mean is not None:
        record["mean_absolute_difference"] = mean
    (target / "verify/verify.json").write_text(json.dumps(record, indent=2) + "\n",
                                             encoding="utf-8", newline="\n")
    shutil.copyfile(target / "verify/figure.png", target / "preview.png")


def compare_images(original: Path, output: Path) -> tuple[float, Path]:
    with Image.open(original) as source, Image.open(output) as rendered:
        left, right = source.convert("RGB"), rendered.convert("RGB")
    height = min(left.height, right.height)
    left = left.resize((round(left.width * height / left.height), height), Image.Resampling.LANCZOS)
    right = right.resize((round(right.width * height / right.height), height), Image.Resampling.LANCZOS)
    compare = Image.new("RGB", (left.width + 24 + right.width, height), "white")
    compare.paste(left, (0, 0))
    compare.paste(right, (left.width + 24, 0))
    path = output.parent / "compare.png"
    compare.save(path)
    difference = ImageChops.difference(left, right.resize(left.size, Image.Resampling.LANCZOS))
    return sum(ImageStat.Stat(difference).mean) / 3, path
