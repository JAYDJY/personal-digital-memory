"""M8.2 查漏补缺回归测试：DSH / Claude Code / 其他 AI 适配 + 智能复盘全库精准检索 + 候选分类。"""

from __future__ import annotations

from contextlib import closing
import json
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

_BACKEND_DIR = str(Path(__file__).resolve().parent)
if _BACKEND_DIR not in sys.path:
    sys.path.insert(0, _BACKEND_DIR)

import activity_store
import bridge
import collector
import smart_review
import source_plugins


class TestM82Enhancements(unittest.TestCase):
    def test_dsh_claude_and_other_ai_plugins_import_and_trace(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            db_path = root / "m82.db"
            auth = root / "auth"
            dsh_dir = auth / ".dsh" / "sessions" / "proj-a" / "sess-1"
            cc_dir = auth / ".claude" / "projects" / "demo"
            kimi_dir = auth / "kimi_exports"
            chatgpt_dir = auth / "chatgpt_exports"
            for d in (dsh_dir, cc_dir, kimi_dir, chatgpt_dir):
                d.mkdir(parents=True)

            # 1) DSH plain jsonl (and zstd if zstd binary available)
            dsh_lines = [
                json.dumps({"type": "session", "id": "dsh-sess-1", "createdAt": "2026-12-30T10:00:00Z", "cwd": "/tmp/brotato-ai"}),
                json.dumps({"type": "session/title", "seq": 2, "data": {"title": "土豆兄弟策略研究"}}),
                json.dumps({"type": "user/message", "seq": 3, "time": "2026-12-30T10:01:00Z", "data": {"content": [{"type": "text", "text": "帮我分析土豆兄弟无尽波次配装"}]}}),
                json.dumps({"type": "user/message", "seq": 4, "time": "2026-12-30T10:01:01Z", "data": {"content": [{"type": "text", "text": "<system-reminder>ignore me</system-reminder>"}]}}),
                json.dumps({"type": "assistant/message", "seq": 5, "time": "2026-12-30T10:01:05Z", "data": {"message": {"role": "assistant", "content": [{"type": "text", "text": "建议使用工程流搭配炮塔与护甲。"}]}}}),
            ]
            dsh_payload = ("\n".join(dsh_lines) + "\n").encode("utf-8")
            zstd_bin = source_plugins._find_zstd_binary()
            if zstd_bin:
                zstd_file = dsh_dir / "session.v4.jsonl.zstd"
                proc = subprocess.run([zstd_bin, "-q", "-c"], input=dsh_payload, stdout=subprocess.PIPE, check=True)
                zstd_file.write_bytes(proc.stdout)
                # 放一个 lock 文件验证绝不误读
                (dsh_dir / "session.lock").write_text("", encoding="utf-8")
            else:
                (dsh_dir / "session.jsonl").write_bytes(dsh_payload)

            # 2) Claude Code jsonl
            cc_file = cc_dir / "abc.jsonl"
            cc_file.write_text(
                "\n".join([
                    json.dumps({"type": "queue-operation", "sessionId": "cc-1"}),
                    json.dumps({"type": "user", "uuid": "cc-u1", "sessionId": "cc-1", "cwd": "/tmp/brotato-ai", "timestamp": "2026-12-30T11:00:00Z", "message": {"role": "user", "content": "优化 brotato 伤害公式"}}),
                    json.dumps({"type": "assistant", "uuid": "cc-a1", "sessionId": "cc-1", "cwd": "/tmp/brotato-ai", "timestamp": "2026-12-30T11:00:10Z", "message": {"role": "assistant", "content": [{"type": "text", "text": "已重构暴击与攻速倍率计算。"}]}}),
                ]) + "\n",
                encoding="utf-8",
            )

            # 3) Kimi json export
            (kimi_dir / "kimi_chat.json").write_text(
                json.dumps({
                    "title": "Kimi 毕设大纲",
                    "messages": [
                        {"role": "user", "content": "帮我梳理个人数字记忆的论文结构", "created_at": "2026-12-30T12:00:00Z"},
                        {"role": "assistant", "content": "建议分为背景、架构、防幻觉检索与评测四章。", "created_at": "2026-12-30T12:00:05Z"},
                    ],
                }, ensure_ascii=False),
                encoding="utf-8",
            )

            # 4) ChatGPT conversations.json
            (chatgpt_dir / "conversations.json").write_text(
                json.dumps([{
                    "id": "conv-gpt-1",
                    "title": "ChatGPT 复盘",
                    "create_time": 1798600000,
                    "mapping": {
                        "n1": {"message": {"author": {"role": "user"}, "content": {"parts": ["总结土豆兄弟项目进度"]}}},
                    },
                }], ensure_ascii=False),
                encoding="utf-8",
            )

            collector.save_sources_config(
                db_path,
                {
                    "sources": {
                        "dsh": {"enabled": True},
                        "claude_code": {"enabled": True},
                        "kimi": {"enabled": True},
                        "chatgpt": {"enabled": True},
                    },
                    "authorized_dirs": [str(auth)],
                    "excluded_dirs": [],
                },
            )
            stats = collector.import_from_sources(db_path)
            self.assertEqual(stats["inserted"], 7)

            # 验证 DSH（含 .zstd）与 Claude Code 都能通过 SHA-256 核验
            with closing(sqlite3.connect(db_path)) as conn:
                rows = conn.execute("SELECT source, id FROM events").fetchall()
            self.assertEqual(len(rows), 7)
            for src, eid in rows:
                tr = collector.trace_event(db_path, src, eid)
                self.assertTrue(tr.valid, f"trace failed for {src}:{eid} -> {tr.status}")

    def test_smart_review_full_index_synonym_and_no_zhihu_noise(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            db_path = root / "review.db"
            auth = root / "auth"
            auth.mkdir()

            # 构造 1 条真正的 brotato 英文对话 + 1 条无关知乎网页剪藏（含 "关于" 和 "main" / "detail"）
            codex_file = auth / "codex_brotato.jsonl"
            codex_file.write_text(
                json.dumps({
                    "source": "codex",
                    "id": "b1",
                    "text": "Today we refactored brotato wave 16 enemy spawner and damage multiplier.",
                    "project": "brotato-game",
                    "timestamp": "2026-12-29T10:00:00Z",
                }) + "\n",
                encoding="utf-8",
            )
            collector.save_sources_config(
                db_path,
                {
                    "sources": {"codex": {"enabled": True}},
                    "authorized_dirs": [str(auth)],
                    "excluded_dirs": [],
                },
            )
            collector.import_from_sources(db_path)

            # 插入无关 Chrome 网页剪藏（含“关于”“项目”与带 ai 子串的 URL main/detail）
            activity_store.record_activity_event(
                db_path,
                kind="web_clip",
                source_app="Google Chrome",
                title="为什么武则天欣赏骆宾王的檄文 - 知乎",
                content="关于武则天与骆宾王的历史故事，详见 main detail 项目页面。",
                url="https://www.zhihu.com/question/main-detail",
                project="未分类",
            )

            # 1) 搜「土豆兄弟」应通过同义词命中 brotato，且零知乎噪点
            r1 = smart_review.gather_review_evidence(db_path, "土豆兄弟", days=0)
            self.assertEqual(len(r1["items"]), 1)
            self.assertEqual(r1["items"][0]["project"], "brotato-game")

            # 2) 搜「我这两天用 ai 做关于土豆兄弟的项目」应只命中 brotato，绝不出现知乎武则天
            r2 = smart_review.gather_review_evidence(db_path, "我这两天用 ai 做关于土豆兄弟的项目", days=0)
            self.assertEqual(len(r2["items"]), 1)
            self.assertNotIn("武则天", r2["items"][0]["snippet"])

    def test_candidate_classification_recommends_ai_chat_over_code_version(self) -> None:
        cands = bridge._build_safe_candidates(
            ["codex:m1", "FileVersion:ver_1"],
            [
                {"id": "codex:m1", "source": "codex", "project": "brotato", "timestamp": "2026-12-30", "title": "策略讨论"},
                {"id": "FileVersion:ver_1", "source": "FileVersion", "project": "brotato", "timestamp": "2026-12-30", "source_file": "/tmp/brotato/index.js"},
            ],
        )
        self.assertEqual(cands[0]["category"], "ai_chat")
        self.assertTrue(cands[0]["recommended"])
        self.assertEqual(cands[1]["category"], "code_version")
        self.assertFalse(cands[1]["recommended"])


if __name__ == "__main__":
    unittest.main()
