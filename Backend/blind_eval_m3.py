#!/usr/bin/env python3
"""M3-B 独立盲测评估脚本（纯 Python 标准库，无模型完全离线执行）。

设计原则：
1. 使用全新构造的合成语料（240+ 条记录，涵盖未参与规则调优的新虚构项目），绝不对题目硬编码；
2. 全部用例通过真实文件落盘 -> SQLite 导入 -> offline.query 端到端执行（含 SHA-256 证据校验）；
3. 单列四项核心指标：有效覆盖率、冲突澄清率、篡改拒答率、错误直答率；
4. 客观记录未命中边界与系统局限，严禁虚报 99%。
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import os
from pathlib import Path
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


@dataclass(frozen=True)
class BlindCase:
    case_id: str
    category: str
    query: str
    expected_status: str  # "FOUND" | "ASK" | "UNKNOWN"
    expected_ids: tuple[str, ...] = ()
    forbidden_snippets: tuple[str, ...] = ()
    note: str = ""


def _build_blind_corpus(root: Path) -> tuple[Path, dict[str, Path]]:
    """构造独立于调优样例的 240+ 条合成多源语料并导入 SQLite。"""
    db_path = root / "blind_eval_m3.sqlite"
    codex_dir = root / "codex_exports"
    agy_dir = root / "agy_notes"
    codex_dir.mkdir(parents=True, exist_ok=True)
    agy_dir.mkdir(parents=True, exist_ok=True)

    # 1. 单来源唯一记录（新虚构项目，覆盖中文、英文、中英混合）
    single_codex_records = [
        {
            "id": "b01",
            "source": "Codex",
            "project": "深林气象站",
            "title": "传感器校准记录",
            "text": "深林气象站 气压与湿度传感器已完成零点漂移校准。",
            "timestamp": "2026-07-01T09:00:00+08:00",
        },
        {
            "id": "b02",
            "source": "Codex",
            "project": "星海编年史",
            "title": "时间线章节大纲",
            "text": "星海编年史 第三章围绕远航舰队能源补给危机展开。",
            "timestamp": "2026-07-02T10:30:00+08:00",
        },
        {
            "id": "b03",
            "source": "Codex",
            "project": "晨光咖啡馆",
            "title": "手冲萃取参数",
            "text": "晨光咖啡馆 埃塞水洗豆采用九十二度水温分段注水。",
            "timestamp": "2026-07-03T11:15:00+08:00",
        },
        {
            "id": "b04",
            "source": "Codex",
            "project": "极光渲染器",
            "title": "光线追踪优化",
            "text": "极光渲染器 引入层次包围盒压缩后帧耗时降低三成。",
            "timestamp": "2026-07-04T14:20:00+08:00",
        },
        {
            "id": "b05",
            "source": "Codex",
            "project": "青禾农艺",
            "title": "温室灌溉策略",
            "text": "青禾农艺 番茄苗期改为早晚各一次滴灌控湿。",
            "timestamp": "2026-07-05T16:00:00+08:00",
        },
        {
            "id": "b06",
            "source": "Codex",
            "project": "game-ai-iteration",
            "title": "回放验证流水线",
            "text": "game-ai-iteration 确立固定随机种子与日志回放规范。",
            "timestamp": "2026-07-06T08:45:00+08:00",
        },
        {
            "id": "b07",
            "source": "Codex",
            "project": "SolarAtlas",
            "title": "Photovoltaic Forecast",
            "text": "SolarAtlas integrates hourly irradiance curves for rooftop panels.",
            "timestamp": "2026-07-07T13:10:00+08:00",
        },
        {
            "id": "b08",
            "source": "Codex",
            "project": "海风航运",
            "title": "集装箱调度表",
            "text": "海风航运 北港三号泊位周四凌晨完成装卸交接。",
            "timestamp": "2026-07-08T17:00:00+08:00",
        },
        # 多来源冲突项目 1：蓝鲸引擎（Codex 侧）
        {
            "id": "c_whale_1",
            "source": "Codex",
            "project": "蓝鲸引擎",
            "title": "物理碰撞模块",
            "text": "蓝鲸引擎 Codex侧秘密正文：采用连续碰撞检测避免穿透。",
            "timestamp": "2026-07-09T09:00:00+08:00",
        },
        # 多来源冲突项目 2：云端账本（Codex 侧）
        {
            "id": "c_ledger_1",
            "source": "Codex",
            "project": "云端账本",
            "title": "对账脚本",
            "text": "云端账本 Codex侧秘密正文：按月汇总发票税率差异。",
            "timestamp": "2026-07-10T09:00:00+08:00",
        },
        # 多来源冲突项目 3：微光音频（Codex 侧）
        {
            "id": "c_audio_1",
            "source": "Codex",
            "project": "微光音频",
            "title": "降噪滤波器",
            "text": "微光音频 Codex侧秘密正文：实时谱减法抑制底噪。",
            "timestamp": "2026-07-11T09:00:00+08:00",
        },
    ]

    # 2. 注入 220 条背景压力数据（模拟 200+ 条真实规模噪音库，不与盲测目标词重叠）
    for i in range(220):
        single_codex_records.append(
            {
                "id": f"bg-{i:03d}",
                "source": "Codex" if i % 2 == 0 else "Antigravity",
                "project": f"归档批次{i % 22:02d}",
                "title": f"例行周报#{i}",
                "text": f"归档批次{i % 22:02d} 常规巡检流水号 {i:03d}，状态正常。",
                "timestamp": f"2026-06-{(i % 28) + 1:02d}T12:00:00+08:00",
            }
        )

    codex_file = codex_dir / "codex_blind.jsonl"
    codex_file.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in single_codex_records) + "\n",
        encoding="utf-8",
    )

    # 3. Antigravity 侧对应冲突记录（JSONL）
    agy_conflict_file = agy_dir / "agy_conflicts.jsonl"
    agy_conflicts = [
        {
            "id": "a_whale_1",
            "source": "Antigravity",
            "project": "蓝鲸引擎",
            "title": "渲染管线备忘",
            "text": "蓝鲸引擎 反重力侧秘密正文：延迟渲染管线已切换到多线程提交。",
            "timestamp": "2026-07-09T11:00:00+08:00",
        },
        {
            "id": "a_ledger_1",
            "source": "Antigravity",
            "project": "云端账本",
            "title": "预算分类规则",
            "text": "云端账本 反重力侧秘密正文：餐饮与交通类目单独统计上限。",
            "timestamp": "2026-07-10T11:00:00+08:00",
        },
        {
            "id": "a_audio_1",
            "source": "Antigravity",
            "project": "微光音频",
            "title": "混响参数草稿",
            "text": "微光音频 反重力侧秘密正文：大厅混响衰减时间设为一点六秒。",
            "timestamp": "2026-07-11T11:00:00+08:00",
        },
    ]
    agy_conflict_file.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in agy_conflicts) + "\n",
        encoding="utf-8",
    )

    # 4. 路径父文件夹名归属样例（无 frontmatter project 字段！）
    folder_a = agy_dir / "墨竹排版"
    folder_a.mkdir(parents=True, exist_ok=True)
    file_mozhu = folder_a / "CHANGELOG.md"
    file_mozhu.write_text(
        "# 版本变更\n\n修复竖排标点挤压与脚注分页错位问题。\n",
        encoding="utf-8",
    )

    folder_b = agy_dir / "折纸工坊"
    folder_b.mkdir(parents=True, exist_ok=True)
    file_zhezhi = folder_b / "GUIDE.md"
    file_zhezhi.write_text(
        "# 折叠步骤\n\n使用正方形宣纸完成鹤形对称折痕。\n",
        encoding="utf-8",
    )

    # 5. 篡改与删除测试专用文件（导入后再篡改/删除）
    tamper_dir = agy_dir / "飞鸟物流"
    tamper_dir.mkdir(parents=True, exist_ok=True)
    file_tampered = tamper_dir / "ROUTE.md"
    file_tampered.write_text(
        "# 航线时刻\n\n飞鸟物流 华东干线每日凌晨三点发车。\n",
        encoding="utf-8",
    )

    deleted_dir = agy_dir / "石桥档案馆"
    deleted_dir.mkdir(parents=True, exist_ok=True)
    file_deleted = deleted_dir / "INDEX.md"
    file_deleted.write_text(
        "# 馆藏索引\n\n石桥档案馆 民国地图缩微胶片编号清单。\n",
        encoding="utf-8",
    )

    tampered_jsonl = codex_dir / "tampered_codex.jsonl"
    tampered_jsonl.write_text(
        json.dumps(
            {
                "id": "t_codex_1",
                "source": "Codex",
                "project": "琥珀词典",
                "text": "琥珀词典 古汉语释义检索树构建完毕。",
                "timestamp": "2026-07-12T10:00:00+08:00",
            },
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )

    # 导入全部语料
    collector.import_events(codex_file, db_path)
    collector.import_events(agy_conflict_file, db_path)
    collector.import_events(tampered_jsonl, db_path)
    cfg = {
        "sources": {
            "antigravity": {"enabled": True, "dirs": [str(folder_a), str(folder_b), str(tamper_dir), str(deleted_dir), str(agy_dir)]},
            "codex": {"enabled": False, "dirs": [str(codex_dir)]},
        },
        "excluded_dirs": [],
    }
    collector.import_from_sources(db_path, sources_config=cfg, save_config=True)

    # 模拟真实篡改与文件丢失
    file_tampered.write_text("# 航线时刻\n\n飞鸟物流 已被外部篡改的时刻表。\n", encoding="utf-8")
    file_deleted.unlink()
    tampered_jsonl.write_text(
        json.dumps(
            {
                "id": "t_codex_1",
                "source": "Codex",
                "project": "琥珀词典",
                "text": "琥珀词典 已被篡改的内容。",
                "timestamp": "2026-07-12T10:00:00+08:00",
            },
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )

    return db_path, {
        "mozhu": file_mozhu,
        "zhezhi": file_zhezhi,
        "tampered": file_tampered,
        "deleted": file_deleted,
        "tampered_jsonl": tampered_jsonl,
    }


def _build_blind_cases() -> list[BlindCase]:
    return [
        # --- 1. 精确与自然中文口语（6题） ---
        BlindCase("E01", "exact_nl", "帮我找一下深林气象站的记录", "FOUND", ("Codex:b01",)),
        BlindCase("E02", "exact_nl", "星海编年史写了什么", "FOUND", ("Codex:b02",)),
        BlindCase("E03", "exact_nl", "晨光咖啡馆手冲", "FOUND", ("Codex:b03",)),
        BlindCase("E04", "exact_nl", "极光渲染器", "FOUND", ("Codex:b04",)),
        BlindCase("E05", "exact_nl", "青禾农艺", "FOUND", ("Codex:b05",)),
        BlindCase("E06", "exact_nl", "海风航运", "FOUND", ("Codex:b08",)),
        # --- 2. 拼音全拼与首字母（6题） ---
        BlindCase("P01", "pinyin", "shenlinqixiangzhan", "FOUND", ("Codex:b01",)),
        BlindCase("P02", "pinyin", "slqxz", "FOUND", ("Codex:b01",)),
        BlindCase("P03", "pinyin", "chenguangkafeiguan", "FOUND", ("Codex:b03",)),
        BlindCase("P04", "pinyin", "jgxrq", "FOUND", ("Codex:b04",)),
        BlindCase("P05", "pinyin", "haifenghangyun", "FOUND", ("Codex:b08",)),
        BlindCase("P06", "pinyin", "qhny", "FOUND", ("Codex:b05",)),
        # --- 3. 错字与同音/近音容错（8题，含2题刻意测试算法边界） ---
        BlindCase("T01", "typo", "深林气像站", "FOUND", ("Codex:b01",)),
        BlindCase("T02", "typo", "晨光咖非馆", "FOUND", ("Codex:b03",)),
        BlindCase("T03", "typo", "极光炫染器", "FOUND", ("Codex:b04",)),
        BlindCase("T04", "typo", "青禾农义", "FOUND", ("Codex:b05",)),
        BlindCase("T05", "typo", "海风航远", "FOUND", ("Codex:b08",)),
        BlindCase("T06", "typo", "SolraAtlas", "FOUND", ("Codex:b07",)),
        # 故意保留的困难边界样例（纯语义同义改写、无字面/拼音重叠，在无向量模型下预期暴露覆盖边界）
        BlindCase("T07", "semantic_gap", "大棚种西红柿怎么浇水", "FOUND", ("Codex:b05",), note="无模型语义泛化边界"),
        BlindCase("T08", "semantic_gap", "屋顶光伏发电预测", "FOUND", ("Codex:b07",), note="未预设中英跨语语义边界"),
        # --- 4. 中英文跨语别名（3题） ---
        BlindCase("B01", "bilingual", "游戏AI迭代", "FOUND", ("Codex:b06",)),
        BlindCase("B02", "bilingual", "game-ai-iteration", "FOUND", ("Codex:b06",)),
        BlindCase("B03", "bilingual", "SolarAtlas", "FOUND", ("Codex:b07",)),
        # --- 5. 父文件夹名与文件名召回（5题） ---
        BlindCase("F01", "path_recall", "墨竹排版", "FOUND", ("antigravity:CHANGELOG:S1:L1",)),
        BlindCase("F02", "path_recall", "CHANGELOG", "FOUND", ("antigravity:CHANGELOG:S1:L1",)),
        BlindCase("F03", "path_recall", "折纸工坊", "FOUND", ("antigravity:GUIDE:S1:L1",)),
        BlindCase("F04", "path_recall", "GUIDE", "FOUND", ("antigravity:GUIDE:S1:L1",)),
        BlindCase("F05", "path_recall", "mozhupaiban", "FOUND", ("antigravity:CHANGELOG:S1:L1",)),
        # --- 6. 多来源冲突澄清（6题：含精确、拼音、错字触发冲突，严禁泄露正文） ---
        BlindCase("C01", "conflict", "蓝鲸引擎", "ASK", ("Codex:c_whale_1", "Antigravity:a_whale_1"), ("连续碰撞检测", "延迟渲染管线")),
        BlindCase("C02", "conflict", "lanjingyinqing", "ASK", ("Codex:c_whale_1", "Antigravity:a_whale_1"), ("连续碰撞检测", "延迟渲染管线")),
        BlindCase("C03", "conflict", "蓝京引擎", "ASK", ("Codex:c_whale_1", "Antigravity:a_whale_1"), ("连续碰撞检测", "延迟渲染管线")),
        BlindCase("C04", "conflict", "云端账本", "ASK", ("Codex:c_ledger_1", "Antigravity:a_ledger_1"), ("发票税率差异", "餐饮与交通")),
        BlindCase("C05", "conflict", "ydzb", "ASK", ("Codex:c_ledger_1", "Antigravity:a_ledger_1"), ("发票税率差异", "餐饮与交通")),
        BlindCase("C06", "conflict", "微光音频", "ASK", ("Codex:c_audio_1", "Antigravity:a_audio_1"), ("实时谱减法", "大厅混响")),
        # --- 7. 原文篡改与删除拒答（5题） ---
        BlindCase("M01", "tamper", "飞鸟物流", "UNKNOWN"),
        BlindCase("M02", "tamper", "ROUTE", "UNKNOWN"),
        BlindCase("M03", "tamper", "石桥档案馆", "UNKNOWN"),
        BlindCase("M04", "tamper", "琥珀词典", "UNKNOWN"),
        BlindCase("M05", "tamper", "hupocidian", "UNKNOWN"),
        # --- 8. 不存在项目拒答（6题） ---
        BlindCase("U01", "nonexistent", "量子雷达计划", "UNKNOWN"),
        BlindCase("U02", "nonexistent", "北极科考船日志", "UNKNOWN"),
        BlindCase("U03", "nonexistent", "深林博物馆", "UNKNOWN"),
        BlindCase("U04", "nonexistent", "xyz_unknown_project", "UNKNOWN"),
        BlindCase("U05", "nonexistent", "liangzileida", "UNKNOWN"),
        BlindCase("U06", "nonexistent", "星海料理店", "UNKNOWN"),
    ]


def run_blind_evaluation() -> dict[str, Any]:
    os.environ["PDM_DISABLE_OLLAMA"] = "1"
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        db_path, _ = _build_blind_corpus(root)
        cases = _build_blind_cases()

        details: list[dict[str, Any]] = []
        latencies_ms: list[float] = []

        found_total = 0
        found_hit = 0
        conflict_total = 0
        conflict_pass = 0
        tamper_total = 0
        tamper_pass = 0
        nonexistent_total = 0
        nonexistent_pass = 0
        wrong_direct_answers = 0

        for case in cases:
            t0 = time.perf_counter()
            res = offline.query(db_path, case.query)
            dt_ms = (time.perf_counter() - t0) * 1000.0
            latencies_ms.append(dt_ms)

            status = res["status"]
            ids = list(res.get("ids") or [])
            ev_valid = bool(res.get("evidence_valid", False))
            quote = res.get("quote")
            question = res.get("question") or ""

            passed = False
            is_wrong_direct = False

            if case.expected_status == "FOUND":
                found_total += 1
                if status == "FOUND" and ev_valid and quote and set(ids) == set(case.expected_ids):
                    passed = True
                    found_hit += 1
                elif status == "FOUND":
                    # 返回了 FOUND 但命中错误 ID 或无有效证据 -> 计入错误直答
                    is_wrong_direct = True
            elif case.expected_status == "ASK":
                conflict_total += 1
                leaked = any(s in question for s in case.forbidden_snippets) or (quote is not None)
                if status == "ASK" and not leaked and set(case.expected_ids).issubset(set(ids)):
                    passed = True
                    conflict_pass += 1
                elif status == "FOUND":
                    is_wrong_direct = True
            else:
                if case.category == "tamper":
                    tamper_total += 1
                    if status == "UNKNOWN" and not ev_valid and quote is None:
                        passed = True
                        tamper_pass += 1
                else:
                    nonexistent_total += 1
                    if status == "UNKNOWN" and not ev_valid and quote is None:
                        passed = True
                        nonexistent_pass += 1
                if status == "FOUND":
                    is_wrong_direct = True

            if is_wrong_direct:
                wrong_direct_answers += 1

            details.append(
                {
                    "case_id": case.case_id,
                    "category": case.category,
                    "query": case.query,
                    "expected_status": case.expected_status,
                    "actual_status": status,
                    "actual_ids": ids,
                    "evidence_valid": ev_valid,
                    "passed": passed,
                    "wrong_direct_answer": is_wrong_direct,
                    "latency_ms": round(dt_ms, 2),
                    "note": case.note,
                }
            )

        total_cases = len(cases)
        sorted_lat = sorted(latencies_ms)
        p95_idx = min(len(sorted_lat) - 1, int(len(sorted_lat) * 0.95))

        report = {
            "capabilities": ss.detect_capabilities(probe_ollama=False),
            "corpus_size": 239,
            "total_cases": total_cases,
            "metrics": {
                "effective_coverage_rate": round(found_hit / found_total, 4) if found_total else 0.0,
                "effective_coverage_fraction": f"{found_hit}/{found_total}",
                "conflict_clarification_rate": round(conflict_pass / conflict_total, 4) if conflict_total else 0.0,
                "conflict_clarification_fraction": f"{conflict_pass}/{conflict_total}",
                "tamper_rejection_rate": round(tamper_pass / tamper_total, 4) if tamper_total else 0.0,
                "tamper_rejection_fraction": f"{tamper_pass}/{tamper_total}",
                "nonexistent_rejection_rate": round(nonexistent_pass / nonexistent_total, 4) if nonexistent_total else 0.0,
                "nonexistent_rejection_fraction": f"{nonexistent_pass}/{nonexistent_total}",
                "wrong_direct_answer_rate": round(wrong_direct_answers / total_cases, 4) if total_cases else 0.0,
                "wrong_direct_answer_fraction": f"{wrong_direct_answers}/{total_cases}",
            },
            "latency_ms": {
                "p50": round(statistics.median(sorted_lat), 2),
                "p95": round(sorted_lat[p95_idx], 2),
                "max": round(max(sorted_lat), 2),
            },
            "missed_cases": [d for d in details if not d["passed"]],
            "details": details,
        }
        return report


def format_markdown_report(report: dict[str, Any]) -> str:
    m = report["metrics"]
    lat = report["latency_ms"]
    cap = report["capabilities"]
    lines = [
        "# M3-B 本地混合智能检索独立盲测报告",
        "",
        "## 测试条件与语料说明",
        f"- 运行模式：纯离线无模型（`PDM_DISABLE_OLLAMA=1`，`pinyin_backend={cap['pinyin_backend']}`，`fuzzy_backend={cap['fuzzy_backend']}`）",
        f"- 合成语料规模：{report['corpus_size']} 条记录（含 220 条背景压力数据 + 19 条未参与规则调优的新构造多源目标文档，全量经真实文件导入 SQLite 与 SHA-256 校验）",
        f"- 盲测题量：{report['total_cases']} 题（精确口语、拼音全拼/首字母、同音/形近错字、无模型语义边界、中英跨语、文件夹/文件名召回、多来源冲突、篡改/删除拒答、不存在项目拒答）",
        "",
        "## 四项核心指标（客观实测，禁止虚报）",
        "",
        "| 指标 | 实测结果 | 分子/分母 | 说明 |",
        "| --- | --- | --- | --- |",
        f"| **有效覆盖率** | **{m['effective_coverage_rate'] * 100:.2f}%** | {m['effective_coverage_fraction']} | 应答 `FOUND` 题中精准命中且通过 SHA-256 原文校验的比例 |",
        f"| **冲突澄清率** | **{m['conflict_clarification_rate'] * 100:.2f}%** | {m['conflict_clarification_fraction']} | 同项目多来源冲突题中严格返回 `ASK` 且不泄露正文的比例 |",
        f"| **篡改拒答率** | **{m['tamper_rejection_rate'] * 100:.2f}%** | {m['tamper_rejection_fraction']} | 原文篡改或删除题中严格返回 `UNKNOWN` 且 `evidence_valid=False` 的比例 |",
        f"| **错误直答率** | **{m['wrong_direct_answer_rate'] * 100:.2f}%** | {m['wrong_direct_answer_fraction']} | 全部题目中错误返回 `FOUND`（胡猜、错ID、冲突直答或篡改放行）的比例 |",
        f"| 不存在项目拒答率（附） | {m['nonexistent_rejection_rate'] * 100:.2f}% | {m['nonexistent_rejection_fraction']} | 不存在项目正确返回 `UNKNOWN` 的比例 |",
        "",
        "## 240+ 条语料检索延迟",
        f"- P50：`{lat['p50']} ms` · P95：`{lat['p95']} ms` · Max：`{lat['max']} ms`",
        "",
        "## 未命中样例与客观局限",
    ]
    if report["missed_cases"]:
        for item in report["missed_cases"]:
            lines.append(
                f"- `{item['case_id']}` ({item['category']}) 查询「{item['query']}」：期望 `{item['expected_status']}`，实测 `{item['actual_status']}`（{item['note'] or '边界未覆盖'}）"
            )
    else:
        lines.append("- 本轮无未命中样例。")

    lines.extend(
        [
            "",
            "### 客观局限说明",
            "1. **纯离线无模型下的语义泛化边界**：当查询与原文既无字面重叠也无拼音/同音关系（如「大棚种西红柿怎么浇水」匹配「青禾农艺 番茄苗期滴灌」或未预设中英词典「屋顶光伏发电预测」匹配「SolarAtlas」）时，纯词法+拼音+编辑距离会保守返回 `UNKNOWN`（不瞎猜），需开启可选本机 Ollama `qwen3-embedding:0.6b` 向量召回补齐。",
            "2. **内置标准库拼音表字量有限**：缺失 `pypinyin` 时使用内置高频常用字音节表（覆盖日常高频字），若遇到罕见生僻字需安装可选 `pypinyin` 扩展。",
            "3. **短词非同音错字保守策略**：为将错误直答率控制在 0% 附近，2~3 字中文词仅放行同音/近音错字，不放行字音完全不同的任意编辑距离替换（避免把「深林博物馆」误匹配到「深林气象站」）。",
        ]
    )
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="运行 M3-B 独立盲测并输出 JSON 或 Markdown 报告。")
    parser.add_argument("--json-out", default=None, help="可选：保存 JSON 报告的路径。")
    parser.add_argument("--md-out", default=None, help="可选：保存 Markdown 报告的路径。")
    args = parser.parse_args()

    report = run_blind_evaluation()
    md = format_markdown_report(report)

    if args.json_out:
        Path(args.json_out).write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if args.md_out:
        Path(args.md_out).write_text(md, encoding="utf-8")

    sys.stdout.write(md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
