# M6-C 常驻资源监控、隐私安全全项审计与云代理延迟实测报告

- 实测时间：`2026-12-29T19:43:52Z`
- 运行环境：`macOS-27.4-arm64-arm-64bit` · Python `3.9.6`
- 原生 `.app` 实机进程采样：`已纳入联合采样`（`.app` 静态体积 `2.56 MB`）

## 一、常驻资源与磁盘去重实测摘要

| 监控维度 | 实测指标 | 目标 / 达标判定 |
| --- | --- | --- |
| 空闲常驻 CPU（60s / 61 点） | 平均 `0.0%` · P95 `0.0%` · 峰值 `0.0%` | 目标 `< 1%` → **达标** |
| 空闲常驻内存 RSS | 平均 `221.85 MB` · 峰值 `222.45 MB`（MCP 守护 `23.31 MB` + 原生 App `198.54 MB`） | 目标 `< 500 MB` → **达标** |
| 活动期峰值（20 次检索 + 3 轮快照） | 峰值 CPU `20.4%` · 峰值 RSS `240.92 MB` | 检索 P50 `4.24 ms` / P95 `10.656 ms` |
| 索引与去重仓库（5 文档 × 5 版 = 25 版，`restic`） | 原始 `824.68 KB` → 去重仓 `122.34 KB` · SQLite `80.0 KB` | 去重压缩比 **`6.741x`**（节省 `85.16%`） |
| 纯离线与本地运行费用 | 调用 `0` 次 · 费用 **`¥0.00`** | 目标 `¥0.00` → **达标** |

## 二、隐私与安全边界全项审计清单（7 / 7 自动化实测）

| 序号 | 审计项 | 实测结论 | 核心证据摘要 |
| --- | --- | --- | --- |
| 1 | 默认不录屏、不扫全盘 | **通过 (PASS)** | `{"scanned_source_files": 39, "screen_capture_api_hits": [], "default_watch_enabled": false, "default_authorized_dirs": [], "empty_dir_sca...` |
| 2 | 离线与零预算零外发 | **通过 (PASS)** | `{"default_cloud_enabled": false, "offline_mode_cloud_blocked": true, "offline_reason": "offline_mode_locked", "zero_budget_blocked": true...` |
| 3 | Ollama 回环锁死与 keep_alive=0 | **通过 (PASS)** | `{"default_ollama_url": "http://127.0.0.1:11434", "default_keep_alive": "0", "loopback_urls_allowed": true, "external_urls_rejected": true...` |
| 4 | 云端密钥不落明文 SQLite 与日志 | **通过 (PASS)** | `{"cloud_config_stripped_or_rejected_sensitive_keys": true, "sqlite_binary_scan_leak_count": 0, "sanitized_log_leak_count": 0, "sanitized_...` |
| 5 | 采集与上传白名单彻底隔离 | **通过 (PASS)** | `{"captured_local_versions": 2, "default_cloud_off_and_empty_whitelist": true, "unauthorized_dir_enqueue_rejected": true, "authorized_dir_...` |
| 6 | 未校验禁止释放热副本与冷数据安全取回 | **通过 (PASS)** | `{"upload_ok": true, "unverified_release_blocked": true, "unverified_block_reason": "云端快照尚未通过完整性与回读校验（verified=False），坚决拒绝释放本地热副本！请先执行 ver...` |
| 7 | MCP 只读、项目隔离与实时撤权 | **通过 (PASS)** | `{"exposed_tools": ["memory_get_evidence", "memory_list_projects", "memory_search", "memory_timeline"], "all_tools_readonly_annotations": ...` |

## 三、云归档本地元数据缓存代理（cloud_proxy）延迟优化实测

- 工具版本：`restic 0.20.0 compiled with go1.27.4 on darwin/arm64` + `rclone v1.76.1`（每组 5 轮真实 `local_rclone` 仓库复测）

| 操作类型 | 无代理冷启动直连平均耗时 | 启用 `cloud_proxy` 平均耗时 | 延迟降幅 / 加速比 | SHA-256 校验 |
| --- | --- | --- | --- | --- |
| 快照元数据查询 (`snapshots`) | `720.27 ms` | `694.07 ms` | 降低 `3.64%` (`1.04x`) | N/A |
| 冷数据按需取回 (`dump`) | `731.31 ms` | `739.61 ms` | 降低 `-1.13%` (`0.99x`) | **100% 通过** |
