"""OS services shared by the local engine and the Windows bootstrap."""
from contextlib import contextmanager
import os
from pathlib import Path
import stat


def data_directory():
    if os.name == "nt":
        root = Path(os.environ["LOCALAPPDATA"])
        if not root.is_absolute():
            raise ValueError("LOCALAPPDATA must be absolute")
    else:
        root = Path.home() / "Library" / "Application Support"
    return root / "个人数字记忆"


@contextmanager
def exclusive_lock(path):
    # Both kernels release the lock on close, including exception paths.
    with open(path, "a+b") as stream:
        if os.name == "nt":
            import msvcrt
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
        yield


def windows_power_status():
    import ctypes as ct
    from ctypes import wintypes as wt

    class Power(ct.Structure):
        _fields_ = [("ac", wt.BYTE), ("flags", wt.BYTE), ("percent", wt.BYTE),
                    ("saving", wt.BYTE), ("life", wt.DWORD), ("full", wt.DWORD)]

    status = Power()
    ok = ct.windll.kernel32.GetSystemPowerStatus(ct.byref(status))
    known = bool(ok and status.ac in (0, 1))
    return dict(ok=known, on_ac_power=known and status.ac == 1,
                on_battery=not known or status.ac == 0,
                battery_percent=status.percent if ok and 0 <= status.percent <= 100 else None,
                charging_state="charging" if ok and status.flags != -1 and status.flags & 8 else "unknown",
                source="GetSystemPowerStatus")


def windows_source_fd(path):
    """Only read ordinary local files. Reject junctions, streams and device paths."""
    import ctypes as ct
    from ctypes import wintypes as wt
    import msvcrt

    if (len(path.drive) != 2 or not path.is_absolute() or
            any(":" in part for part in path.parts[1:])):
        raise PermissionError("仅支持本地磁盘普通文件")
    for item in (*reversed(path.parents), path):
        info = item.lstat()
        if info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise PermissionError("禁止通过重解析点读取来源")
    if not stat.S_ISREG(info.st_mode) or path.resolve(strict=True) != path:
        raise PermissionError("无法确认来源路径")
    fd = os.open(path, os.O_RDONLY | os.O_BINARY)
    try:
        final_path = ct.windll.kernel32.GetFinalPathNameByHandleW
        final_path.argtypes = (wt.HANDLE, wt.LPWSTR, wt.DWORD, wt.DWORD)
        final_path.restype = wt.DWORD
        buf = ct.create_unicode_buffer(32768)
        count = final_path(msvcrt.get_osfhandle(fd), buf, len(buf), 0)
        if not 0 < count < len(buf) or Path(buf.value.removeprefix("\\\\?\\")) != path:
            raise PermissionError("来源句柄路径不匹配")
        return fd
    except BaseException:
        os.close(fd)
        raise


def expand_windows_alias(path):
    """Expand 8.3 spellings without resolving symlinks or junctions."""
    if "~" not in str(path):
        return path
    import ctypes as ct
    from ctypes import wintypes as wt

    get_long = ct.windll.kernel32.GetLongPathNameW
    get_long.argtypes = (wt.LPCWSTR, wt.LPWSTR, wt.DWORD)
    get_long.restype = wt.DWORD
    buf = ct.create_unicode_buffer(32768)
    length = get_long(str(path), buf, len(buf))
    if not 0 < length < len(buf):
        raise PermissionError("无法核对来源长路径")
    return Path(buf.value)
