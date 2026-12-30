"""M2 项目归属归一、时间戳标准化与时间线聚合模块（纯 Python 标准库）。

兼容 Python 3.9+（macOS 系统自带 /usr/bin/python3）及 Python 3.14+。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone, tzinfo
import re
from typing import Any, Iterable, Sequence

# 通用中英文项目/主题别名组（全部小写；首项作为优先展示/规范键基础）
DEFAULT_PROJECT_ALIAS_GROUPS: tuple[tuple[str, ...], ...] = (
    ("brotato", "土豆兄弟"),
    ("slay the spire", "杀戮尖塔"),
    ("personal digital memory", "个人数字记忆", "personaldigitalmemory", "pdm"),
    ("game ai iteration", "游戏ai迭代", "game-ai-iteration", "game_ai_iteration"),
)

# 路径中不代表项目名的通用父目录
_GENERIC_CONTAINER_DIRS: frozenset[str] = frozenset(
    {
        "users",
        "home",
        "volumes",
        "var",
        "tmp",
        "temp",
        "t",
        "folders",
        "private",
        "opt",
        "etc",
        "usr",
        "library",
        "application support",
        "desktop",
        "documents",
        "downloads",
        "workspace",
        "workspaces",
        "work",
        "projects",
        "project",
        "repos",
        "repo",
        "repositories",
        "code",
        "codes",
        "dev",
        "development",
        "github",
        "gitlab",
        "codex",
        "antigravity",
        "agy",
        "claude",
        "dsh",
        "multica",
        "sandbox",
        "demo",
        "mock",
        "fixture",
        "fixtures",
        "data",
        "storage",
        "mnt",
        "export",
        "exports",
        "sessions",
        "logs",
        "notes",
        "markdown",
        "jsonl",
    }
)

# 路径末尾常见的非项目子目录（需向上回溯到项目根目录）
_TRAILING_SUBDIRS: frozenset[str] = frozenset(
    {
        "src",
        "source",
        "sources",
        "app",
        "apps",
        "backend",
        "frontend",
        "client",
        "server",
        "web",
        "api",
        "core",
        "docs",
        "doc",
        "test",
        "tests",
        "spec",
        "specs",
        "scripts",
        "script",
        "build",
        "dist",
        "out",
        "output",
        "target",
        "workdir",
        "worktree",
        "resources",
        "assets",
        "pkg",
        "cmd",
        "internal",
        "lib",
        "libs",
        "packages",
        "modules",
        "config",
        "configs",
        "bin",
        ".git",
    }
)

# 常见文件扩展名（用于判断路径末段是文件而非目录）
_FILE_EXT_RE = re.compile(
    r"\.(?:py|js|ts|tsx|jsx|swift|go|rs|java|c|cpp|h|hpp|md|markdown|txt|json|jsonl|yaml|yml|toml|ini|db|sqlite|sqlite3|sql|sh|zsh|log|csv|html|css|pdf|docx?|pptx?|xlsx?)$",
    re.IGNORECASE,
)

# 临时随机目录段模式（仅匹配 tempfile 生成的 tmpXXXXXX 等随机临时目录，绝不误伤正常英文项目名）
_TEMP_DIR_SEG_RE = re.compile(r"^tmp[a-z0-9_]{5,}$", re.IGNORECASE)

# 目录名尾部常见环境/分支/版本修饰后缀（仅在生成规范键时尝试剥离）
_DIR_VARIANT_SUFFIX_RE = re.compile(
    r"(?:[-_\s]+(?:main|master|dev|prod|staging|local|repo|workspace|worktree|copy|backup|v\d+(?:\.\d+)*|m\d+))+$",
    re.IGNORECASE,
)

# 文本中显式项目标注模式
_EXPLICIT_PROJECT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(?:项目|工程|仓库|所属项目|project|repo)\s*(?:名称|名)?\s*[:：=]\s*([^\s,，。;；()（）\[\]【】]{1,60})",
        re.IGNORECASE,
    ),
    re.compile(r"^\s*[\[【《]\s*([^\]】》]{2,50})\s*[\]】》]"),
)

# ISO8601 / 常见时间字符串正则（兼容 Python 3.9 无 Z 支持与无冒号时区偏移）
_ISO_DATETIME_RE = re.compile(
    r"^\s*(\d{4})[-/](\d{1,2})[-/](\d{1,2})"
    r"(?:[T\s]+(\d{1,2}):(\d{1,2})(?::(\d{1,2})(?:\.(\d+))?)?)?"
    r"\s*(Z|z|[+-]\d{2}:?\d{2})?\s*$"
)

_CAMEL_BOUNDARY_RE_1 = re.compile(r"([a-z0-9])([A-Z])")
_CAMEL_BOUNDARY_RE_2 = re.compile(r"([A-Z]+)([A-Z][a-z])")
_NON_KEY_PUNCT_RE = re.compile(r"[^\w\u4e00-\u9fff]+")
_SEP_RE = re.compile(r"[-_\s]+")


@dataclass(frozen=True)
class NormalizedTimestamp:
    """标准化后的本地可排序时间戳。"""

    iso_local: str
    epoch_ms: int


@dataclass(frozen=True)
class ProjectInfo:
    """单条记录解析出的项目归属信息。"""

    project: str | None
    project_key: str | None
    origin: str  # "explicit" | "cwd" | "title" | "text" | "none"
    raw_label: str | None = None


def get_local_timezone() -> tzinfo:
    """获取当前系统本地时区。"""
    tz = datetime.now().astimezone().tzinfo
    return tz if tz is not None else timezone.utc


def normalize_timestamp(
    value: Any,
    target_tz: tzinfo | None = None,
) -> NormalizedTimestamp | None:
    """将 ISO8601 / UTC / 本地时间字符串或 Unix 时间戳统一转为本地可排序时间戳。"""
    if value is None or isinstance(value, bool):
        return None

    tz = target_tz if target_tz is not None else get_local_timezone()

    if isinstance(value, datetime):
        dt = value if value.tzinfo is not None else value.replace(tzinfo=tz)
        local_dt = dt.astimezone(tz)
        epoch_ms = int(round(local_dt.timestamp() * 1000))
        return NormalizedTimestamp(
            iso_local=local_dt.replace(microsecond=0).isoformat(),
            epoch_ms=epoch_ms,
        )

    if isinstance(value, (int, float)):
        num = float(value)
        if num <= 0:
            return None
        # 大于等于 1e11 视为毫秒级时间戳
        seconds = num / 1000.0 if abs(num) >= 1e11 else num
        try:
            dt_utc = datetime.fromtimestamp(seconds, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
        local_dt = dt_utc.astimezone(tz)
        epoch_ms = int(round(dt_utc.timestamp() * 1000))
        return NormalizedTimestamp(
            iso_local=local_dt.replace(microsecond=0).isoformat(),
            epoch_ms=epoch_ms,
        )

    if not isinstance(value, str):
        return None

    raw = value.strip()
    if not raw:
        return None

    # 纯数字字符串按 Unix 时间戳解析
    if re.fullmatch(r"\d+(?:\.\d+)?", raw):
        return normalize_timestamp(float(raw), target_tz=tz)

    match = _ISO_DATETIME_RE.match(raw)
    if not match:
        return None

    year = int(match.group(1))
    month = int(match.group(2))
    day = int(match.group(3))
    hour = int(match.group(4) or 0)
    minute = int(match.group(5) or 0)
    second = int(match.group(6) or 0)
    frac = match.group(7) or ""
    tz_token = match.group(8)

    microsecond = 0
    if frac:
        microsecond = int((frac + "000000")[:6])

    parsed_tz: tzinfo = tz
    if tz_token:
        if tz_token in ("Z", "z"):
            parsed_tz = timezone.utc
        else:
            clean_tz = tz_token.replace(":", "")
            sign = 1 if clean_tz[0] == "+" else -1
            tz_h = int(clean_tz[1:3])
            tz_m = int(clean_tz[3:5])
            if tz_h > 23 or tz_m > 59:
                return None
            parsed_tz = timezone(timedelta(minutes=sign * (tz_h * 60 + tz_m)))

    try:
        dt = datetime(year, month, day, hour, minute, second, microsecond, tzinfo=parsed_tz)
    except ValueError:
        return None

    local_dt = dt.astimezone(tz)
    epoch_ms = int(round(dt.timestamp() * 1000))
    return NormalizedTimestamp(
        iso_local=local_dt.replace(microsecond=0).isoformat(),
        epoch_ms=epoch_ms,
    )


def extract_row_timestamp(
    row: dict[str, Any],
    target_tz: tzinfo | None = None,
) -> NormalizedTimestamp | None:
    """从记录字典的常见时间字段中提取并标准化时间戳。"""
    for key in ("timestamp", "created_at", "updated_at", "ts", "time", "datetime", "date"):
        if key in row and row[key] is not None:
            parsed = normalize_timestamp(row[key], target_tz=target_tz)
            if parsed is not None:
                return parsed
    return None


def _split_camel_and_normalize(raw: str) -> str:
    """拆解驼峰并统一分隔符与大小写，返回空格分隔的小写串。"""
    s = raw.strip()
    if not s:
        return ""
    s = _CAMEL_BOUNDARY_RE_2.sub(r"\1 \2", s)
    s = _CAMEL_BOUNDARY_RE_1.sub(r"\1 \2", s)
    s = _NON_KEY_PUNCT_RE.sub(" ", s)
    s = _SEP_RE.sub(" ", s).strip().lower()
    return s


def _compact_token(norm: str) -> str:
    """去除所有空白用于无分隔符紧凑比对（如 PersonalDigitalMemory vs personal digital memory）。"""
    return re.sub(r"\s+", "", norm)


def _merge_alias_groups(
    extra_groups: Sequence[tuple[str, ...]] | None = None,
) -> list[tuple[str, ...]]:
    groups: list[tuple[str, ...]] = list(DEFAULT_PROJECT_ALIAS_GROUPS)
    if extra_groups:
        for grp in extra_groups:
            cleaned = tuple(item.strip().lower() for item in grp if isinstance(item, str) and item.strip())
            if cleaned:
                groups.append(cleaned)
    return groups


def canonical_project_key(
    label: str | None,
    alias_groups: Sequence[tuple[str, ...]] | None = None,
) -> str | None:
    """将项目名/路径段/中英文别名归一为稳定的逻辑项目键。"""
    if not isinstance(label, str) or not label.strip():
        return None

    stripped = label.strip()
    # 先尝试剥离常见目录变体后缀（如 -main / -v2 / -workspace）
    base_candidate = _DIR_VARIANT_SUFFIX_RE.sub("", stripped).strip() or stripped

    norm = _split_camel_and_normalize(base_candidate)
    if not norm:
        return None
    compact = _compact_token(norm)

    for grp in _merge_alias_groups(alias_groups):
        grp_norms = [_split_camel_and_normalize(a) for a in grp]
        grp_compacts = [_compact_token(a) for a in grp_norms]
        if norm in grp_norms or compact in grp_compacts:
            # 使用别名组首项作为统一规范键
            return grp_norms[0].replace(" ", "_")

    return norm.replace(" ", "_")


def compact_project_key(key: str | None) -> str | None:
    """生成去除分隔符的紧凑项目键，用于兼容全小写/驼峰/连字符/下划线变体比对。"""
    if not isinstance(key, str):
        return None
    compact = key.replace("_", "").replace("-", "").replace(" ", "").strip().lower()
    return compact or None


def project_keys_match(key_a: str | None, key_b: str | None) -> bool:
    """判断两个项目规范键是否指向同一逻辑项目（兼容驼峰拆词与紧凑全小写写法）。"""
    if not key_a or not key_b:
        return False
    if key_a == key_b:
        return True
    ca = compact_project_key(key_a)
    cb = compact_project_key(key_b)
    return bool(ca and cb and ca == cb)


def _pretty_project_display(
    raw_label: str,
    project_key: str,
    alias_groups: Sequence[tuple[str, ...]] | None = None,
) -> str:
    """生成可读的逻辑项目展示名（同组别名统一展示）。"""
    for grp in _merge_alias_groups(alias_groups):
        first_norm = _split_camel_and_normalize(grp[0]).replace(" ", "_")
        if first_norm == project_key:
            # 优先使用中文别名（若存在），否则使用首项标题化形式
            for alias in grp:
                if any("\u4e00" <= ch <= "\u9fff" for ch in alias):
                    return alias
            return grp[0].title()
    return raw_label.strip()


def _extract_project_from_path(path_value: Any) -> str | None:
    """从 cwd/路径中提取最可能代表逻辑项目的目录段。"""
    if not isinstance(path_value, str) or not path_value.strip():
        return None

    normalized = path_value.strip().replace("\\", "/")
    raw_segments = [seg.strip() for seg in normalized.split("/") if seg.strip()]
    if not raw_segments:
        return None

    # 去掉 Windows 盘符段（如 "C:"）
    if re.fullmatch(r"[A-Za-z]:", raw_segments[0]):
        raw_segments = raw_segments[1:]
    if not raw_segments:
        return None

    # 如果末段像文件名，去掉文件名
    if _FILE_EXT_RE.search(raw_segments[-1]):
        raw_segments = raw_segments[:-1]
    if not raw_segments:
        return None

    # 若路径形如 /Users/<username>/... 或 /home/<username>/...，记录用户目录索引避免误认用户名
    skip_indices: set[int] = set()
    if len(raw_segments) >= 2 and raw_segments[0].lower() in ("users", "home"):
        skip_indices.add(0)
        skip_indices.add(1)
    # 若路径形如 /private/var/folders/<xx>/<hash>/T/... 或 /var/folders/<xx>/<hash>/T/...，跳过系统临时目录前缀
    lower_segs = [s.lower() for s in raw_segments]
    for start_i in (0, 1):
        if (
            len(lower_segs) >= start_i + 4
            and lower_segs[start_i] == "var"
            and lower_segs[start_i + 1] == "folders"
        ):
            for k in range(0, min(len(lower_segs), start_i + 5)):
                skip_indices.add(k)
            break

    # 从右向左跳过常见子目录与通用容器目录
    for idx in range(len(raw_segments) - 1, -1, -1):
        if idx in skip_indices:
            continue
        seg = raw_segments[idx]
        seg_norm = _split_camel_and_normalize(seg)
        if not seg_norm:
            continue
        if seg_norm in _TRAILING_SUBDIRS or seg_norm in _GENERIC_CONTAINER_DIRS:
            continue
        # 跳过纯随机/哈希工作区段（如 tita-25-0e63cab7c82a 或长十六进制串或 tempfile 随机目录）
        if re.fullmatch(r"[0-9a-f]{12,}", seg_norm.replace(" ", "")):
            continue
        if _TEMP_DIR_SEG_RE.fullmatch(seg.strip()):
            continue
        return seg

    return None


def extract_path_components(row: dict[str, Any]) -> dict[str, str | None]:
    """从记录的路径字段中提取文件名、无扩展名文件名与父目录名，用于混合检索加权。"""
    filename: str | None = None
    file_stem: str | None = None
    parent_dir: str | None = None

    for path_key in ("source_file", "path", "cwd", "workspace", "repo_path", "project_path"):
        raw = row.get(path_key)
        if not isinstance(raw, str) or not raw.strip():
            continue
        normalized = raw.strip().replace("\\", "/")
        segments = [seg.strip() for seg in normalized.split("/") if seg.strip()]
        if segments and re.fullmatch(r"[A-Za-z]:", segments[0]):
            segments = segments[1:]
        if not segments:
            continue

        if _FILE_EXT_RE.search(segments[-1]):
            if filename is None:
                filename = segments[-1]
                dot_idx = filename.rfind(".")
                file_stem = filename[:dot_idx] if dot_idx > 0 else filename
            if parent_dir is None:
                parent_dir = _extract_project_from_path(raw)
                if parent_dir is None and len(segments) >= 2:
                    cand = segments[-2]
                    cand_norm = _split_camel_and_normalize(cand)
                    if (
                        cand_norm
                        and cand_norm not in _GENERIC_CONTAINER_DIRS
                        and not _TEMP_DIR_SEG_RE.fullmatch(cand.strip())
                    ):
                        parent_dir = cand
        else:
            if parent_dir is None:
                parent_dir = _extract_project_from_path(raw)

        if filename is not None and parent_dir is not None:
            break

    return {
        "filename": filename,
        "file_stem": file_stem,
        "parent_dir": parent_dir,
    }


def _match_alias_in_text(
    text: str,
    alias_groups: Sequence[tuple[str, ...]] | None = None,
) -> tuple[str, str] | None:
    """在标题或正文中匹配已知项目别名组，返回 (matched_alias, project_key)。"""
    norm = _split_camel_and_normalize(text)
    if not norm:
        return None
    compact = _compact_token(norm)

    candidates: list[tuple[int, str, str]] = []
    for grp in _merge_alias_groups(alias_groups):
        key = _split_camel_and_normalize(grp[0]).replace(" ", "_")
        for alias in grp:
            alias_norm = _split_camel_and_normalize(alias)
            if not alias_norm:
                continue
            alias_compact = _compact_token(alias_norm)
            if re.fullmatch(r"[a-z0-9 ]+", alias_norm):
                pat = rf"(?<![a-z0-9]){re.escape(alias_norm)}(?![a-z0-9])"
                if re.search(pat, norm):
                    candidates.append((len(alias_norm), alias, key))
                elif len(alias_compact) >= 5 and alias_compact in compact:
                    candidates.append((len(alias_compact), alias, key))
            else:
                if alias_norm in norm:
                    candidates.append((len(alias_norm), alias, key))

    if not candidates:
        return None
    candidates.sort(key=lambda item: -item[0])
    _, matched_alias, key = candidates[0]
    return matched_alias, key


def _extract_project_from_text(
    text: Any,
    alias_groups: Sequence[tuple[str, ...]] | None = None,
) -> tuple[str | None, str | None]:
    """从标题或正文中提取项目名（显式标注优先，其次别名组匹配）。"""
    if not isinstance(text, str) or not text.strip():
        return None, None

    for pat in _EXPLICIT_PROJECT_PATTERNS:
        m = pat.search(text)
        if m:
            raw_label = m.group(1).strip().strip("\"'“”‘’")
            key = canonical_project_key(raw_label, alias_groups=alias_groups)
            if key:
                return raw_label, key

    alias_hit = _match_alias_in_text(text, alias_groups=alias_groups)
    if alias_hit is not None:
        return alias_hit

    return None, None


def extract_project_info(
    row: dict[str, Any],
    alias_groups: Sequence[tuple[str, ...]] | None = None,
) -> ProjectInfo:
    """按优先级从记录的 project / cwd(路径) / source_file(父目录) / title / text 中提取并归一逻辑项目。"""
    # 1. 显式 project 字段
    explicit = row.get("project")
    if isinstance(explicit, str) and explicit.strip():
        key = canonical_project_key(explicit, alias_groups=alias_groups)
        if key:
            display = _pretty_project_display(explicit, key, alias_groups=alias_groups)
            return ProjectInfo(project=display, project_key=key, origin="explicit", raw_label=explicit.strip())

    # 2. cwd / 路径字段
    for path_key in ("cwd", "workspace", "repo_path", "project_path", "path"):
        seg = _extract_project_from_path(row.get(path_key))
        if seg:
            key = canonical_project_key(seg, alias_groups=alias_groups)
            if key:
                display = _pretty_project_display(seg, key, alias_groups=alias_groups)
                return ProjectInfo(project=display, project_key=key, origin="cwd", raw_label=seg)

    # 2.5 若 source_file 为独立文档（非 jsonl 聚合文件），优先从父文件夹提取项目名（如 .../计算机写作/README.md -> 计算机写作）
    source_file = row.get("source_file")
    sf_is_doc = (
        isinstance(source_file, str)
        and source_file.strip()
        and not source_file.strip().lower().endswith(".jsonl")
    )
    if sf_is_doc:
        seg = _extract_project_from_path(source_file)
        if seg:
            key = canonical_project_key(seg, alias_groups=alias_groups)
            if key:
                display = _pretty_project_display(seg, key, alias_groups=alias_groups)
                return ProjectInfo(project=display, project_key=key, origin="source_file", raw_label=seg)

    # 3. title 字段
    title = row.get("title")
    if isinstance(title, str) and title.strip():
        raw_label, key = _extract_project_from_text(title, alias_groups=alias_groups)
        if key and raw_label:
            display = _pretty_project_display(raw_label, key, alias_groups=alias_groups)
            return ProjectInfo(project=display, project_key=key, origin="title", raw_label=raw_label)

    # 4. 正文（name / text / content / description）
    for text_key in ("name", "text", "content", "description"):
        val = row.get(text_key)
        if isinstance(val, str) and val.strip():
            raw_label, key = _extract_project_from_text(val, alias_groups=alias_groups)
            if key and raw_label:
                display = _pretty_project_display(raw_label, key, alias_groups=alias_groups)
                return ProjectInfo(project=display, project_key=key, origin="text", raw_label=raw_label)

    # 5. jsonl 等文件的 source_file 父文件夹兜底提取
    if isinstance(source_file, str) and source_file.strip() and not sf_is_doc:
        seg = _extract_project_from_path(source_file)
        if seg:
            key = canonical_project_key(seg, alias_groups=alias_groups)
            if key:
                display = _pretty_project_display(seg, key, alias_groups=alias_groups)
                return ProjectInfo(project=display, project_key=key, origin="source_file", raw_label=seg)

    return ProjectInfo(project=None, project_key=None, origin="none", raw_label=None)


def display_source(row: dict[str, Any]) -> str:
    raw = row.get("source")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    return "未知来源"


def build_timeline_entry(
    row: dict[str, Any],
    *,
    alias_groups: Sequence[tuple[str, ...]] | None = None,
    target_tz: tzinfo | None = None,
) -> dict[str, Any]:
    """构造单条安全时间线元数据（绝不包含正文/quote）。"""
    proj = extract_project_info(row, alias_groups=alias_groups)
    ts = extract_row_timestamp(row, target_tz=target_tz)
    return {
        "id": str(row.get("id", "")),
        "source": display_source(row),
        "project": proj.project,
        "project_key": proj.project_key,
        "timestamp": ts.iso_local if ts is not None else None,
        "epoch_ms": ts.epoch_ms if ts is not None else None,
    }


def sort_timeline_entries(
    entries: Sequence[dict[str, Any]],
    order: str = "desc",
) -> list[dict[str, Any]]:
    """按时间倒序（desc）或正序（asc）稳定排序；无时间戳条目始终排在末尾。"""
    normalized_order = "asc" if str(order).strip().lower() == "asc" else "desc"
    indexed = list(enumerate(entries))

    if normalized_order == "asc":
        indexed.sort(
            key=lambda pair: (
                0 if pair[1].get("epoch_ms") is not None else 1,
                pair[1].get("epoch_ms") if pair[1].get("epoch_ms") is not None else 0,
                pair[0],
            )
        )
    else:
        indexed.sort(
            key=lambda pair: (
                0 if pair[1].get("epoch_ms") is not None else 1,
                -(pair[1].get("epoch_ms") if pair[1].get("epoch_ms") is not None else 0),
                pair[0],
            )
        )

    return [item for _, item in indexed]


def build_timeline(
    rows: Iterable[dict[str, Any]],
    *,
    project: str | None = None,
    source: str | None = None,
    order: str = "desc",
    alias_groups: Sequence[tuple[str, ...]] | None = None,
    target_tz: tzinfo | None = None,
) -> list[dict[str, Any]]:
    """构建按时间倒序或正序排列的安全时间线视图（不含正文）。"""
    target_proj_key = (
        canonical_project_key(project, alias_groups=alias_groups)
        if isinstance(project, str) and project.strip()
        else None
    )
    target_src_norm = (
        _split_camel_and_normalize(source)
        if isinstance(source, str) and source.strip()
        else None
    )

    entries: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict) or "id" not in row:
            continue
        entry = build_timeline_entry(row, alias_groups=alias_groups, target_tz=target_tz)
        if target_proj_key is not None and not project_keys_match(entry["project_key"], target_proj_key):
            continue
        if target_src_norm is not None:
            row_src_norm = _split_camel_and_normalize(entry["source"])
            if target_src_norm not in row_src_norm and row_src_norm not in target_src_norm:
                continue
        entries.append(entry)

    return sort_timeline_entries(entries, order=order)


def aggregate_projects(
    rows: Iterable[dict[str, Any]],
    *,
    order: str = "desc",
    include_unassigned: bool = False,
    alias_groups: Sequence[tuple[str, ...]] | None = None,
    target_tz: tzinfo | None = None,
) -> list[dict[str, Any]]:
    """按逻辑项目跨来源聚合记录，返回每个项目的来源、路径、别名及时间线。"""
    grouped: dict[str, dict[str, Any]] = {}

    for row in rows:
        if not isinstance(row, dict) or "id" not in row:
            continue
        proj = extract_project_info(row, alias_groups=alias_groups)
        if proj.project_key is None:
            if not include_unassigned:
                continue
            cluster_key = "__unassigned__"
            canonical_key = None
            display = "未归属项目"
        else:
            cluster_key = compact_project_key(proj.project_key) or proj.project_key
            canonical_key = proj.project_key
            display = proj.project or proj.project_key

        entry = build_timeline_entry(row, alias_groups=alias_groups, target_tz=target_tz)
        bucket = grouped.get(cluster_key)
        if bucket is None:
            bucket = {
                "project": display,
                "project_key": canonical_key,
                "aliases": [],
                "sources": [],
                "cwds": [],
                "entries": [],
            }
            grouped[cluster_key] = bucket
        else:
            # 同簇中若新键带分词下划线（如 lunar_ledger）而旧键为紧凑串（lunarledger），优先升级为分词规范键
            if (
                canonical_key is not None
                and bucket["project_key"] is not None
                and "_" in canonical_key
                and "_" not in bucket["project_key"]
            ):
                bucket["project_key"] = canonical_key
            if any("\u4e00" <= ch <= "\u9fff" for ch in display) and not any(
                "\u4e00" <= ch <= "\u9fff" for ch in bucket["project"]
            ):
                # 同一簇中若出现更可读的中文展示名，统一采用中文展示名
                bucket["project"] = display

        if proj.raw_label and proj.raw_label not in bucket["aliases"]:
            bucket["aliases"].append(proj.raw_label)

        src = entry["source"]
        if src not in bucket["sources"]:
            bucket["sources"].append(src)

        cwd = row.get("cwd")
        if isinstance(cwd, str) and cwd.strip() and cwd.strip() not in bucket["cwds"]:
            bucket["cwds"].append(cwd.strip())

        bucket["entries"].append(entry)

    results: list[dict[str, Any]] = []
    for bucket in grouped.values():
        sorted_entries = sort_timeline_entries(bucket["entries"], order=order)
        # 用统一的展示名与规范键回填时间线条目
        for item in sorted_entries:
            if bucket["project_key"] is not None:
                item["project"] = bucket["project"]
                item["project_key"] = bucket["project_key"]

        timed = [e for e in sorted_entries if e["epoch_ms"] is not None]
        if timed:
            latest_entry = max(timed, key=lambda e: e["epoch_ms"])
            earliest_entry = min(timed, key=lambda e: e["epoch_ms"])
            latest_ts = latest_entry["timestamp"]
            earliest_ts = earliest_entry["timestamp"]
            latest_epoch = latest_entry["epoch_ms"]
        else:
            latest_ts = None
            earliest_ts = None
            latest_epoch = None

        results.append(
            {
                "project": bucket["project"],
                "project_key": bucket["project_key"],
                "aliases": bucket["aliases"],
                "sources": bucket["sources"],
                "cwds": bucket["cwds"],
                "record_count": len(sorted_entries),
                "ids": [e["id"] for e in sorted_entries],
                "earliest_timestamp": earliest_ts,
                "latest_timestamp": latest_ts,
                "timeline": sorted_entries,
                "_sort_epoch": latest_epoch,
            }
        )

    # 项目列表按最新活动时间倒序排列（无时间戳的按项目名稳定排后）
    results.sort(
        key=lambda item: (
            0 if item["_sort_epoch"] is not None else 1,
            -(item["_sort_epoch"] if item["_sort_epoch"] is not None else 0),
            str(item["project"]),
        )
    )
    for item in results:
        item.pop("_sort_epoch", None)
    return results
