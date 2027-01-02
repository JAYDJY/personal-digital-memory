"""M3 模型与预算管理、超预算强制拦截降级及 MCP 只读共享配置模块（纯 Python 标准库）。

设计原则：
1. 默认无感自动兜底（auto）：平时纯本地秒搜（零延迟、零内存、零费用），仅本地未命中时自动尝试本机 Ollama（默认用完即卸 keep_alive="0"）；云端默认关闭（enabled=False），绝不擅自联网。切换为仅纯离线模式（offline）时，任何入口（含强制深搜）均硬性禁止调用本地或云端模型。
2. 本地模型（Ollama）默认地址 http://127.0.0.1:11434，支持 qwen3:8b / qwen3:4b 等模型、
   思考模式开关（think: true/false）、空闲卸载策略（keep_alive）与本地连接测试。
3. 云端模型默认关闭（enabled=False），默认使用 DeepSeek 真实模型标识 deepseek-chat，并预留
   OpenAI / Claude / Gemini / 自定义兼容 API 入口；API Key 按供应商严格隔离且仅存钥匙串，绝不写入源码、数据库或日志。
4. 真实预算管理：调用前按完整提示词与输出上限预检，发包后无条件据实入账；
   超出单次/每日/每月任一预算上限时强制拦截云端调用并自动降级回本地离线检索。
5. MCP 共享配置：总开关默认关闭，按项目白名单控制只读共享，生成标准启动命令与 JSON 配置片段。
"""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
from bundled_tools import sqlite_connect as _sqlite_connect
import time
from typing import Any
from urllib import error as urllib_error
from urllib import parse as urllib_parse
from urllib import request as urllib_request

CONFIG_KEY_MODEL_BUDGET = "model_budget_config"
CONFIG_KEY_MODEL_USAGE = "model_usage_stats"
CONFIG_KEY_MCP = "mcp_config"

VALID_MODES: tuple[str, ...] = ("auto", "offline", "ollama", "cloud")
VALID_KEEP_ALIVES: tuple[str, ...] = ("0", "5m", "15m", "30m")

CLOUD_PROVIDER_ORDER: tuple[str, ...] = (
    "deepseek",
    "openai",
    "gemini",
    "claude",
    "qwen",
    "openrouter",
    "siliconflow",
    "zhipu",
    "moonshot",
    "custom",
)

CLOUD_PROVIDER_PRESETS: dict[str, dict[str, Any]] = {
    "deepseek": {
        "label": "DeepSeek（V4.1-Flash / V4-Pro）",
        "default_model": "deepseek-flash@low",
        "default_base_url": "https://api.deepseek.com/v1",
        "allowed_hosts": ("api.deepseek.com",),
        "price_per_1k_tokens_cny": 0.002,
        "api_style": "openai",
        "preset_models": [
            {
                "id": "deepseek-flash",
                "label": "DeepSeek-V4.1-Flash（1214 · 高速多模态）",
                "tag": "主力",
                "efforts": ["none", "low", "high", "max"],
                "default_effort": "low",
            },
            {
                "id": "deepseek-v4-pro",
                "label": "DeepSeek-V4-Pro（旗舰深度推理）",
                "tag": "旗舰",
                "efforts": ["none", "low", "high", "max"],
                "default_effort": "low",
            },
        ],
    },
    "openai": {
        "label": "OpenAI（GPT-6 系列）",
        "default_model": "gpt-6.2-sol@medium",
        "default_base_url": "https://api.openai.com/v1",
        "allowed_hosts": ("api.openai.com",),
        "price_per_1k_tokens_cny": 0.005,
        "api_style": "openai",
        "preset_models": [
            {
                "id": "gpt-6.3-astra",
                "label": "GPT-6.3 Astra（旗舰综合与复杂推理）",
                "tag": "旗舰",
                "efforts": ["low", "medium", "high", "xhigh", "max"],
                "default_effort": "medium",
            },
            {
                "id": "gpt-6.2-astra",
                "label": "GPT-6.2 Astra（高阶工程推理）",
                "tag": "旗舰",
                "efforts": ["low", "medium", "high", "xhigh", "max"],
                "default_effort": "medium",
            },
            {
                "id": "gpt-6.2-sol",
                "label": "GPT-6.2 Sol（主力日常均衡）",
                "tag": "主力",
                "efforts": ["low", "medium", "high", "xhigh", "max"],
                "default_effort": "medium",
            },
            {
                "id": "gpt-6.1-terra",
                "label": "GPT-6.1 Terra（长文写作与视觉理解）",
                "tag": "主力",
                "efforts": ["low", "medium", "high", "xhigh"],
                "default_effort": "medium",
            },
            {
                "id": "gpt-6.1-sol",
                "label": "GPT-6.1 Sol（稳定兼容）",
                "tag": "主力",
                "efforts": ["low", "medium", "high", "xhigh"],
                "default_effort": "medium",
            },
            {
                "id": "gpt-6-luna",
                "label": "GPT-6 Luna（高速极省）",
                "tag": "轻量",
                "efforts": ["none", "low", "medium", "high"],
                "default_effort": "medium",
            },
        ],
    },
    "gemini": {
        "label": "Google Gemini（Gemini 4 系列）",
        "default_model": "gemini-4-neon@high",
        "default_base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "allowed_hosts": ("generativelanguage.googleapis.com",),
        "price_per_1k_tokens_cny": 0.003,
        "api_style": "openai",
        "preset_models": [
            {
                "id": "gemini-4-carbon",
                "label": "Gemini 4 Carbon（旗舰最强推理）",
                "tag": "旗舰",
                "efforts": ["low", "medium", "high", "xhigh"],
                "default_effort": "high",
            },
            {
                "id": "gemini-4-neon",
                "label": "Gemini 4 Neon（主力均衡强模型）",
                "tag": "主力",
                "efforts": ["low", "medium", "high", "xhigh"],
                "default_effort": "high",
            },
            {
                "id": "gemini-4-hydrogen",
                "label": "Gemini 4 Hydrogen（高速主力）",
                "tag": "主力",
                "efforts": ["low", "medium", "high", "xhigh"],
                "default_effort": "high",
            },
            {
                "id": "gemini-4-argon",
                "label": "Gemini 4 Argon（极速轻量）",
                "tag": "轻量",
                "efforts": ["minimal", "low", "medium", "high"],
                "default_effort": "medium",
            },
            {
                "id": "gemini-3.8-flash",
                "label": "Gemini 3.8 Flash（高性价比稳定）",
                "tag": "轻量",
                "efforts": ["minimal", "low", "medium", "high"],
                "default_effort": "medium",
            },
        ],
    },
    "claude": {
        "label": "Anthropic Claude（Claude 5 系列）",
        "default_model": "claude-sonnet-5-6@medium",
        "default_base_url": "https://api.anthropic.com/v1",
        "allowed_hosts": ("api.anthropic.com",),
        "price_per_1k_tokens_cny": 0.008,
        "api_style": "anthropic",
        "preset_models": [
            {
                "id": "claude-fable-5-2",
                "label": "Claude Fable 5.2（顶级长程推理）",
                "tag": "旗舰",
                "efforts": ["low", "medium", "high", "xhigh", "max"],
                "default_effort": "high",
            },
            {
                "id": "claude-opus-5-6",
                "label": "Claude Opus 5.6（旗舰复盘与知识工程）",
                "tag": "旗舰",
                "efforts": ["low", "medium", "high", "xhigh", "max"],
                "default_effort": "medium",
            },
            {
                "id": "claude-sonnet-5-6",
                "label": "Claude Sonnet 5.6（主力速度与智能均衡）",
                "tag": "主力",
                "efforts": ["low", "medium", "high", "xhigh", "max"],
                "default_effort": "medium",
            },
            {
                "id": "claude-haiku-5-5",
                "label": "Claude Haiku 5.5（极速轻量）",
                "tag": "轻量",
                "efforts": ["low", "medium", "high", "xhigh", "max"],
                "default_effort": "medium",
            },
        ],
    },
    "qwen": {
        "label": "通义千问（Qwen 4 / 3.8 · DashScope）",
        "default_model": "qwen3.7-plus@medium",
        "default_base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "allowed_hosts": ("dashscope.aliyuncs.com",),
        "price_per_1k_tokens_cny": 0.003,
        "api_style": "openai",
        "preset_models": [
            {"id": "qwen4-max", "label": "Qwen4 Max（旗舰多模态中文复盘）", "tag": "旗舰", "efforts": ["none", "low", "medium", "high"], "default_effort": "medium"},
            {"id": "qwen3.8-max", "label": "Qwen3.8 Max（1M 上下文强推理）", "tag": "旗舰", "efforts": ["none", "low", "medium", "high"], "default_effort": "medium"},
            {"id": "qwen3.7-plus", "label": "Qwen3.7 Plus（主力高性价比）", "tag": "主力", "efforts": ["none", "low", "medium", "high"], "default_effort": "medium"},
            {"id": "qwen3.8-flash", "label": "Qwen3.8 Flash（极速低价）", "tag": "轻量", "efforts": ["none", "low", "medium", "high"], "default_effort": "low"},
        ],
    },
    "openrouter": {
        "label": "OpenRouter（多模型聚合）",
        "default_model": "deepseek/deepseek-v4.1-flash@low",
        "default_base_url": "https://openrouter.ai/api/v1",
        "allowed_hosts": ("openrouter.ai",),
        "price_per_1k_tokens_cny": 0.005,
        "api_style": "openai",
        "preset_models": [
            {"id": "deepseek/deepseek-v4.1-flash", "label": "DeepSeek V4.1 Flash via OpenRouter", "tag": "主力", "efforts": ["none", "low", "high", "max"], "default_effort": "low"},
            {"id": "deepseek/deepseek-v4-pro", "label": "DeepSeek V4 Pro via OpenRouter", "tag": "旗舰", "efforts": ["none", "low", "high", "max"], "default_effort": "low"},
            {"id": "openai/gpt-6.3-astra", "label": "GPT-6.3 Astra via OpenRouter", "tag": "旗舰", "efforts": ["low", "medium", "high", "xhigh", "max"], "default_effort": "medium"},
            {"id": "anthropic/claude-opus-5-6", "label": "Claude Opus 5.6 via OpenRouter", "tag": "旗舰", "efforts": ["low", "medium", "high", "xhigh", "max"], "default_effort": "medium"},
            {"id": "google/gemini-4-neon", "label": "Gemini 4 Neon via OpenRouter", "tag": "主力", "efforts": ["low", "medium", "high", "xhigh"], "default_effort": "high"},
        ],
    },
    "siliconflow": {
        "label": "SiliconFlow（硅基流动）",
        "default_model": "deepseek-ai/DeepSeek-V4.1-Flash@low",
        "default_base_url": "https://api.siliconflow.cn/v1",
        "allowed_hosts": ("api.siliconflow.cn",),
        "price_per_1k_tokens_cny": 0.002,
        "api_style": "openai",
        "preset_models": [
            {"id": "deepseek-ai/DeepSeek-V4.1-Flash", "label": "DeepSeek-V4.1-Flash（主力低价）", "tag": "主力", "efforts": ["none", "low", "high", "max"], "default_effort": "low"},
            {"id": "deepseek-ai/DeepSeek-V4-Pro", "label": "DeepSeek-V4-Pro（旗舰推理）", "tag": "旗舰", "efforts": ["none", "low", "high", "max"], "default_effort": "low"},
            {"id": "Qwen/Qwen4-Max", "label": "Qwen4-Max（中文旗舰）", "tag": "旗舰", "efforts": ["none", "low", "medium", "high"], "default_effort": "medium"},
            {"id": "zai-org/GLM-5.3-Flash", "label": "GLM-5.3-Flash（极速低价）", "tag": "轻量", "efforts": ["none", "low", "medium", "high"], "default_effort": "low"},
        ],
    },
    "zhipu": {
        "label": "智谱 GLM（GLM-5 系列 · BigModel）",
        "default_model": "glm-5.3-flash@low",
        "default_base_url": "https://open.bigmodel.cn/api/paas/v4",
        "allowed_hosts": ("open.bigmodel.cn",),
        "price_per_1k_tokens_cny": 0.002,
        "api_style": "openai",
        "preset_models": [
            {"id": "glm-5.4", "label": "GLM-5.4（旗舰工程与深度推理）", "tag": "旗舰", "efforts": ["none", "low", "medium", "high"], "default_effort": "medium"},
            {"id": "glm-5.3", "label": "GLM-5.3（主力长程工作流）", "tag": "主力", "efforts": ["none", "low", "medium", "high"], "default_effort": "medium"},
            {"id": "glm-5.3-flash", "label": "GLM-5.3 Flash（1M 上下文极速低价）", "tag": "轻量", "efforts": ["none", "low", "medium", "high"], "default_effort": "low"},
            {"id": "glm-4.7-flash", "label": "GLM-4.7 Flash（免费轻量档）", "tag": "轻量", "efforts": ["none", "low", "medium"], "default_effort": "low"},
        ],
    },
    "moonshot": {
        "label": "Kimi（K3 系列 · Moonshot）",
        "default_model": "kimi-k3.1-pro@medium",
        "default_base_url": "https://api.moonshot.cn/v1",
        "allowed_hosts": ("api.moonshot.cn",),
        "price_per_1k_tokens_cny": 0.004,
        "api_style": "openai",
        "preset_models": [
            {"id": "kimi-k3.1-pro", "label": "Kimi K3.1 Pro（1M 旗舰深度复盘）", "tag": "旗舰", "efforts": ["low", "medium", "high"], "default_effort": "medium"},
            {"id": "kimi-k3.1-pro-highspeed", "label": "Kimi K3.1 Pro Highspeed（高速旗舰）", "tag": "主力", "efforts": ["low", "medium", "high"], "default_effort": "medium"},
            {"id": "kimi-k3.2-flash", "label": "Kimi K3.2 Flash（高吞吐轻量）", "tag": "轻量", "efforts": ["none", "low", "medium"], "default_effort": "low"},
            {"id": "kimi-k3", "label": "Kimi K3（通用多模态）", "tag": "主力", "efforts": ["low", "medium", "high"], "default_effort": "medium"},
        ],
    },
    "custom": {
        "label": "自定义 OpenAI 兼容 API",
        "default_model": "custom-model",
        "default_base_url": "http://127.0.0.1:8000/v1",
        "allowed_hosts": (),
        "price_per_1k_tokens_cny": 0.004,
        "api_style": "openai",
        "preset_models": [
            {"id": "custom-model", "label": "自定义模型（可手动输入任意 Model ID）", "tag": "自定义", "efforts": [], "default_effort": ""},
        ],
    },
}

OLLAMA_PRESET_MODELS: list[dict[str, str]] = [
    {"id": "qwen3:8b", "label": "Qwen3 8B（推荐本机中文主力）", "tag": "本地"},
    {"id": "qwen3:4b", "label": "Qwen3 4B（轻快低内存）", "tag": "本地"},
    {"id": "qwen3:14b", "label": "Qwen3 14B（强理解 · 16GB 可跑）", "tag": "本地"},
    {"id": "qwen2.5:7b", "label": "Qwen2.5 7B（稳定轻量）", "tag": "本地"},
    {"id": "deepseek-r1:8b", "label": "DeepSeek-R1 8B（本地推理）", "tag": "推理"},
]


class _NoRedirectHandler(urllib_request.HTTPRedirectHandler):
    """禁止 HTTP 3xx 自动重定向，防止本机/云端请求被跳转至第三方外网或泄露 Bearer 密钥。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        raise urllib_error.HTTPError(req.full_url, code, "redirect_blocked", headers, fp)


def _safe_opener(*, disable_proxy: bool) -> urllib_request.OpenerDirector:
    if disable_proxy:
        return urllib_request.build_opener(urllib_request.ProxyHandler({}), _NoRedirectHandler())
    return urllib_request.build_opener(_NoRedirectHandler())


def is_loopback_ollama_url(url: str) -> bool:
    """严格校验本地 Ollama 地址仅允许本机回环（127.0.0.1 / localhost / ::1），杜绝外联。"""
    parsed = urllib_parse.urlparse((url or "").strip())
    if parsed.scheme not in ("http", "https"):
        return False
    host = (parsed.hostname or "").strip().lower()
    return host in ("127.0.0.1", "localhost", "::1")


def is_trusted_cloud_url(provider: str, url: str) -> bool:
    """校验云端接口地址是否属于当前供应商的可信域名，防止同供应商改 URL 偷发密钥。"""
    parsed = urllib_parse.urlparse((url or "").strip())
    if parsed.scheme not in ("http", "https"):
        return False
    host = (parsed.hostname or "").strip().lower()
    if not host:
        return False
    prov = (provider or "deepseek").strip().lower()
    if prov == "custom":
        return True
    # 测试环境显式允许回环假服务（PDM_ALLOW_LOOPBACK_CLOUD_TEST=1），绝不放行任何公网陌生域名
    if os.environ.get("PDM_ALLOW_LOOPBACK_CLOUD_TEST", "").strip() == "1" and host in ("127.0.0.1", "localhost", "::1"):
        return True
    preset = CLOUD_PROVIDER_PRESETS.get(prov)
    if not preset:
        return False
    allowed_hosts = tuple(str(h).lower() for h in preset.get("allowed_hosts") or ())
    return parsed.scheme == "https" and host in allowed_hosts


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _today_str() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def _month_str() -> str:
    return datetime.now().strftime("%Y-%m")


def _ensure_config_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS import_config (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )


def _read_config_json(db_path: str | os.PathLike[str], key: str) -> dict[str, Any] | None:
    db_file = Path(os.path.expanduser(os.fspath(db_path)))
    if not db_file.is_file() or db_file.stat().st_size == 0:
        return None
    try:
        with closing(_sqlite_connect(db_file)) as conn:
            row = conn.execute(
                "SELECT value FROM import_config WHERE key = ?",
                (key,),
            ).fetchone()
    except sqlite3.OperationalError:
        return None
    if not row or not isinstance(row[0], str):
        return None
    try:
        parsed = json.loads(row[0])
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        return None


def _write_config_json(db_path: str | os.PathLike[str], key: str, payload: dict[str, Any]) -> None:
    db_file = Path(os.path.expanduser(os.fspath(db_path)))
    db_file.parent.mkdir(parents=True, exist_ok=True)
    with closing(_sqlite_connect(db_file)) as conn, conn:
        _ensure_config_table(conn)
        conn.execute(
            """
            INSERT INTO import_config (key, value, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                value = excluded.value,
                updated_at = excluded.updated_at
            """,
            (key, json.dumps(payload, ensure_ascii=False), _now_iso()),
        )
        conn.commit()


def default_model_budget_config() -> dict[str, Any]:
    return {
        "mode": "auto",
        "ollama": {
            "base_url": "http://127.0.0.1:11434",
            "model": "qwen3:8b",
            "think": False,
            "keep_alive": "0",
        },
        "cloud": {
            "enabled": False,
            "provider": "deepseek",
            "model": "deepseek-flash@low",
            "base_url": "https://api.deepseek.com/v1",
            "api_key_configured": False,
        },
        "budget": {
            "per_call_limit_cny": 0.05,
            "daily_limit_cny": 1.00,
            "monthly_limit_cny": 10.00,
        },
    }


def _safe_non_negative_float(val: Any, default: float) -> float:
    try:
        num = float(val)
        if num < 0 or num != num:  # negative or NaN
            return default
        return round(num, 6)
    except (TypeError, ValueError):
        return default


def normalize_model_budget_config(raw: dict[str, Any] | None) -> dict[str, Any]:
    base = default_model_budget_config()
    if not isinstance(raw, dict):
        return base

    mode = str(raw.get("mode", base["mode"])).strip().lower()
    if mode not in VALID_MODES:
        mode = "offline"

    raw_ollama = raw.get("ollama") if isinstance(raw.get("ollama"), dict) else {}
    ollama_url = str(raw_ollama.get("base_url") or base["ollama"]["base_url"]).strip().rstrip("/")
    if not ollama_url or not is_loopback_ollama_url(ollama_url):
        ollama_url = base["ollama"]["base_url"]
    ollama_model = str(raw_ollama.get("model") or base["ollama"]["model"]).strip() or base["ollama"]["model"]
    ollama_think = bool(raw_ollama.get("think", base["ollama"]["think"]))
    keep_alive = str(raw_ollama.get("keep_alive") or base["ollama"]["keep_alive"]).strip()
    if keep_alive not in VALID_KEEP_ALIVES:
        keep_alive = "5m"

    raw_cloud = raw.get("cloud") if isinstance(raw.get("cloud"), dict) else {}
    cloud_enabled = bool(raw_cloud.get("enabled", False))
    provider = str(raw_cloud.get("provider") or "deepseek").strip().lower()
    if provider not in CLOUD_PROVIDER_PRESETS:
        provider = "deepseek"
    preset = CLOUD_PROVIDER_PRESETS[provider]
    cloud_model = str(raw_cloud.get("model") or preset["default_model"]).strip() or preset["default_model"]
    # 兼容旧版配置里残留的别名，统一规范为实际请求模型名，杜绝界面与真实请求不一致
    if provider == "deepseek" and cloud_model == "deepseek-flash-low":
        cloud_model = "deepseek-flash@low"
    cloud_url = str(raw_cloud.get("base_url") or preset["default_base_url"]).strip() or preset["default_base_url"]
    # 严禁保存明文 api_key，只记录布尔标记
    api_key_configured = bool(raw_cloud.get("api_key_configured", False))

    # 若云端开关关闭但 mode 选了 cloud，自动保持配置合法并回退离线模式
    if mode == "cloud" and not cloud_enabled:
        mode = "offline"

    raw_budget = raw.get("budget") if isinstance(raw.get("budget"), dict) else {}
    per_call = _safe_non_negative_float(raw_budget.get("per_call_limit_cny"), base["budget"]["per_call_limit_cny"])
    daily = _safe_non_negative_float(raw_budget.get("daily_limit_cny"), base["budget"]["daily_limit_cny"])
    monthly = _safe_non_negative_float(raw_budget.get("monthly_limit_cny"), base["budget"]["monthly_limit_cny"])

    return {
        "mode": mode,
        "ollama": {
            "base_url": ollama_url,
            "model": ollama_model,
            "think": ollama_think,
            "keep_alive": keep_alive,
        },
        "cloud": {
            "enabled": cloud_enabled,
            "provider": provider,
            "model": cloud_model,
            "base_url": cloud_url,
            "api_key_configured": api_key_configured,
        },
        "budget": {
            "per_call_limit_cny": per_call,
            "daily_limit_cny": daily,
            "monthly_limit_cny": monthly,
        },
    }


def load_model_budget_config(db_path: str | os.PathLike[str]) -> dict[str, Any]:
    stored = _read_config_json(db_path, CONFIG_KEY_MODEL_BUDGET)
    return normalize_model_budget_config(stored)


def save_model_budget_config(
    db_path: str | os.PathLike[str],
    incoming: dict[str, Any],
) -> dict[str, Any]:
    normalized = normalize_model_budget_config(incoming)
    _write_config_json(db_path, CONFIG_KEY_MODEL_BUDGET, normalized)
    return normalized


def default_usage_stats() -> dict[str, Any]:
    return {
        "date": _today_str(),
        "month": _month_str(),
        "local_calls": 0,
        "local_tokens": 0,
        "cloud_calls": 0,
        "cloud_tokens": 0,
        "daily_cost_cny": 0.0,
        "monthly_cost_cny": 0.0,
        "last_call_cost_cny": 0.0,
        "blocked_count": 0,
        "last_blocked_reason": None,
    }


def load_usage_stats(db_path: str | os.PathLike[str]) -> dict[str, Any]:
    raw = _read_config_json(db_path, CONFIG_KEY_MODEL_USAGE)
    stats = default_usage_stats()
    if not isinstance(raw, dict):
        return stats

    today = _today_str()
    month = _month_str()
    same_day = str(raw.get("date", "")) == today
    same_month = str(raw.get("month", "")) == month

    stats["local_calls"] = max(0, int(raw.get("local_calls", 0) or 0))
    stats["local_tokens"] = max(0, int(raw.get("local_tokens", 0) or 0))
    stats["cloud_calls"] = max(0, int(raw.get("cloud_calls", 0) or 0))
    stats["cloud_tokens"] = max(0, int(raw.get("cloud_tokens", 0) or 0))
    stats["daily_cost_cny"] = round(float(raw.get("daily_cost_cny", 0.0) or 0.0), 6) if same_day else 0.0
    stats["monthly_cost_cny"] = round(float(raw.get("monthly_cost_cny", 0.0) or 0.0), 6) if same_month else 0.0
    stats["last_call_cost_cny"] = round(float(raw.get("last_call_cost_cny", 0.0) or 0.0), 6)
    stats["blocked_count"] = max(0, int(raw.get("blocked_count", 0) or 0))
    stats["last_blocked_reason"] = raw.get("last_blocked_reason") if isinstance(raw.get("last_blocked_reason"), str) else None
    return stats


def save_usage_stats(db_path: str | os.PathLike[str], stats: dict[str, Any]) -> dict[str, Any]:
    _write_config_json(db_path, CONFIG_KEY_MODEL_USAGE, stats)
    return stats


def reset_usage_stats(db_path: str | os.PathLike[str]) -> dict[str, Any]:
    fresh = default_usage_stats()
    return save_usage_stats(db_path, fresh)


def estimate_cloud_call_cost(
    provider: str,
    estimated_tokens: int,
) -> float:
    preset = CLOUD_PROVIDER_PRESETS.get(provider, CLOUD_PROVIDER_PRESETS["deepseek"])
    price_per_1k = float(preset["price_per_1k_tokens_cny"])
    tokens = max(0, int(estimated_tokens))
    return round((tokens / 1000.0) * price_per_1k, 6)


def evaluate_budget_guard(
    db_path: str | os.PathLike[str],
    *,
    estimated_tokens: int = 800,
    override_cost_cny: float | None = None,
    record_on_allow: bool = False,
) -> dict[str, Any]:
    """评估当前模型模式与预算上限；超预算时强制拦截云端调用并自动降级回本地离线检索。"""
    cfg = load_model_budget_config(db_path)
    stats = load_usage_stats(db_path)
    mode = cfg["mode"]
    cloud = cfg["cloud"]
    budget = cfg["budget"]

    if mode == "offline":
        return {
            "allowed": False,
            "intercepted": True,
            "effective_mode": "offline",
            "fallback_to_offline": True,
            "estimated_cost_cny": 0.0,
            "reason": "offline_mode_locked",
            "message": "当前处于仅纯离线模式（永不调用本地或云端模型，零费用、不联网）。",
            "usage": stats,
        }

    if mode == "auto" and not cloud.get("enabled", False):
        return {
            "allowed": False,
            "intercepted": True,
            "effective_mode": "auto",
            "fallback_to_offline": True,
            "estimated_cost_cny": 0.0,
            "reason": "cloud_disabled",
            "message": f"无感自动兜底模式（云端未开启）：仅在本地未命中时尝试本机 Ollama（{cfg['ollama']['model']} · 卸载策略 {cfg['ollama']['keep_alive']}），不联网、零云端费用。",
            "usage": stats,
        }

    if mode == "ollama":
        if record_on_allow:
            stats["local_calls"] += 1
            stats["local_tokens"] += max(0, int(estimated_tokens))
            stats["last_call_cost_cny"] = 0.0
            save_usage_stats(db_path, stats)
        return {
            "allowed": True,
            "intercepted": False,
            "effective_mode": "ollama",
            "fallback_to_offline": False,
            "estimated_cost_cny": 0.0,
            "reason": None,
            "message": f"本地 Ollama 模型（{cfg['ollama']['model']} · 思考模式：{'开' if cfg['ollama']['think'] else '关'}），本地推理零云端费用。",
            "usage": stats,
        }

    # mode == "cloud"
    if not cloud.get("enabled", False):
        return {
            "allowed": False,
            "intercepted": True,
            "effective_mode": "offline",
            "fallback_to_offline": True,
            "estimated_cost_cny": 0.0,
            "reason": "cloud_disabled",
            "message": "云端模型开关未开启，已自动降级回本地离线检索。",
            "usage": stats,
        }

    cost = (
        round(max(0.0, float(override_cost_cny)), 6)
        if override_cost_cny is not None
        else estimate_cloud_call_cost(cloud["provider"], estimated_tokens)
    )
    per_call_limit = float(budget["per_call_limit_cny"])
    daily_limit = float(budget["daily_limit_cny"])
    monthly_limit = float(budget["monthly_limit_cny"])

    blocked_reason: str | None = None
    blocked_message: str | None = None

    if cost > per_call_limit:
        blocked_reason = "per_call_budget_exceeded"
        blocked_message = (
            f"已拦截云端调用并自动降级回本地离线检索：本次预估费用 ¥{cost:.4f} "
            f"超过单次上限 ¥{per_call_limit:.4f}。"
        )
    elif stats["daily_cost_cny"] + cost > daily_limit:
        blocked_reason = "daily_budget_exceeded"
        blocked_message = (
            f"已拦截云端调用并自动降级回本地离线检索：今日累计 ¥{stats['daily_cost_cny'] + cost:.4f} "
            f"将超过每日上限 ¥{daily_limit:.4f}。"
        )
    elif stats["monthly_cost_cny"] + cost > monthly_limit:
        blocked_reason = "monthly_budget_exceeded"
        blocked_message = (
            f"已拦截云端调用并自动降级回本地离线检索：本月累计 ¥{stats['monthly_cost_cny'] + cost:.4f} "
            f"将超过每月上限 ¥{monthly_limit:.4f}。"
        )

    if blocked_reason is not None:
        stats["blocked_count"] += 1
        stats["last_blocked_reason"] = blocked_message
        save_usage_stats(db_path, stats)
        return {
            "allowed": False,
            "intercepted": True,
            "effective_mode": "offline",
            "fallback_to_offline": True,
            "estimated_cost_cny": cost,
            "reason": blocked_reason,
            "message": blocked_message,
            "usage": stats,
        }

    if not cloud.get("api_key_configured", False):
        return {
            "allowed": False,
            "intercepted": True,
            "effective_mode": "offline",
            "fallback_to_offline": True,
            "estimated_cost_cny": cost,
            "reason": "api_key_missing",
            "message": "云端模型尚未配置 API Key，已自动降级回本地离线检索（零费用）。",
            "usage": stats,
        }

    if record_on_allow:
        stats["cloud_calls"] += 1
        stats["cloud_tokens"] += max(0, int(estimated_tokens))
        stats["daily_cost_cny"] = round(stats["daily_cost_cny"] + cost, 6)
        stats["monthly_cost_cny"] = round(stats["monthly_cost_cny"] + cost, 6)
        stats["last_call_cost_cny"] = cost
        save_usage_stats(db_path, stats)

    return {
        "allowed": True,
        "intercepted": False,
        "effective_mode": "cloud",
        "fallback_to_offline": False,
        "estimated_cost_cny": cost,
        "reason": None,
        "message": f"预算校验通过（本次预估 ¥{cost:.4f}，今日累计 ¥{stats['daily_cost_cny']:.4f}/¥{daily_limit:.2f}）。",
        "usage": stats,
    }


def estimate_prompt_tokens(
    sys_prompt: str,
    user_prompt: str,
    max_output_tokens: int = 128,
) -> int:
    """按完整提示词长度（含目录/候选）与输出上限做保守 token 估算，避免漏估超限。"""
    combined = (sys_prompt or "") + "\n" + (user_prompt or "")
    # 中英文混合按保守上界（约 1.25 token/字符）估算，确保不会低估实际输入消耗
    input_est = max(64, int(len(combined) * 1.25) + 32)
    return input_est + max(0, int(max_output_tokens))


def record_cloud_usage(
    db_path: str | os.PathLike[str],
    provider: str,
    actual_tokens: int,
    *,
    override_cost_cny: float | None = None,
) -> dict[str, Any]:
    """云端真实回包后无条件据实入账，绝不因超预估而漏记已发生费用。"""
    cfg = load_model_budget_config(db_path)
    stats = load_usage_stats(db_path)
    budget = cfg["budget"]
    tokens = max(0, int(actual_tokens))
    cost = (
        round(max(0.0, float(override_cost_cny)), 6)
        if override_cost_cny is not None
        else estimate_cloud_call_cost(provider, tokens)
    )
    stats["cloud_calls"] += 1
    stats["cloud_tokens"] += tokens
    stats["daily_cost_cny"] = round(stats["daily_cost_cny"] + cost, 6)
    stats["monthly_cost_cny"] = round(stats["monthly_cost_cny"] + cost, 6)
    stats["last_call_cost_cny"] = cost

    exceeded_notes: list[str] = []
    if cost > float(budget["per_call_limit_cny"]):
        exceeded_notes.append(f"本次实耗 ¥{cost:.4f} 超过单次上限 ¥{float(budget['per_call_limit_cny']):.4f}")
    if stats["daily_cost_cny"] > float(budget["daily_limit_cny"]):
        exceeded_notes.append(f"今日累计 ¥{stats['daily_cost_cny']:.4f} 已超过每日上限 ¥{float(budget['daily_limit_cny']):.4f}")
    if stats["monthly_cost_cny"] > float(budget["monthly_limit_cny"]):
        exceeded_notes.append(f"本月累计 ¥{stats['monthly_cost_cny']:.4f} 已超过每月上限 ¥{float(budget['monthly_limit_cny']):.4f}")
    if exceeded_notes:
        stats["last_blocked_reason"] = "已据实入账，但" + "；".join(exceeded_notes) + "，后续云端调用将被拦截。"

    save_usage_stats(db_path, stats)
    return {
        "recorded": True,
        "actual_tokens": tokens,
        "actual_cost_cny": cost,
        "exceeded": bool(exceeded_notes),
        "usage": stats,
    }


def _sanitize_cloud_snippet(text: str, max_len: int = 48) -> str:
    """外发云端前的最小化脱敏裁剪，剥离疑似密钥/Bearer 凭据并控制长度。"""
    import re

    from source_plugins import redact_sensitive_text
    cleaned = " ".join(redact_sensitive_text(text).split())
    cleaned = re.sub(r"(?i)bearer\s+[a-z0-9._\-]{8,}", "Bearer [REDACTED]", cleaned)
    cleaned = re.sub(r"\bsk-[a-zA-Z0-9_\-]{10,}\b", "[REDACTED_KEY]", cleaned)
    return cleaned[:max_len]


def _extract_json_object(text: str) -> dict[str, Any] | None:
    raw = (text or "").strip()
    if not raw:
        return None
    # 剥离 <think>...</think> 思考段（兼容开启思考模式的 Qwen3 / DeepSeek）
    if "</think>" in raw:
        raw = raw.split("</think>", 1)[-1].strip()
    start = raw.find("{")
    end = raw.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return None
    try:
        obj = json.loads(raw[start : end + 1])
        return obj if isinstance(obj, dict) else None
    except json.JSONDecodeError:
        return None


def collect_semantic_catalog(
    db_path: str | os.PathLike[str],
    max_items: int = 28,
    *,
    project: str | None = None,
    for_cloud: bool = False,
) -> str:
    """从本地库提取精简的项目与代表记录摘要目录，供无感兜底语义匹配使用。

    安全红线：
    - 若调用方限定了 project，严格只采样该项目记录，绝不混入其他项目正文。
    - 若用于云端外发（for_cloud=True），强制脱敏裁剪每条摘要长度。
    """
    db_file = Path(os.path.expanduser(os.fspath(db_path)))
    if not db_file.is_file():
        return ""
    lines: list[str] = []
    seen_keys: set[str] = set()
    target_proj = project.strip() if isinstance(project, str) and project.strip() else None
    target_proj_lower = target_proj.lower() if target_proj else None
    try:
        with closing(_sqlite_connect(db_file)) as conn:
            import collector
            collector.filter_visible_events(conn)
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT source, id, project, source_file, text FROM events ORDER BY rowid DESC LIMIT 260"
            ).fetchall()
    except sqlite3.OperationalError:
        return ""

    by_project: dict[str, list[str]] = {}
    for row in rows:
        proj = str(row["project"] or "").strip()
        src_file = str(row["source_file"] or "").strip()
        if not proj and src_file:
            fp = Path(src_file)
            if fp.parent.name and fp.parent.name not in (".", "/", "个人数字记忆"):
                proj = fp.parent.name
        if target_proj_lower is not None:
            if not proj or proj.lower() != target_proj_lower:
                continue
        raw_text = str(row["text"] or "")
        snippet = _sanitize_cloud_snippet(raw_text, max_len=48) if for_cloud else _sanitize_cloud_snippet(raw_text, max_len=90)
        if not snippet:
            continue
        key = f"{proj}|{snippet[:28]}"
        if key in seen_keys:
            continue
        seen_keys.add(key)
        tag = proj if proj else "未分类"
        bucket = by_project.setdefault(tag, [])
        per_proj_cap = max_items if target_proj_lower is not None else 3
        if len(bucket) < per_proj_cap:
            bucket.append(f"- 项目「{tag}」: {snippet}")

    # 轮询各项目均衡采样，防止单个大项目占满目录名额
    idx = 0
    while len(lines) < max_items:
        added = False
        for tag, bucket in by_project.items():
            if idx < len(bucket):
                lines.append(bucket[idx])
                added = True
                if len(lines) >= max_items:
                    break
        if not added:
            break
        idx += 1
    return "\n".join(lines)


def semantic_expand_with_ollama(
    db_path: str | os.PathLike[str],
    query: str,
    ollama_cfg: dict[str, Any],
    *,
    project: str | None = None,
    timeout_sec: float = 22.0,
) -> dict[str, Any]:
    """纯本地搜不到（UNKNOWN）时，真实调用本机 Ollama 做语义匹配，并严格按 keep_alive 卸载内存。"""
    cfg = load_model_budget_config(db_path)
    if cfg["mode"] == "offline":
        return {"ok": False, "matched": False, "keyword": "", "tokens": 0, "error": "offline_mode_locked"}
    if os.environ.get("PDM_DISABLE_OLLAMA", "").strip() == "1":
        return {"ok": False, "matched": False, "keyword": "", "tokens": 0, "error": "ollama_disabled_by_env"}
    catalog = collect_semantic_catalog(db_path, project=project, for_cloud=False)
    if not catalog:
        return {"ok": False, "matched": False, "keyword": "", "tokens": 0, "error": "empty_catalog"}

    base = str(ollama_cfg.get("base_url") or "http://127.0.0.1:11434").rstrip("/")
    if not is_loopback_ollama_url(base):
        return {"ok": False, "ranked_ids": [], "tokens": 0, "error": "ollama_non_loopback_blocked"}
    model = str(ollama_cfg.get("model") or "qwen3:8b").strip()
    think = bool(ollama_cfg.get("think", False))
    keep_raw = str(ollama_cfg.get("keep_alive", "0")).strip()
    keep_alive: int | str = 0 if keep_raw == "0" else keep_raw

    sys_prompt = (
        "你是本地个人数字记忆系统的语义检索助手。"
        "下面给出用户本地记忆库里真实存在的项目和摘要清单。"
        "请判断用户的口语提问与清单中哪一项高度相关；如果相关，只输出 JSON："
        "{\"matched\": true, \"keyword\": \"清单中实际出现的项目名或2到6字核心词\"}。"
        "如果用户的提问与清单里所有内容都不相关，必须输出 {\"matched\": false, \"keyword\": \"\"}，严禁胡编！"
    )
    user_prompt = f"用户提问：{query}\n\n本地记忆库目录：\n{catalog}"

    body = {
        "model": model,
        "stream": False,
        "think": think,
        "keep_alive": keep_alive,
        "options": {"temperature": 0.0, "num_predict": 1024 if think else 120},
        "messages": [
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": _sanitize_cloud_snippet(user_prompt, max_len=len(user_prompt))},
        ],
    }
    req = urllib_request.Request(
        f"{base}/api/chat",
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        opener = _safe_opener(disable_proxy=True)
        with opener.open(req, timeout=timeout_sec) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception as exc:
        return {"ok": False, "matched": False, "keyword": "", "tokens": 0, "error": str(exc)}

    content = str(((data.get("message") or {}).get("content")) or "")
    tokens = int(data.get("prompt_eval_count") or 0) + int(data.get("eval_count") or 0)
    if tokens <= 0:
        tokens = max(120, len(user_prompt) // 2)

    # 记录真实本地调用统计
    stats = load_usage_stats(db_path)
    stats["local_calls"] += 1
    stats["local_tokens"] += tokens
    stats["last_call_cost_cny"] = 0.0
    save_usage_stats(db_path, stats)

    parsed = _extract_json_object(content)
    if parsed and parsed.get("matched") is True:
        kw = str(parsed.get("keyword") or "").strip()
        if kw:
            return {"ok": True, "matched": True, "keyword": kw, "tokens": tokens, "error": None}
    return {"ok": True, "matched": False, "keyword": "", "tokens": tokens, "error": None}


def semantic_expand_with_cloud(
    db_path: str | os.PathLike[str],
    query: str,
    cloud_cfg: dict[str, Any],
    api_key: str,
    *,
    project: str | None = None,
    timeout_sec: float = 15.0,
) -> dict[str, Any]:
    """纯本地与本地 Ollama 均未命中且用户开启云端、预算允许时，真实调用云端 API 语义匹配。"""
    cfg = load_model_budget_config(db_path)
    if cfg["mode"] == "offline":
        return {"ok": False, "matched": False, "keyword": "", "tokens": 0, "error": "offline_mode_locked"}
    if not cfg["cloud"].get("enabled", False):
        return {"ok": False, "matched": False, "keyword": "", "tokens": 0, "error": "cloud_disabled"}
    key = (api_key or "").strip()
    if not key:
        return {"ok": False, "matched": False, "keyword": "", "tokens": 0, "error": "missing_api_key"}
    catalog = collect_semantic_catalog(db_path, project=project, for_cloud=True)
    if not catalog:
        return {"ok": False, "matched": False, "keyword": "", "tokens": 0, "error": "empty_catalog"}

    provider = str(cloud_cfg.get("provider") or "deepseek").strip().lower()
    base = str(cloud_cfg.get("base_url") or "https://api.deepseek.com/v1").rstrip("/")
    if not is_trusted_cloud_url(provider, base):
        return {"ok": False, "ranked_ids": [], "tokens": 0, "error": "untrusted_cloud_host_blocked"}
    model_raw = str(cloud_cfg.get("model") or "deepseek-flash@low").strip()
    if provider == "deepseek" and model_raw == "deepseek-flash-low":
        model_raw = "deepseek-flash@low"
    model, reasoning_effort = split_model_and_effort(model_raw)

    sys_prompt = (
        "你是本地个人数字记忆系统的语义检索助手。"
        "根据下方本地记忆库目录，判断用户口语提问与哪项高度相关。"
        "若相关只返回 JSON：{\"matched\": true, \"keyword\": \"目录中实际出现的项目名或2到6字核心词\"}；"
        "若无关必须返回 {\"matched\": false, \"keyword\": \"\"}，严禁编造。"
    )
    user_prompt = f"用户提问：{query}\n\n本地记忆库目录：\n{catalog}"

    # 出口硬守卫：按完整输入提示词 + 输出上限预估并校验预算，超限绝不发包
    est_tokens = estimate_prompt_tokens(sys_prompt, user_prompt, max_output_tokens=96)
    pre_guard = evaluate_budget_guard(db_path, estimated_tokens=est_tokens, record_on_allow=False)
    if pre_guard["intercepted"]:
        return {
            "ok": False,
            "matched": False,
            "keyword": "",
            "tokens": 0,
            "error": pre_guard["reason"] or "budget_blocked",
            "budget_guard": pre_guard,
        }

    body: dict[str, Any] = {
        "model": model,
        "temperature": 0.0,
        "max_tokens": 96,
        "messages": [
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": _sanitize_cloud_snippet(user_prompt, max_len=len(user_prompt))},
        ],
    }
    if reasoning_effort:
        body["reasoning_effort"] = reasoning_effort
    url = base if base.endswith("/chat/completions") else f"{base}/chat/completions"
    req = urllib_request.Request(
        url,
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {key}",
        },
        method="POST",
    )
    try:
        opener = _safe_opener(disable_proxy=False)
        with opener.open(req, timeout=timeout_sec) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception as exc:
        return {"ok": False, "matched": False, "keyword": "", "tokens": 0, "error": str(exc)}

    choices = data.get("choices") or []
    content = str((((choices[0] or {}).get("message") or {}).get("content")) or "") if choices else ""
    usage_obj = data.get("usage") or {}
    tokens = int(usage_obj.get("total_tokens") or 0) or est_tokens

    # 回包后无条件据实入账，绝不漏记已发生费用
    record_cloud_usage(db_path, provider, tokens)

    parsed = _extract_json_object(content)
    if parsed and parsed.get("matched") is True:
        kw = str(parsed.get("keyword") or "").strip()
        if kw:
            return {"ok": True, "matched": True, "keyword": kw, "tokens": tokens, "error": None}
    return {"ok": True, "matched": False, "keyword": "", "tokens": tokens, "error": None}


def _lookup_candidate_summaries(
    db_path: str | os.PathLike[str],
    ids: list[str],
    limit: int = 18,
    *,
    project: str | None = None,
    for_cloud: bool = False,
) -> list[tuple[str, str]]:
    """按候选 ID（source:id）从本地库取出简短摘要，供模型精筛重排使用。"""
    db_file = Path(os.path.expanduser(os.fspath(db_path)))
    if not db_file.is_file() or not ids:
        return []
    target_proj_lower = project.strip().lower() if isinstance(project, str) and project.strip() else None
    out: list[tuple[str, str]] = []
    try:
        with closing(_sqlite_connect(db_file)) as conn:
            import collector
            collector.filter_visible_events(conn)
            conn.row_factory = sqlite3.Row
            for uid in ids[:limit]:
                if ":" not in uid:
                    continue
                src, rid = uid.split(":", 1)
                row = conn.execute(
                    "SELECT project, text FROM events WHERE source = ? AND id = ? LIMIT 1",
                    (src, rid),
                ).fetchone()
                if row:
                    proj = str(row["project"] or "未分类")
                    if target_proj_lower is not None and proj.strip().lower() != target_proj_lower:
                        continue
                    raw_text = str(row["text"] or "")
                    snippet = _sanitize_cloud_snippet(raw_text, max_len=64) if for_cloud else _sanitize_cloud_snippet(raw_text, max_len=100)
                    out.append((uid, f"[{proj}] {snippet}"))
    except sqlite3.OperationalError:
        return []
    return out


def semantic_rerank_with_ollama(
    db_path: str | os.PathLike[str],
    query: str,
    candidate_ids: list[str],
    ollama_cfg: dict[str, Any],
    *,
    project: str | None = None,
    timeout_sec: float = 22.0,
) -> dict[str, Any]:
    """A1/A3：纯本地命中过杂或用户主动深搜时，用本机 Ollama 对候选做语义精筛排重，用完按 keep_alive 卸载。"""
    cfg = load_model_budget_config(db_path)
    if cfg["mode"] == "offline":
        return {"ok": False, "ranked_ids": [], "tokens": 0, "error": "offline_mode_locked"}
    if os.environ.get("PDM_DISABLE_OLLAMA", "").strip() == "1":
        return {"ok": False, "ranked_ids": [], "tokens": 0, "error": "ollama_disabled_by_env"}
    pairs = _lookup_candidate_summaries(db_path, candidate_ids, limit=18, project=project, for_cloud=False)
    if not pairs:
        return {"ok": False, "ranked_ids": [], "tokens": 0, "error": "no_candidates"}

    base = str(ollama_cfg.get("base_url") or "http://127.0.0.1:11434").rstrip("/")
    if not is_loopback_ollama_url(base):
        return {"ok": False, "ranked_ids": [], "tokens": 0, "error": "ollama_non_loopback_blocked"}
    model = str(ollama_cfg.get("model") or "qwen3:8b").strip()
    think = bool(ollama_cfg.get("think", False))
    keep_raw = str(ollama_cfg.get("keep_alive", "0")).strip()
    keep_alive: int | str = 0 if keep_raw == "0" else keep_raw

    listing = "\n".join(f"{i+1}. {desc}" for i, (_, desc) in enumerate(pairs))
    sys_prompt = (
        "你是个人数字记忆系统的精准重排助手。下面给出编号 1..N 的候选记录摘要。"
        "请找出最直接回答用户问题的 1 到 3 条编号（按相关度从高到低），只输出 JSON："
        "{\"picks\": [编号整数...]}。如果都不相关输出 {\"picks\": []}。"
    )
    user_prompt = f"用户问题：{query}\n\n候选列表：\n{listing}"
    body = {
        "model": model,
        "stream": False,
        "think": think,
        "keep_alive": keep_alive,
        "options": {"temperature": 0.0, "num_predict": 1024 if think else 120},
        "messages": [
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": _sanitize_cloud_snippet(user_prompt, max_len=len(user_prompt))},
        ],
    }
    req = urllib_request.Request(
        f"{base}/api/chat",
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        opener = _safe_opener(disable_proxy=True)
        with opener.open(req, timeout=timeout_sec) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception as exc:
        return {"ok": False, "ranked_ids": [], "tokens": 0, "error": str(exc)}

    content = str(((data.get("message") or {}).get("content")) or "")
    tokens = int(data.get("prompt_eval_count") or 0) + int(data.get("eval_count") or 0) or max(150, len(user_prompt) // 2)
    stats = load_usage_stats(db_path)
    stats["local_calls"] += 1
    stats["local_tokens"] += tokens
    stats["last_call_cost_cny"] = 0.0
    save_usage_stats(db_path, stats)

    parsed = _extract_json_object(content)
    picks = parsed.get("picks") if parsed else None
    ranked: list[str] = []
    if isinstance(picks, list):
        for p in picks:
            try:
                idx = int(p) - 1
                if 0 <= idx < len(pairs) and pairs[idx][0] not in ranked:
                    ranked.append(pairs[idx][0])
            except (TypeError, ValueError):
                continue
    return {"ok": True, "ranked_ids": ranked, "tokens": tokens, "error": None}


def semantic_rerank_with_cloud(
    db_path: str | os.PathLike[str],
    query: str,
    candidate_ids: list[str],
    cloud_cfg: dict[str, Any],
    api_key: str,
    *,
    project: str | None = None,
    timeout_sec: float = 15.0,
) -> dict[str, Any]:
    """A2/A3：本地未命中或置信不足且预算允许时，用云端 API 对候选做精准重排。"""
    cfg = load_model_budget_config(db_path)
    if cfg["mode"] == "offline":
        return {"ok": False, "ranked_ids": [], "tokens": 0, "error": "offline_mode_locked"}
    if not cfg["cloud"].get("enabled", False):
        return {"ok": False, "ranked_ids": [], "tokens": 0, "error": "cloud_disabled"}
    key = (api_key or "").strip()
    if not key:
        return {"ok": False, "ranked_ids": [], "tokens": 0, "error": "missing_api_key"}
    pairs = _lookup_candidate_summaries(db_path, candidate_ids, limit=18, project=project, for_cloud=True)
    if not pairs:
        return {"ok": False, "ranked_ids": [], "tokens": 0, "error": "no_candidates"}

    provider = str(cloud_cfg.get("provider") or "deepseek").strip().lower()
    base = str(cloud_cfg.get("base_url") or "https://api.deepseek.com/v1").rstrip("/")
    if not is_trusted_cloud_url(provider, base):
        return {"ok": False, "ranked_ids": [], "tokens": 0, "error": "untrusted_cloud_host_blocked"}
    model_raw = str(cloud_cfg.get("model") or "deepseek-flash@low").strip()
    if provider == "deepseek" and model_raw == "deepseek-flash-low":
        model_raw = "deepseek-flash@low"
    model, reasoning_effort = split_model_and_effort(model_raw)

    listing = "\n".join(f"{i+1}. {desc}" for i, (_, desc) in enumerate(pairs))
    sys_prompt = (
        "你是个人数字记忆系统的精准重排助手。根据候选摘要挑出最直接回答用户问题的 1 到 3 条编号，"
        "只输出 JSON：{\"picks\": [编号整数...]}；都不相关输出 {\"picks\": []}。"
    )
    user_prompt = f"用户问题：{query}\n\n候选列表：\n{listing}"

    est_tokens = estimate_prompt_tokens(sys_prompt, user_prompt, max_output_tokens=96)
    pre_guard = evaluate_budget_guard(db_path, estimated_tokens=est_tokens, record_on_allow=False)
    if pre_guard["intercepted"]:
        return {
            "ok": False,
            "ranked_ids": [],
            "tokens": 0,
            "error": pre_guard["reason"] or "budget_blocked",
            "budget_guard": pre_guard,
        }

    body: dict[str, Any] = {
        "model": model,
        "temperature": 0.0,
        "max_tokens": 96,
        "messages": [
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": _sanitize_cloud_snippet(user_prompt, max_len=len(user_prompt))},
        ],
    }
    if reasoning_effort:
        body["reasoning_effort"] = reasoning_effort
    url = base if base.endswith("/chat/completions") else f"{base}/chat/completions"
    req = urllib_request.Request(
        url,
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"},
        method="POST",
    )
    try:
        opener = _safe_opener(disable_proxy=False)
        with opener.open(req, timeout=timeout_sec) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception as exc:
        return {"ok": False, "ranked_ids": [], "tokens": 0, "error": str(exc)}

    choices = data.get("choices") or []
    content = str((((choices[0] or {}).get("message") or {}).get("content")) or "") if choices else ""
    usage_obj = data.get("usage") or {}
    tokens = int(usage_obj.get("total_tokens") or 0) or est_tokens
    record_cloud_usage(db_path, provider, tokens)

    parsed = _extract_json_object(content)
    picks = parsed.get("picks") if parsed else None
    ranked: list[str] = []
    if isinstance(picks, list):
        for p in picks:
            try:
                idx = int(p) - 1
                if 0 <= idx < len(pairs) and pairs[idx][0] not in ranked:
                    ranked.append(pairs[idx][0])
            except (TypeError, ValueError):
                continue
    return {"ok": True, "ranked_ids": ranked, "tokens": tokens, "error": None}


def test_ollama_connection(base_url: str = "http://127.0.0.1:11434", timeout_sec: float = 2.0) -> dict[str, Any]:
    """测试本地 Ollama 服务连通性（仅请求 /api/tags，短超时，不阻塞离线使用）。"""
    clean_url = (base_url or "http://127.0.0.1:11434").strip().rstrip("/")
    if not is_loopback_ollama_url(clean_url):
        return {
            "ok": True,
            "connected": False,
            "base_url": clean_url,
            "latency_ms": 0,
            "models": [],
            "message": f"已拦截非本机回环地址（{clean_url}）：本地 Ollama 仅允许连接 127.0.0.1 / localhost / ::1，防止意外外联。",
        }
    tags_url = f"{clean_url}/api/tags"
    started = time.monotonic()
    try:
        opener = _safe_opener(disable_proxy=True)
        req = urllib_request.Request(tags_url, method="GET")
        with opener.open(req, timeout=timeout_sec) as resp:
            raw_bytes = resp.read(262144)
        elapsed_ms = int((time.monotonic() - started) * 1000)
        parsed = json.loads(raw_bytes.decode("utf-8", errors="replace"))
        models_raw = parsed.get("models") if isinstance(parsed, dict) else []
        model_names = [
            str(m.get("name"))
            for m in models_raw
            if isinstance(m, dict) and isinstance(m.get("name"), str)
        ]
        return {
            "ok": True,
            "connected": True,
            "base_url": clean_url,
            "latency_ms": elapsed_ms,
            "models": model_names,
            "message": f"已连接本地 Ollama（{elapsed_ms} ms），检测到 {len(model_names)} 个本地模型。",
        }
    except (urllib_error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
        elapsed_ms = int((time.monotonic() - started) * 1000)
        return {
            "ok": True,
            "connected": False,
            "base_url": clean_url,
            "latency_ms": elapsed_ms,
            "models": [],
            "message": f"未检测到运行中的本地 Ollama（{clean_url}）：{exc}。无需担心，无模型纯离线检索仍可正常使用。",
        }


# MARK: - M7-1 多供应商预设目录、实时模型拉取（/v1/models & /api/tags）与通用受控对话调用


def list_provider_presets() -> dict[str, Any]:
    """返回全部云端供应商预设与本地 Ollama 推荐模型，供现代可搜索模型选择器渲染。"""
    providers: list[dict[str, Any]] = []
    for key in CLOUD_PROVIDER_ORDER:
        p = CLOUD_PROVIDER_PRESETS[key]
        providers.append(
            {
                "id": key,
                "label": p["label"],
                "default_model": p["default_model"],
                "default_base_url": p["default_base_url"],
                "allowed_hosts": list(p.get("allowed_hosts") or ()),
                "price_per_1k_tokens_cny": float(p.get("price_per_1k_tokens_cny", 0.004)),
                "api_style": p.get("api_style", "openai"),
                "preset_models": list(p.get("preset_models") or []),
            }
        )
    return {
        "ok": True,
        "providers": providers,
        "ollama_presets": list(OLLAMA_PRESET_MODELS),
    }


def fetch_provider_models(
    provider: str,
    *,
    base_url: str | None = None,
    api_key: str = "",
    timeout_sec: float = 8.0,
) -> dict[str, Any]:
    """实时拉取云端供应商 /v1/models 或本地 Ollama /api/tags 模型列表，严格执行域名锁与禁重定向。"""
    prov = (provider or "deepseek").strip().lower()
    if prov == "ollama":
        target = (base_url or "http://127.0.0.1:11434").strip().rstrip("/")
        res = test_ollama_connection(base_url=target, timeout_sec=min(timeout_sec, 4.0))
        live_items = [
            {"id": m, "label": f"{m}（本机已安装）", "tag": "已安装", "source": "live"}
            for m in res.get("models") or []
        ]
        preset_items = [
            {**item, "source": "preset"}
            for item in OLLAMA_PRESET_MODELS
            if item["id"] not in {x["id"] for x in live_items}
        ]
        return {
            "ok": True,
            "provider": "ollama",
            "fetched_live": bool(res.get("connected")),
            "latency_ms": int(res.get("latency_ms", 0)),
            "models": live_items + preset_items,
            "live_count": len(live_items),
            "message": str(res.get("message") or ""),
        }

    if prov not in CLOUD_PROVIDER_PRESETS:
        prov = "custom"
    preset = CLOUD_PROVIDER_PRESETS[prov]
    preset_items = [{**item, "source": "preset"} for item in (preset.get("preset_models") or [])]
    clean_base = (base_url or preset["default_base_url"]).strip().rstrip("/")

    if not is_trusted_cloud_url(prov, clean_base):
        allowed = ", ".join(preset.get("allowed_hosts") or ())
        return {
            "ok": True,
            "provider": prov,
            "fetched_live": False,
            "latency_ms": 0,
            "models": preset_items,
            "live_count": 0,
            "error": "untrusted_cloud_host_blocked",
            "message": f"已拦截不可信地址（{clean_base}）：{prov} 仅允许连接官方 HTTPS 域名 {allowed or '自定义'}；当前仅显示预设列表。",
        }

    key = (api_key or "").strip()
    if not key:
        return {
            "ok": True,
            "provider": prov,
            "fetched_live": False,
            "latency_ms": 0,
            "models": preset_items,
            "live_count": 0,
            "error": "api_key_missing",
            "message": f"尚未配置 {prov} API Key，当前展示 {len(preset_items)} 个推荐预设（保存 Key 后可一键拉取最新 /v1/models）。",
        }

    models_url = clean_base if clean_base.endswith("/models") else f"{clean_base}/models"
    headers: dict[str, str] = {"Accept": "application/json"}
    if preset.get("api_style") == "anthropic":
        headers["x-api-key"] = key
        headers["anthropic-version"] = "2023-06-01"
    else:
        headers["Authorization"] = f"Bearer {key}"

    started = time.monotonic()
    req = urllib_request.Request(models_url, headers=headers, method="GET")
    try:
        opener = _safe_opener(disable_proxy=False)
        with opener.open(req, timeout=timeout_sec) as resp:
            raw = resp.read(2 * 1024 * 1024)
        elapsed_ms = int((time.monotonic() - started) * 1000)
        parsed = json.loads(raw.decode("utf-8", errors="replace"))
    except Exception as exc:
        elapsed_ms = int((time.monotonic() - started) * 1000)
        return {
            "ok": True,
            "provider": prov,
            "fetched_live": False,
            "latency_ms": elapsed_ms,
            "models": preset_items,
            "live_count": 0,
            "error": str(exc),
            "message": f"实时拉取 {prov} 模型列表失败（{elapsed_ms} ms）：{exc}；已自动保留推荐预设。",
        }

    raw_list: list[Any] = []
    if isinstance(parsed, dict):
        if isinstance(parsed.get("data"), list):
            raw_list = parsed["data"]
        elif isinstance(parsed.get("models"), list):
            raw_list = parsed["models"]
    elif isinstance(parsed, list):
        raw_list = parsed

    preset_map = {item["id"]: item for item in preset_items}
    live_ids: list[str] = []
    seen: set[str] = set()
    for entry in raw_list:
        mid = ""
        display = ""
        if isinstance(entry, dict):
            mid = str(entry.get("id") or entry.get("name") or "").strip()
            display = str(entry.get("display_name") or "").strip()
        elif isinstance(entry, str):
            mid = entry.strip()
        if not mid or mid in seen:
            continue
        # 兼容 Gemini 等返回的 "models/xxx" 前缀
        if mid.startswith("models/") and prov == "gemini":
            mid = mid[len("models/") :]
        seen.add(mid)
        live_ids.append(mid)

    live_ids.sort()
    live_items: list[dict[str, str]] = []
    for mid in live_ids:
        if mid in preset_map:
            live_items.append(
                {
                    "id": mid,
                    "label": preset_map[mid]["label"],
                    "tag": preset_map[mid].get("tag") or "实时",
                    "source": "live",
                }
            )
        else:
            live_items.append(
                {
                    "id": mid,
                    "label": mid,
                    "tag": "实时",
                    "source": "live",
                }
            )

    # 将推荐预设中未出现在实时列表里的项追加在后，方便搜索
    extra_presets = [item for item in preset_items if item["id"] not in seen]
    merged = live_items + extra_presets
    return {
        "ok": True,
        "provider": prov,
        "fetched_live": True,
        "latency_ms": elapsed_ms,
        "models": merged,
        "live_count": len(live_items),
        "message": f"已从 {prov} 实时拉取 {len(live_items)} 个模型（{elapsed_ms} ms）。",
    }


def split_model_and_effort(model_spec: str) -> tuple[str, str | None]:
    """拆解带推理强度后缀的模型标识（如 gpt-6.2-sol@medium -> ('gpt-6.2-sol', 'medium')）。"""
    raw = (model_spec or "").strip()
    if "@" in raw:
        base_m, eff = raw.rsplit("@", 1)
        eff_low = eff.strip().lower()
        if base_m.strip() and eff_low in ("none", "minimal", "low", "medium", "high", "xhigh", "max"):
            return base_m.strip(), eff_low
    return raw, None


def call_llm_chat(
    db_path: str | os.PathLike[str],
    sys_prompt: str,
    user_prompt: str,
    *,
    target_engine: str = "auto",
    provider: str | None = None,
    model: str | None = None,
    base_url: str | None = None,
    api_key: str = "",
    max_output_tokens: int = 1200,
    timeout_sec: float = 45.0,
    stream_progress: bool = False,
) -> dict[str, Any]:
    """受预算、离线锁与域名白名单保护的通用对话调用，支持本机 Ollama 与 10 家云端供应商（含 Anthropic 原生接口）。"""
    cfg = load_model_budget_config(db_path)
    engine = (target_engine or "auto").strip().lower()

    if cfg["mode"] == "offline" and engine != "local_only":
        return {
            "ok": False,
            "content": "",
            "engine_used": "offline",
            "model_used": "",
            "tokens": 0,
            "cost_cny": 0.0,
            "error": "offline_mode_locked",
            "message": "当前处于仅纯离线模式，已硬性拦截模型调用（零费用、不联网）。",
        }

    if engine == "local_only":
        return {
            "ok": False,
            "content": "",
            "engine_used": "local_only",
            "model_used": "",
            "tokens": 0,
            "cost_cny": 0.0,
            "error": "local_only_requested",
            "message": "已选择纯本地汇总模式，不调用大模型。",
        }

    # 解析目标引擎
    if engine == "auto":
        if cfg["cloud"].get("enabled", False) and (api_key or "").strip():
            engine = "cloud"
        else:
            engine = "ollama"

    if engine == "ollama":
        if os.environ.get("PDM_DISABLE_OLLAMA", "").strip() == "1":
            return {
                "ok": False,
                "content": "",
                "engine_used": "ollama",
                "model_used": "",
                "tokens": 0,
                "cost_cny": 0.0,
                "error": "ollama_disabled_by_env",
                "message": "当前环境已禁用本地 Ollama。",
            }
        ollama_cfg = cfg["ollama"]
        o_base = (base_url or ollama_cfg.get("base_url") or "http://127.0.0.1:11434").strip().rstrip("/")
        if not is_loopback_ollama_url(o_base):
            return {
                "ok": False,
                "content": "",
                "engine_used": "ollama",
                "model_used": "",
                "tokens": 0,
                "cost_cny": 0.0,
                "error": "ollama_non_loopback_blocked",
                "message": f"已拦截非本机回环 Ollama 地址：{o_base}",
            }
        o_model = (model or ollama_cfg.get("model") or "qwen3:8b").strip()
        think = bool(ollama_cfg.get("think", False))
        keep_raw = str(ollama_cfg.get("keep_alive", "0")).strip()
        keep_alive: int | str = 0 if keep_raw == "0" else keep_raw
        body = {
            "model": o_model,
            "stream": False,
            "think": think,
            "keep_alive": keep_alive,
            "options": {"temperature": 0.2, "num_predict": max_output_tokens},
            "messages": [
                {"role": "system", "content": sys_prompt},
                {"role": "user", "content": _sanitize_cloud_snippet(user_prompt, max_len=len(user_prompt))},
            ],
        }
        req = urllib_request.Request(
            f"{o_base}/api/chat",
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            opener = _safe_opener(disable_proxy=True)
            with opener.open(req, timeout=timeout_sec) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
        except Exception as exc:
            return {
                "ok": False,
                "content": "",
                "engine_used": "ollama",
                "model_used": o_model,
                "tokens": 0,
                "cost_cny": 0.0,
                "error": str(exc),
                "message": f"调用本机 Ollama（{o_model}）失败：{exc}",
            }
        content = str(((data.get("message") or {}).get("content")) or "").strip()
        if "</think>" in content:
            content = content.split("</think>", 1)[-1].strip()
        tokens = int(data.get("prompt_eval_count") or 0) + int(data.get("eval_count") or 0)
        if tokens <= 0:
            tokens = max(120, (len(sys_prompt) + len(user_prompt) + len(content)) // 2)
        stats = load_usage_stats(db_path)
        stats["local_calls"] += 1
        stats["local_tokens"] += tokens
        stats["last_call_cost_cny"] = 0.0
        save_usage_stats(db_path, stats)
        return {
            "ok": True,
            "content": content,
            "engine_used": "ollama",
            "provider_used": "ollama",
            "model_used": o_model,
            "tokens": tokens,
            "cost_cny": 0.0,
            "usage": stats,
            "error": None,
            "message": f"已使用本机 Ollama（{o_model}）生成，零云端费用。",
        }

    # 云端受控调用
    cloud_cfg = cfg["cloud"]
    if not cloud_cfg.get("enabled", False):
        return {
            "ok": False,
            "content": "",
            "engine_used": "cloud",
            "model_used": "",
            "tokens": 0,
            "cost_cny": 0.0,
            "error": "cloud_disabled",
            "message": "云端模型总开关未开启：请先在「模型预算」页显式启用云端模型，或切换为「本机 Ollama / 纯本地汇总」。",
        }
    prov = (provider or cloud_cfg.get("provider") or "deepseek").strip().lower()
    if prov not in CLOUD_PROVIDER_PRESETS:
        prov = "custom"
    preset = CLOUD_PROVIDER_PRESETS[prov]
    c_base = (base_url or (cloud_cfg.get("base_url") if prov == cloud_cfg.get("provider") else preset["default_base_url"]) or preset["default_base_url"]).strip().rstrip("/")
    c_model_raw = (model or (cloud_cfg.get("model") if prov == cloud_cfg.get("provider") else preset["default_model"]) or preset["default_model"]).strip()
    if prov == "deepseek" and c_model_raw == "deepseek-flash-low":
        c_model_raw = "deepseek-flash@low"
    c_model, reasoning_effort = split_model_and_effort(c_model_raw)

    if not is_trusted_cloud_url(prov, c_base):
        return {
            "ok": False,
            "content": "",
            "engine_used": "cloud",
            "provider_used": prov,
            "model_used": c_model,
            "tokens": 0,
            "cost_cny": 0.0,
            "error": "untrusted_cloud_host_blocked",
            "message": f"已拦截不可信云端地址（{c_base}）：{prov} 密钥仅允许发往官方 HTTPS 域名。",
        }

    key = (api_key or "").strip()
    if not key:
        return {
            "ok": False,
            "content": "",
            "engine_used": "cloud",
            "provider_used": prov,
            "model_used": c_model,
            "tokens": 0,
            "cost_cny": 0.0,
            "error": "api_key_missing",
            "message": f"尚未配置 {prov} 的 API Key：请先在「模型预算」页保存该服务商的钥匙串密钥。",
        }

    # 按完整提示词预检预算（使用当前选中供应商的单价，严格遵守单次/每日/每月上限）
    # 思考模型的 API max_tokens 上限放宽以避免半路截断，但事前预算预检按期望回复量（封顶 2000）估算，
    # 真实回包后仍无条件按实际 total_tokens 据实入账。
    est_output_for_budget = min(max(int(max_output_tokens), 128), 2000)
    est_tokens = estimate_prompt_tokens(sys_prompt, user_prompt, max_output_tokens=est_output_for_budget)
    est_cost = estimate_cloud_call_cost(prov, est_tokens)
    pre_guard = evaluate_budget_guard(
        db_path,
        estimated_tokens=est_tokens,
        override_cost_cny=est_cost,
        record_on_allow=False,
    )
    # 若用户临时切换了其他已保存 Key 的供应商，cfg.cloud.api_key_configured 可能是针对默认供应商的，
    # 只有当 reason 不是 api_key_missing（因为这里已经校验过 key 非空）才拦截
    if pre_guard["intercepted"] and pre_guard.get("reason") != "api_key_missing":
        return {
            "ok": False,
            "content": "",
            "engine_used": "cloud",
            "provider_used": prov,
            "model_used": c_model,
            "tokens": 0,
            "cost_cny": 0.0,
            "budget_guard": pre_guard,
            "usage": pre_guard.get("usage"),
            "error": pre_guard.get("reason") or "budget_blocked",
            "message": str(pre_guard.get("message") or "超出预算上限，已强制拦截云端调用。"),
        }

    api_style = preset.get("api_style", "openai")
    if api_style == "anthropic":
        url = c_base if c_base.endswith("/messages") else f"{c_base}/messages"
        body = {
            "model": c_model,
            "max_tokens": max(max_output_tokens, 2048),
            "temperature": 0.2,
            "system": sys_prompt,
            "messages": [{"role": "user", "content": _sanitize_cloud_snippet(user_prompt, max_len=len(user_prompt))}],
        }
        if reasoning_effort:
            body["output_config"] = {"effort": reasoning_effort}
        headers = {
            "Content-Type": "application/json",
            "x-api-key": key,
            "anthropic-version": "2023-06-01",
        }
    else:
        url = c_base if c_base.endswith("/chat/completions") else f"{c_base}/chat/completions"
        # 思考模型（如 DeepSeek V4.1/V4-Pro、GPT-6、Gemini 4）的内部 reasoning token 会计入 max_tokens，
        # 给足输出上限（16384）防止思考耗尽导致正文写到一半被截断；模型写完即停，回包后按真实 tokens 据实入账。
        effective_max_tokens = max(max_output_tokens, 16384) if reasoning_effort and reasoning_effort != "none" else max(max_output_tokens, 4096)
        body: dict[str, Any] = {
            "model": c_model,
            "max_tokens": effective_max_tokens,
            "messages": [
                {"role": "system", "content": sys_prompt},
                {"role": "user", "content": _sanitize_cloud_snippet(user_prompt, max_len=len(user_prompt))},
            ],
        }
        if not reasoning_effort or reasoning_effort == "none":
            body["temperature"] = 0.2
        if reasoning_effort:
            body["reasoning_effort"] = reasoning_effort
            if prov == "deepseek" and reasoning_effort == "none":
                body["thinking"] = {"type": "disabled"}
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {key}",
        }

    req = urllib_request.Request(
        url,
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    started_ts = time.monotonic()
    thinking_text = ""
    content = ""
    tokens = 0

    def _emit_stream(phase: str, delta: str = "", thinking_chars: int = 0, content_chars: int = 0) -> None:
        if not stream_progress:
            return
        import sys
        evt = {
            "phase": phase,
            "delta": delta,
            "thinking_chars": thinking_chars,
            "content_chars": content_chars,
            "elapsed_sec": round(time.monotonic() - started_ts, 1),
        }
        try:
            sys.stderr.write("__PDM_STREAM__:" + json.dumps(evt, ensure_ascii=False) + "\n")
            sys.stderr.flush()
        except Exception:
            pass

    if stream_progress and api_style != "anthropic":
        stream_body = dict(body)
        stream_body["stream"] = True
        stream_body["stream_options"] = {"include_usage": True}
        stream_req = urllib_request.Request(
            url,
            data=json.dumps(stream_body, ensure_ascii=False).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        _emit_stream("connecting")
        try:
            opener = _safe_opener(disable_proxy=False)
            with opener.open(stream_req, timeout=timeout_sec) as resp:
                think_parts: list[str] = []
                content_parts: list[str] = []
                think_len = 0
                content_len = 0
                last_emit_ts = 0.0
                pending_think = ""
                pending_content = ""
                for raw_line in resp:
                    line = raw_line.decode("utf-8", errors="replace").strip()
                    if not line or not line.startswith("data:"):
                        continue
                    data_str = line[5:].strip()
                    if data_str == "[DONE]":
                        break
                    try:
                        chunk = json.loads(data_str)
                    except json.JSONDecodeError:
                        continue
                    u_obj = chunk.get("usage")
                    if isinstance(u_obj, dict) and u_obj.get("total_tokens"):
                        tokens = int(u_obj.get("total_tokens") or 0)
                    choices = chunk.get("choices") or []
                    if not choices:
                        continue
                    delta_obj = (choices[0] or {}).get("delta") or {}
                    r_piece = str(delta_obj.get("reasoning_content") or "")
                    c_piece = str(delta_obj.get("content") or "")
                    now = time.monotonic()
                    if r_piece:
                        think_parts.append(r_piece)
                        think_len += len(r_piece)
                        pending_think += r_piece
                        if now - last_emit_ts >= 0.25:
                            _emit_stream("thinking", pending_think, think_len, content_len)
                            pending_think = ""
                            last_emit_ts = now
                    if c_piece:
                        if pending_think:
                            _emit_stream("thinking", pending_think, think_len, content_len)
                            pending_think = ""
                        content_parts.append(c_piece)
                        content_len += len(c_piece)
                        pending_content += c_piece
                        if now - last_emit_ts >= 0.25:
                            _emit_stream("content", pending_content, think_len, content_len)
                            pending_content = ""
                            last_emit_ts = now
                if pending_think:
                    _emit_stream("thinking", pending_think, think_len, content_len)
                if pending_content:
                    _emit_stream("content", pending_content, think_len, content_len)
                thinking_text = "".join(think_parts).strip()
                content = "".join(content_parts).strip()
                if not content and thinking_text:
                    content = thinking_text
                if tokens <= 0:
                    tokens = max(est_tokens, (len(sys_prompt) + len(user_prompt) + len(thinking_text) + len(content)) // 2)
                _emit_stream("done", "", len(thinking_text), len(content))
        except Exception as exc:
            return {
                "ok": False,
                "content": "",
                "thinking": "",
                "engine_used": "cloud",
                "provider_used": prov,
                "model_used": c_model,
                "tokens": 0,
                "cost_cny": 0.0,
                "error": str(exc),
                "message": f"调用云端 {prov}（{c_model}）失败：{exc}",
            }
    else:
        _emit_stream("connecting")
        try:
            opener = _safe_opener(disable_proxy=False)
            with opener.open(req, timeout=timeout_sec) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
        except Exception as exc:
            return {
                "ok": False,
                "content": "",
                "thinking": "",
                "engine_used": "cloud",
                "provider_used": prov,
                "model_used": c_model,
                "tokens": 0,
                "cost_cny": 0.0,
                "error": str(exc),
                "message": f"调用云端 {prov}（{c_model}）失败：{exc}",
            }

        if api_style == "anthropic":
            blocks = data.get("content") or []
            parts = [str(b.get("text") or "") for b in blocks if isinstance(b, dict) and b.get("type") == "text"]
            t_parts = [str(b.get("thinking") or "") for b in blocks if isinstance(b, dict) and b.get("type") == "thinking"]
            thinking_text = "\n".join(t_parts).strip()
            content = "\n".join(parts).strip()
            usage_obj = data.get("usage") or {}
            tokens = int(usage_obj.get("input_tokens") or 0) + int(usage_obj.get("output_tokens") or 0) or est_tokens
        else:
            choices = data.get("choices") or []
            msg_obj = ((choices[0] or {}).get("message") or {}) if choices else {}
            thinking_text = str(msg_obj.get("reasoning_content") or "").strip()
            content = str(msg_obj.get("content") or "").strip()
            if not content and thinking_text:
                # 兜底：部分思考模型在输出上限偏紧时仅返回 reasoning_content，绝不丢弃已付费内容
                content = thinking_text
            usage_obj = data.get("usage") or {}
            tokens = int(usage_obj.get("total_tokens") or 0) or est_tokens
        _emit_stream("done", "", len(thinking_text), len(content))

    recorded = record_cloud_usage(db_path, prov, tokens)
    return {
        "ok": True,
        "content": content,
        "thinking": thinking_text,
        "elapsed_sec": round(time.monotonic() - started_ts, 1),
        "engine_used": "cloud",
        "provider_used": prov,
        "model_used": c_model,
        "tokens": tokens,
        "cost_cny": recorded["actual_cost_cny"],
        "usage": recorded["usage"],
        "error": None,
        "message": f"已使用云端 {prov} / {c_model} 生成（{tokens} tokens · 实耗 ¥{recorded['actual_cost_cny']:.4f} · 用时 {time.monotonic() - started_ts:.1f}s）。",
    }


# MARK: - MCP 只读共享配置（统一复用 collector.py 的 SQLite 真实 mcp_config 持久化）


def default_mcp_config() -> dict[str, Any]:
    import collector

    return collector.default_mcp_config()


def normalize_mcp_config(raw: dict[str, Any] | None) -> dict[str, Any]:
    import collector

    return collector.normalize_mcp_config(raw)


def load_mcp_config(db_path: str | os.PathLike[str]) -> dict[str, Any]:
    import collector

    return collector.load_mcp_config(db_path)


def save_mcp_config(
    db_path: str | os.PathLike[str],
    incoming: dict[str, Any],
) -> dict[str, Any]:
    import collector

    return collector.save_mcp_config(db_path, incoming)


def build_mcp_client_snippets(
    *,
    python_path: str,
    bridge_script_path: str,
    db_path: str,
    mcp_config: dict[str, Any],
) -> dict[str, Any]:
    """根据当前只读白名单生成指向真实 mcp_server.py 的启动命令与各主流客户端 JSON 配置片段。"""
    backend_dir = str(Path(bridge_script_path).resolve().parent) if bridge_script_path else ""
    mcp_entry = str((Path(backend_dir) / "mcp_server.py").resolve()) if backend_dir else "mcp_server.py"
    resolved_db = str(Path(os.path.expanduser(db_path)).resolve()) if db_path else ""
    allowed = list(mcp_config.get("allowed_projects", []))

    # 客户端 JSON 配置直接指向真实 mcp_server.py，实时读取 SQLite mcp_config 白名单
    server_args: list[str] = [
        mcp_entry,
        "--db",
        resolved_db,
        "--read-only",
    ]
    cmd_args: list[str] = list(server_args)
    for proj in allowed:
        cmd_args.extend(["--allow-project", proj])

    shell_parts = [python_path or "/usr/bin/python3", "-B"] + cmd_args
    quoted_parts = [f'"{p}"' if (" " in p or not p.isascii()) else p for p in shell_parts]
    start_command = " ".join(quoted_parts)

    server_entry = {
        "command": python_path or "/usr/bin/python3",
        "args": server_args,
        "env": {
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONIOENCODING": "utf-8",
            "PDM_MCP_READ_ONLY": "1",
        },
    }

    generic_json = json.dumps(
        {"mcpServers": {"personal-digital-memory": server_entry}},
        ensure_ascii=False,
        indent=2,
    )
    codex_json = json.dumps(
        {
            "mcp_servers": {
                "personal-digital-memory": {
                    "command": server_entry["command"],
                    "args": server_entry["args"],
                    "env": server_entry["env"],
                }
            }
        },
        ensure_ascii=False,
        indent=2,
    )

    return {
        "start_command": start_command,
        "generic_json": generic_json,
        "antigravity_json": generic_json,
        "claude_code_json": generic_json,
        "codex_json": codex_json,
    }
