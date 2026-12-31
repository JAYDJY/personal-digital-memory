"""Windows lifecycle, optional account startup and local resource discovery."""
import base64
import json
import os
from pathlib import Path
import sys
import threading


def startup(enabled=None):
    if os.name != 'nt' or not getattr(sys, 'frozen', False):
        return False
    import winreg
    name = 'PersonalDigitalMemory'
    exe = Path(sys.executable).parent.parent / 'pdm-desktop.exe'
    value = f'"{exe}" --background'
    access = winreg.KEY_READ | (winreg.KEY_SET_VALUE if enabled is not None else 0)
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r'Software\Microsoft\Windows\CurrentVersion\Run', 0, access) as key:
            if enabled is True:
                winreg.SetValueEx(key, name, 0, winreg.REG_SZ, value)
            elif enabled is False:
                winreg.DeleteValue(key, name)
            return winreg.QueryValueEx(key, name)[0] == value
    except FileNotFoundError:
        return False


def wechat():
    if os.name != 'nt':
        return ''
    from win32com.shell import shell, shellcon
    docs = Path(shell.SHGetFolderPath(0, shellcon.CSIDL_PERSONAL, None, 0))
    for name in ('xwechat_files', 'WeChat Files'):
        path = docs / name
        if path.is_dir():
            return str(path)
    return ''


def pets():
    root = Path.home() / '.codex' / 'pets'
    result = []
    total = 0
    for manifest in root.glob('*/pet.json'):
        try:
            if not manifest.resolve().is_relative_to(root.resolve()) or manifest.stat().st_size > 65536:
                continue
            obj = json.loads(manifest.read_text(encoding='utf-8'))
            sheet = (manifest.parent / obj.get('spritesheetPath','spritesheet.webp')).resolve()
            if not sheet.is_relative_to(manifest.parent.resolve()) or sheet.stat().st_size > 12*1024**2:
                continue
            data = sheet.read_bytes()
            if data[8:12] != b'WEBP':
                continue
            total += len(data)
            if total > 32*1024**2:
                break
            result.append(dict(name=obj.get('displayName') or manifest.parent.name,
                               url='data:image/webp;base64,' + base64.b64encode(data).decode()))
        except (ValueError, OSError, TypeError, AttributeError):
            continue
    return dict(pets=result)


def background(db):
    import activity_win
    import storage_win
    db.parent.mkdir(exist_ok=True, parents=True)
    stop = threading.Event()
    workers = [threading.Thread(target=module.run, args=(db, stop), daemon=True)
               for module in (activity_win, storage_win)]
    workers.append(threading.Thread(target=auto_sync, args=(db, stop), daemon=True))
    for thread in workers:
        thread.start()
    # The owner retains the write end. EOF also covers abnormal GUI termination.
    try:
        sys.stdin.buffer.read(1)
    finally:
        stop.set()
        for thread in workers:
            thread.join(timeout=4)


def auto_sync(db, stop):
    import collector
    from platform_support import exclusive_lock
    marker = db.parent / "sync.enabled"
    while not stop.wait(60):
        if not marker.is_file():
            continue
        try:
            with exclusive_lock(db.parent / "sources.lock"):
                if marker.is_file() and not stop.is_set():
                    cfg = collector.load_sources_config(db)
                    if any(s["enabled"] and s["directories"] for s in cfg["sources"].values()):
                        collector.import_from_sources(db, cfg)
        except Exception:
            # Never record private paths or document contents in background logs.
            continue
