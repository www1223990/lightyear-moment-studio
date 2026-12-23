"""Local lightweight Web UI server for 光年一瞬 / Lightyear Moment.

This project is deliberately a thin client of ``lightyear_moment``:
the core package performs online-first observation lookup/download, verification,
generation and provenance export.  The UI only collects a few parameters,
starts a background job, shows progress, and reveals the completed output folder.

Design constraints:
* Standard-library HTTP server only (no web framework dependency).
* Binds to localhost by default; no accounts, no upload, no telemetry.
* Job parameters/results never contain private salts or raw observation payloads.
* Resource endpoints only expose the three fixed output files of a known job.
"""
from __future__ import annotations

import argparse
import copy
import json
import os
import platform
import subprocess
import sys
import threading
import time
import uuid
import webbrowser
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from typing import Any, Optional
from urllib.parse import parse_qs, unquote, urlparse

from lightyear_moment import __version__ as CORE_VERSION
from lightyear_moment.anchor import load_catalog
from lightyear_moment.automation import run_job
from lightyear_moment.sources.registry import SOURCE_CATALOG, default_cache_dir as _default_cache_dir

from . import __version__ as STUDIO_VERSION

ALLOWED_FILES = {"result.txt", "report.json", "provenance.json"}
DEFAULT_MAX_DOWNLOAD_MB = 286.0


def _now_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def catalog_payload() -> dict[str, Any]:
    entries, info = load_catalog()
    registered = {s["target"] for s in SOURCE_CATALOG.values()}
    rows = []
    for e in entries:
        rows.append({
            "name": e["name"],
            "aliases": list(e.get("aliases") or []),
            "ra_j2000": e.get("ra_j2000"),
            "dec_j2000": e.get("dec_j2000"),
            "spin_period_ms": e.get("spin_period_ms"),
            "registered_source": e["name"] in registered,
            "acquisition_note": (
                "在线优先：查询 CSIRO DAP；已验证缓存/本地文件仅作后备"
                if e["name"] in registered else
                "在线获取：按脉冲星名查询 CSIRO DAP 真实原始 PSRFITS 观测"
            ),
            "coordinate_source": e.get("coordinate_source"),
        })
    return {
        "mode": info.get("mode"),
        "entries": rows,
        "online_primary": True,
        "note": (
            "主流程联网查找真实原始观测；本地仓库文件与下载缓存仅作为辅助后备。"
            "不编造脉冲星数据、星表或 CSIRO 来源。"),
    }


class JobManager:
    """Thread-safe in-memory job registry for one local user session."""

    def __init__(self, *, default_output_dir: Optional[str] = None,
                 default_cache_dir: Optional[str] = None):
        self.jobs: dict[str, dict[str, Any]] = {}
        self.order: list[str] = []
        self.lock = threading.Lock()
        self.default_output_dir = default_output_dir or str(Path.home() / "LightyearMoment" / "outputs")
        self.default_cache_dir = default_cache_dir or str(_default_cache_dir())

    # ---------------- parameter validation ----------------
    def _sanitize_params(self, raw: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(raw, dict):
            raise ValueError("请求体必须是 JSON 对象")
        mode = str(raw.get("mode") or "generate").strip().lower()
        if mode not in ("generate", "anniversary"):
            raise ValueError("mode 必须是 generate 或 anniversary")
        out_format = str(raw.get("format") or "decimal").strip().lower()
        if out_format not in ("decimal", "dice", "range"):
            raise ValueError("format 必须是 decimal、dice 或 range")
        try:
            count = int(raw.get("count") or 100)
        except Exception as exc:
            raise ValueError("位数/数量必须是整数") from exc
        if count <= 0 or count > 1_000_000:
            raise ValueError("位数/数量必须在 1 到 1,000,000 之间")
        try:
            start_index = int(raw.get("start_index") or 1)
        except Exception as exc:
            raise ValueError("起始位必须是整数") from exc
        if start_index < 1:
            raise ValueError("起始位是从 1 开始的")
        pulsar = str(raw.get("pulsar") or "auto").strip() or "auto"
        anchor_time = raw.get("anchor_time")
        if anchor_time is not None:
            anchor_time = str(anchor_time).strip() or None
        if mode == "anniversary":
            if not anchor_time:
                raise ValueError("纪念时刻模式需要填写时间")
            if out_format != "decimal":
                raise ValueError("纪念时刻模式当前仅支持十进制输出")
        range_min = raw.get("range_min")
        range_max = raw.get("range_max")
        if out_format == "range":
            try:
                range_min = int(range_min)
                range_max = int(range_max)
            except Exception as exc:
                raise ValueError("区间模式需要填写整数下限和上限") from exc
            if range_max < range_min:
                raise ValueError("区间上限必须大于等于下限")
        else:
            range_min = range_max = None
        output_dir = raw.get("output_dir")
        output_dir = str(output_dir).strip() if output_dir else self.default_output_dir
        cache_dir = raw.get("cache_dir")
        cache_dir = str(cache_dir).strip() if cache_dir else self.default_cache_dir
        try:
            max_mb = float(raw.get("max_download_mb") or DEFAULT_MAX_DOWNLOAD_MB)
        except Exception as exc:
            raise ValueError("最大下载大小必须是数字") from exc
        if max_mb <= 0 or max_mb > 4096:
            raise ValueError("最大下载大小必须在 0 到 4096 MiB 之间")
        lat = raw.get("lat")
        lon = raw.get("lon")
        try:
            lat = float(lat) if lat not in (None, "") else None
            lon = float(lon) if lon not in (None, "") else None
        except (TypeError, ValueError) as exc:
            raise ValueError("观测点纬度和经度必须是数字") from exc
        if (lat is None) != (lon is None):
            raise ValueError("观测点纬度和经度需要同时填写，或同时留空")
        if lat is not None and not (-90.0 <= lat <= 90.0):
            raise ValueError("纬度必须在 -90 到 90 度之间（北纬为正）")
        if lon is not None and not (-180.0 <= lon <= 180.0):
            raise ValueError("经度必须在 -180 到 180 度之间（东经为正）")
        if mode == "anniversary" and pulsar.lower() == "auto" and (lat is None or lon is None):
            raise ValueError("纪念时刻的自动选星需要填写观测点纬度和经度；不填时请手动选择脉冲星")
        return {
            "mode": mode,
            "pulsar": pulsar,
            "anchor_time": anchor_time,
            "count": count,
            "format": out_format,
            "range_min": range_min,
            "range_max": range_max,
            "start_index": start_index,
            "allow_phase_extrapolation": bool(raw.get("allow_phase_extrapolation")),
            "lat": lat,
            "lon": lon,
            "output_dir": output_dir,
            "cache_dir": cache_dir,
            "online": not bool(raw.get("offline")),
            "allow_local_fallback": True,
            "max_download_mb": max_mb,
        }

    # ---------------- job lifecycle ----------------
    def submit(self, raw_params: dict[str, Any]) -> dict[str, Any]:
        params = self._sanitize_params(raw_params)
        job_id = uuid.uuid4().hex[:12]
        record: dict[str, Any] = {
            "job_id": job_id,
            "status": "queued",
            "created_at_utc": _now_utc(),
            "params": params,
            "progress": {"stage": "queued", "message": "任务已排队", "percent": 0},
            "result": None,
            "error": None,
        }
        with self.lock:
            self.jobs[job_id] = record
            self.order.append(job_id)
        t = threading.Thread(target=self._run, args=(job_id, params), daemon=True, name=f"lym-job-{job_id}")
        t.start()
        return {"job_id": job_id, "status": "queued"}

    def _run(self, job_id: str, params: dict[str, Any]) -> None:
        def progress(ev: dict[str, Any]) -> None:
            with self.lock:
                rec = self.jobs.get(job_id)
                if rec is not None:
                    rec["progress"] = {
                        "stage": ev.get("stage"),
                        "message": ev.get("message"),
                        "percent": ev.get("percent", 0),
                        "time_utc": ev.get("time_utc"),
                    }
                    if rec["status"] in ("queued",):
                        rec["status"] = "running"

        with self.lock:
            if job_id in self.jobs:
                self.jobs[job_id]["status"] = "running"
                self.jobs[job_id]["progress"] = {
                    "stage": "starting", "message": "任务启动中", "percent": 1}
        try:
            result = run_job(
                mode=params["mode"],
                pulsar=params["pulsar"],
                anchor_time=params["anchor_time"],
                count=params["count"],
                out_format=params["format"],
                range_min=params["range_min"],
                range_max=params["range_max"],
                start_index=params["start_index"],
                allow_phase_extrapolation=params["allow_phase_extrapolation"],
                lat=params["lat"],
                lon=params["lon"],
                output_dir=params["output_dir"],
                cache_dir=params["cache_dir"],
                online=params["online"],
                allow_local_fallback=params["allow_local_fallback"],
                max_download_bytes=int(params["max_download_mb"] * 1024 * 1024),
                retries=3,
                timeout=120.0,
                progress=progress,
            )
            with self.lock:
                rec = self.jobs[job_id]
                rec["status"] = "completed"
                rec["result"] = result
                rec["progress"] = {"stage": "completed", "message": "生成完成", "percent": 100}
        except Exception as exc:  # noqa: BLE001
            with self.lock:
                rec = self.jobs[job_id]
                rec["status"] = "error"
                rec["error"] = str(exc)
                rec["progress"] = {"stage": "error", "message": str(exc), "percent": 100}

    def get(self, job_id: str) -> Optional[dict[str, Any]]:
        with self.lock:
            rec = self.jobs.get(job_id)
            return copy.deepcopy(rec) if rec is not None else None

    def list(self) -> list[dict[str, Any]]:
        with self.lock:
            out = []
            for jid in reversed(self.order):
                r = self.jobs.get(jid)
                if not r:
                    continue
                out.append({
                    "job_id": r["job_id"], "status": r["status"],
                    "created_at_utc": r["created_at_utc"],
                    "mode": r["params"].get("mode"),
                    "pulsar": (r.get("result") or {}).get("pulsar", {}).get("selected")
                              or r["params"].get("pulsar"),
                    "job_dir": (r.get("result") or {}).get("job_dir"),
                })
            return out[:20]

    def job_file_path(self, job_id: str, name: str) -> Optional[Path]:
        if name not in ALLOWED_FILES:
            return None
        rec = self.get(job_id)
        if not rec or rec.get("status") != "completed":
            return None
        job_dir = Path((rec.get("result") or {}).get("job_dir") or "")
        p = (job_dir / name).resolve()
        try:
            p.relative_to(job_dir.resolve())
        except Exception:
            return None
        return p if p.is_file() else None

    def open_folder(self, job_id: str) -> dict[str, Any]:
        rec = self.get(job_id)
        if not rec or rec.get("status") != "completed":
            return {"ok": False, "message": "任务尚未完成"}
        job_dir = Path((rec.get("result") or {}).get("job_dir") or "").resolve()
        # Only allow opening folders that were actually produced by a registered job.
        if not job_dir.is_dir():
            return {"ok": False, "message": "输出文件夹不存在"}
        try:
            if platform.system().lower().startswith("win"):
                os.startfile(str(job_dir))  # type: ignore[attr-defined]
            elif platform.system().lower() == "darwin":
                subprocess.Popen(["open", str(job_dir)])
            else:
                subprocess.Popen(["xdg-open", str(job_dir)])
            return {"ok": True, "message": "已打开输出文件夹", "job_dir": str(job_dir)}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "message": f"无法打开文件夹：{type(exc).__name__}: {exc}",
                    "job_dir": str(job_dir)}


def _load_index_html() -> bytes:
    try:
        return resources.files("lightyear_moment_studio").joinpath("static/index.html").read_bytes()
    except Exception:
        p = Path(__file__).resolve().parent / "static" / "index.html"
        return p.read_bytes()


def make_handler(manager: JobManager):
    class Handler(BaseHTTPRequestHandler):
        server_version = f"LightyearMomentStudio/{STUDIO_VERSION}"

        def log_message(self, fmt, *args):
            # Keep terminal output concise; no request bodies or secrets are logged.
            return

        def _send_json(self, code: int, payload: Any) -> None:
            body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _send_bytes(self, code: int, body: bytes, content_type: str,
                        extra_headers: Optional[dict[str, str]] = None) -> None:
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for k, v in (extra_headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0 or length > 1_000_000:
                raise ValueError("请求体为空或过大")
            raw = self.rfile.read(length)
            data = json.loads(raw.decode("utf-8"))
            if not isinstance(data, dict):
                raise ValueError("请求体必须是 JSON 对象")
            return data

        def do_GET(self):
            parsed = urlparse(self.path)
            path = parsed.path
            if path in ("/", "/index.html"):
                self._send_bytes(200, _load_index_html(), "text/html; charset=utf-8")
                return
            if path == "/api/health":
                self._send_json(200, {
                    "ok": True,
                    "studio_version": STUDIO_VERSION,
                    "core_version": CORE_VERSION,
                    "project": "光年一瞬 / Lightyear Moment",
                    "online_primary": True,
                })
                return
            if path == "/api/catalog":
                try:
                    self._send_json(200, catalog_payload())
                except Exception as exc:  # noqa: BLE001
                    self._send_json(500, {"error": f"{type(exc).__name__}: {exc}"})
                return
            if path == "/api/defaults":
                self._send_json(200, {
                    "output_dir": manager.default_output_dir,
                    "cache_dir": manager.default_cache_dir,
                    "max_download_mb": DEFAULT_MAX_DOWNLOAD_MB,
                })
                return
            if path == "/api/jobs":
                self._send_json(200, {"jobs": manager.list()})
                return
            if path.startswith("/api/jobs/"):
                rest = path[len("/api/jobs/"):].strip("/")
                parts = rest.split("/")
                job_id = parts[0]
                if len(parts) == 1:
                    rec = manager.get(job_id)
                    if rec is None:
                        self._send_json(404, {"error": "任务不存在"})
                    else:
                        self._send_json(200, rec)
                    return
                if len(parts) == 2 and parts[1] == "file":
                    # /api/jobs/<id>/file?name=result.txt
                    qs = parse_qs(parsed.query)
                    name = unquote((qs.get("name") or [""])[0])
                    fp = manager.job_file_path(job_id, name)
                    if fp is None:
                        self._send_json(404, {"error": "文件不存在"})
                        return
                    ctype = "application/json; charset=utf-8" if name.endswith(".json") else "text/plain; charset=utf-8"
                    self._send_bytes(200, fp.read_bytes(), ctype)
                    return
                self._send_json(404, {"error": "接口不存在"})
                return
            self._send_json(404, {"error": "接口不存在"})

        def do_POST(self):
            parsed = urlparse(self.path)
            path = parsed.path
            if path.startswith("/api/jobs/") and path.endswith("/open-folder"):
                rest = path[len("/api/jobs/"):].strip("/")
                parts = rest.split("/")
                if len(parts) == 2 and parts[1] == "open-folder":
                    job_id = parts[0]
                    res = manager.open_folder(job_id)
                    self._send_json(200 if res.get("ok") else 400, res)
                    return
            try:
                data = self._read_json()
            except Exception as exc:  # noqa: BLE001
                self._send_json(400, {"error": f"无效请求：{exc}"})
                return
            if path == "/api/jobs":
                try:
                    res = manager.submit(data)
                except ValueError as exc:
                    self._send_json(400, {"error": str(exc)})
                    return
                except Exception as exc:  # noqa: BLE001
                    self._send_json(500, {"error": f"无法创建任务：{type(exc).__name__}: {exc}"})
                    return
                self._send_json(202, res)
                return
            self._send_json(404, {"error": "接口不存在"})

        def do_DELETE(self):
            self._send_json(405, {"error": "不支持删除任务或文件"})

    return Handler


class StudioServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, server_address, handler, manager: JobManager):
        super().__init__(server_address, handler)
        self.manager = manager


def create_server(host: str = "127.0.0.1", port: int = 8765, *,
                  default_output_dir: Optional[str] = None,
                  default_cache_dir: Optional[str] = None) -> StudioServer:
    manager = JobManager(default_output_dir=default_output_dir, default_cache_dir=default_cache_dir)
    return StudioServer((host, int(port)), make_handler(manager), manager)


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(
        prog="lightyear-moment-studio",
        description="光年一瞬 / Lightyear Moment 本地 Web UI（简单参数 → 自动联网获取 → 生成文件到文件夹）")
    ap.add_argument("--host", default="127.0.0.1", help="bind address (default 127.0.0.1; localhost only)")
    ap.add_argument("--port", type=int, default=8765, help="port (default 8765; use 0 for a free port)")
    ap.add_argument("--no-browser", action="store_true", help="do not open the browser automatically")
    ap.add_argument("--output-dir", default=None, help="default base output folder")
    ap.add_argument("--cache-dir", default=None, help="download cache folder")
    ap.add_argument("--version", action="version", version=f"%(prog)s {STUDIO_VERSION}")
    args = ap.parse_args(argv)
    try:
        srv = create_server(args.host, args.port, default_output_dir=args.output_dir,
                            default_cache_dir=args.cache_dir)
    except OSError as exc:
        print(f"ERROR: cannot bind {args.host}:{args.port}: {exc}. Try --port 0 or another port.",
              file=sys.stderr)
        return 2
    host, port = srv.server_address[:2]
    url = f"http://{host}:{port}/"
    print("=" * 78)
    print("光年一瞬 / Lightyear Moment Studio")
    print(f"  URL        : {url}")
    print(f"  core       : lightyear_moment {CORE_VERSION}")
    print(f"  output dir : {srv.manager.default_output_dir}")
    print(f"  cache dir  : {srv.manager.default_cache_dir}")
    print("  数据获取    : 联网优先（CSIRO DAP），已验证缓存/本地文件仅作后备")
    print("  按 Ctrl+C 停止本地服务")
    print("=" * 78)
    if not args.no_browser:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n正在停止本地服务...")
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())