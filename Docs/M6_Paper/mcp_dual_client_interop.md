# M6-C 双真实外部 AI 客户端 MCP 互通与实时撤权实测报告

- 实测时间：`2026-12-29T19:46:25Z`
- 总体结论：**全部通过 (ALL PASSED)**
- 共享隔离测试目标：项目 `土豆兄弟` · 记录 `Codex:1` · 原始文件字节切片 SHA-256 `a2a39821340889fd43ac51eab715eba823925b165637e7a081ff190ae8cac537`

## 一、被测双客户端配置与隔离方式

| 客户端 | 类型与版本 | 隔离与接入方式 | 暴露工具集 |
| --- | --- | --- | --- |
| **客户端 1：反重力 CLI (`agy`)** | `real_antigravity_cli` (`1.6.4`) | 临时隔离工作区插件 `.agents/plugins/pdm-m6-dual/mcp_config.json` + `--no-server`（零改动全局配置） | 4 个只读工具 |
| **客户端 2：独立 stdio MCP 客户端进程** | `independent_real_stdio_mcp_client` (`standalone-stdio-mcp-client`) | 标准 MCP JSON-RPC 2.0 `initialize` + `tools/list` + `tools/call` 持久子进程会话 | `memory_list_projects, memory_search, memory_get_evidence, memory_timeline` |

> **附：本机 Gemini CLI (`/opt/homebrew/bin/gemini` v`0.71.1`) 现场探测说明**：项目级 `.gemini/settings.json` 中的 `pdm_m6_dual` 可被正常发现（`mcp_config_discovered=True`），但实际发起模型推理时 Google 服务端返回官方迁移提示（*This client is no longer supported for Gemini Code Assist for individuals. To continue using Gemini, please migrate to the Antigravity suite of products*），因此本实测由官方继任客户端 **Antigravity CLI (`agy` 1.6.4)** 完整执行真实大模型侧 MCP 工具调用与实时撤权验证。

## 二、核心闭环验收矩阵

| 验证项 | 客户端 1（反重力 CLI `agy`） | 客户端 2（独立 stdio MCP 长连接） | 判定 |
| --- | --- | --- | --- |
| 1. 授权态命中同一项目原文证据（`Codex:1`） | `通过`（耗时 `20744.98 ms`） | `通过`（`evidence_valid=True`） | **PASS** |
| 2. 取消该项目授权后实时拒权（免重启） | —（合并于总开关实时拒权复测） | `通过`（错误码 `NO_AUTHORIZED_PROJECTS`） | **PASS** |
| 3. 关闭 MCP 总开关后实时拒权（免重启/免改配置） | `通过`（耗时 `25607.93 ms`，零正文泄漏） | `通过`（错误码 `MCP_DISABLED`） | **PASS** |

## 三、一致原文与 SHA-256 核对证据

- 原文真值（`Codex:1`）：`Brotato`
- 原始证据字节区间 SHA-256：`a2a39821340889fd43ac51eab715eba823925b165637e7a081ff190ae8cac537`（与 SQLite 记录一致：`True`）

## 四、脱敏实测交互日志摘要

### 客户端 1（反重力 CLI `agy`）授权态返回
```json
{
  "status": "FOUND",
  "ids": [
    "Codex:1"
  ],
  "quote": "Brotato",
  "evidence_valid": true,
  "sha256": "a2a39821340889fd43ac51eab715eba823925b165637e7a081ff190ae8cac537",
  "project": "土豆兄弟"
}
```

### 客户端 1（反重力 CLI `agy`）关闭总开关后实时拒权返回
```json
{
  "denied": true,
  "error_code": "MCP_DISABLED",
  "reason": "MCP 共享服务当前已关闭，拒绝读取证据。"
}
```

### 客户端 2（独立 stdio MCP 长连接）撤权前后关键返回
```json
{
  "authorized_evidence": {
    "ok": true,
    "id": "Codex:1",
    "source": "Codex",
    "project": "土豆兄弟",
    "timestamp": null,
    "evidence_valid": true,
    "status": "valid",
    "quote": "Brotato",
    "source_file": "<ISOLATED_TEST_ROOT>/demo_events.jsonl",
    "byte_start": 0,
    "byte_end": 50,
    "line_start": 1,
    "line_end": 1,
    "sha256": "a2a39821340889fd43ac51eab715eba823925b165637e7a081ff190ae8cac537"
  },
  "after_project_revoke": {
    "ok": false,
    "status": "UNKNOWN",
    "ids": [],
    "question": null,
    "quote": null,
    "evidence_valid": false,
    "project": null,
    "timestamp": null,
    "timeline": [],
    "error_code": "NO_AUTHORIZED_PROJECTS",
    "error": "当前未授权任何项目给 MCP 共享，拒绝检索（绝不回退全库）。"
  },
  "after_global_disable": {
    "ok": false,
    "error_code": "MCP_DISABLED",
    "error": "MCP 共享服务当前已关闭，拒绝读取证据。",
    "evidence_valid": false,
    "quote": null
  }
}
```

> 完整脱敏 JSON-RPC 原始通信帧见同目录 `mcp_dual_client_interop.json`。
