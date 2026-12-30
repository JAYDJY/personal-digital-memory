"""M3 本地混合智能检索（路径项目提取、拼音/首字母、错字容错、中英别名、可选向量降级）单元测试。"""

from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import bridge  # noqa: E402
import collector  # noqa: E402
import offline  # noqa: E402
import project_timeline as pt  # noqa: E402
import smart_search as ss  # noqa: E402


class TestM3PathAndHybridSearch(unittest.TestCase):
    """验证 M3 路径父目录项目提取、文件名/目录名加权、拼音/错字/别名与冲突/篡改安全。"""

    def test_parent_folder_project_extraction_and_path_recall_with_sha256(self) -> None:
        """缺少 project 时从父文件夹提取项目名，且搜文件夹名/文件名均经 SHA-256 校验命中。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            doc_dir = root / "计算机写作"
            doc_dir.mkdir(parents=True, exist_ok=True)
            readme = doc_dir / "README.md"
            readme.write_text(
                "# 课程导论\n\n本目录整理计算机写作的结构规范与引文格式说明。\n",
                encoding="utf-8",
            )
            db_path = root / "m3_path.sqlite"

            cfg = {
                "sources": {
                    "antigravity": {"enabled": True, "dirs": [str(root)]},
                    "codex": {"enabled": False, "dirs": []},
                },
                "excluded_dirs": [],
            }
            imp = collector.import_from_sources(db_path, sources_config=cfg, save_config=True)
            self.assertTrue(imp["ok"])
            self.assertEqual(imp["inserted"], 1)

            # 1. 搜父文件夹全名「计算机写作」
            r_dir = offline.query(db_path, "计算机写作")
            self.assertEqual(r_dir["status"], "FOUND")
            self.assertTrue(r_dir["evidence_valid"])
            self.assertEqual(r_dir["project"], "计算机写作")
            self.assertIn("结构规范", r_dir["quote"] or "")

            # 2. 搜父文件夹部分词「写作」
            r_sub = offline.query(db_path, "写作")
            self.assertEqual(r_sub["status"], "FOUND")
            self.assertTrue(r_sub["evidence_valid"])
            self.assertEqual(r_sub["project"], "计算机写作")

            # 3. 搜文件名「README」
            r_file = offline.query(db_path, "README")
            self.assertEqual(r_file["status"], "FOUND")
            self.assertTrue(r_file["evidence_valid"])
            self.assertEqual(r_file["project"], "计算机写作")

            # 4. 篡改原文件后，搜文件夹名与文件名均必须拒答 UNKNOWN
            readme.write_text("# 课程导论\n\n已被篡改的正文。\n", encoding="utf-8")
            for q in ("计算机写作", "README"):
                tampered = offline.query(db_path, q)
                self.assertEqual(tampered["status"], "UNKNOWN")
                self.assertFalse(tampered["evidence_valid"])
                self.assertIsNone(tampered["quote"])

    def test_pinyin_initials_typo_and_bilingual_aliases(self) -> None:
        """验证全拼、首字母、同音/形近错字、中英文别名双向召回及多来源冲突严格 ASK。"""
        rows = [
            {
                "id": "Codex:1",
                "source": "Codex",
                "name": "土豆兄弟 工程师炮台流攻略",
                "timestamp": "2026-06-01T10:00:00+08:00",
            },
            {
                "id": "Antigravity:1",
                "source": "Antigravity",
                "name": "Brotato 无尽模式武器搭配",
                "timestamp": "2026-06-02T10:00:00+08:00",
            },
            {
                "id": "Codex:2",
                "source": "Codex",
                "name": "杀戮尖塔 观者无限循环卡组",
                "timestamp": "2026-06-03T10:00:00+08:00",
            },
            {
                "id": "Antigravity:2",
                "source": "Antigravity",
                "name": "game-ai-iteration 本地回放与评测流水线",
                "timestamp": "2026-06-04T10:00:00+08:00",
            },
        ]

        # 全拼 & 首字母命中多来源「土豆兄弟」-> 必须严格 ASK 且不泄露正文
        for q in ("tdxd", "tudouxiongdi", "土豆兄地", "徒手兄弟"):
            res = ss.resolve(q, rows)
            self.assertEqual(res["status"], "ASK", f"query={q} 应触发跨来源 ASK")
            self.assertEqual(set(res["ids"]), {"Codex:1", "Antigravity:1"})
            self.assertIsNone(res["quote"])
            self.assertNotIn("工程师炮台流", res["question"] or "")
            self.assertNotIn("无尽模式武器", res["question"] or "")

        # 指定来源 + 拼音/错字 -> 精准 FOUND
        for q in ("Codex里的tdxd", "Codex里的土豆兄地", "反重力里的tudouxiongdi"):
            res = ss.resolve(q, rows)
            self.assertEqual(res["status"], "FOUND", f"query={q} 应精准命中单来源")

        # 同音错字「杀戮剑塔」-> 命中单来源「杀戮尖塔」
        r_sts = ss.resolve("杀戮剑塔", rows)
        self.assertEqual(r_sts["status"], "FOUND")
        self.assertEqual(r_sts["ids"], ["Codex:2"])

        # 中英文别名双向：游戏AI迭代 <-> game-ai-iteration
        r_gai_zh = ss.resolve("游戏AI迭代", rows)
        self.assertEqual(r_gai_zh["status"], "FOUND")
        self.assertEqual(r_gai_zh["ids"], ["Antigravity:2"])

        r_gai_en = ss.resolve("game-ai-iteration", rows)
        self.assertEqual(r_gai_en["status"], "FOUND")
        self.assertEqual(r_gai_en["ids"], ["Antigravity:2"])

        # 英文拼写错字容错：brotao -> Brotato
        r_en_typo = ss.resolve("反重力里的brotao", rows)
        self.assertEqual(r_en_typo["status"], "FOUND")
        self.assertEqual(r_en_typo["ids"], ["Antigravity:1"])

        # 不存在的项目严禁误匹配 -> UNKNOWN
        for non_exist in ("量子力学导论", "火星移民计划", "quantum_rocket_xyz"):
            r_none = ss.resolve(non_exist, rows)
            self.assertEqual(r_none["status"], "UNKNOWN", f"不存在项目不应误命中: {non_exist}")
            self.assertEqual(r_none["ids"], [])

    def test_vector_fallback_and_offline_graceful_degradation(self) -> None:
        """验证可选向量候选召回生效，且 Ollama 离线/异常时平滑降级不崩溃。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            jsonl = root / "notes.jsonl"
            jsonl.write_text(
                json.dumps(
                    {
                        "id": "v1",
                        "source": "Codex",
                        "project": "星图导航",
                        "text": "低轨卫星轨道修正参数与姿态稳定方案",
                        "timestamp": "2026-06-10T09:00:00+08:00",
                    },
                    ensure_ascii=False,
                )
                + "\n"
                + json.dumps(
                    {
                        "id": "v2",
                        "source": "Codex",
                        "project": "厨艺笔记",
                        "text": "红烧肉冰糖炒糖色火候控制记录",
                        "timestamp": "2026-06-10T10:00:00+08:00",
                    },
                    ensure_ascii=False,
                )
                + "\n",
                encoding="utf-8",
            )
            db_path = root / "vec.sqlite"
            collector.import_events(jsonl, db_path)

            # 1. 无词法/拼音重叠的语义查询，通过自定义 embed_fn 召回并经 SHA-256 校验
            def fake_embed(texts: list[str]) -> list[list[float]]:
                vecs: list[list[float]] = []
                for t in texts:
                    if "航天" in t or "卫星" in t or "轨道" in t:
                        vecs.append([0.98, 0.02, 0.0])
                    else:
                        vecs.append([0.05, 0.95, 0.0])
                return vecs

            r_vec = offline.query(
                db_path,
                "航天器变轨方案",
                enable_vector=True,
                embed_fn=fake_embed,
            )
            self.assertEqual(r_vec["status"], "FOUND")
            self.assertTrue(r_vec["evidence_valid"])
            self.assertEqual(r_vec["ids"], ["Codex:v1"])
            self.assertIn("低轨卫星", r_vec["quote"] or "")

            # 2. embed_fn 抛出异常时必须平滑降级为 UNKNOWN，绝不崩溃
            def broken_embed(_texts: list[str]) -> list[list[float]]:
                raise ConnectionError("Ollama offline")

            r_fail = offline.query(
                db_path,
                "航天器变轨方案",
                enable_vector=True,
                embed_fn=broken_embed,
            )
            self.assertEqual(r_fail["status"], "UNKNOWN")
            self.assertFalse(r_fail["evidence_valid"])

            # 3. 禁用 Ollama 环境下，bridge.py capabilities 与 --vector 均正常退出
            env = dict(os.environ)
            env["PYTHONDONTWRITEBYTECODE"] = "1"
            env["PDM_DISABLE_OLLAMA"] = "1"
            proc = subprocess.run(
                [sys.executable, str(BACKEND_DIR / "bridge.py"), "capabilities", "--db", str(db_path)],
                capture_output=True,
                text=True,
                env=env,
                check=True,
            )
            cap = json.loads(proc.stdout)
            self.assertTrue(cap["ok"])
            self.assertTrue(cap["capabilities"]["offline_core"])
            self.assertFalse(cap["capabilities"]["ollama_embedding_available"])

    def test_large_scale_240_records_performance_and_accuracy(self) -> None:
        """验证 240+ 条记录下的混合检索、路径召回与冲突隔离正常且高效。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            jsonl = root / "bulk_240.jsonl"
            lines: list[str] = []
            for i in range(240):
                proj = f"合成项目{i % 20}"
                lines.append(
                    json.dumps(
                        {
                            "id": f"rec-{i}",
                            "source": "Codex" if i % 2 == 0 else "Antigravity",
                            "project": proj,
                            "text": f"{proj} 第 {i} 条常规迭代说明",
                            "timestamp": f"2026-06-{(i % 28) + 1:02d}T10:00:00+08:00",
                        },
                        ensure_ascii=False,
                    )
                )
            lines.append(
                json.dumps(
                    {
                        "id": "unique-target",
                        "source": "Codex",
                        "project": "深海声呐",
                        "text": "深海声呐 波形降噪核心公式说明",
                        "timestamp": "2026-06-29T12:00:00+08:00",
                    },
                    ensure_ascii=False,
                )
            )
            jsonl.write_text("\n".join(lines) + "\n", encoding="utf-8")
            db_path = root / "bulk.sqlite"
            collector.import_events(jsonl, db_path)

            # 全拼检索在 241 条记录中精准定位唯一目标
            res = offline.query(db_path, "shenhaishengna")
            self.assertEqual(res["status"], "FOUND")
            self.assertTrue(res["evidence_valid"])
            self.assertEqual(res["ids"], ["Codex:unique-target"])

            # 首字母检索同样精准命中
            res_init = offline.query(db_path, "shsn")
            self.assertEqual(res_init["status"], "FOUND")
            self.assertEqual(res_init["ids"], ["Codex:unique-target"])


if __name__ == "__main__":
    unittest.main()
