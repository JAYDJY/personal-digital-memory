"""Run only synthetic checks. No network, user sources or persistent database."""
import importlib
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

if not getattr(sys, "frozen", False):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Backend"))


def check():
    import bridge
    import collector
    import platform_support

    for name in ("activity_store", "cloud_archive", "smart_review", "tier_search",
                 "workflow_timeline", "mcp_server", "smart_search", "project_timeline",
                 "cloud_proxy"):
        importlib.import_module(name)
    print("PASS  后端模块加载")
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo
    if datetime(2026, 1, 1, tzinfo=ZoneInfo("Asia/Shanghai")).utcoffset() != timedelta(hours=8):
        raise RuntimeError("时区数据异常")
    print("PASS  上海时区数据")
    if os.name == "nt":
        import cloud_archive
        state = cloud_archive.get_power_status()
        print("PASS  电源接口" if state["ok"] else "WARN  电源状态未知，后台任务将保守处理")
    with TemporaryDirectory(prefix="PDM M9 中文 ") as temp:
        root = Path(temp).resolve()
        with platform_support.exclusive_lock(root / "test.lock"):
            db = root / "自检 样本.db"
            result = bridge.run_bridge(db, "土豆兄弟")
            if result["status"] != "ASK" or result["quote"] is not None:
                raise RuntimeError("跨来源检索异常")
            print("PASS  文件锁、中文路径、SQLite 和跨来源检索")
            source = root / "demo_events.jsonl"
            with collector._open_checked(source) as handle:
                if not handle.read(1):
                    raise RuntimeError("来源文件为空")
            result = bridge.run_bridge(db, "土豆兄弟", "Codex:1")
            if result["status"] != "FOUND" or result["quote"] != "Brotato" or not result["evidence_valid"]:
                raise RuntimeError("原文复核异常")
            print("PASS  授权文件读取和原文复核")
            source.write_bytes(source.read_bytes().replace(b"Brotato", b"Changed"))
            result = bridge.run_bridge(db, "土豆兄弟", "Codex:1")
            if result["evidence_valid"] or result["quote"]:
                raise RuntimeError("原文篡改未拦截")
            print("PASS  原文篡改拦截")
    print("PASS  临时数据清理完成")


if __name__ == "__main__":
    if not sys.stdout.isatty():
        sys.stdout.reconfigure(encoding="utf-8")
    print("个人数字记忆 · v2.3.0 · M9.0  |  本地引擎自检")
    code = 0
    try:
        check()
    except Exception as error:
        code = 1
        if "--ci" in sys.argv:
            raise
        print("FAIL  自检失败，请反馈本窗口截图", type(error).__name__, getattr(error, "winerror", ""))
    if "--ci" not in sys.argv and sys.stdin.isatty():
        input("按回车键退出…")
    sys.exit(code)
