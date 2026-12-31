"""Single-request desktop protocol. Secrets never travel via argv or SQLite."""
import json
import os
from pathlib import Path
import sys
import tempfile
from urllib.parse import urlsplit

if not getattr(sys, "frozen", False):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Backend"))

import integration
import bridge
import collector
import mcp_server
import model_budget
import platform_support
import smart_review

SOURCES = ("codex", "antigravity", "documents", "wechat", "chatgpt", "kimi", "qwen", "doubao", "cursor")


def custom_url(req):
    url = str(req.get("baseUrl") or "").strip().rstrip("/")
    parts = urlsplit(url)
    if (not parts.hostname or parts.username or parts.password or parts.query or parts.fragment
            or not (parts.scheme == "https" or model_budget.is_loopback_ollama_url(url))):
        raise ValueError("需要 HTTPS 或本机地址")
    return url


def credential(db, provider, value=None, *, endpoint=None):
    import win32crypt
    if provider not in model_budget.CLOUD_PROVIDER_PRESETS:
        raise ValueError("未知供应商")
    file = db.parent / (provider + ".dpapi")
    if value is None:
        plain = win32crypt.CryptUnprotectData(file.read_bytes(), None, None, None, 1)[1].decode()
        if provider == "custom":
            data = json.loads(plain)
            if not endpoint or data["endpoint"] != endpoint:
                raise ValueError("接口地址变更，请重新输入密钥")
            return data["key"]
        return plain
    if not value:
        file.unlink(missing_ok=True)
        return
    if provider == "custom":
        value = json.dumps(dict(endpoint=endpoint,key=value))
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
    db = Path(db)
    if req.get("action") in ("autoSync","add","remove","sync","clearIndex"):
        db.parent.mkdir(exist_ok=True, parents=True)
        with platform_support.exclusive_lock(db.parent / "sources.lock"):
            return _dispatch(db, req)
    return _dispatch(db, req)


def _dispatch(db, req):
    if not db.exists():
        collector.save_sources_config(db, collector.default_sources_config())
    action = req["action"]
    marker = db.parent / "sync.enabled"
    if action == "clearIndex":
        if req.get("confirm") is not True or req.get("source") not in (*SOURCES, "all"):
            raise ValueError("请确认清理范围")
        marker.unlink(missing_ok=True)
        collector.save_mcp_config(db, collector.default_mcp_config())
        return collector.clear_records(db, req["source"])
    if action == "autoSync":
        if req["enabled"] is True:
            marker.touch()
        else:
            marker.unlink(missing_ok=True)
        return dict(enabled=marker.is_file())
    if action == "activity":
        import activity_win
        return activity_win.dispatch(db, req)
    if action == "storage":
        import storage_win
        return storage_win.dispatch(db, req)
    if action == "pets":
        return integration.pets()
    if action == "autostart":
        return dict(enabled=integration.startup(req["enabled"]))
    if action == "models":
        provider = req["provider"]
        key = req.get("key", "").strip()
        if provider == "custom":
            base = custom_url(req)
            current = settings(db)["cloud"]
            if not key and current["provider"] == provider and current["base_url"] == base and (db.parent / "custom.dpapi").exists():
                key = credential(db, provider, endpoint=base)
            return model_budget.fetch_provider_models(provider, base_url=base, api_key=key)
        if provider != "ollama" and not key and provider in model_budget.CLOUD_PROVIDER_PRESETS:
            if (db.parent / (provider + ".dpapi")).exists():
                key = credential(db, provider)
        return model_budget.fetch_provider_models(provider, api_key=key)
    sources = collector.load_sources_config(db)
    config = settings(db)
    if action == "state":
        return dict(autoSync=marker.is_file(),usage=model_budget.load_usage_stats(db), autostart=integration.startup(),
                    wechatPath=integration.wechat(), sources={k: v["directories"] for k, v in sources["sources"].items()
                             if k in SOURCES and v.get("supported")},
                    model=config, providers=[p for p in model_budget.list_provider_presets()["providers"]],
                    mcp=collector.load_mcp_config(db), projects=bridge._collect_available_projects(db),
                    command=sys.executable, root=str(db.parent),
                    keys=[p for p in model_budget.CLOUD_PROVIDER_PRESETS if (db.parent / (p+".dpapi")).exists()])
    if action == "timeline":
        return collector.get_timeline(db, project=req.get("project"), limit=25, offset=req.get("offset", 0))
    if action in ("add", "remove", "sync", "preview"):
        if action != "sync":
            source = req["source"]
            if source not in SOURCES:
                raise ValueError("不支持该来源")
            spec = sources["sources"][source]
            folder = Path(req["path"])
            paths = spec["directories"]
            if action in ("add", "preview"):
                if not folder.is_absolute() or folder == folder.parent or not folder.is_dir():
                    raise ValueError("请选择本地子目录")
                if os.name == "nt" and (len(folder.drive) != 2 or folder.resolve() != collector._lexical_path(folder)):
                    raise ValueError("请选择本地真实目录")
                if db.parent.resolve().is_relative_to(folder.resolve()) or folder.resolve().is_relative_to(db.parent.resolve()):
                    raise ValueError("请勿导入包含程序数据库的目录")
                if str(folder) not in paths:
                    paths.append(str(folder))
            else:
                paths.remove(str(folder))
            spec["enabled"] = bool(paths)
            if action == "preview":
                plan = collector.default_sources_config()
                plan["sources"][source].update(enabled=True, directories=[str(folder)])
                return collector.import_from_sources(db, plan, preview=True)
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
        base = preset["default_base_url"]
        if provider == "custom":
            base = custom_url(req) if mode == "cloud" else config["cloud"]["base_url"]
            if mode == "cloud" and not req.get("key") and (config["cloud"]["provider"] != provider or config["cloud"]["base_url"] != base):
                raise ValueError("变更接口地址后需要重新输入密钥")
        if req.get("forget") or (mode == "cloud" and req.get("key")):
            credential(db, provider, "" if req.get("forget") else req["key"].strip(), endpoint=base)
        saved = (db.parent / (provider + ".dpapi")).exists()
        if mode == "cloud" and not saved:
            raise ValueError("请先填写该供应商的密钥")
        config.update(mode=mode, budget=req.get("budget", config["budget"]))
        config["ollama"]["model"] = req["localModel"]
        config["cloud"].update(enabled=mode == "cloud", provider=provider, model=req["model"],
                               base_url=base, api_key_configured=saved)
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
        if mode == "cloud" and cloud["provider"] == "custom" and custom_url(req) != cloud["base_url"]:
            raise ValueError("接口地址变更，请重新确认")
        return smart_review.synthesize_review(
            db, req["query"], req["items"], days=req["days"],
            stream_progress=bool(req.get("stream", True)),
            target_engine="local_only" if mode == "offline" else mode,
            provider=cloud["provider"], model=cloud["model"] if mode == "cloud" else config["ollama"]["model"],
            base_url=cloud["base_url"] if mode == "cloud" else config["ollama"]["base_url"],
            api_key=credential(db, cloud["provider"], endpoint=cloud["base_url"]) if mode == "cloud" else "")
    raise ValueError("不支持的请求")


if __name__ == "__main__":
    bridge._configure_utf8_io()
    if getattr(sys,"frozen",False):
        os.environ["PDM_BUNDLED_BIN_DIR"] = str(Path(sys.executable).parent.parent / "bin")
        os.environ["PDM_FORCE_BUNDLED"] = "1"
    db = platform_support.data_directory() / "Windows" / "memory.db"
    if sys.argv[1:] == ["--background"]:
        integration.background(db)
        raise SystemExit(0)
    if sys.argv[1:] == ["--mcp"]:
        raise SystemExit(mcp_server.main(["--db", str(db)]))
    try:
        result = dispatch(db, json.loads(sys.stdin.buffer.read().decode("utf-8")))
    except Exception as exc:
        result = {"error": "请求失败，请检查目录、授权与模型配置。", "type":type(exc).__name__}
    sys.stdout.buffer.write(json.dumps(result, ensure_ascii=False).encode("utf-8"))
