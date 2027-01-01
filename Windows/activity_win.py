"""Opt-in desktop activity adapters. Configuration is shared across IPC processes."""
from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import re
import sqlite3
import threading
import time
from urllib.parse import urlsplit, unquote

import activity_store as store
from platform_support import exclusive_lock
import workflow_timeline

BROWSERS = {"chrome": "Google/Chrome/User Data", "edge": "Microsoft/Edge/User Data"}
CHANNELS = ("paused", "clipboard", "windows", "clipper")
LISTS = ("allow", "exclude", "domains", "profiles")
_MUTEX = threading.RLock()


@contextmanager
def _locked(db):
    db.parent.mkdir(parents=True, exist_ok=True)
    with _MUTEX, exclusive_lock(db.parent / "activity.lock"):
        yield


def _config(db):
    path = db.parent / "activity-win.json"
    if path.is_file():
        return json.loads(path.read_text(encoding="utf8"))
    return dict(paused=False, clipboard=False, windows=False, clipper=False,
                profiles=[], allow=[], exclude=[], domains=[], mode="whitelist", generation=0)


def _save(db, raw):
    cfg = {k: raw.get(k) is True for k in CHANNELS}
    for k in LISTS:
        cfg[k] = list(dict.fromkeys(str(x).strip()[:256] for x in raw.get(k, []) if str(x).strip()))
    cfg["mode"] = "blacklist" if raw.get("mode") == "blacklist" else "whitelist"
    cfg["generation"] = time.time_ns() // 1000
    store.save_activity_config(db, dict(browser_sync_enabled=bool(cfg["profiles"]),
        window_watch_enabled=cfg["windows"], clipboard_enabled=cfg["clipboard"],
        excluded_apps=cfg["exclude"], excluded_domains=cfg["domains"],
        window_filter_mode=cfg["mode"], allowed_apps=cfg["allow"]))
    path = db.parent / "activity-win.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg), encoding="utf8")
    tmp.replace(path)
    return cfg


def _profiles(selected=None):
    root = os.environ.get("LOCALAPPDATA")
    if not root:
        return {}
    found = {}
    for browser, relative in BROWSERS.items():
        folder = Path(root) / relative
        if selected is not None and not any(k.startswith(browser + ":") for k in selected):
            continue
        try:
            if not folder.is_dir() or folder.resolve() != folder:
                continue
            for profile in folder.iterdir():
                if not re.fullmatch(r"Default|Profile [0-9]+", profile.name):
                    continue
                key = browser + ":" + profile.name
                if selected is not None and key not in selected:
                    continue
                history = profile / "History"
                if history.is_file() and all(p.resolve() == p for p in
                     (history, profile / "History-wal", profile / "History-shm")):
                    found[key] = history
        except OSError:
            continue
    return found


def _sync(db, cfg):
    if cfg["paused"] or not cfg["profiles"]:
        return "同步未开启或已暂停"
    paths = _profiles(cfg["profiles"])
    if not paths:
        return "找不到已选的浏览器历史库"
    report = store.sync_browser_history(db, browsers=list(BROWSERS), custom_db_paths=paths)
    failed = len(cfg["profiles"]) - sum(s["status"] == "ok" for s in report["sources"])
    return f"新增 {report['synced']} 条，隐私过滤 {report['skipped_privacy']} 条" + (
        f"，{failed} 个配置读取失败，可退出浏览器后重试" if failed else "")


def _visible_apps():
    import win32gui
    apps = set()
    def visit(hwnd, _):
        try:
            if win32gui.IsWindowVisible(hwnd):
                name = _app(hwnd)
                if name and name != "pdm-desktop.exe":
                    apps.add(name)
        except Exception:
            # Higher integrity processes can decline inspection.
            pass
        return True
    win32gui.EnumWindows(visit, None)
    return sorted(apps)


def _event(db, event_id):
    with closing(store._connect(db)) as conn:
        row = conn.execute("SELECT title,content,url FROM activity_events WHERE event_id=?",
                           (event_id,)).fetchone()
    if row is None:
        raise ValueError("记录已删除")
    return dict(row)


def _duration(db, generation, event_id, seconds):
    if not event_id or seconds < 1:
        return
    with _locked(db):
        cfg = _config(db)
        if not cfg["windows"] or cfg["paused"] or cfg["generation"] != generation:
            return
        with closing(store._connect(db)) as conn, conn:
            conn.execute("""UPDATE activity_events SET duration_sec=duration_sec+?
                            WHERE event_id=? AND kind='window_focus'""", (seconds,event_id))


def dispatch(db, req):
    db = Path(db)
    op = req["op"]
    if op == "list":
        return store.list_activity_events(db, days=req.get("days", 7), kind=req.get("kind"),
            query=req.get("query"), limit=30, offset=req.get("offset", 0))
    if op == "sessions":
        return workflow_timeline.build_workflow_sessions(db, days=req.get("days", 7),
            project=req.get("project"), gap_minutes=30,
            kind_filter=req.get("kind") or None, limit=500)
    if op == "apps":
        return {"apps": _visible_apps()}
    if op == "full":
        return _event(db, req["id"])
    if op == "open":
        url = str(_event(db, req["id"])["url"] or "")
        parts = urlsplit(url)
        if (parts.scheme not in ("http", "https") or not parts.hostname or parts.username
                or any(ord(c) < 32 for c in url) or "\\" in url):
            raise ValueError("仅支持浏览器网页")
        os.startfile(url)
        return {"ok": True}
    if op == "profiles":
        return {"profiles": sorted(_profiles())}
    with _locked(db):
        cfg = _config(db)
        if op == "state":
            return {"config": cfg}
        if op == "save":
            return {"config": _save(db, req["config"])}
        if op == "pause":
            return {"config": _save(db, dict(cfg, paused=req["paused"]))}
        if op == "sync":
            return {"message": _sync(db, cfg)}
        if op == "note":
            text = req["text"].strip()
            if not text or len(text) > 20000:
                raise ValueError("手记长度不符")
            return store.record_activity_event(db, kind="quick_note", source_app="个人数字记忆",
                content=text, project=req.get("project"), title=str(req.get("title") or "").strip()[:200] or text.splitlines()[0][:48])
        if op == "delete":
            return store.delete_activity_event(db, req["id"])
        if op == "clear" and req.get("confirm") is True:
            return store.clear_activity_events(db, kind=req.get("kind") or None)
    raise ValueError("未知操作")


def _app(hwnd):
    import win32api
    import win32process
    import ctypes
    if not hwnd:
        return ""
    pid = win32process.GetWindowThreadProcessId(hwnd)[1]
    proc = win32api.OpenProcess(0x1000, False, pid)
    try:
        buf = ctypes.create_unicode_buffer(32768)
        size = ctypes.c_ulong(len(buf))
        if ctypes.windll.kernel32.QueryFullProcessImageNameW(
                ctypes.c_void_p(int(proc)), 0, buf, ctypes.byref(size)):
            return Path(buf.value).name.lower()
        return ""
    finally:
        proc.Close()


def _allowed(app, cfg, clipboard=False):
    if not app or app == "pdm-desktop.exe":
        return False
    if store.check_privacy_filter(source_app=app, excluded_apps=cfg["exclude"])[0]:
        return False
    return (not clipboard and cfg["mode"] == "blacklist") or app in {x.lower() for x in cfg["allow"]}


def _read(channel, cfg):
    import win32gui
    if channel == "windows":
        hwnd = win32gui.GetForegroundWindow()
        app = _app(hwnd)
        if _allowed(app, cfg):
            title = win32gui.GetWindowText(hwnd).strip()
            if title and hwnd == win32gui.GetForegroundWindow() and _app(hwnd) == app:
                return dict(kind="window_focus", source_app=app, title=title[:512])
        return None
    import win32clipboard as cb
    cb.OpenClipboard()
    try:
        app = _app(cb.GetClipboardOwner())
        if not _allowed(app, cfg, clipboard=True) or not cb.IsClipboardFormatAvailable(13):
            return None
        for tag in ("ExcludeClipboardContentFromMonitorProcessing", "CanIncludeInClipboardHistory",
                    "CanUploadToCloudClipboard"):
            if cb.IsClipboardFormatAvailable(cb.RegisterClipboardFormat(tag)):
                return None
        content = cb.GetClipboardData(13).strip()
        if not 3 <= len(content) <= 12000 or re.fullmatch(r"\d{4,10}", content):
            return None
        return dict(kind="clipboard", source_app=app, content=content)
    finally:
        cb.CloseClipboard()


def _record(db, channel, expected, payload):
    with _locked(db):
        cfg = _config(db)
        if cfg["generation"] != expected or cfg["paused"] or not cfg[channel]:
            return {"ok": False, "recorded": False, "reason": "disabled", "error": "采集已暂停或设置已变化"}
        return store.record_activity_event(db, **payload)


class Receiver(store.WebClipperServer):
    """Keep extension wire format, but recheck consent after reading the payload."""
    def _build_handler(self):
        parent = super()._build_handler()
        db = self.db_path
        with _locked(db):
            expected = _config(db)["generation"]

        class Handler(parent):
            def do_POST(self):
                origin = self.headers.get("Origin", "")
                if not re.fullmatch("chrome-extension://[a-p]{32}", origin):
                    self.send_error(403)
                    return
                if self.path != "/clip" or self.headers.get_content_type() != "application/json":
                    self.send_error(400)
                    return
                self.connection.settimeout(4)
                try:
                    n = int(self.headers.get("Content-Length", 0))
                    if not 0 < n <= 2_000_000:
                        raise ValueError
                    p = json.loads(self.rfile.read(n))
                    url = str(p["url"])
                    parsed = urlsplit(url)
                    if parsed.scheme not in ("https","http") or not parsed.hostname or parsed.username:
                        raise ValueError
                    if store.check_privacy_filter(content=unquote(url))[0]:
                        self._write_json(200, {"ok": True, "recorded": False, "skipped": True,
                                               "reason": "privacy:url"}, cors_origin=origin)
                        return
                    content = str(p.get("selection") or p.get("content") or p.get("text") or "")
                    record = dict(kind="web_clip", title=str(p.get("title") or "")[:512],
                        url=url, source_app="Chromium", content=content[:100000],
                        project=str(p.get("project") or "")[:128])
                except (ValueError, KeyError, TypeError, OSError):
                    self.send_error(400)
                    return
                self._write_json(200, _record(db, "clipper", expected, record), cors_origin=origin)
        return Handler


def run(db, stop):
    """Run once per desktop process. Do not sample pre-existing clipboard contents."""
    import ctypes
    db = Path(db)
    previous = None
    receiver = None
    sequence = last_window = None
    sync_at = 0
    focused_id = None
    since = 0
    try:
        while not stop.is_set():
            try:
                cfg = _config(db)
                generation = cfg["generation"]
                if generation != previous:
                    if receiver:
                        receiver.stop()
                        receiver = None
                    previous, sequence, last_window = generation, None, None
                    focused_id = None
                    sync_at = time.monotonic()+10
                if not cfg["paused"]:
                    if cfg["clipper"] and not receiver:
                        try:
                            receiver = Receiver(db).start()
                        except OSError:
                            # Port occupied: leave unrelated sources operational.
                            pass
                    if cfg["profiles"] and time.monotonic() >= sync_at:
                        sync_at = time.monotonic()+300
                        with _locked(db):
                            if _config(db)["generation"] == generation:
                                _sync(db, cfg)
                    for channel in ("windows", "clipboard"):
                        if not cfg[channel] or stop.is_set():
                            continue
                        try:
                            with _locked(db):
                                if _config(db)["generation"] != generation:
                                    break
                                if channel == "clipboard":
                                    current = ctypes.windll.user32.GetClipboardSequenceNumber()
                                    if sequence is None or sequence == current:
                                        sequence = current
                                        continue
                                payload = _read(channel, cfg)
                                if channel == "clipboard":
                                    sequence = current
                            if channel == "windows":
                                now = time.monotonic()
                                if last_window == payload:
                                    if focused_id and now - since >= 15:
                                        elapsed = int(now - since)
                                        _duration(db, generation, focused_id, min(elapsed, 16))
                                        since = now
                                    continue
                                _duration(db, generation, focused_id, min(int(now - since), 16))
                                last_window, focused_id, since = payload, None, now
                            if payload and not stop.is_set():
                                result = _record(db, channel, generation, payload)
                                if channel == "windows":
                                    focused_id = result.get("event_id")
                        except Exception:
                            # Access-denied or disappearing HWND. Never retry with broader permissions.
                            continue
            except (OSError, ValueError, RuntimeError, sqlite3.Error):
                stop.wait(2)
            stop.wait(1)
    finally:
        if receiver:
            receiver.stop()
