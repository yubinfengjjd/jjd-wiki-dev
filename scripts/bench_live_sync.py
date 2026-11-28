# -*- coding: utf-8 -*-
"""Item #76 benchmark: live ops/pages P95 latency + SSE write→delta latency.

Run with the wiki env interpreter:
  wiki-python/Scripts/python.exe scripts/bench_live_sync.py --config <real config.json>

Part A (real vault, read-only): spins uvicorn on an ephemeral port, warms then
measures N requests to /api/live/ops, /api/pages and a real `?w=360` thumbnail.

Part B (temporary isolated vault in tempfile.TemporaryDirectory): builds a
minimal vault, streams /api/events, performs `--rounds` edit rounds measuring
file-write→delta latency (P95 must be < 250 ms), then a 20-write burst which
must coalesce into 1-2 frames each < 4096 bytes.
"""
from __future__ import annotations

import argparse
import http.client
import json
import math
import socket
import statistics
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parents[1] / "skills" / "research-wiki"
if str(SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT))

OPS_BUDGET_MS = 30.0
SSE_BUDGET_MS = 250.0
SSE_MAX_FRAME = 4096


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, max(0, math.ceil(pct * len(ordered)) - 1))]


def _free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


_DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _http_get(url: str, timeout: float = 10.0):
    req = urllib.request.Request(url)
    return _DIRECT_OPENER.open(req, timeout=timeout)


def _wait_ready(port: int, timeout: float = 60.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with _http_get(f"http://127.0.0.1:{port}/api/live/ops", timeout=2) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            pass
        time.sleep(0.25)
    return False


def _start_server(config, port: int):
    import uvicorn
    from rwiki.server import create_app

    app = create_app(config)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    return server, thread


def _timed(url: str, count: int) -> list[float]:
    from urllib.parse import urlsplit

    parts = urlsplit(url)
    target = parts.path + (f"?{parts.query}" if parts.query else "")
    conn = http.client.HTTPConnection(parts.hostname or "127.0.0.1", parts.port or 80, timeout=30)
    out: list[float] = []
    try:
        for _ in range(count):
            t0 = time.perf_counter()
            conn.request("GET", target, headers={"Connection": "keep-alive"})
            resp = conn.getresponse()
            resp.read()
            out.append((time.perf_counter() - t0) * 1000.0)
    finally:
        conn.close()
    return out


def _bench_endpoint(name: str, url: str, count: int, budget_ms: float) -> dict:
    _timed(url, 5)  # warm
    lat = _timed(url, count)
    return {"endpoint": name, "count": count, "p50_ms": round(statistics.median(lat), 2),
            "p95_ms": round(_percentile(lat, 0.95), 2), "max_ms": round(max(lat), 2),
            "budget_ms": budget_ms, "pass": _percentile(lat, 0.95) < budget_ms}


# ---------- Part A: real vault (read-only) ----------

def bench_real(config_path: Path, count: int) -> dict:
    from rwiki.config import load_config

    config = load_config(config_path)
    port = _free_port()
    server, thread = _start_server(config, port)
    try:
        if not _wait_ready(port):
            return {"error": f"server failed to start on {port}"}
        base = f"http://127.0.0.1:{port}"
        results = [
            _bench_endpoint("/api/live/ops", f"{base}/api/live/ops", count, OPS_BUDGET_MS),
            _bench_endpoint("/api/pages", f"{base}/api/pages", count, OPS_BUDGET_MS),
        ]
        previews = sorted((config.wiki_root / "templates").glob("*/preview.png"))
        if previews:
            rel = previews[0].relative_to(config.wiki_root).as_posix()
            result = _bench_endpoint("thumb w=360", f"{base}/files/wiki/{rel}?w=360",
                                     count, OPS_BUDGET_MS)
            with _http_get(f"{base}/files/wiki/{rel}?w=360", timeout=30) as resp:
                thumb_kb = len(resp.read()) / 1024
            orig_kb = previews[0].stat().st_size / 1024
            result["original_kb"] = round(orig_kb, 1)
            result["thumb_kb"] = round(thumb_kb, 1)
            result["compression_ratio"] = round(orig_kb / max(thumb_kb, 0.001), 2)
            results.append(result)
        else:
            results.append({"endpoint": "thumb w=360", "skipped": "no templates/*/preview.png"})
        return {"config": str(config_path), "results": results}
    finally:
        server.should_exit = True
        thread.join(timeout=10)


# ---------- Part B: isolated temp vault, SSE latency ----------

_BODY = "<!-- user:start -->\n<!-- user:end -->\n"


def _write_page(root: Path, rel: str, meta: dict, body: str = _BODY) -> None:
    import yaml

    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    text = "---\n" + yaml.safe_dump(meta, allow_unicode=True, sort_keys=False) + "---\n" + body
    target.write_text(text, encoding="utf-8", newline="\n")


def _build_fixture(tmp: Path):
    from rwiki.config import load_config

    wiki = tmp / "wiki"
    for d in ("layouts", "templates", "methods", "interfaces", "chart-types",
              "projects", "recipes", "scenarios", "sources"):
        (wiki / d).mkdir(parents=True, exist_ok=True)
    gallery = tmp / "gallery"
    gallery.mkdir()
    sources = tmp / "sources"
    (sources / "papers" / "demo-paper").mkdir(parents=True)
    (sources / "papers" / "demo-paper" / "paper.json").write_text(json.dumps({
        "paper_id": "demo-paper", "title": "演示论文", "revision": 1, "generation": 1,
        "workflow": {"schema_version": 1, "approvals": [], "figure_reviews": {},
                     "exclusions": []},
    }, ensure_ascii=False), encoding="utf-8", newline="\n")
    taxonomy = tmp / "taxonomy.json"
    taxonomy.write_text(json.dumps({"scenarios": {}}, ensure_ascii=False), encoding="utf-8")
    _write_page(wiki, "templates/t-alpha.md",
                {"type": "template", "id": "t-alpha", "title": "模板A", "status": "draft",
                 "craft_tier": "gold", "sources": []})
    _write_page(wiki, "methods/m-one.md",
                {"type": "method", "id": "m-one", "title": "方法一", "status": "draft",
                 "method_kind": "analysis", "implementations": []})
    _write_page(wiki, "scenarios/s-one.md",
                {"type": "scenario", "id": "s-one", "title": "场景一", "status": "draft",
                 "preconditions": ["interfaces/x.md"], "steps": []})
    config_path = tmp / "config.json"
    config_path.write_text(json.dumps({
        "wiki_root": str(wiki), "gallery_root": str(gallery),
        "taxonomy": str(taxonomy), "python_exe": sys.executable,
        "rscript_exe": sys.executable, "port": 8765,
        "sources_root": str(sources),
    }, ensure_ascii=False), encoding="utf-8", newline="\n")
    return load_config(config_path)


def _sse_events(resp, buffer: bytearray):
    """Yield complete SSE frames (split on blank line) from a streaming response."""
    while True:
        while b"\n\n" in buffer:
            idx = buffer.index(b"\n\n")
            frame = bytes(buffer[:idx])
            del buffer[:idx + 2]
            if frame.strip():
                yield frame
        chunk = resp.read1(4096)
        if not chunk:
            return
        buffer.extend(chunk)


def _parse_frame(frame: bytes) -> tuple[str, dict]:
    kind, data = "", {}
    for line in frame.decode("utf-8", "replace").splitlines():
        if line.startswith("event:"):
            kind = line[6:].strip()
        elif line.startswith("data:"):
            try:
                data = json.loads(line[5:].strip())
            except ValueError:
                data = {}
    return kind, data


def bench_temp_vault(rounds: int) -> dict:
    out = {"latency_ms": [], "frames": []}
    with tempfile.TemporaryDirectory(prefix="rwiki-bench-") as tmpdir:
        config = _build_fixture(Path(tmpdir))
        port = _free_port()
        server, thread = _start_server(config, port)
        try:
            if not _wait_ready(port):
                return {"error": "temp-vault server failed to start"}
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
            conn.request("GET", "/api/events")
            resp = conn.getresponse()
            buffer = bytearray()
            gen = _sse_events(resp, buffer)
            hello = next(gen)
            kind, data = _parse_frame(hello)
            out["hello"] = {"kind": kind, "rev": data.get("rev")}
            wiki = config.wiki_root

            for i in range(rounds):
                rel = f"templates/bench-{i % 3}.md"
                target = wiki / rel
                meta = {"type": "template", "id": f"bench-{i % 3}", "title": f"基准{i}",
                        "status": "draft", "craft_tier": "standard", "sources": [],
                        "round": i}
                t0 = time.perf_counter()
                _write_page(wiki, rel, meta)
                deadline = t0 + 5.0
                seen = False
                while time.perf_counter() < deadline:
                    try:
                        frame = next(gen)
                    except (StopIteration, TimeoutError):
                        break
                    kind, data = _parse_frame(frame)
                    if kind in ("page_upsert", "page_delete", "batch_delta", "paper_update") \
                            and rel in (data.get("paths") or []):
                        out["latency_ms"].append((time.perf_counter() - t0) * 1000.0)
                        out["frames"].append({"kind": kind, "bytes": len(frame), "rev": data.get("rev")})
                        seen = True
                        break
                if not seen:
                    out["latency_ms"].append(5000.0)

            # Burst: 20 writes inside ~30 ms must coalesce into 1-2 delta frames <4096 B.
            burst_rel = "templates/bench-burst.md"
            t0 = time.perf_counter()
            for i in range(20):
                _write_page(wiki, burst_rel, {
                    "type": "template", "id": "bench-burst", "title": f"突发{i}",
                    "status": "draft", "craft_tier": "gold", "sources": [], "round": i})
            write_span_ms = (time.perf_counter() - t0) * 1000.0
            burst_frames = []
            deadline = t0 + 3.0
            while time.perf_counter() < deadline and len(burst_frames) < 3:
                try:
                    frame = next(gen)
                except (StopIteration, TimeoutError):
                    break
                kind, data = _parse_frame(frame)
                if kind in ("page_upsert", "page_delete", "batch_delta", "paper_update") \
                        and burst_rel in (data.get("paths") or []):
                    burst_frames.append(len(frame))
                    # keep draining briefly to catch a possible second frame
                    deadline = min(deadline, time.perf_counter() + 0.4)
            out["burst"] = {"frames": len(burst_frames), "frame_bytes": burst_frames,
                            "write_span_ms": round(write_span_ms, 1)}
            conn.close()
        finally:
            server.should_exit = True
            thread.join(timeout=10)
    lat = out.get("latency_ms", [])
    out["p50_ms"] = round(statistics.median(lat), 1) if lat else None
    out["p95_ms"] = round(_percentile(lat, 0.95), 1) if lat else None
    out["pass"] = bool(
        lat and _percentile(lat, 0.95) < SSE_BUDGET_MS
        and out.get("burst", {}).get("frames", 0) in (1, 2)
        and all(b < SSE_MAX_FRAME for b in out.get("burst", {}).get("frame_bytes", []))
        and all(f["bytes"] < SSE_MAX_FRAME for f in out.get("frames", []))
    )
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, help="real vault config.json (Part A, read-only)")
    parser.add_argument("--requests", type=int, default=50)
    parser.add_argument("--rounds", type=int, default=10)
    parser.add_argument("--skip-real", action="store_true")
    args = parser.parse_args()

    report = {"live_engine_bench": {}}
    ok = True
    if args.config and not args.skip_real:
        part_a = bench_real(args.config, args.requests)
        report["live_engine_bench"]["real_vault"] = part_a
        ok = ok and ("error" not in part_a) and bool(part_a.get("results")) and all(
            r.get("pass", True) for r in part_a.get("results", [])
        )
    part_b = bench_temp_vault(args.rounds)
    report["live_engine_bench"]["temp_vault_sse"] = part_b
    ok = ok and bool(part_b.get("pass"))

    print(json.dumps(report, ensure_ascii=False, indent=2))
    for name, section in report["live_engine_bench"].items():
        if "results" in section:
            for r in section["results"]:
                if "skipped" in r:
                    print(f"  {r['endpoint']}: skipped ({r['skipped']})")
                else:
                    print(f"  {r['endpoint']}: P95={r['p95_ms']}ms budget={r['budget_ms']}ms "
                          f"{'PASS' if r['pass'] else 'FAIL'}")
        if "p95_ms" in section:
            print(f"  {name}: write→delta P95={section['p95_ms']}ms "
                  f"burst_frames={section.get('burst', {}).get('frames')} "
                  f"{'PASS' if section.get('pass') else 'FAIL'}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
