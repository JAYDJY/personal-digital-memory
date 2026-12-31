import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def verify(cmd):
    with tempfile.TemporaryDirectory(prefix="M91 中文 ") as t:
        root = Path(t).resolve()
        docs = root / "示例 文稿"
        docs.mkdir()
        (docs / "研究.md").write_text("本周已完成记忆检索优化。", encoding="utf-8")
        env = dict(os.environ, LOCALAPPDATA=str(root), HOME=str(root))
        def call(action, **body):
            data = json.dumps(dict(action=action, **body)).encode()
            output = subprocess.check_output(cmd, input=data, env=env, timeout=30)
            obj = json.loads(output)
            assert "error" not in obj, obj
            return obj
        assert call("timeline")["total"] == 0
        assert "documents" in call("state")["sources"]
        args = dict(source="documents", path=str(docs))
        assert call("preview", **args)["files"]
        assert not call("state")["sources"]["documents"]
        assert call("add", **args)["inserted"] == 1
        assert call("sync")["inserted"] == 0
        assert call("timeline")["items"][0]["evidence_valid"]
        query = dict(query="记忆检索", days=0)
        items = call("search", **query)["items"]
        assert items and items[0]["verified"]
        assert call("review", items=[{"evidence_id": items[0]["evidence_id"]}], mode="offline", **query)["evidence_count"] == 1
        assert "test-only-fictitious" not in json.dumps(call("state"))
        project = call("state")["projects"][0]
        assert call("mcp", projects=[project])["enabled"]
        msg = b'{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"ci","version":"1"}}}\n'
        assert "result" in json.loads(subprocess.check_output(cmd+["--mcp"], input=msg, env=env, timeout=15))
        if os.name == "nt":
            cfg = dict(mode="cloud", provider="deepseek", model="test", localModel="test")
            call("settings", key="test-only-fictitious", **cfg)
            assert "deepseek" in call("state")["keys"]
            assert b"test-only-fictitious" not in next(root.rglob("deepseek.dpapi")).read_bytes()
            assert "test-only-fictitious" not in json.dumps(call("state"))
            cfg["mode"] = "offline"
            call("settings", forget=True, **cfg)
            assert not call("state")["keys"]
        call("remove", **args)
        assert not call("state")["mcp"]["enabled"]
        assert not call("search", **query)["items"]
        cfg = call("activity", op="state")["config"]
        assert not any(cfg[k] for k in ("clipboard", "windows", "clipper", "profiles"))
        note = call("activity", op="note", text="虚构工作手记验证", project="样本")
        assert note["recorded"]
        query = dict(query="工作手记", days=0)
        evidence = call("search", **query)["items"]
        assert len(evidence) == 1
        assert call("review", mode="offline", items=evidence, **query)["evidence_count"] == 1
        call("activity", op="delete", id=note["event_id"])
        assert call("review", mode="offline", items=evidence, **query)["evidence_count"] == 0
        assert call("autoSync",enabled=True)["enabled"]
        assert call("clearIndex", source="all",confirm=True)["deleted_count"] == 1
        assert not call("state")["autoSync"]
        assert (docs / "研究.md").read_text(encoding="utf-8") == "本周已完成记忆检索优化。"
        print("PASS desktop protocol, activity and evidence revocation")


if __name__ == "__main__":
    verify(sys.argv[1:] or [sys.executable, str(Path(__file__).with_name("engine.py"))])
