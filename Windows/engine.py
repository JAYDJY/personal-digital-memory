"""Single-request desktop protocol. Secrets never travel via argv or SQLite."""
import json
import os
from pathlib import Path
import sys
import tempfile

if not getattr(sys, "frozen", False):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Backend"))

import bridge
import collector
import mcp_server
import model_budget
import platform_support
import smart_review

SOURCES = ("codex", "antigravity", "documents", "wechat", "chatgpt", "kimi", "qwen", "doubao", "cursor")


def credential(db, provider, value=None):
    import win32crypt
    if provider not in model_budget.CLOUD_PROVIDER_PRESETS:
        raise ValueError("未知供应商")
    file = db.parent / (provider + ".dpapi")
    if value is None:
        return win32crypt.CryptUnprotectData(file.read_bytes(), None, None, None, 1)[1].decode()
    if not value:
        file.unlink(missing_ok=True)
        return
    data = win32crypt.CryptProtectData(value.encode(), provider, None, None, None, 1)
    with tempfile.NamedTemporaryFile(dir=db.parent, delete=False) as handle:
        handle.write(data)
    Path(handle.name).replace(file)


def settings(db):
    config = model_budget.load_model_budget_config(db)
    if config["mode"] == "auto":
        config["mode"] = "offline"
    return config


def dispatch(db, req):
    if not db.exists():
        collector.save_sources_config(db, collector.default_sources_config())
    action = req["action"]
    sources = collector.load_sources_config(db)
    config = settings(db)
    if action == "state":
        return dict(sources={k: v["directories"] for k, v in sources["sources"].items()
                             if k in SOURCES and v.get("supported")},
                    model=config, providers=[p for p in model_budget.list_provider_presets()["providers"] if p["id"] != "custom"],
                    mcp=collector.load_mcp_config(db), projects=bridge._collect_available_projects(db),
                    command=sys.executable, root=str(db.parent),
                    keys=[p for p in model_budget.CLOUD_PROVIDER_PRESETS if (db.parent / (p+".dpapi")).exists()])
    if action == "timeline":
        return collector.get_timeline(db, project=req.get("project"), limit=25, offset=req.get("offset", 0))
    if action in ("add", "remove", "sync"):
        if action != "sync":
            source = req["source"]
            if source not in SOURCES:
                raise ValueError("不支持该来源")
            spec = sources["sources"][source]
            folder = Path(req["path"])
            paths = spec["directories"]
            if action == "add":
                if not folder.is_absolute() or folder == folder.parent or not folder.is_dir():
                    raise ValueError("请选择本地子目录")
                if os.name == "nt" and (len(folder.drive) != 2 or folder.resolve() != collector._lexical_path(folder)):
                    raise ValueError("请选择本地真实目录")
                if db.parent.resolve().is_relative_to(folder.resolve()):
                    raise ValueError("请勿导入包含程序数据库的目录")
                if str(folder) not in paths:
                    paths.append(str(folder))
            else:
                paths.remove(str(folder))
            spec["enabled"] = bool(paths)
            collector.save_sources_config(db, sources)
            if action == "remove":
                collector.save_mcp_config(db, collector.default_mcp_config())
                return {"removed": True}
        result = collector.import_from_sources(db, sources)
        return {k:result.get(k) for k in ("inserted","skipped_files","imported_files","errors")}
    if action == "mcp":
        allowed = req["projects"]
        if not set(allowed).issubset(bridge._collect_available_projects(db)):
            raise ValueError("授权项目已变化")
        return collector.save_mcp_config(db, {"enabled": bool(allowed), "allowed_projects": allowed})
    if action == "settings":
        mode = req["mode"]
        if mode not in ("offline","ollama","cloud"):
            raise ValueError("未知模式")
        provider = req["provider"]
        preset = model_budget.CLOUD_PROVIDER_PRESETS[provider]
        if req.get("forget") or req.get("key"):
            credential(db, provider, "" if req.get("forget") else req["key"].strip())
        saved = (db.parent / (provider + ".dpapi")).exists()
        if mode == "cloud" and not saved:
            raise ValueError("请先填写该供应商的密钥")
        config.update(mode=mode)
        config["ollama"]["model"] = req["localModel"]
        config["cloud"].update(enabled=mode == "cloud", provider=provider, model=req["model"],
                               base_url=preset["default_base_url"], api_key_configured=saved)
        return model_budget.save_model_budget_config(db, config)
    if action == "search":
        return smart_review.gather_review_evidence(db, req["query"], days=req["days"],
                                                  project=req.get("project"), limit=45, target_engine="local_only")
    if action == "review":
        mode = config["mode"]
        if mode != req["mode"]:
            raise ValueError("模型设置已变化，请刷新")
        cloud = config["cloud"]
        if mode == "cloud" and (not req.get("confirmed") or req.get("provider") != cloud["provider"]):
            raise ValueError("需要确认发送到云端")
        return smart_review.synthesize_review(
            db, req["query"], req["items"], days=req["days"],
            target_engine="local_only" if mode == "offline" else mode,
            provider=cloud["provider"], model=cloud["model"] if mode == "cloud" else config["ollama"]["model"],
            base_url=cloud["base_url"] if mode == "cloud" else config["ollama"]["base_url"],
            api_key=credential(db, cloud["provider"]) if mode == "cloud" else "")
    raise ValueError("不支持的请求")


if __name__ == "__main__":
    db = platform_support.data_directory() / "Windows" / "memory.db"
    if sys.argv[1:] == ["--mcp"]:
        raise SystemExit(mcp_server.main(["--db", str(db)]))
    try:
        result = dispatch(db, json.loads(sys.stdin.buffer.read().decode("utf-8")))
    except Exception as exc:
        result = {"error": "请求失败，请检查目录、授权与模型配置。", "type":type(exc).__name__}
    sys.stdout.buffer.write(json.dumps(result, ensure_ascii=False).encode("utf-8"))
