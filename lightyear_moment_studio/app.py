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
from lightyear_moment.multisource import (
    InsufficientSourceData,
    MAX_COUNT as MULTISOURCE_MAX_COUNT,
    OutOfOrderIngestError,
    SOURCE_NAMES,
    SOURCE_SPECS,
    default_online_cache_dir as _default_multisource_online_cache_dir,
    default_state_dir as _default_multisource_state_dir,
    fetch_online_snapshot,
    generate_from_source,
    preview_source_window,
    state_summary,
    source_catalog as multisource_source_catalog,
)
from lightyear_moment.multisource.sources import resolve_data_root
from lightyear_moment.sources.registry import SOURCE_CATALOG, default_cache_dir as _default_cache_dir

from . import __version__ as STUDIO_VERSION

ALLOWED_FILES = {"result.txt", "report.json", "provenance.json"}
DEFAULT_MAX_DOWNLOAD_MB = 286.0
STUDIO_MAX_MULTISOURCE_COUNT = min(1_000_000, int(MULTISOURCE_MAX_COUNT))
PULSAR_SOURCES = ("auto", "csiro", "nanshan", "ctpa", "fast")
PULSAR_SOURCE_LABELS = {
    "auto": "自动（按星表来源顺序）",
    "csiro": "CSIRO DAP（Parkes/ASKAP 原始 PSRFITS）",
    "nanshan": "新疆天文台南山 25 m（公开 .FTp 多文件聚合）",
    "ctpa": "国家天文科学数据中心 CTPA DR1（FAST 积分偏振轮廓 .npz）",
    "fast": "ScienceDB FAST 单脉冲（J1922+3745，按需下载 1 个 .pazi）",
}
OUTPUT_FORMATS = ("decimal", "dice", "range")
OUTPUT_FORMAT_LABELS = {
    "decimal": "十进制数字（0-9）",
    "dice": "骰子（1-6）",
    "range": "任意整数区间",
}


def _normalize_output_format(raw_format: Any, raw_range_min: Any, raw_range_max: Any, *,
                             default: str = "dice") -> tuple[str, Optional[int], Optional[int]]:
    fmt = str(raw_format or default).strip().lower()
    if fmt not in OUTPUT_FORMATS:
        raise ValueError("format 必须是 decimal、dice 或 range")
    if fmt == "range":
        if any(isinstance(v, float) and not v.is_integer() for v in (raw_range_min, raw_range_max)):
            raise ValueError("区间模式需要填写整数下限和上限")
        try:
            low = int(raw_range_min)
            high = int(raw_range_max)
        except (TypeError, ValueError) as exc:
            raise ValueError("区间模式需要填写整数下限和上限") from exc
        if high < low:
            raise ValueError("区间上限必须大于等于下限")
        return fmt, low, high
    return fmt, None, None


def _now_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sha256_file(path: Path) -> str:
    import hashlib
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _validate_utc_text(value: Any, label: str) -> str:
    """Validate an ISO-8601 timestamp; naive values are interpreted as UTC."""
    text = str(value or "").strip()
    if not text:
        raise ValueError(f"多源模式需要填写{label}")
    probe = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
    try:
        dt = datetime.fromisoformat(probe.replace(" ", "T"))
    except ValueError as exc:
        raise ValueError(f"{label}格式无效，需要 ISO 8601 时间（如 2026-12-24T03:00:00Z）") from exc
    if dt.tzinfo is None:
        return text + "Z"
    return text


def multisource_catalog_payload(*, state_dir: Optional[str] = None,
                                data_root: Optional[str] = None) -> dict[str, Any]:
    """Real source catalog + per-source durable state summary for the Web UI."""
    rows = multisource_source_catalog(data_root=data_root)
    for row in rows:
        try:
            row["state"] = state_summary(row["name"], state_dir)
        except Exception as exc:  # noqa: BLE001
            row["state"] = {"error": f"{type(exc).__name__}: {exc}"}
    return {
        "sources": rows,
        "source_order": list(SOURCE_NAMES),
        "tiers": {
            "A": "主力来源（工程接入优先；不代表物理熵已证明）",
            "B": "历史真实观测（真实原始记录；静态数据不会凭空新增）",
            "C": "有限可用（保留接入，不作为主力输入）",
        },
        "format": "dice",
        "format_label": OUTPUT_FORMAT_LABELS["dice"],
        "format_options": [
            {"key": key, "label": OUTPUT_FORMAT_LABELS[key]}
            for key in OUTPUT_FORMATS
        ],
        "default_format": "dice",
        "state_dir": str(Path(state_dir).expanduser().resolve()) if state_dir else str(_default_multisource_state_dir()),
        "online_cache_dir": str(_default_multisource_online_cache_dir()),
        "note": (
            "默认读取仓库/数据根目录中的真实本地快照；NMDB（OULU/APTY/NAIN）与 GOES（18/19 XRS-B）"
            "可显式启用在线获取最新公开快照并缓存校验；Parkes 与 IceCube 是归档来源，不提供在线实时模式。"
            "按真实时间戳或文件+记录身份去重；不插值、不补齐缺失、不重复输入旧观测；观测不足时拒绝且不提交状态。"
        ),
        "honesty": (
            "这里的观测数量、物理输入字节、哈希输出字节与生成数字数量是不同量；"
            "统计分布、哈希长度和编码长度都不能作为物理熵或不可预测性证明。"),
    }


def catalog_payload() -> dict[str, Any]:
    entries, info = load_catalog()
    registered = {s["target"] for s in SOURCE_CATALOG.values()}
    rows = []
    for e in entries:
        online_sources = list(e.get("online_sources") or [])
        if e["name"] in registered:
            note = "在线优先：查询 CSIRO DAP；已验证缓存/本地文件仅作后备"
        elif online_sources:
            labels = []
            for key in online_sources:
                labels.append({
                    "csiro": "CSIRO DAP 原始 PSRFITS",
                    "nanshan": "南山 25 m 公开 .FTp 多文件",
                    "ctpa": "CTPA DR1 积分偏振轮廓（无时间轴）",
                    "fast": "ScienceDB FAST 单脉冲 PSRFITS（按需下载 1 个 .pazi）",
                }.get(key, key))
            note = "在线获取：" + " → ".join(labels)
        else:
            note = "在线获取：按星表默认来源查询真实公开观测"
        rows.append({
            "name": e["name"],
            "aliases": list(e.get("aliases") or []),
            "ra_j2000": e.get("ra_j2000"),
            "dec_j2000": e.get("dec_j2000"),
            "ra_deg": e.get("ra_deg"),
            "dec_deg": e.get("dec_deg"),
            "spin_period_ms": e.get("spin_period_ms"),
            "registered_source": e["name"] in registered,
            "online_sources": online_sources,
            "primary_source": online_sources[0] if online_sources else None,
            "primary_has_time_axis": (online_sources[0] != "ctpa") if online_sources else True,
            "sources_with_time_axis": [k for k in online_sources if k != "ctpa"],
            "nanshan_object": e.get("nanshan_object"),
            "ctpa_profile": e.get("ctpa_profile"),
            "fast_dataset_id": e.get("fast_dataset_id"),
            "acquisition_note": note,
            "coordinate_source": e.get("coordinate_source"),
        })
    return {
        "mode": info.get("mode"),
        "entries": rows,
        "entry_count": len(rows),
        "online_primary": True,
        "source_options": [
            {"key": key, "label": PULSAR_SOURCE_LABELS[key]}
            for key in PULSAR_SOURCES
        ],
        "note": (
            "主流程联网查找真实公开观测（CSIRO DAP / 新疆天文台南山 / 国家天文科学数据中心 CTPA / ScienceDB FAST 单脉冲）；"
            "本地仓库文件与下载缓存仅作为辅助后备。CTPA DR1 是处理后积分偏振轮廓，没有时间轴，"
            "只支持普通生成，不能用于纪念时刻锚定；FAST 单脉冲（J1922+3745）每次只按需获取 1 个 .pazi 文件，"
            "不下载整个数据集；不编造脉冲星数据、星表或上游来源。"),
    }


class JobManager:
    """Thread-safe in-memory job registry for one local user session."""

    def __init__(self, *, default_output_dir: Optional[str] = None,
                 default_cache_dir: Optional[str] = None,
                 default_state_dir: Optional[str] = None,
                 default_data_root: Optional[str] = None):
        self.jobs: dict[str, dict[str, Any]] = {}
        self.order: list[str] = []
        self.lock = threading.Lock()
        self.default_output_dir = default_output_dir or str(Path.home() / "LightyearMoment" / "outputs")
        self.default_cache_dir = default_cache_dir or str(_default_cache_dir())
        self.default_state_dir = default_state_dir or str(_default_multisource_state_dir())
        self.default_data_root = default_data_root

    def resolve_state_dir(self, raw_value: Any = None,
                          data_root: Any = None) -> str:
        """Resolve the persistent multi-source state dir, refusing phase4 snapshots."""
        value = str(raw_value).strip() if raw_value is not None else ""
        p = Path(value or self.default_state_dir).expanduser().resolve()
        root_input = str(data_root).strip() if data_root and str(data_root).strip() else None
        roots = {resolve_data_root(None)}
        if self.default_data_root:
            roots.add(resolve_data_root(self.default_data_root))
        if root_input:
            roots.add(resolve_data_root(root_input))
        for root in roots:
            forbidden = (Path(root) / "phase4").resolve()
            try:
                p.relative_to(forbidden)
            except ValueError:
                continue
            raise ValueError(
                "多源状态目录必须独立，不能指向 phase4 历史快照目录或其子目录；"
                "请另选 state_dir（默认 ~/LightyearMoment/multisource_state）。")
        return str(p)

    # ---------------- parameter validation ----------------
    def _sanitize_multisource_params(self, raw: dict[str, Any]) -> dict[str, Any]:
        source = str(raw.get("source") or "").strip().upper()
        if source not in SOURCE_NAMES:
            raise ValueError(f"source 必须是以下真实来源之一：{', '.join(SOURCE_NAMES)}")
        start_text = _validate_utc_text(raw.get("start_time"), "起始时间")
        end_text = _validate_utc_text(raw.get("end_time"), "结束时间")
        try:
            from lightyear_moment.multisource.sources import parse_utc
            if parse_utc(end_text) < parse_utc(start_text):
                raise ValueError("结束时间必须晚于或等于起始时间")
        except ValueError as exc:
            if "结束时间必须" in str(exc):
                raise
            raise ValueError(f"时间范围无效：{exc}") from exc
        out_format, range_min, range_max = _normalize_output_format(
            raw.get("format"), raw.get("range_min"), raw.get("range_max"), default="dice")
        try:
            count = int(raw.get("count") or 100)
        except Exception as exc:
            raise ValueError("位数/数量必须是整数") from exc
        if count <= 0 or count > STUDIO_MAX_MULTISOURCE_COUNT:
            raise ValueError(f"多源模式位数/数量必须在 1 到 {STUDIO_MAX_MULTISOURCE_COUNT} 之间")
        output_dir = raw.get("output_dir")
        output_dir = str(output_dir).strip() if output_dir else self.default_output_dir
        data_root = raw.get("data_root")
        data_root = (str(data_root).strip() or None) if data_root is not None else None
        state_dir = self.resolve_state_dir(raw.get("state_dir"), data_root)
        icecube_max_events = raw.get("icecube_max_events")
        if icecube_max_events in (None, ""):
            icecube_max_events = None
        else:
            try:
                icecube_max_events = int(icecube_max_events)
            except Exception as exc:
                raise ValueError("IceCube 最大扫描事件数必须是整数") from exc
            if icecube_max_events <= 0 or icecube_max_events > 100_000:
                raise ValueError("IceCube 最大扫描事件数必须在 1 到 100000 之间")
        nmdb_mode = str(raw.get("nmdb_mode") or "original_plus_live").strip().lower()
        if nmdb_mode not in ("original_plus_live", "live_new_only", "live_only"):
            raise ValueError("nmdb_mode 必须是 original_plus_live、live_new_only 或 live_only")
        raw_online = raw.get("online")
        online = (raw_online is True or
                  (isinstance(raw_online, (int, float)) and not isinstance(raw_online, bool) and raw_online == 1) or
                  (isinstance(raw_online, str) and raw_online.strip().lower() in ("1", "true", "yes", "on")))
        if online and not SOURCE_SPECS[source].online_supported:
            raise ValueError(
                f"{source} 是归档来源，没有公开近实时接口，不能启用在线获取最新数据；"
                "请关闭在线选项后使用本地/归档快照。")
        online_cache_dir = raw.get("online_cache_dir")
        online_cache_dir = (str(online_cache_dir).strip() or None) if online_cache_dir is not None else None
        return {
            "mode": "multisource",
            "source": source,
            "start_time": start_text,
            "end_time": end_text,
            "count": count,
            "format": out_format,
            "range_min": range_min,
            "range_max": range_max,
            "output_dir": output_dir,
            "state_dir": state_dir,
            "data_root": data_root,
            "icecube_max_events": icecube_max_events,
            "nmdb_mode": nmdb_mode,
            "online": online,
            "online_cache_dir": online_cache_dir,
        }

    def _sanitize_params(self, raw: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(raw, dict):
            raise ValueError("请求体必须是 JSON 对象")
        mode = str(raw.get("mode") or "generate").strip().lower()
        if mode not in ("generate", "anniversary", "multisource"):
            raise ValueError("mode 必须是 generate、anniversary 或 multisource")
        if mode == "multisource":
            return self._sanitize_multisource_params(raw)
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
        source = str(raw.get("source") or "auto").strip().lower()
        if source not in PULSAR_SOURCES:
            raise ValueError("来源必须是 auto、csiro、nanshan、ctpa 或 fast")
        if mode == "anniversary" and source == "ctpa":
            raise ValueError("纪念时刻模式需要带时间轴的观测，不能使用 CTPA DR1 积分轮廓；请改用普通生成或选择其他来源")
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
            "source": source,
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
            "error_details": None,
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
            if params.get("mode") == "multisource":
                result = self._run_multisource(job_id, params, progress)
            else:
                result = run_job(
                    mode=params["mode"],
                    pulsar=params["pulsar"],
                    source=params.get("source", "auto"),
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
            details = getattr(exc, "details", None) if isinstance(exc, InsufficientSourceData) else None
            with self.lock:
                rec = self.jobs[job_id]
                rec["status"] = "error"
                rec["error"] = str(exc)
                rec["error_details"] = copy.deepcopy(details) if isinstance(details, dict) else None
                rec["progress"] = {"stage": "error", "message": str(exc), "percent": 100}

    def _make_multisource_job_dir(self, params: dict[str, Any]) -> Path:
        base = Path(params["output_dir"]).expanduser().resolve()
        base.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        stem = f"{stamp}_multisource_{params['source']}_{params['format']}_{params['count']}"
        candidate = base / stem
        n = 2
        while candidate.exists():
            candidate = base / f"{stem}_{n}"
            n += 1
        return candidate

    def _run_multisource(self, job_id: str, params: dict[str, Any],
                         progress) -> dict[str, Any]:
        source = params["source"]
        spec = SOURCE_SPECS[source]
        if params.get("online"):
            load_message = f"在线获取 {spec.label} 最新公开快照，校验 SHA-256 缓存与上游覆盖范围…"
        else:
            load_message = f"读取 {spec.label} 本地/归档快照，按持久状态去重并校验缺口…"
        progress({
            "stage": "multisource_loading",
            "message": load_message,
            "percent": 15,
        })
        kwargs: dict[str, Any] = {
            "state_dir": params["state_dir"],
            "nmdb_mode": params["nmdb_mode"],
            "online": bool(params.get("online")),
            "online_cache_dir": params.get("online_cache_dir"),
        }
        if params.get("data_root"):
            kwargs["data_root"] = params["data_root"]
        if params.get("icecube_max_events") is not None and spec.source_class == "event_stream":
            kwargs["icecube_max_events"] = int(params["icecube_max_events"])
        progress({
            "stage": "multisource_generating",
            "message": f"使用未处理的真实新观测进行白化与 {params['format']} 映射（不重复输入、不补齐）…",
            "percent": 55,
        })
        ms = generate_from_source(
            source, params["start_time"], params["end_time"],
            count=int(params["count"]), out_format=params["format"],
            range_min=params.get("range_min"), range_max=params.get("range_max"),
            **kwargs,
        )
        progress({"stage": "exporting", "message": "写入结果文件、完整报告与来源参数记录…", "percent": 85})
        job_dir = self._make_multisource_job_dir(params)
        job_dir.mkdir(parents=True, exist_ok=True)
        result_path = job_dir / "result.txt"
        report_path = job_dir / "report.json"
        provenance_path = job_dir / "provenance.json"

        text = str(ms["text"])
        result_path.write_text(text, encoding="utf-8")
        result_sha = _sha256_file(result_path)
        data_mode = ms.get("data_mode") or (ms.get("source_meta") or {}).get("data_mode")
        online_fetch = (ms.get("source_meta") or {}).get("online_fetch")
        source_status = ("real_online_near_realtime_stateful"
                         if data_mode == "online_latest_snapshot"
                         else "real_local_observation_stateful")

        report_core = {k: v for k, v in ms.items() if k not in ("digits", "text")}
        report = {
            "schema": "lightyear-moment.multisource-report/v1",
            "generated_at_utc": _now_utc(),
            "studio_version": STUDIO_VERSION,
            "core_version": CORE_VERSION,
            "result": report_core,
            "text_preview": text[:200],
            "text_length": len(text),
        }
        report_path.write_text(
            json.dumps(report, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
        report_sha = _sha256_file(report_path)

        progress({"stage": "exporting", "message": "写入 provenance.json 与状态摘要…", "percent": 94})
        state_after = state_summary(source, params["state_dir"])
        provenance = {
            "schema": "lightyear-moment.multisource-provenance/v1",
            "package": "lightyear_moment_studio",
            "package_version": STUDIO_VERSION,
            "core_version": CORE_VERSION,
            "created_at_utc": _now_utc(),
            "job": {
                "mode": "multisource",
                "source": source,
                "source_label": spec.label,
                "source_tier": spec.tier,
                "source_class": spec.source_class,
                "product_class": spec.product_class,
                "start_time_utc": ms["start_time_utc"],
                "end_time_utc": ms["end_time_utc"],
                "count": int(ms["digits_generated"]),
                "format": ms.get("out_format", params["format"]),
                "range_min": ms.get("range_min"),
                "range_max": ms.get("range_max"),
                "output_dir": str(job_dir.parent),
                "job_dir": str(job_dir),
                "state_dir": str(params["state_dir"]),
                "data_root": params.get("data_root"),
                "nmdb_mode": params["nmdb_mode"],
                "icecube_max_events": params.get("icecube_max_events"),
                "online": bool(params.get("online")),
                "online_cache_dir": params.get("online_cache_dir"),
                "data_mode": data_mode,
            },
            "input_batch": ms["input_batch"],
            "generation": {
                "digits_generated": int(ms["digits_generated"]),
                "counter_start": ms["counter_start"],
                "counter_end_exclusive": ms["counter_end_exclusive"],
                "blocks_hashed_this_call": ms["blocks_hashed_this_call"],
                "raw_bytes_hashed_this_call": int(ms["blocks_hashed_this_call"]) * 64,
                "hash_output_bytes_this_call": ms["hash_output_bytes_this_call"],
                "whitened_bytes_available": ms["whitened_bytes_available"],
                "whitened_bytes_consumed": ms["whitened_bytes_consumed"],
                "whitened_bytes_pending_after": ms["whitened_bytes_pending_after"],
                "pending_raw_bytes_after": ms["pending_raw_bytes_after"],
                "segments_started_this_call": ms["segments_started_this_call"],
                "discarded_segment_tail_bytes_this_call": ms["discarded_segment_tail_bytes_this_call"],
                "state_existed_before": ms["state_existed_before"],
                "state_committed": ms["state_committed"],
                "output_sha256": ms["output_sha256"],
                "mapping": ms["mapping"],
                "out_format": ms.get("out_format", params["format"]),
                "range_min": ms.get("range_min"),
                "range_max": ms.get("range_max"),
            },
            "state_file": ms["state_file"],
            "state_after": state_after,
            "source_quality": ms["source_quality"],
            "source_meta": ms["source_meta"],
            "algorithm": ms["algorithm"],
            "honesty": {
                **ms["honesty"],
                "physical_entropy_proven": False,
                "unpredictability_proven": False,
                "note": (
                    "输入观测数/物理字节、哈希输出字节与最终输出数量分别计量，互不替代；"
                    "统计表现、物理熵估计与不可预测性证明是三件不同的事。"),
            },
            "outputs": {
                "result": {"name": "result.txt", "path": "result.txt", "sha256": result_sha,
                           "size_bytes": result_path.stat().st_size},
                "report": {"name": "report.json", "path": "report.json", "sha256": report_sha,
                           "size_bytes": report_path.stat().st_size},
                "provenance": {"name": "provenance.json", "path": "provenance.json"},
            },
            "raw_observation_content_present": False,
            "private_salt_present": False,
            "public_repro_salt_is_secret": False,
        }
        provenance_path.write_text(
            json.dumps(provenance, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
        prov_sha = _sha256_file(provenance_path)

        outputs = {
            "result": {"name": "result.txt", "path": str(result_path), "sha256": result_sha,
                       "size_bytes": result_path.stat().st_size},
            "report": {"name": "report.json", "path": str(report_path), "sha256": report_sha,
                       "size_bytes": report_path.stat().st_size},
            "provenance": {"name": "provenance.json", "path": str(provenance_path),
                           "sha256": prov_sha, "size_bytes": provenance_path.stat().st_size},
        }
        return {
            "ok": True,
            "mode": "multisource",
            "job_dir": str(job_dir),
            "files": {
                "result": str(result_path),
                "report": str(report_path),
                "provenance": str(provenance_path),
            },
            "outputs": outputs,
            "source": {
                "name": source,
                "label": spec.label,
                "tier": spec.tier,
                "source_class": spec.source_class,
                "product_class": spec.product_class,
                "data_role": spec.data_role,
                "data_mode": data_mode,
                "source_status": source_status,
            },
            "multisource": {
                "source": source,
                "source_tier": spec.tier,
                "source_class": spec.source_class,
                "source_label": spec.label,
                "data_role": spec.data_role,
                "data_mode": data_mode,
                "online_fetch": online_fetch,
                "start_time_utc": ms["start_time_utc"],
                "end_time_utc": ms["end_time_utc"],
                "out_format": ms.get("out_format", params["format"]),
                "range_min": ms.get("range_min"),
                "range_max": ms.get("range_max"),
                "digits_generated": int(ms["digits_generated"]),
                "text_length": len(text),
                "output_sha256": ms["output_sha256"],
                "input_batch": ms["input_batch"],
                "counter_start": ms["counter_start"],
                "counter_end_exclusive": ms["counter_end_exclusive"],
                "blocks_hashed_this_call": ms["blocks_hashed_this_call"],
                "hash_output_bytes_this_call": ms["hash_output_bytes_this_call"],
                "whitened_bytes_available": ms["whitened_bytes_available"],
                "whitened_bytes_consumed": ms["whitened_bytes_consumed"],
                "whitened_bytes_pending_after": ms["whitened_bytes_pending_after"],
                "pending_raw_bytes_after": ms["pending_raw_bytes_after"],
                "segments_started_this_call": ms["segments_started_this_call"],
                "discarded_segment_tail_bytes_this_call": ms["discarded_segment_tail_bytes_this_call"],
                "raw_values_ingested_this_call": ms["raw_values_ingested_this_call"],
                "duplicates_skipped_in_window": ms["duplicates_skipped_in_window"],
                "total_digits_generated_after": ms["total_digits_generated_after"],
                "total_processed_identities_after": ms["total_processed_identities_after"],
                "state_file": ms["state_file"],
                "state_dir": ms["state_dir"],
                "state_existed_before": ms["state_existed_before"],
                "state_committed": ms["state_committed"],
            },
            "honesty": {
                **ms["honesty"],
                "physical_entropy_proven": False,
                "unpredictability_proven": False,
                "note": (
                    "输入观测数/物理字节、哈希输出字节与最终输出数量分别计量，互不替代；"
                    "统计表现、物理熵估计与不可预测性证明是三件不同的事。"),
            },
            "text_preview": text[:200],
        }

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
                res = r.get("result") or {}
                out.append({
                    "job_id": r["job_id"], "status": r["status"],
                    "created_at_utc": r["created_at_utc"],
                    "mode": r["params"].get("mode"),
                    "source": r["params"].get("source") or (res.get("source") or {}).get("name"),
                    "pulsar": (res.get("pulsar") or {}).get("selected")
                              or r["params"].get("pulsar"),
                    "job_dir": res.get("job_dir"),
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
                    "state_dir": manager.default_state_dir,
                    "online_cache_dir": str(_default_multisource_online_cache_dir()),
                    "data_root": manager.default_data_root,
                    "max_download_mb": DEFAULT_MAX_DOWNLOAD_MB,
                    "multisource_max_count": STUDIO_MAX_MULTISOURCE_COUNT,
                })
                return
            if path == "/api/multisource/sources":
                qs = parse_qs(parsed.query)
                try:
                    raw_state = (qs.get("state_dir") or [""])[0]
                    raw_root = (qs.get("data_root") or [""])[0]
                    data_root = raw_root.strip() or manager.default_data_root
                    state_dir = manager.resolve_state_dir(raw_state, data_root)
                    payload = multisource_catalog_payload(state_dir=state_dir, data_root=data_root)
                except ValueError as exc:
                    self._send_json(400, {"error": str(exc)})
                    return
                except Exception as exc:  # noqa: BLE001
                    self._send_json(500, {"error": f"{type(exc).__name__}: {exc}"})
                    return
                self._send_json(200, payload)
                return
            if path == "/api/multisource/state":
                qs = parse_qs(parsed.query)
                source = str((qs.get("source") or [""])[0]).strip().upper()
                if source not in SOURCE_NAMES:
                    self._send_json(400, {"error": f"source 必须是：{', '.join(SOURCE_NAMES)}"})
                    return
                try:
                    raw_state = (qs.get("state_dir") or [""])[0]
                    raw_root = (qs.get("data_root") or [""])[0]
                    data_root = raw_root.strip() or manager.default_data_root
                    state_dir = manager.resolve_state_dir(raw_state, data_root)
                    summary = state_summary(source, state_dir)
                except ValueError as exc:
                    self._send_json(400, {"error": str(exc)})
                    return
                except Exception as exc:  # noqa: BLE001
                    self._send_json(500, {"error": f"{type(exc).__name__}: {exc}"})
                    return
                spec = SOURCE_SPECS[source]
                summary.update({
                    "source": source, "source_label": spec.label,
                    "tier": spec.tier, "source_class": spec.source_class,
                })
                self._send_json(200, summary)
                return
            if path == "/api/multisource/online/latest":
                qs = parse_qs(parsed.query)
                source = str((qs.get("source") or [""])[0]).strip().upper()
                if source not in SOURCE_NAMES:
                    self._send_json(400, {"error": f"source 必须是：{', '.join(SOURCE_NAMES)}"})
                    return
                spec = SOURCE_SPECS[source]
                if not spec.online_supported:
                    self._send_json(400, {
                        "error": (f"{source} 是归档来源，没有公开近实时接口，不能在线刷新；"
                                  "请直接使用本地/归档快照。")
                    })
                    return
                try:
                    raw_cache = (qs.get("online_cache_dir") or [""])[0].strip() or None
                    snap = fetch_online_snapshot(source, cache_dir=raw_cache, timeout=20.0)
                except ValueError as exc:
                    self._send_json(400, {"error": str(exc)})
                    return
                except Exception as exc:  # noqa: BLE001
                    self._send_json(502, {"error": f"{type(exc).__name__}: {exc}"})
                    return
                snap.update({
                    "source": source, "source_label": spec.label,
                    "data_role": spec.data_role, "online_supported": True,
                })
                self._send_json(200, snap)
                return
            if path == "/api/multisource/preview":
                qs = parse_qs(parsed.query)
                source = str((qs.get("source") or [""])[0]).strip().upper()
                if source not in SOURCE_NAMES:
                    self._send_json(400, {"error": f"source 必须是：{', '.join(SOURCE_NAMES)}"})
                    return
                try:
                    start_text = _validate_utc_text((qs.get("start_time") or [""])[0], "起始时间")
                    end_text = _validate_utc_text((qs.get("end_time") or [""])[0], "结束时间")
                    raw_state = (qs.get("state_dir") or [""])[0]
                    raw_root = (qs.get("data_root") or [""])[0]
                    data_root = raw_root.strip() or manager.default_data_root
                    state_dir = manager.resolve_state_dir(raw_state, data_root)
                    raw_max = (qs.get("icecube_max_events") or [""])[0].strip()
                    max_events = int(raw_max) if raw_max else None
                    if max_events is not None and (max_events <= 0 or max_events > 100_000):
                        raise ValueError("IceCube 最大扫描事件数必须在 1 到 100000 之间")
                    online = (qs.get("online") or [""])[0].strip().lower() in ("1", "true", "yes", "on")
                    if online and not SOURCE_SPECS[source].online_supported:
                        raise ValueError(
                            f"{source} 是归档来源，没有公开近实时接口，不能启用在线获取最新数据；"
                            "请关闭在线选项后使用本地/归档快照。")
                    raw_online_cache = (qs.get("online_cache_dir") or [""])[0].strip() or None
                    out_format, range_min, range_max = _normalize_output_format(
                        (qs.get("format") or ["dice"])[0],
                        (qs.get("range_min") or [""])[0],
                        (qs.get("range_max") or [""])[0],
                        default="dice",
                    )
                    prev = preview_source_window(
                        source, start_text, end_text,
                        state_dir=state_dir, data_root=data_root,
                        nmdb_mode="original_plus_live", icecube_max_events=max_events,
                        out_format=out_format, range_min=range_min, range_max=range_max,
                        online=online, online_cache_dir=raw_online_cache,
                    )
                except ValueError as exc:
                    self._send_json(400, {"error": str(exc)})
                    return
                except Exception as exc:  # noqa: BLE001
                    self._send_json(400, {"error": f"{type(exc).__name__}: {exc}"})
                    return
                prev["source_label"] = SOURCE_SPECS[source].label
                prev["tier"] = SOURCE_SPECS[source].tier
                self._send_json(200, prev)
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
                  default_cache_dir: Optional[str] = None,
                  default_state_dir: Optional[str] = None,
                  default_data_root: Optional[str] = None) -> StudioServer:
    manager = JobManager(
        default_output_dir=default_output_dir, default_cache_dir=default_cache_dir,
        default_state_dir=default_state_dir, default_data_root=default_data_root)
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
    ap.add_argument("--state-dir", default=None, help="multi-source persistent state folder")
    ap.add_argument("--data-root", default=None, help="multi-source observation data root (defaults to core repo root)")
    ap.add_argument("--version", action="version", version=f"%(prog)s {STUDIO_VERSION}")
    args = ap.parse_args(argv)
    try:
        srv = create_server(args.host, args.port, default_output_dir=args.output_dir,
                            default_cache_dir=args.cache_dir, default_state_dir=args.state_dir,
                            default_data_root=args.data_root)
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
    print(f"  state dir  : {srv.manager.default_state_dir}")
    print("  数据获取    : 脉冲星联网优先（CSIRO / 南山 / CTPA）；NMDB/GOES 可在线刷新最新快照；Parkes/IceCube 为归档来源")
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