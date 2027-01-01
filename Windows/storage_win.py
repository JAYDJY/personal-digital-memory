"""Windows storage actions. Explicit watch and upload scopes are independent."""
import configparser
import sqlite3
from contextlib import closing
import tier_search
import os
from pathlib import Path
import tempfile
import time

import bridge
import bundled_tools as tools
import cloud_archive as cloud
import collector
from platform_support import exclusive_lock
import version_store as versions

PROVIDERS = {"gdrive_rclone", "baidu", "quark"}
FIELDS = {
    "list_versioned_files": ("active_only","offset"),
    "list_file_versions": ("file_path","offset"),
    "preview_file_version": ("version_id",),
    "diff_file_versions": ("old_version_id","new_version_id"),
    "restore_file_version": ("version_id","mode"),
    "verify_version_repo": (),
    "prune_untracked_versions": (),
    "enqueue_whitelisted_versions": (),
    "list_cloud_archives": ("offset",),
    "verify_cloud_archive": ("version_id","provider"),
    "release_local_copy": ("version_id",),
    "retrieve_cloud_version": ("version_id",),
    "rehydrate_cloud_version": ("version_id",),
    "authorize_baidu_netdisk": ("app_key","secret_key","redirect_uri"),
    "configure_quark_netdisk": ("cookie",),
    "clear_quark_auth": (),
    "get_storage_tier_summary": (),
    "search_tiered_versions": ("query","tier"),
}


def _folder(db, value):
    p = Path(value)
    if (not p.is_absolute() or p == p.parent or (os.name == "nt" and len(p.drive) != 2)
            or not p.is_dir() or collector._lexical_path(p) != p.resolve()
            or db.parent.resolve().is_relative_to(p.resolve()) or p.resolve().is_relative_to(db.parent.resolve())):
        raise ValueError("请选择独立的本地子目录")
    return str(p.resolve())


def _google(db):
    # Do not modify the user's rclone configuration. Retain only a DPAPI-protected token.
    with tempfile.TemporaryDirectory(prefix="pdm-gdrive-") as folder:
        path = Path(folder) / "auth.conf"
        p = tools.run_tool([tools.resolve_tool("rclone"), "--config", str(path), "config", "create",
                            "gdrive", "drive", "scope", "drive.file", "config_is_local", "true"],
                           timeout=240, capture_output=True, input=b"")
        if p.returncode or not path.exists():
            return dict(ok=False, message="Google Drive 授权未完成")
        cfg = configparser.RawConfigParser()
        cfg.read(path, encoding="utf-8")
        token = cfg.get("gdrive", "token", fallback="")
        if not token:
            return dict(ok=False, message="未取得 Google 授权")
        tools.save_windows_private(db.parent / "gdrive.dpapi", token)
        return dict(ok=True, message="Google Drive 已授权")


def _scan(db):
    cfg = versions.load_watch_config(db)
    if not cfg.get("enabled"):
        return dict(ok=False, message="请先启用目录快照")
    for path in cfg["authorized_dirs"]:
        if Path(path).exists():
            _folder(db, path)
    res = versions.scan_file_versions(db, watch_config=cfg, max_capture_per_batch=100)
    if res["captured_count"] and cloud.load_cloud_archive_config(db)["enabled"]:
        cloud.enqueue_whitelisted_versions(db)
    res["message"] = "已快照 %d 个版本，未变化 %d，失败 %d，待处理 %d" % tuple(
        res[k] for k in ("captured_count","unchanged_count","error_count","remaining_pending"))
    return res


def _preview(db, version_id, page):
    import base64
    import io
    import source_plugins
    import version_diff
    raw, name, _ = bridge._resolve_version_bytes_from_db(db, version_id)
    suffix = Path(name).suffix.lower()
    result = version_diff.preview_file_version(raw, name)
    if suffix == ".pdf":
        try:
            import pypdfium2 as pdf
            with closing(pdf.PdfDocument(raw)) as doc:
                page = max(0, min(int(page), len(doc)-1))
                sheet = doc[page]
                width, height = sheet.get_size()
                bitmap = sheet.render(scale=min(2, 1650 / max(width, height, 1)))
                stream = io.BytesIO()
                bitmap.to_pil().save(stream, format="PNG")
                result.update(page=page, pages=len(doc),
                              image="data:image/png;base64," + base64.b64encode(stream.getvalue()).decode())
        except Exception:
            result["warning"] = "此 PDF 无法渲染，已尝试文本预览"
    try:
        if suffix in (".pdf", ".rtf", ".doc"):
            text = source_plugins._windows_document_text(raw, suffix)
        elif suffix == ".pptx":
            data = source_plugins.parse_export(Path(name), raw, "documents", local_original=True)
            text = "\n\n".join(r.text for r in data.records)
        else:
            return result
        if text:
            result.update(preview=text[:64000], truncated=len(text)>64000)
    except Exception:
        result["warning"] = "此文档未能提取文本"
    return result


def _shortcuts():
    home = Path.home()
    desktop, docs = home / "Desktop", home / "Documents"
    if os.name == "nt":
        import ctypes
        def known(folder, fallback):
            out = ctypes.create_unicode_buffer(260)
            return Path(out.value) if ctypes.windll.shell32.SHGetFolderPathW(None, folder, None, 0, out) == 0 else fallback
        desktop, docs = known(16, desktop), known(5, docs)
    return {k:str(v) for k,v in {"桌面":desktop,"文档":docs,"微信接收文档":docs/"xwechat_files","旧版微信":docs/"WeChat Files"}.items() if v.is_dir()}


def _progress(db):
    counts = {}
    current = []
    if db.exists():
        with closing(sqlite3.connect(db)) as conn:
            if conn.execute("SELECT 1 FROM sqlite_master WHERE name='cloud_archive_queue'").fetchone():
                counts = dict(conn.execute("SELECT status,count(*) FROM cloud_archive_queue GROUP BY status"))
                current = [{"name":Path(name).name,"provider":provider} for name,provider in conn.execute(
                    "SELECT file_path,target_provider FROM cloud_archive_queue WHERE status='uploading' LIMIT 10")]
    return dict(counts=counts,current=current,paused=(db.parent/".archive-paused").exists())


def dispatch(db, req):
    db = Path(db)
    db.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        os.environ["PDM_WINDOWS_STORAGE"] = "1"
    op = req["op"]
    def call(name, **kwargs):
        return bridge.run_action(db, name, payload=kwargs)
    if op == "state":
        info = call("get_watch_config")
        info["cloud"] = cloud.load_cloud_archive_config(db)
        info["baidu"] = call("get_baidu_oauth_status")
        info["quark"] = call("get_quark_auth_status")
        info["google"] = (db.parent / "gdrive.dpapi").is_file()
        info["shortcuts"] = _shortcuts()
        info["projects"] = []
        if db.exists():
            with closing(sqlite3.connect(db)) as conn:
                if conn.execute("SELECT 1 FROM sqlite_master WHERE name='file_versions'").fetchone():
                    info["projects"] = sorted({str(Path(row[0]).parent) for row in conn.execute("SELECT DISTINCT file_path FROM file_versions")})
        info["summary"] = tier_search.get_storage_tier_summary(db)
        info["power"] = cloud.get_power_status()
        return info
    if op == "progress":
        return _progress(db)
    if op == "pause":
        flag = db.parent / ".archive-paused"
        if req["paused"]:
            flag.touch()
        else:
            flag.unlink(missing_ok=True)
        return _progress(db)
    if op == "list_cloud_archives":
        res = call(op,offset=req.get("offset",0))
        if res["queue"]:
            with closing(sqlite3.connect(db)) as conn:
                targets = dict(conn.execute("SELECT queue_id,target_provider FROM cloud_archive_queue ORDER BY created_at DESC LIMIT 100"))
            for row in res["queue"]:
                row["target_provider"] = targets.get(row["queue_id"])
        return res
    if op == "search_tiered_versions":
        scope = {}
        if req.get("current"):
            cfg = cloud.load_cloud_archive_config(db) if req.get("cloud") else versions.load_watch_config(db)
            scope = dict(scope="current", allowed_dirs=cfg.get("allowed_upload_dirs",cfg.get("authorized_dirs",[])),
                         allowed_projects=cfg.get("allowed_upload_projects",[]))
        return tier_search.search_tiered_versions(db,req["query"],tier=req.get("tier") or None,**scope)
    if op == "reveal":
        import subprocess
        path = Path(bridge._hot_version_row(db,req["version_id"])["file_path"])
        if os.name != "nt" or not path.is_file() or path.resolve()!=path:
            raise ValueError("原件已移动或不可用")
        subprocess.Popen([str(Path(os.environ["WINDIR"])/"explorer.exe"),"/select,",str(path)])
        return {"message":"已定位原件"}
    if op == "watch":
        cfg = {k:req[k] for k in ("enabled","authorized_dirs","excluded_dirs","allowed_extensions","include_code_files","max_file_size_mb") if k in req}
        old = versions.load_watch_config(db)
        cfg["authorized_dirs"] = [_folder(db,p) if p not in old["authorized_dirs"] else p
                                  for p in cfg.get("authorized_dirs",old["authorized_dirs"])]
        if not cfg["authorized_dirs"]:
            cfg["enabled"] = False
        return versions.save_watch_config(db,cfg,merge_existing=True)
    if op == "cloud":
        cfg = {k:req[k] for k in ("enabled","provider","remote_path","allowed_upload_dirs","only_on_ac_power","low_battery_threshold","sync_targets")}
        if cfg["provider"] not in PROVIDERS or not set(cfg["sync_targets"]).issubset(PROVIDERS):
            raise ValueError("未知云服务")
        cfg["allowed_upload_projects"] = [_folder(db,p) for p in req.get("allowed_upload_projects",[])] if cfg["enabled"] else []
        if cfg["enabled"] and not ((cfg["allowed_upload_dirs"] or cfg["allowed_upload_projects"]) and cfg["sync_targets"]):
            raise ValueError("请选择上传目录和目标")
        cfg["allowed_upload_dirs"] = [_folder(db,p) for p in cfg["allowed_upload_dirs"]] if cfg["enabled"] else []
        cfg["remote_name"] = {"baidu":"baidu","quark":"quark","gdrive_rclone":"gdrive"}[cfg["provider"]]
        if ".." in cfg["remote_path"] or any(c in cfg["remote_path"] for c in "\\:\r\n"):
            raise ValueError("无效网盘目录")
        cfg["pause_on_low_battery"] = bool(req.get("pause_on_low_battery", True))
        return cloud.save_cloud_archive_config(db,cfg,merge_existing=True)
    if op == "google":
        return _google(db)
    if op == "test":
        return cloud.test_cloud_remote(db)
    with exclusive_lock(db.parent / ".storage.lock"):
        if op == "scan":
            return _scan(db)
        if op == "preview_file_version":
            return _preview(db,req["version_id"],req.get("page",0))
        if op == "upload":
            if (db.parent/".archive-paused").exists():
                return dict(paused=True,message="上传队列已暂停")
            return cloud.process_archive_queue(db,limit=1)
        if op not in FIELDS:
            raise ValueError("未知存储操作")
        params = {k:req[k] for k in FIELDS[op] if k in req}
        if req.get("destination") and op in ("restore_file_version","retrieve_cloud_version"):
            out = Path(_folder(db,req["destination"]))
            if op == "restore_file_version":
                row = bridge._hot_version_row(db, req["version_id"])
                source = Path(row["file_path"])
                out = out / f"{source.stem}_v{row['version_num']}{source.suffix}"
                if out.exists() or out.is_symlink():
                    raise ValueError("已存在同名副本，请选择其他目录")
                params["mode"] = "copy"
            params["target_path"] = str(out)
        if op == "restore_file_version" and params.get("mode") == "overwrite" and not req.get("confirm"):
            raise ValueError("覆盖前请确认")
        if op in ("release_local_copy","prune_untracked_versions","clear_quark_auth") and not req.get("confirm"):
            raise ValueError("需要确认")
        if op in ("release_local_copy", "verify_cloud_archive", "retrieve_cloud_version","rehydrate_cloud_version") and not cloud.load_cloud_archive_config(db)["enabled"]:
            raise ValueError("请先启用云归档")
        return call(op, **params)


def run(db, stop):
    """Watch local changes with native recursive notifications and periodic catch-up."""
    import ctypes as ct
    from ctypes import wintypes as wt
    os.environ["PDM_WINDOWS_STORAGE"] = "1"
    kernel = ct.WinDLL("kernel32", use_last_error=True)
    watch = kernel.FindFirstChangeNotificationW
    watch.argtypes = [wt.LPCWSTR, wt.BOOL, wt.DWORD]
    watch.restype = wt.HANDLE
    close = kernel.FindCloseChangeNotification
    close.argtypes = [wt.HANDLE]
    renew = kernel.FindNextChangeNotification
    renew.argtypes = [wt.HANDLE]
    wait = kernel.WaitForSingleObject
    wait.argtypes = [wt.HANDLE, wt.DWORD]
    wait.restype = wt.DWORD
    handles = {}
    next_scan = next_upload = 0
    try:
        while not stop.wait(2):
            try:
                cfg = versions.load_watch_config(db)
                roots = set(cfg["authorized_dirs"]) if cfg["enabled"] else set()
                for folder in set(handles) - roots:
                    close(handles.pop(folder))
                now = time.monotonic()
                for folder in roots - set(handles):
                    try:
                        handle = watch(_folder(Path(db),folder), True, 0x1B)
                        if handle in (None, ct.c_void_p(-1).value):
                            continue
                        handles[folder] = handle
                        next_scan = 0
                    except Exception:
                        continue
                for folder, handle in list(handles.items()):
                    result = wait(handle, 0)
                    if result == 0 or result == 0xffffffff:
                        if result != 0 or not renew(handle):
                            close(handles.pop(folder))
                        next_scan = 0
                if roots and now >= next_scan:
                    next_scan = now + 120
                    res = dispatch(db, dict(op="scan"))
                    if res.get("remaining_pending"):
                        next_scan = 0
                if now >= next_upload and not (Path(db).parent / ".archive-paused").exists() and cloud.load_cloud_archive_config(db)["enabled"]:
                    next_upload = now + 30
                    if dispatch(db, dict(op="upload")).get("uploaded_count"):
                        next_upload = 0
            except Exception:
                stop.wait(4)
    finally:
        for handle in handles.values():
            close(handle)
