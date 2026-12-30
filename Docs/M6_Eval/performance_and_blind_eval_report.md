# M6-B 万级记录检索性能优化、系统时效性压测与独立盲测总报告

## 1. 评估概述与实验环境

本报告基于 M5 最终封板基线 `PersonalDigitalMemory-M5-src.zip`（SHA-256：`1a49462dec960fac96f5b83ccf02406a1f470c2cd82e0c6918e5823db197729f`），面向“个人数字记忆系统（PersonalDigitalMemory）”在万级记录规模下的本地检索延迟瓶颈开展系统优化、可复现阶梯压测、版本引擎耗时测量、M5 真机云归档端到端时效性复盘以及 45 题独立盲测回归评估。

- **测试平台**：`macOS-27.4-arm64-arm-64bit-Mach-O`（Apple Silicon）
- **运行环境**：Python `3.14.5` · SQLite `3.54.1`（原生内置 FTS5 `trigram` 分词器）
- **检索模式**：纯离线无模型（`PDM_DISABLE_OLLAMA=1`，`pinyin_backend=builtin_stdlib`，`fuzzy_backend=builtin_stdlib`）
- **数据隔离原则**：全部阶梯压测（1,000 / 5,000 / 10,000 条）与盲测均在 `tempfile.TemporaryDirectory` 隔离临时目录中独立建库执行，绝不触碰用户真实数据库。
- **原始数据附件**：
  - 性能阶梯压测 JSON：`Docs/M6_Eval/perf_metrics.json`
  - 性能阶梯压测 CSV：`Docs/M6_Eval/perf_metrics.csv`
  - 45 题独立盲测 JSON：`Docs/M6_Eval/blind_eval_metrics.json`

---

## 2. 万级记录检索性能瓶颈诊断与优化架构

### 2.1 瓶颈定位
在 M5 基线实现中，`Backend/offline.py` 的常规查询入口 `query()` 每次调用均执行 `_load_event_rows()`，对 SQLite `events` 表执行无条件全表扫描 `SELECT ... FROM events` + `fetchall()`，将全部记录构造为 Python 字典列表后整体传入 `smart_search.resolve()`：
1. **全表 I/O 与反序列化开销**：在 10,000 条记录下，单次查询需全量构造 10,000 个字典对象；
2. **重复元数据处理**：`smart_search._search_detailed()` 对全部记录逐条执行来源归一化、项目路径解析与时间戳解析；
3. **无命中查询退化严重**：当查询属于拼音、错字或不存在项目（`UNKNOWN`）时，Tier-1 全量扫描无果后触发 Tier-2 对全部 10,000 条记录执行汉字转拼音与编辑距离匹配，导致 P95 延迟飙升至 **2,623.65 ms**（Max 达 **2,973.51 ms**）。

### 2.2 优化方案（零回归、语义 100% 等价）
1. **SQLite B-Tree 索引与 FTS5 `trigram` 预筛选虚拟表**（`Backend/collector.py`、`Backend/offline.py`）：
   - 在 `events` 表补充 `idx_events_source` 与 `idx_events_id` 索引（配合既有 `idx_events_project_ts` 与主键 `(source, id)`）；
   - 按需构建并自动维护 `events_fts_v1`（`USING fts5(content_norm, pinyin_full, pinyin_init, phonetic_fuzzy, tokenize='trigram')`），预计算并索引每条记录的规范化文本与汉字全拼/首字母/平翘舌近音键；
   - 通过 `events_fts_meta` 同步态标记实现 **O(1)** 索引新鲜度检查（< 0.1 ms），新增记录走 **O(Δ)** 尾部增量写入，并挂接 `AFTER DELETE` / `AFTER UPDATE` 触发器自动失效变更行；遇到只读数据库文件时静默降级至全表路径，保持 100% 向后兼容。
2. **查询解析同源与两阶段候选集裁剪**（`Backend/smart_search.py`、`Backend/offline.py`）：
   - 抽象 `smart_search.parse_query_plan()` 使 SQL 预筛选层与 `resolve()` 精排层共享同一套 ID/来源/时间意图/同义词/版本号解析规则；
   - **Tier-1 预筛**：ID 过滤直走 `idx_events_id`；>=3 字符关键词与同义词直走 FTS5 `content_norm` 短语/多词 `AND` 检索（跨字段无空格连写采用首尾 3-gram 锚点召回），1–2 字符短词走 SQLite C 层 `instr()`；
   - **Tier-2 预筛**：仅当 Tier-1 预筛经 `resolve()` 未命中时触发，使用 FTS5 `pinyin_full`、`pinyin_init`、`phonetic_fuzzy` 与 3-gram `BM25` Top-150 裁剪候选集；
   - **安全裁决不变**：裁剪后的候选集仍全部交由 `smart_search.resolve()` 执行精确评分、冲突 `ASK` 判定与防正文泄露，以及 `collector.trace_event()` 执行实时原始文件字节偏移与 SHA-256 校验。
3. **`smart_search.py` 常规内存路径微优化**：
   - `_build_source_groups()` 对原始来源字符串先去重再归一化；
   - `_search_detailed()` 将 `extract_row_timestamp()` 延迟至命中或进入 Tier-2/3 时按需执行，消除未命中行的正则时间解析开销。

---

## 3. 万级记录阶梯性能压测结果

使用 `Backend/bench_m6_performance.py` 在 1,000 / 5,000 / 10,000 条合成多源记录上，采用同一套 24 类标准化查询（覆盖精确中文、自然口语、中英别名、显式 ID、来源限定、多来源冲突 `ASK`、拼音全拼/首字母、中文同音错字、英文拼写错字、不存在项目 `UNKNOWN`）进行优化前（`use_fts_index=False`）与优化后（`use_fts_index=True`）同库对照压测。

### 3.1 总体阶梯性能对照表

| 记录规模 (N) | 导入吞吐 (条/秒) | 索引构建耗时 (ms) | 含索引库大小 (KB) | 优化前 P50 (ms) | 优化后 P50 (ms) | P50 加速比 | 优化前 P95 (ms) | 优化后 P95 (ms) | P95 加速比 | 优化后 P99 / Max (ms) | 结果等价校验 |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :---: |
| **1,000** | 113,601.4 | 92.14 | 2,940.0 | 72.83 | **0.82** | **88.81x** | 249.58 | **29.94** | **8.34x** | 35.38 / 35.50 | 100% 一致 |
| **5,000** | 134,859.3 | 549.41 | 15,892.0 | 417.72 | **1.19** | **351.91x** | 1,435.36 | **36.91** | **38.89x** | 44.41 / 45.11 | 100% 一致 |
| **10,000** | 117,779.2 | 1,018.07 | 30,124.0 | 871.59 | **1.21** | **722.12x** | 2,623.65 | **35.57** | **73.75x** | 44.75 / 45.52 | 100% 一致 |

> **目标达成结论**：在 **10,000 条记录**规模下，优化后稳态检索延迟 **P50 = 1.21 ms**（目标 `< 50 ms`）、**P95 = 35.57 ms**（目标 `< 120 ms`）、**Max = 45.52 ms**，较优化前分别实现 **722.12x**（P50）与 **73.75x**（P95）加速，且全量 24 类查询与全表扫描基线结果 **100% 语义等价**。

### 3.2 10,000 条记录分项查询类型延迟对比（P50）

| 查询类型 | 示例查询 | 优化前 P50 (ms) | 优化后 P50 (ms) | 加速比 |
| :--- | :--- | ---: | ---: | ---: |
| 精确中文 (`exact_zh`) | 深林气象站 / 极光渲染器 | 866.82 | **1.02** | **849.83x** |
| 自然口语 (`exact_nl`) | 帮我找一下星海编年史的记录 | 864.28 | **1.15** | **751.55x** |
| 中英别名 (`bilingual`) | 游戏AI迭代 / SolarAtlas | 822.14 | **1.39** | **589.77x** |
| 显式 ID (`id_exact`) | Codex:t01 | 21.79 | **1.96** | **11.14x** |
| 来源限定 (`source_scoped`) | 反重力里的蓝鲸引擎 | 549.82 | **1.01** | **546.00x** |
| 多来源冲突 (`conflict_ask`) | 蓝鲸引擎 / 云端账本 | 792.87 | **1.17** | **679.99x** |
| 拼音全拼 (`pinyin_full`) | shenlinqixiangzhan | 1,941.42 | **35.29** | **55.02x** |
| 拼音首字母 (`pinyin_init`) | slqxz / qhny | 1,609.91 | **1.36** | **1,187.25x** |
| 中文同音错字 (`typo_zh`) | 深林气像站 / 青禾农义 | 2,812.93 | **1.37** | **2,059.24x** |
| 英文拼写错字 (`typo_en`) | SolraAtlas | 2,157.46 | **1.25** | **1,728.74x** |
| 不存在项目 (`unknown`) | 量子雷达计划 / liangzileida | 2,397.54 | **1.07** | **2,232.35x** |

*注：`pinyin_full`（长全拼串）因触发 3-gram 拼写容错候选集（最多 150 条）在 Python 端做音节滑窗比对，耗时约 `35.29 ms`，仍远低于 `120 ms` 的 P95 目标。*

### 3.3 版本快照捕获与差异对比耗时

在隔离目录上对 80 段 Markdown 论文草稿执行 `A -> B -> C` 三版连续快照捕获（`local_cas` 内容寻址后端）与 20 次跨版本结构化差异对比（`version_diff.diff_file_versions`）：

| 操作 | 样本数 | P50 (ms) | P95 (ms) | P99 (ms) | Max (ms) | 说明 |
| :--- | ---: | ---: | ---: | ---: | ---: | :--- |
| 版本快照捕获 (`scan_file_versions`) | 3 | **1.223** | 1.387 | 1.401 | 1.405 | 含文件扫描、SHA-256 去重与 SQLite 记录写入 |
| 版本差异对比 (`diff_file_versions`) | 20 | **0.227** | 0.368 | 2.302 | 2.785 | A->B / B->C 结构化行级 Diff（+16 / -16 行） |

---

## 4. M5 真机 Google Drive 端到端时效性优化与架构权衡

在 M5 阶段真实接入 Google Drive（Restic 0.20.0 + Rclone 1.76.1）时，早期冷启动直连模式存在单次操作 10~15 秒的交互卡顿。通过引入本机常驻元数据缓存代理 `Backend/cloud_proxy.py` 以及 `Backend/cloud_archive.py` 中的只读 `--no-lock` 与免重复复查策略，端到端时效性取得数量级改善：

| 真机端到端操作 | 优化前耗时 | 优化后耗时 | 提速倍率 | 核心优化机制 |
| :--- | :---: | :---: | :---: | :--- |
| **安全释放本地热副本** (`release_local_hot_copy`) | ~10.0s | **0.906s** | **~11.0x** | 已通过完整回读 SHA-256 校验（`verified=1`）的版本免重复远端 `snapshots` 往返，纯本地释放并保留 SQLite 索引 |
| **云端同步回本地** (`sync_from_cloud` / `restore`) | ~12–15s | **2.247s** | **~6.0x** | `cloud_proxy.py` 复用 HTTP/2 连接与只读元数据内存缓存 + 只读 `--no-lock` 免远程建锁/删锁 |
| **另存为按需取回** (`retrieve_from_cloud`) | ~10–14s | **1.543s** | **~7–9x** | 元数据缓存命中 + 单次 `--no-lock restore` 直取 `/data/*` 并实时校验 SHA-256，省去冷启动 OAuth/TLS 与前置 `snapshots` 握手 |

### 关键架构权衡（Trade-offs）

1. **本机常驻元数据缓存代理（`cloud_proxy.py`）的安全性与一致性权衡**
   - **设计取舍**：每次冷启动 `rclone serve restic --stdio` 需耗费 8~12 秒完成进程拉起、OAuth/TLS 握手、Google Drive 目录 ID 解析与元数据拉取。`cloud_proxy.py` 仅监听 `127.0.0.1` 随机端口，托管单个长驻 `rclone serve restic` 并在内存中缓存体积极小（合计 < 50 KB）且内容寻址的只读元数据（`/config`、`/keys/*`、`/index/*`、`/snapshots/*`）。
   - **安全不变量**：代理**绝不缓存 `/data/*` 与 `/locks/*`**，确保每次按需取回与同步均 100% 从远端拉取真实密文块并逐字节校验 SHA-256；任何 `POST`/`PUT`/`DELETE` 写请求到达时立即清空整个元数据缓存，杜绝脏读。
   - **资源权衡**：活跃期间驻留单个轻量守护进程换取 6~9 倍交互加速；通过 `IDLE_TIMEOUT_SECONDS = 1800`（30 分钟无请求自动退出）与 `atexit`/`SIGTERM` 钩子清理子进程，避免长期常驻内存泄漏或僵尸进程。

2. **只读 `--no-lock` 与释放阶段免重复复查的并发与可靠性权衡**
   - **`--no-lock` 只读取回**：Restic 默认操作会在远端 `locks/` 目录执行建锁与删锁两次云盘写操作（在 Google Drive 上不仅耗时数秒，还易触发云盘删锁回收站干扰）。在纯只读 `restore` 与 `snapshots` 查询中使用 `--no-lock`，结合本地缓存，将网络往返压至单次数据拉取；代价是架构上需避免在远端执行破坏性 `prune` 的同一时刻并发只读取回（个人单机单写多读场景下完全可控）。
   - **免重复复查释放**：将“远端存在性 + 真实回读 SHA-256 逐字节校验”作为强门禁前置到 `verify_cloud_archive` 阶段；`release_local_hot_copy` 严格校验数据库中的 `verified == 1`、`verified_at` 非空与 `cloud_snapshot_id` 有效，未通过校验坚决拒绝释放，已通过校验则不再重复发起耗时的远端 `snapshots` 往返，直接执行本地 `restic forget` / `local_cas` 清理并永久保留 SQLite 索引（将释放耗时从 ~10.0s 降至 0.906s）。

---

## 5. 45 题 M3 独立盲测总评（纯离线无模型，客观实测）

在引入 FTS5 预筛选优化后，重新运行 `Backend/blind_eval_m3.py`（239 条全新合成多源语料，全量经真实文件导入 SQLite 与 SHA-256 校验，45 题覆盖精确口语、拼音、错字、语义边界、中英跨语、路径召回、多来源冲突、篡改/删除拒答、不存在项目拒答）：

| 核心指标 | 优化前（M5 基线） | 优化后（M6-B FTS5） | 分子/分母 | 说明 |
| :--- | :---: | :---: | :---: | :--- |
| **有效覆盖率** | 82.14% | **82.14%** | 23 / 28 | 应答 `FOUND` 题精准命中且通过 SHA-256 原文校验（零降级） |
| **冲突澄清率** | 83.33% | **83.33%** | 5 / 6 | 多来源冲突题严格返回 `ASK` 且不泄露正文 |
| **篡改拒答率** | 100.00% | **100.00%** | 5 / 5 | 原文篡改或删除题严格返回 `UNKNOWN` 且 `evidence_valid=False` |
| **错误直答率** | **0.00%** | **0.00%** | **0 / 45** | **严守 0.00% 绝对红线**（零胡猜、零错 ID、零冲突直答、零篡改放行） |
| 不存在项目拒答率（附） | 100.00% | **100.00%** | 6 / 6 | 不存在项目正确返回 `UNKNOWN` |
| 盲测库检索延迟 P50 | 35.83 ms | **0.69 ms** | — | P50 延迟下降 **51.9x**（含首查建索引 P95 = 28.08 ms，Max = 29.62 ms） |

### 客观局限与未命中边界（共 6 题，严禁虚报）
- `T07`（「大棚种西红柿怎么浇水」->「青禾农艺 番茄苗期滴灌」）、`T08`（「屋顶光伏发电预测」->「SolarAtlas」）：纯离线无模型下的语义泛化/未预设跨语边界，系统保守返回 `UNKNOWN` 不瞎猜，开启本机 Ollama 向量召回可补齐。
- `P03`（`chenguangkafeiguan`）、`P04`（`jgxrq`）、`F05`（`mozhupaiban`）、`C02`（`lanjingyinqing`）：内置纯标准库拼音表未收录部分中低频字（如「晨」「咖」「啡」「渲」「墨」「鲸」），安装可选 `pypinyin` 扩展即可自动覆盖。

---

## 6. 自动化回归测试与复现指南

新增 `Backend/test_m6_performance.py`（5 项自动化测试），覆盖：
1. 10,000 条记录检索延迟红线（断言 `P50 < 50ms`、`P95 < 120ms`）+ 多来源冲突 `ASK` + 篡改原文实时 SHA-256 拒答；
2. 新增 / 删除 / 更新记录后的 FTS5 索引增量同步与触发器失效机制；
3. 未建索引的只读数据库自动优雅回退；
4. 1,000 条记录上优化前/后 24 类查询 100% 结果等价校验；
5. 45 题 M3 独立盲测零降级与错误直答率 `0.00%` 回归守护。

### 一键复现命令
```bash
# 1. 运行全量单元测试（原有 76 项 + 新增 M6-B 5 项 = 81 项）
cd Backend && python3 -m unittest discover -s . -p "test_*.py" -v

# 2. 运行 1,000 / 5,000 / 10,000 阶梯性能压测并导出 JSON + CSV
python3 Backend/bench_m6_performance.py \
  --json-out Docs/M6_Eval/perf_metrics.json \
  --csv-out Docs/M6_Eval/perf_metrics.csv

# 3. 运行 45 题独立盲测并导出 JSON
python3 Backend/blind_eval_m3.py \
  --json-out Docs/M6_Eval/blind_eval_metrics.json
```
