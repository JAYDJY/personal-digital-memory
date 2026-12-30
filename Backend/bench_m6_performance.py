#!/usr/bin/env python3
"""M6-B 可复现性能与时效性阶梯压测脚本（纯 Python 标准库，严格隔离临时目录）。

核心功能：
1. 在独立临时目录构建 1,000 / 5,000 / 10,000 条合成多源记录阶梯库（绝不触碰用户真实库）；
2. 实测批量导入吞吐（条/秒）、FTS5 索引构建耗时；
3. 在完全相同的查询集上对比优化前（全表 fetchall()）与优化后（SQLite 索引 + FTS5 预筛选）
   的检索延迟（P50 / P95 / P99 / Max ms），并逐条校验查询结果 100% 等价；
4. 实测版本快照捕获与 A->B->C 版本差异对比耗时；
5. 汇总 M5 真机 Google Drive 端到端时效性优化对比数据；
6. 输出结构化 JSON 与 CSV 供论文与总报告直接引用。
"""

from __future__ import annotations

import argparse
import csv
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import platform
import sqlite3
import statistics
import sys
import tempfile
import time
from typing import Any

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import collector  # noqa: E402
import offline  # noqa: E402
import smart_search as ss  # noqa: E402
import version_diff  # noqa: E402
import version_store  # noqa: E402

DEFAULT_SCALES: tuple[int, ...] = (1000, 5000, 10000)

# M5 真机 Google Drive 端到端时效性优化实测对照数据（来自 M5 封板实测）
M5_GDRIVE_E2E_BENCHMARK: list[dict[str, Any]] = [
    {
        "operation": "安全释放本地热副本 (release_local_hot_copy)",
        "before_range_s": "~10.0s",
        "before_mid_s": 10.0,
        "after_s": 0.906,
        "speedup_label": "~11.0x",
        "optimization_mechanism": "已通过 SHA-256 完整回读校验（verified=1）的版本免重复发起远端 snapshots 往返，纯本地 Restic forget/CAS 释放并保留 SQLite 索引",
    },
    {
        "operation": "云端同步回本地 (sync_from_cloud / restore)",
        "before_range_s": "~12-15s",
        "before_mid_s": 13.5,
        "after_s": 2.247,
        "speedup_label": "~6.0x",
        "optimization_mechanism": "cloud_proxy.py 长驻 rclone serve restic 复用 HTTP/2 连接与 /config /keys /index /snapshots 内存缓存 + 只读 --no-lock 免远程锁往返",
    },
    {
        "operation": "另存为按需取回 (retrieve_from_cloud)",
        "before_range_s": "~10-14s",
        "before_mid_s": 12.0,
        "after_s": 1.543,
        "speedup_label": "~7-9x",
        "optimization_mechanism": "cloud_proxy.py 元数据缓存命中 + 单次 --no-lock restore 直取 /data/* 并实时校验 SHA-256，省去冷启动 OAuth/TLS 与前置 snapshots 握手",
    },
]


@dataclass(frozen=True)
class BenchQuery:
    qid: str
    category: str
    query: str
    expected_status: str
    expected_ids: tuple[str, ...] = ()


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    rank = (len(sorted_vals) - 1) * (pct / 100.0)
    lo = int(math.floor(rank))
    hi = min(len(sorted_vals) - 1, int(math.ceil(rank)))
    if lo == hi:
        return sorted_vals[lo]
    frac = rank - lo
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * frac


def _summarize_latencies(latencies_ms: list[float]) -> dict[str, float]:
    s = sorted(latencies_ms)
    return {
        "count": len(s),
        "p50_ms": round(_percentile(s, 50), 3),
        "p95_ms": round(_percentile(s, 95), 3),
        "p99_ms": round(_percentile(s, 99), 3),
        "max_ms": round(max(s), 3) if s else 0.0,
        "mean_ms": round(statistics.mean(s), 3) if s else 0.0,
    }


def _build_bench_queries() -> list[BenchQuery]:
    """24 条覆盖常规检索全路径的标准化压测查询集。"""
    return [
        # 精确中文 & 自然中文口语
        BenchQuery("Q01", "exact_zh", "深林气象站", "FOUND", ("Codex:t01",)),
        BenchQuery("Q02", "exact_nl", "帮我找一下星海编年史的记录", "FOUND", ("Codex:t02",)),
        BenchQuery("Q03", "exact_nl", "晨光咖啡馆手冲", "FOUND", ("Codex:t03",)),
        BenchQuery("Q04", "exact_zh", "极光渲染器", "FOUND", ("Codex:t04",)),
        BenchQuery("Q05", "exact_zh", "青禾农艺", "FOUND", ("Codex:t05",)),
        BenchQuery("Q06", "exact_zh", "海风航运", "FOUND", ("Codex:t08",)),
        # 英文与中英别名
        BenchQuery("Q07", "bilingual", "SolarAtlas", "FOUND", ("Codex:t07",)),
        BenchQuery("Q08", "bilingual", "游戏AI迭代", "FOUND", ("Codex:t06",)),
        BenchQuery("Q09", "bilingual", "game-ai-iteration", "FOUND", ("Codex:t06",)),
        # 显式 ID / 来源限定
        BenchQuery("Q10", "id_exact", "Codex:t01", "FOUND", ("Codex:t01",)),
        BenchQuery("Q11", "source_scoped", "反重力里的蓝鲸引擎", "FOUND", ("Antigravity:a_whale_1",)),
        BenchQuery("Q12", "source_scoped", "Codex 的云端账本", "FOUND", ("Codex:c_ledger_1",)),
        # 多来源冲突 ASK（必须拒绝直答）
        BenchQuery("Q13", "conflict_ask", "蓝鲸引擎", "ASK", ("Codex:c_whale_1", "Antigravity:a_whale_1")),
        BenchQuery("Q14", "conflict_ask", "云端账本", "ASK", ("Codex:c_ledger_1", "Antigravity:a_ledger_1")),
        BenchQuery("Q15", "conflict_ask", "微光音频", "ASK", ("Codex:c_audio_1", "Antigravity:a_audio_1")),
        # 拼音全拼与首字母
        BenchQuery("Q16", "pinyin_full", "shenlinqixiangzhan", "FOUND", ("Codex:t01",)),
        BenchQuery("Q17", "pinyin_init", "slqxz", "FOUND", ("Codex:t01",)),
        BenchQuery("Q18", "pinyin_init", "qhny", "FOUND", ("Codex:t05",)),
        # 同音错字与英文拼写错字
        BenchQuery("Q19", "typo_zh", "深林气像站", "FOUND", ("Codex:t01",)),
        BenchQuery("Q20", "typo_zh", "青禾农义", "FOUND", ("Codex:t05",)),
        BenchQuery("Q21", "typo_en", "SolraAtlas", "FOUND", ("Codex:t07",)),
        # 不存在项目拒答 UNKNOWN（最能暴露全表扫描与 Tier-2 退化瓶颈）
        BenchQuery("Q22", "unknown", "量子雷达计划", "UNKNOWN"),
        BenchQuery("Q23", "unknown", "xyz_unknown_project", "UNKNOWN"),
        BenchQuery("Q24", "unknown", "liangzileida", "UNKNOWN"),
    ]


def _generate_synthetic_corpus(root: Path, total_records: int) -> tuple[Path, Path]:
    """在临时目录生成指定规模（1000 / 5000 / 10000）的合成 JSONL 语料。"""
    jsonl_path = root / f"synthetic_{total_records}.jsonl"
    db_path = root / f"bench_{total_records}.sqlite"

    target_records: list[dict[str, Any]] = [
        {
            "id": "t01",
            "source": "Codex",
            "project": "深林气象站",
            "title": "传感器校准记录",
            "text": "深林气象站 气压与湿度传感器已完成零点漂移校准。",
            "timestamp": "2026-07-01T09:00:00+08:00",
        },
        {
            "id": "t02",
            "source": "Codex",
            "project": "星海编年史",
            "title": "时间线章节大纲",
            "text": "星海编年史 第三章围绕远航舰队能源补给危机展开。",
            "timestamp": "2026-07-02T10:30:00+08:00",
        },
        {
            "id": "t03",
            "source": "Codex",
            "project": "晨光咖啡馆",
            "title": "手冲萃取参数",
            "text": "晨光咖啡馆 埃塞水洗豆采用九十二度水温分段注水。",
            "timestamp": "2026-07-03T11:15:00+08:00",
        },
        {
            "id": "t04",
            "source": "Codex",
            "project": "极光渲染器",
            "title": "光线追踪优化",
            "text": "极光渲染器 引入层次包围盒压缩后帧耗时降低三成。",
            "timestamp": "2026-07-04T14:20:00+08:00",
        },
        {
            "id": "t05",
            "source": "Codex",
            "project": "青禾农艺",
            "title": "温室灌溉策略",
            "text": "青禾农艺 番茄苗期改为早晚各一次滴灌控湿。",
            "timestamp": "2026-07-05T16:00:00+08:00",
        },
        {
            "id": "t06",
            "source": "Codex",
            "project": "game-ai-iteration",
            "title": "回放验证流水线",
            "text": "game-ai-iteration 确立固定随机种子与日志回放规范。",
            "timestamp": "2026-07-06T08:45:00+08:00",
        },
        {
            "id": "t07",
            "source": "Codex",
            "project": "SolarAtlas",
            "title": "Photovoltaic Forecast",
            "text": "SolarAtlas integrates hourly irradiance curves for rooftop panels.",
            "timestamp": "2026-07-07T13:10:00+08:00",
        },
        {
            "id": "t08",
            "source": "Codex",
            "project": "海风航运",
            "title": "集装箱调度表",
            "text": "海风航运 北港三号泊位周四凌晨完成装卸交接。",
            "timestamp": "2026-07-08T17:00:00+08:00",
        },
        {
            "id": "c_whale_1",
            "source": "Codex",
            "project": "蓝鲸引擎",
            "title": "物理碰撞模块",
            "text": "蓝鲸引擎 Codex侧记录：采用连续碰撞检测避免穿透。",
            "timestamp": "2026-07-09T09:00:00+08:00",
        },
        {
            "id": "a_whale_1",
            "source": "Antigravity",
            "project": "蓝鲸引擎",
            "title": "渲染管线备忘",
            "text": "蓝鲸引擎 反重力侧记录：延迟渲染管线已切换到多线程提交。",
            "timestamp": "2026-07-09T11:00:00+08:00",
        },
        {
            "id": "c_ledger_1",
            "source": "Codex",
            "project": "云端账本",
            "title": "对账脚本",
            "text": "云端账本 Codex侧记录：按月汇总发票税率差异。",
            "timestamp": "2026-07-10T09:00:00+08:00",
        },
        {
            "id": "a_ledger_1",
            "source": "Antigravity",
            "project": "云端账本",
            "title": "预算分类规则",
            "text": "云端账本 反重力侧记录：餐饮与交通类目单独统计上限。",
            "timestamp": "2026-07-10T11:00:00+08:00",
        },
        {
            "id": "c_audio_1",
            "source": "Codex",
            "project": "微光音频",
            "title": "降噪滤波器",
            "text": "微光音频 Codex侧记录：实时谱减法抑制底噪。",
            "timestamp": "2026-07-11T09:00:00+08:00",
        },
        {
            "id": "a_audio_1",
            "source": "Antigravity",
            "project": "微光音频",
            "title": "混响参数草稿",
            "text": "微光音频 反重力侧记录：大厅混响衰减时间设为一点六秒。",
            "timestamp": "2026-07-11T11:00:00+08:00",
        },
    ]

    bg_count = max(0, total_records - len(target_records))
    topics = (
        ("巡检日志", "服务器磁盘与内存巡检状态正常，无异常告警"),
        ("周报汇总", "完成本周期代码审查、接口联调与文档整理"),
        ("数据备份", "增量快照校验通过，归档目录容量处于安全阈值"),
        ("实验记录", "模型超参数网格扫描完成，收敛曲线平稳"),
        ("架构讨论", "本地优先存储与离线检索模块的边界解耦方案"),
    )
    sources = ("Codex", "Antigravity")

    with open(jsonl_path, "w", encoding="utf-8") as f:
        for rec in target_records:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        for i in range(bg_count):
            t_title, t_desc = topics[i % len(topics)]
            rec = {
                "id": f"bg-{i:05d}",
                "source": sources[i % 2],
                "project": f"合成归档组{i % 64:02d}",
                "title": f"{t_title}#{i:05d}",
                "text": f"合成归档组{i % 64:02d} {t_desc}，流水编号 {i:05d}，标签 batch_{i % 100:02d}。",
                "timestamp": f"2026-0{(i % 5) + 1}-{(i % 28) + 1:02d}T{(i % 24):02d}:{(i % 60):02d}:00+08:00",
            }
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    return jsonl_path, db_path


def _benchmark_version_snapshot_and_diff(root: Path) -> dict[str, Any]:
    """在隔离临时目录测量版本快照捕获（A->B->C）与差异对比耗时。"""
    v_db = root / "version_bench.sqlite"
    watch_dir = root / "watched_docs"
    watch_dir.mkdir(parents=True, exist_ok=True)
    doc = watch_dir / "thesis_chapter.md"

    # 配置隔离的本地授权监控目录（走 local_cas 测纯本地快照与差异引擎耗时）
    version_store.save_watch_config(
        v_db,
        {
            "authorized_dirs": [str(watch_dir)],
            "excluded_dirs": [],
            "repo_root": str(root / "version_repo"),
        },
    )

    revisions = [
        "# 第一章 绪论\n\n" + "\n".join(f"段落 {i}: 个人数字记忆系统原始设计方案 A。" for i in range(1, 81)),
        "# 第一章 绪论\n\n"
        + "\n".join(
            f"段落 {i}: 个人数字记忆系统改进方案 B（新增本地 FTS5 索引）。" if i % 5 == 0 else f"段落 {i}: 个人数字记忆系统原始设计方案 A。"
            for i in range(1, 81)
        ),
        "# 第一章 绪论\n\n"
        + "\n".join(
            f"段落 {i}: 个人数字记忆系统终稿 C（含冷热分层与证据校验）。" if i % 4 == 0 else f"段落 {i}: 个人数字记忆系统原始设计方案 A。"
            for i in range(1, 81)
        ),
    ]

    capture_ms_list: list[float] = []
    rev_bytes: list[bytes] = []
    for content in revisions:
        raw = content.encode("utf-8")
        rev_bytes.append(raw)
        doc.write_bytes(raw)
        t0 = time.perf_counter()
        scan_res = version_store.scan_file_versions(v_db, restic_bin="none")
        capture_ms_list.append((time.perf_counter() - t0) * 1000.0)
        if int(scan_res.get("captured_count", 0)) < 1:
            raise RuntimeError(f"版本快照捕获失败: {scan_res}")

    versions = version_store.list_file_versions(v_db, str(doc))

    # 连续执行 20 次 A->B 与 B->C 差异对比以统计稳定耗时
    diff_ms_list: list[float] = []
    diff_summary_sample: dict[str, Any] = {}
    for idx in range(20):
        old_b, new_b = (rev_bytes[0], rev_bytes[1]) if idx % 2 == 0 else (rev_bytes[1], rev_bytes[2])
        t0 = time.perf_counter()
        res = version_diff.diff_file_versions(old_b, new_b, doc.name)
        diff_ms_list.append((time.perf_counter() - t0) * 1000.0)
        if idx == 0:
            diff_summary_sample = {
                "kind": res.get("kind"),
                "added_lines": res.get("summary", {}).get("added_lines"),
                "removed_lines": res.get("summary", {}).get("removed_lines"),
            }

    return {
        "backend": "local_cas",
        "revisions_captured": len(versions),
        "capture_latency": _summarize_latencies(capture_ms_list),
        "diff_latency": _summarize_latencies(diff_ms_list),
        "diff_sample": diff_summary_sample,
    }


def run_scale_benchmark(
    scale: int,
    *,
    opt_rounds: int = 3,
    baseline_rounds: int = 1,
) -> dict[str, Any]:
    queries = _build_bench_queries()
    with tempfile.TemporaryDirectory(prefix=f"pdm_m6_bench_{scale}_") as tmp_str:
        root = Path(tmp_str)
        jsonl_path, db_path = _generate_synthetic_corpus(root, scale)

        # 1. 批量导入吞吐
        t_imp0 = time.perf_counter()
        imp_res = collector.import_events(jsonl_path, db_path)
        imp_sec = time.perf_counter() - t_imp0
        inserted = int(imp_res["inserted"])
        throughput_rps = round(inserted / imp_sec, 1) if imp_sec > 0 else 0.0

        # 2. 优化前（全表 fetchall()）压测
        baseline_lat: list[float] = []
        baseline_by_cat: dict[str, list[float]] = {}
        baseline_outputs: dict[str, tuple[str, tuple[str, ...]]] = {}

        for r in range(baseline_rounds):
            for bq in queries:
                t0 = time.perf_counter()
                res = offline.query(db_path, bq.query, use_fts_index=False)
                dt_ms = (time.perf_counter() - t0) * 1000.0
                baseline_lat.append(dt_ms)
                baseline_by_cat.setdefault(bq.category, []).append(dt_ms)
                if r == 0:
                    baseline_outputs[bq.qid] = (str(res["status"]), tuple(res.get("ids") or []))

        # 3. 一次性构建 SQLite FTS5 + 常规索引耗时
        t_idx0 = time.perf_counter()
        idx_ok = offline.ensure_search_index_for_db(db_path)
        idx_build_ms = round((time.perf_counter() - t_idx0) * 1000.0, 2)
        if not idx_ok:
            raise RuntimeError("FTS5 索引构建失败")

        # 4. 优化后（SQLite 索引 + FTS5 预筛选）稳态压测 + 等价性校验
        opt_lat: list[float] = []
        opt_by_cat: dict[str, list[float]] = {}
        equivalence_mismatches: list[dict[str, Any]] = []

        for r in range(opt_rounds):
            for bq in queries:
                t0 = time.perf_counter()
                res = offline.query(db_path, bq.query, use_fts_index=True)
                dt_ms = (time.perf_counter() - t0) * 1000.0
                opt_lat.append(dt_ms)
                opt_by_cat.setdefault(bq.category, []).append(dt_ms)
                if r == 0:
                    got = (str(res["status"]), tuple(res.get("ids") or []))
                    exp = baseline_outputs[bq.qid]
                    if got != exp:
                        equivalence_mismatches.append(
                            {
                                "qid": bq.qid,
                                "query": bq.query,
                                "baseline": {"status": exp[0], "ids": list(exp[1])},
                                "optimized": {"status": got[0], "ids": list(got[1])},
                            }
                        )

        base_stats = _summarize_latencies(baseline_lat)
        opt_stats = _summarize_latencies(opt_lat)
        p50_speedup = round(base_stats["p50_ms"] / opt_stats["p50_ms"], 2) if opt_stats["p50_ms"] > 0 else 0.0
        p95_speedup = round(base_stats["p95_ms"] / opt_stats["p95_ms"], 2) if opt_stats["p95_ms"] > 0 else 0.0

        category_breakdown: dict[str, dict[str, Any]] = {}
        for cat in baseline_by_cat:
            b_cat = _summarize_latencies(baseline_by_cat[cat])
            o_cat = _summarize_latencies(opt_by_cat[cat])
            category_breakdown[cat] = {
                "baseline_p50_ms": b_cat["p50_ms"],
                "optimized_p50_ms": o_cat["p50_ms"],
                "speedup_p50": round(b_cat["p50_ms"] / o_cat["p50_ms"], 2) if o_cat["p50_ms"] > 0 else 0.0,
            }

        db_size_kb = round(db_path.stat().st_size / 1024.0, 1)

        return {
            "scale": scale,
            "records_inserted": inserted,
            "db_size_kb_with_fts": db_size_kb,
            "import_seconds": round(imp_sec, 4),
            "import_throughput_rps": throughput_rps,
            "fts_index_build_ms": idx_build_ms,
            "baseline_fetchall": base_stats,
            "optimized_fts5": opt_stats,
            "speedup": {
                "p50": p50_speedup,
                "p95": p95_speedup,
            },
            "equivalence_ok": len(equivalence_mismatches) == 0,
            "equivalence_mismatches": equivalence_mismatches,
            "category_breakdown": category_breakdown,
        }


def run_all_benchmarks(scales: tuple[int, ...] = DEFAULT_SCALES) -> dict[str, Any]:
    os.environ["PDM_DISABLE_OLLAMA"] = "1"
    scale_results = [run_scale_benchmark(s) for s in scales]
    with tempfile.TemporaryDirectory(prefix="pdm_m6_ver_bench_") as tmp_str:
        version_bench = _benchmark_version_snapshot_and_diff(Path(tmp_str))

    return {
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "environment": {
            "python_version": platform.python_version(),
            "sqlite_version": sqlite3.sqlite_version,
            "platform": platform.platform(),
            "machine": platform.machine(),
            "capabilities": ss.detect_capabilities(probe_ollama=False),
        },
        "scales": scale_results,
        "version_snapshot_and_diff": version_bench,
        "m5_gdrive_e2e_timeliness": M5_GDRIVE_E2E_BENCHMARK,
    }


def write_csv_summary(report: dict[str, Any], csv_path: Path) -> None:
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = [
        "scale",
        "mode",
        "p50_ms",
        "p95_ms",
        "p99_ms",
        "max_ms",
        "mean_ms",
        "import_throughput_rps",
        "fts_index_build_ms",
        "db_size_kb_with_fts",
        "speedup_p50",
        "speedup_p95",
        "equivalence_ok",
    ]
    with open(csv_path, "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for item in report["scales"]:
            for mode_key, mode_label in (
                ("baseline_fetchall", "before_fetchall"),
                ("optimized_fts5", "after_fts5_index"),
            ):
                st = item[mode_key]
                writer.writerow(
                    {
                        "scale": item["scale"],
                        "mode": mode_label,
                        "p50_ms": st["p50_ms"],
                        "p95_ms": st["p95_ms"],
                        "p99_ms": st["p99_ms"],
                        "max_ms": st["max_ms"],
                        "mean_ms": st["mean_ms"],
                        "import_throughput_rps": item["import_throughput_rps"],
                        "fts_index_build_ms": item["fts_index_build_ms"],
                        "db_size_kb_with_fts": item["db_size_kb_with_fts"],
                        "speedup_p50": item["speedup"]["p50"] if mode_label == "after_fts5_index" else 1.0,
                        "speedup_p95": item["speedup"]["p95"] if mode_label == "after_fts5_index" else 1.0,
                        "equivalence_ok": item["equivalence_ok"],
                    }
                )


def main() -> int:
    parser = argparse.ArgumentParser(description="M6-B 万级记录检索性能与时效性阶梯压测")
    parser.add_argument(
        "--scales",
        default="1000,5000,10000",
        help="逗号分隔的记录规模列表，默认 1000,5000,10000",
    )
    parser.add_argument("--json-out", default=None, help="输出 JSON 路径")
    parser.add_argument("--csv-out", default=None, help="输出 CSV 路径")
    args = parser.parse_args()

    scales = tuple(int(x.strip()) for x in args.scales.split(",") if x.strip())
    report = run_all_benchmarks(scales=scales)

    if args.json_out:
        out_p = Path(args.json_out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if args.csv_out:
        write_csv_summary(report, Path(args.csv_out))

    # 控制台打印简洁汇总
    print("=== M6-B 阶梯压测结果汇总 ===")
    for item in report["scales"]:
        b = item["baseline_fetchall"]
        o = item["optimized_fts5"]
        print(
            f"[N={item['scale']:>5}] import={item['import_throughput_rps']:>7.1f} rec/s | "
            f"idx_build={item['fts_index_build_ms']:>6.1f} ms | "
            f"BEFORE P50={b['p50_ms']:>7.2f}ms P95={b['p95_ms']:>7.2f}ms | "
            f"AFTER P50={o['p50_ms']:>6.2f}ms P95={o['p95_ms']:>6.2f}ms | "
            f"speedup P50={item['speedup']['p50']}x P95={item['speedup']['p95']}x | "
            f"equiv={item['equivalence_ok']}"
        )
    v = report["version_snapshot_and_diff"]
    print(
        f"[Version] capture P50={v['capture_latency']['p50_ms']}ms | "
        f"diff P50={v['diff_latency']['p50_ms']}ms P95={v['diff_latency']['p95_ms']}ms"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
