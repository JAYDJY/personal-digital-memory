import { useState, useEffect } from "react";
import { invoke } from "@tauri-apps/api/core";
import "./storage.css";
type Props = {
  api: (action: string, fields?: any) => Promise<any>;
  cloud: boolean;
  policyOnly?: boolean;
  initialVersion?: string;
};
const providers: Record<string, string> = {
  gdrive_rclone: "Google Drive",
  baidu: "百度网盘",
  quark: "夸克网盘",
};
const time = (value: string) => new Date(value).toLocaleString("zh-CN");
export default function Storage({
  api,
  cloud,
  initialVersion,
  policyOnly = false,
}: Props) {
  const [s, S] = useState<any>(),
    [cfg, C] = useState<any>(),
    [list, L] = useState<any>(),
    [rows, R] = useState<any[]>([]),
    [path, P] = useState(""),
    [preview, V] = useState(""),
    [msg, M] = useState(""),
    [busy, B] = useState(false),
    [all, A] = useState(false),
    [offset, O] = useState(0),
    [key, K] = useState(""),
    [secret, H] = useState(""),
    [left, D] = useState("");
  const [query, setQuery] = useState(""),
    [tier, setTier] = useState(""),
    [hits, setHits] = useState<any[] | null>(null);
  const [prog, setProg] = useState<any>({ counts: {}, current: [] }),
    [current, setCurrent] = useState(false),
    [visual, setVisual] = useState<any>(null),
    [split, setSplit] = useState(false);
  const call = (op: string, p: any = {}) => api("storage", { ...p, op });
  async function load(o = offset, show = all) {
    const a = await call("state");
    S(a);
    C(cloud ? a.cloud : a.config);
    const l = await call(
      cloud ? "list_cloud_archives" : "list_versioned_files",
      { offset: o, active_only: !show },
    );
    L(l);
    O(o);
    if (cloud) setProg(await call("progress"));
    if (path && !cloud)
      R((await call("list_file_versions", { file_path: path })).versions);
  }
  async function task(fn: () => Promise<any>, refresh = true) {
    B(true);
    M("");
    try {
      const r = await fn();
      if (r)
        M(
          r.message ||
            r.restored_path ||
            r.reason ||
            (r.ok === false ? "操作未完成，请检查授权与网络" : "操作完成"),
        );
      if (refresh) await load();
    } catch (e) {
      M(String(e));
    } finally {
      B(false);
    }
  }
  useEffect(() => {
    task(async () => {
      await load(0);
      if (initialVersion && !cloud) {
        const r = await call("preview_file_version", {
          version_id: initialVersion,
        });
        setVisual({ ...r, version_id: initialVersion });
        V(r.preview || r.message || "没有可预览内容");
        requestAnimationFrame(() =>
          document
            .querySelector(".storage-preview")
            ?.scrollIntoView({ block: "center" }),
        );
      }
    }, false);
  }, [cloud]);
  useEffect(() => {
    if (!cloud || !s?.cloud.enabled || policyOnly) return;
    let active = true,
      running = false;
    const timer = setInterval(async () => {
      if (running) return;
      running = true;
      try {
        const x = await call("progress");
        if (!active) return;
        setProg(x);
        if (JSON.stringify(x.counts) !== JSON.stringify(prog.counts)) {
          const l = await call("list_cloud_archives", { offset });
          if (active) L(l);
        }
      } catch {
        if (active) M("进度刷新失败，请手动刷新");
      } finally {
        running = false;
      }
    }, 5000);
    return () => {
      active = false;
      clearInterval(timer);
    };
  }, [cloud, s?.cloud.enabled, offset, JSON.stringify(prog.counts)]);
  const c = prog.counts,
    remaining = (c.queued || 0) + (c.uploading || 0),
    done = c.completed || 0,
    failed = c.failed || 0;
  async function batch() {
    const start = await call("progress");
    const total = (start.counts.queued || 0) + (start.counts.uploading || 0);
    let result;
    for (let i = 0; i < total; i++) {
      result = await call("upload");
      setProg(await call("progress"));
      if (!result.uploaded_count || !result.remaining_queued) break;
    }
    return result || { message: "当前没有待上传任务" };
  }
  function set(k: string, v: any) {
    C({ ...cfg, [k]: v });
  }
  function dir(k: string, title: string) {
    const add = (p: string) => set(k, Array.from(new Set([...cfg[k], p])));
    return (
      <div>
        <div className="row storage-directory-head">
          <strong>{title}</strong>
          <button
            onClick={async () => {
              const p = await invoke<string | null>("choose");
              if (p) add(p);
            }}
          >
            ＋ 添加目录
          </button>
          {k === "authorized_dirs" &&
            Object.entries(s.shortcuts || {}).map(([label, p]) => (
              <button
                key={label}
                title={String(p)}
                onClick={() => add(String(p))}
              >
                ＋ {label}
              </button>
            ))}
        </div>
        {cfg[k].map((p: string) => (
          <div className="row storage-directory-item" key={p}>
            <span className="grow">{p}</span>
            <button
              onClick={() =>
                set(
                  k,
                  cfg[k].filter((x: string) => x !== p),
                )
              }
            >
              移除
            </button>
          </div>
        ))}
      </div>
    );
  }
  function check(k: string, label: string) {
    return (
      <label className="storage-check">
        <input
          type="checkbox"
          checked={!!cfg[k]}
          onChange={(e) => set(k, e.target.checked)}
        />
        {label}
      </label>
    );
  }
  function action(label: string, op: string, args: any = {}, warning = "") {
    return (
      <button className="storage-action"
        onClick={() => {
          if (warning && !window.confirm(warning)) return;
          task(async () => {
            if (args.pick) {
              const destination = await invoke<string | null>("choose");
              if (!destination) return;
              args = { ...args, destination };
            }
            const r = await call(op, { ...args, confirm: !!warning });
            if (op === "diff_file_versions" || op === "preview_file_version") {
              setVisual({ ...r, ...args });
              setSplit(false);
              V(r.preview || r.unified_diff || JSON.stringify(r, null, 2));
              return;
            }
            if (op === "verify_version_repo") {
              setVisual(null);
              V(JSON.stringify(r, null, 2));
            }
            return r;
          }, !["diff_file_versions", "preview_file_version", "test"].includes(op));
        }}
      >
        {label}
      </button>
    );
  }
  const next = () => task(() => load(offset + 100), false);
  return (
    <section
      className={`pdm-storage ${cloud ? "storage-cloud" : "storage-history"} ${
        policyOnly ? "storage-policy" : ""
      }`}
    >
      {!cloud && !policyOnly ? (
        <header className="storage-history-toolbar" aria-label="文件历史工具栏">
          <div className="storage-breadcrumb">
            <span>工作台</span><i>/</i><strong>文件历史</strong>
          </div>
          <div className="storage-filter-set">
            <button className="storage-filter" type="button">
              <strong>当前监听目录</strong><span>⌄</span>
            </button>
            <button className="storage-filter" type="button">
              <strong>全部文档</strong><span>⌄</span>
            </button>
            <span className="storage-filter storage-filter-folder">
              {s?.config?.authorized_dirs?.length || 0} 个目录已监听
            </span>
          </div>
          <div className="storage-toolbar-right">
            <label className="storage-search">
              <span aria-hidden="true">⌕</span>
              <input
                aria-label="筛选文件名或正文"
                placeholder="筛选文件名或正文…"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
              />
            </label>
            <span className="storage-watch-state">
              <i className={s?.config?.enabled ? "is-live" : ""} />
              {s?.config?.enabled ? "实时监听中" : "监听已暂停"}
            </span>
            {action("立即快照", "scan")}
          </div>
        </header>
      ) : (
        <div className="storage-page-heading">
          <div>
            <span className="storage-eyebrow">PERSONAL DIGITAL MEMORY</span>
            <h1>{cloud ? "云归档" : "云归档策略"}</h1>
            <p>仅归档已授权范围中的历史快照。连接网盘后可按策略保存与恢复。</p>
          </div>
          <span className="storage-heading-mark" aria-hidden="true">☁</span>
        </div>
      )}
      {!cloud && !policyOnly && (
        <p className="storage-history-caption">
          按目录追踪文档变化，按批次创建本地快照。历史版本不会随原件变化。
        </p>
      )}
      {s && !policyOnly && (
        <div className="box storage-summary-box">
          <div className="row storage-summary-head">
            <strong>{s.summary?.total_versions || 0} 个历史版本</strong>
            <span className="grow">
              本地占用{" "}
              {((s.summary?.local_used_bytes || 0) / 1048576).toFixed(2)} MB ·
              已释放 {((s.summary?.freed_bytes || 0) / 1048576).toFixed(2)} MB
            </span>
            <button disabled={busy} onClick={() => task(() => load(), false)}>
              刷新
            </button>
            {cloud ? (
              <button
                onClick={async () => {
                  try {
                    setProg(await call("pause", { paused: !prog.paused }));
                  } catch (err) {
                    M(String(err));
                  }
                }}
              >
                {prog.paused ? "恢复队列" : "暂停队列"}
              </button>
            ) : (
              <button
                disabled={!s.config.authorized_dirs.length}
                onClick={() =>
                  task(() => call("watch", { enabled: !s.config.enabled }))
                }
              >
                {s.config.enabled ? "暂停建档" : "恢复建档"}
              </button>
            )}
          </div>
          {cloud && (
            <>
              <progress
                className="storage-progress"
                aria-label="队列完成进度"
                value={done}
                max={Math.max(1, done + remaining + failed)}
              />
              <p className="storage-progress-copy">
                {prog.paused ? "已暂停后续上传 · " : ""}累计完成 {done} · 排队{" "}
                {c.queued || 0} · 上传中 {c.uploading || 0} · 失败 {failed}
              </p>
              {prog.current.map((x: any, i: number) => (
                <p className="storage-progress-copy" key={i}>
                  {providers[x.provider]} · {x.name}
                </p>
              ))}
            </>
          )}
        </div>
      )}
      {cloud && s && (
        <div className="storage-provider-grid" aria-label="云端连接状态">
          {Object.entries(providers).map(([provider, label]) => {
            const authorized =
              provider === "quark"
                ? !!s.quark?.authorized
                : provider === "baidu"
                  ? !!s.baidu?.authorized
                  : !!s.google;
            const active = cfg?.sync_targets?.includes(provider);
            return (
              <article className={`storage-provider-card ${authorized ? "is-ready" : ""}`} key={provider}>
                <div className={`storage-provider-icon storage-provider-${provider}`} aria-hidden="true">
                  {provider === "baidu" ? "度" : provider === "quark" ? "夸" : "G"}
                </div>
                <div className="storage-provider-copy">
                  <strong>{label}</strong>
                  <span>{authorized ? "已连接" : "等待授权"}</span>
                </div>
                <span className={`storage-provider-pill ${authorized ? "is-ready" : ""}`}>
                  {active ? "同步中" : authorized ? "可用" : "未连接"}
                </span>
              </article>
            );
          })}
        </div>
      )}
      {(busy || msg) && (
        <div role="status" className="box storage-status-box">
          {busy ? "正在处理，请稍候…" : msg}
        </div>
      )}
      {!s && !busy && (
        <button className="storage-action" onClick={() => task(() => load(), false)}>
          重新加载
        </button>
      )}
      {s && cfg && (
        <fieldset className="storage-fieldset" disabled={busy}>
          <div className={`box storage-config-card ${cloud ? "storage-cloud-config" : "storage-history-config"}`}>
            {cloud ? (
              <>
                <div className="row storage-provider-head">
                  <strong>网盘授权</strong>
                  <select
                    value={cfg.provider}
                    onChange={(e) => {
                      const provider = e.target.value;
                      C({
                        ...cfg,
                        provider,
                        remote_path:
                          cfg.provider_settings?.[provider]?.remote_path ||
                          "PersonalDigitalMemory/restic_repo",
                      });
                      K("");
                      H("");
                    }}
                  >
                    {Object.entries(providers).map(([k, v]) => (
                      <option value={k} key={k}>
                        {v}
                      </option>
                    ))}
                  </select>
                  <span>
                    {(
                      cfg.provider === "quark"
                        ? s.quark.authorized
                        : cfg.provider === "baidu"
                          ? s.baidu.authorized
                          : s.google
                    )
                      ? "已授权"
                      : "待授权"}
                  </span>
                </div>
                <div className="row storage-provider-actions">
                  {cfg.provider === "gdrive_rclone" ? (
                    action("浏览器授权", "google")
                  ) : (
                    <>
                      {cfg.provider === "baidu" && (
                        <input
                          placeholder="App Key"
                          value={key}
                          onChange={(e) => K(e.target.value)}
                        />
                      )}
                      <input
                        type="password"
                        autoComplete="off"
                        placeholder={
                          cfg.provider === "baidu"
                            ? "Secret Key"
                            : "夸克网盘 Cookie"
                        }
                        value={secret}
                        onChange={(e) => H(e.target.value)}
                      />
                      <button
                        disabled={!secret}
                        onClick={() =>
                          task(async () => {
                            const a =
                              cfg.provider === "baidu"
                                ? call("authorize_baidu_netdisk", {
                                    app_key: key,
                                    secret_key: secret,
                                  })
                                : call("configure_quark_netdisk", {
                                    cookie: secret,
                                  });
                            H("");
                            K("");
                            return a;
                          })
                        }
                      >
                        验证并授权
                      </button>
                      {cfg.provider === "quark" &&
                        action(
                          "清除授权",
                          "clear_quark_auth",
                          {},
                          "确认清除夸克授权？",
                        )}
                    </>
                  )}
                </div>
                <label className="storage-field-label">
                  远端目录
                  <input
                    value={cfg.remote_path}
                    onChange={(e) => set("remote_path", e.target.value)}
                  />
                </label>
                <div className="row storage-check-group">
                  同步到{" "}
                  {Object.entries(providers).map(([k, v]) => (
                    <label className="storage-check" key={k}>
                      <input
                        type="checkbox"
                        checked={cfg.sync_targets.includes(k)}
                        onChange={(e) =>
                          set(
                            "sync_targets",
                            e.target.checked
                              ? [...cfg.sync_targets, k]
                              : cfg.sync_targets.filter((x: string) => x !== k),
                          )
                        }
                      />
                      {v}
                    </label>
                  ))}
                </div>
                {dir("allowed_upload_dirs", "允许上传的目录")}
                <details className="storage-details">
                  <summary>
                    按项目授权 · 仅该项目目录直属文件（已选{" "}
                    {cfg.allowed_upload_projects.length} 项）
                  </summary>
                  {!s.projects.length && <p>请先在文件历史中创建快照。</p>}
                  {Array.from(
                    new Set<string>([
                      ...s.projects,
                      ...cfg.allowed_upload_projects,
                    ]),
                  ).map((project) => (
                    <label className="row storage-check" key={project}>
                      <input
                        type="checkbox"
                        checked={cfg.allowed_upload_projects.includes(project)}
                        onChange={(e) =>
                          set(
                            "allowed_upload_projects",
                            e.target.checked
                              ? [...cfg.allowed_upload_projects, project]
                              : cfg.allowed_upload_projects.filter(
                                  (p: string) => p !== project,
                                ),
                          )
                        }
                      />
                      {project}
                    </label>
                  ))}
                </details>
                <div className="row storage-check-group">
                  {check("enabled", "自动归档")}
                  {check("only_on_ac_power", "仅插电上传")}
                  {check("pause_on_low_battery", "低电量暂停")}阈值 %
                  <input
                    type="number"
                    value={cfg.low_battery_threshold}
                    onChange={(e) =>
                      set("low_battery_threshold", +e.target.value)
                    }
                  />
                </div>
              </>
            ) : (
              <>
                <div className="row storage-repository-head">
                  <strong>
                    {s.backend === "restic"
                      ? "Restic 加密仓库"
                      : "本地内容仓库"}
                  </strong>{" "}
                  {s.tracked_files} 个文件 · {s.total_versions} 个版本
                </div>
                {dir("authorized_dirs", "跟踪目录")}
                {dir("excluded_dirs", "排除目录")}
                <div className="row storage-check-group">
                  {check("enabled", "自动快照")}
                  {check("include_code_files", "包含代码")}大小上限 MB
                  <input
                    type="number"
                    value={cfg.max_file_size_mb}
                    onChange={(e) => set("max_file_size_mb", +e.target.value)}
                  />
                </div>
                <details className="storage-details">
                  <summary>文件类型</summary>
                    <div className="row storage-check-group">
                    {s.default_extensions.map((ext: string) => (
                      <label className="storage-check" key={ext}>
                        <input
                          type="checkbox"
                          checked={cfg.allowed_extensions.includes(ext)}
                          onChange={(e) =>
                            set(
                              "allowed_extensions",
                              e.target.checked
                                ? [...cfg.allowed_extensions, ext]
                                : cfg.allowed_extensions.filter(
                                    (x: string) => x !== ext,
                                  ),
                            )
                          }
                        />
                        {ext}
                      </label>
                    ))}
                  </div>
                </details>
              </>
            )}
            <button
              className="primary storage-save-button"
              onClick={() => task(() => call(cloud ? "cloud" : "watch", cfg))}
            >
              保存{cloud ? "归档策略" : "跟踪设置"}
            </button>
          </div>
          {!policyOnly && (
            <>
              {" "}
              <div className="row storage-quick-actions">
                {cloud ? (
                  <>
                    {action("测试已保存网盘", "test")}
                    {action("批量入队", "enqueue_whitelisted_versions")}
                    <button
                      disabled={prog.paused || !s.cloud.enabled}
                      onClick={() => task(batch)}
                    >
                      立即同步队列
                    </button>
                    待上传 {list?.queued_count || 0} 项
                  </>
                ) : (
                  <>
                    {action("立即快照", "scan")}
                    {action("校验仓库", "verify_version_repo")}
                    {action(
                      "清理未跟踪索引",
                      "prune_untracked_versions",
                      {},
                      "移除全部未跟踪文件的历史索引？此操作不可撤销。",
                    )}
                    <label>
                      <input
                        type="checkbox"
                        checked={all}
                        onChange={(e) => {
                          A(e.target.checked);
                          task(() => load(0, e.target.checked), false);
                        }}
                      />
                      全部历史
                    </label>
                  </>
                )}
              </div>
              <details className="box storage-search-details">
                <summary>查找历史版本 · 本地与云端</summary>
                <div className="row">
                  <input
                    placeholder="文件名或版本号"
                    value={query}
                    onChange={(e) => setQuery(e.target.value)}
                  />
                  <label>
                    <input
                      type="checkbox"
                      checked={current}
                      onChange={(e) => {
                        setCurrent(e.target.checked);
                        setHits(null);
                      }}
                    />
                    仅当前授权范围
                  </label>
                  <select
                    value={tier}
                    onChange={(e) => setTier(e.target.value)}
                  >
                    <option value="">全部</option>
                    <option value="hot_local">本地</option>
                    <option value="synced_both">双端</option>
                    <option value="cold_cloud">仅云端</option>
                  </select>
                  <button
                    onClick={() =>
                      task(
                        async () =>
                          setHits(
                            (
                              await call("search_tiered_versions", {
                                query,
                                tier,
                                current,
                                cloud,
                              })
                            ).items,
                          ),
                        false,
                      )
                    }
                  >
                    查找
                  </button>
                </div>
                {hits?.length === 0 && <p>未命中历史版本</p>}
                {hits?.map((x) => (
                  <div className="row" key={x.version_id}>
                    {x.file_name} · v{x.version_num} · {x.size_display}
                    {x.needs_cloud_retrieve
                      ? action("取回副本", "retrieve_cloud_version", {
                          version_id: x.version_id,
                        })
                      : action("预览", "preview_file_version", {
                          version_id: x.version_id,
                        })}
                  </div>
                ))}
              </details>
              {cloud && list?.queue?.length > 0 && (
                <details className="storage-queue-details">
                  <summary>任务详情</summary>
                  {list.queue.map((x: any) => (
                    <p key={x.queue_id}>
                      {x.file_path} ·{" "}
                      {providers[x.target_provider] || x.target_provider} ·{" "}
                      {x.status} {x.reason}
                    </p>
                  ))}
                </details>
              )}
              {cloud
                ? list?.archives?.map((x: any) => {
                    const p = { version_id: x.version_id };
                    return (
                      <div className="box storage-archive-card" key={x.version_id}>
                        <strong>
                          {x.file_name} · v{x.version_num}
                        </strong>
                        <p>{x.file_path}</p>
                        {x.remote_providers
                          .map((k: string) => providers[k])
                          .join(" + ")}{" "}
                        · {x.verified ? "已校验" : "待校验"} ·{" "}
                        {x.local_released ? "仅云端" : "本地与云端"}
                        <div className="row storage-archive-actions">
                          {x.remote_providers.map((k: string) => (
                            <span key={k}>
                              {action(
                                (x.provider_checks[k] ? "✓ " : "") +
                                  "校验 " +
                                  providers[k],
                                "verify_cloud_archive",
                                { ...p, provider: k },
                              )}
                            </span>
                          ))}
                          {action("另存到…", "retrieve_cloud_version", {
                            ...p,
                            pick: true,
                          })}
                          {action("取回副本", "retrieve_cloud_version", p)}
                          {x.local_released
                            ? action(
                                "恢复到本地仓库",
                                "rehydrate_cloud_version",
                                p,
                              )
                            : action(
                                "释放热副本",
                                "release_local_copy",
                                p,
                                "重新校验云端后释放本地快照副本？不删除原文件。",
                              )}
                        </div>
                      </div>
                    );
                  })
                : (
                    <div className="storage-history-grid">
                      <div className="storage-history-list">
                        <div className="storage-history-list-head">
                          <strong>文档历史</strong>
                          <span>{list?.files?.length || 0} 个文档</span>
                        </div>
                        <div className="storage-history-list-scroll">
                          {list?.files?.map((x: any) => (
                            <article
                              className={`box storage-file-card ${x.file_path === path ? "is-selected" : ""}`}
                              key={x.file_path}
                            >
                              <button
                                className="file-link"
                                onClick={() =>
                                  task(async () => {
                                    R(
                                      (
                                        await call("list_file_versions", {
                                          file_path: x.file_path,
                                        })
                                      ).versions,
                                    );
                                    P(x.file_path);
                                    D("");
                                  }, false)
                                }
                              >
                                <span className="storage-file-icon" aria-hidden="true">▤</span>
                                <span className="storage-file-name">{x.file_name}</span>
                                <span className="storage-file-version">v{x.version_count}</span>
                              </button>
                              <p>{x.file_path}</p>
                              <div className="storage-file-badges">
                                <span>本地热仓</span>
                                {x.remote_providers?.length ? (
                                  <span className="is-cloud">
                                    {x.remote_providers.map((provider: string) => providers[provider] || provider).join(" + ")}
                                  </span>
                                ) : x.version_count > 1 ? (
                                  <span className="is-cloud">历史快照</span>
                                ) : null}
                                {String(x.file_name).includes("微信") && <span className="is-wechat">微信文档</span>}
                              </div>
                            </article>
                          ))}
                        </div>
                      </div>
                      <section className="storage-paper" aria-label="文档预览与版本差异">
                        <header className="storage-paper-head">
                          <div className="storage-paper-title">
                            <span className="storage-paper-kicker">DOCUMENT HISTORY</span>
                            <h2>{path ? path.split(/[\\/]/).pop() : "选择一个文档"}</h2>
                            <p>{path || "从左侧列表选择文档以查看版本时间轴"}</p>
                          </div>
                          <div className="storage-paper-segmented" role="tablist" aria-label="文档视图">
                            <button className={!visual?.unified_diff ? "is-active" : ""} type="button">原版预览</button>
                            <button className={visual?.unified_diff ? "is-active" : ""} type="button">版本差异</button>
                            <button type="button">历史时间轴</button>
                          </div>
                        </header>
                        <div className="storage-paper-body">
                          {path ? (
                            <>
                              <div className="storage-paper-note">
                                <span className="storage-note-mark">✦</span>
                                <span>本地热仓 · {rows.length} 个可恢复版本</span>
                              </div>
                              <h3>版本变更与来源</h3>
                              <p className="storage-paper-lead">保留原文版本和变更依据，让每一次判断都能回到来源。</p>
                              <div className="storage-paper-rule" />
                              <div className="storage-version-stack">
                                {rows.length ? rows.map((r: any, i: number) => {
                                  const p = { version_id: r.version_id };
                                  return (
                                    <article className={`storage-paper-version ${i === 0 ? "is-current" : ""}`} key={r.version_id}>
                                      <div className="storage-paper-version-rail"><span>{String(r.version_num).padStart(2, "0")}</span></div>
                                      <div className="storage-paper-version-main">
                                        <div className="storage-paper-version-heading">
                                          <strong>版本 v{r.version_num}</strong>
                                          <time>{time(r.captured_at)}</time>
                                        </div>
                                        <p>{r.gap_detected ? "检测到版本缺口，请先校验仓库。" : "已保存于本地热仓，可安全预览或恢复。"}</p>
                                        <div className="storage-paper-version-actions">
                                          <label className="storage-check storage-baseline">
                                            <input type="radio" name="baseline" checked={left === r.version_id} onChange={() => D(r.version_id)} />
                                            基准
                                          </label>
                                          {action("预览", "preview_file_version", p)}
                                          {(left ? left !== r.version_id : rows[i + 1]) && action("对比", "diff_file_versions", { old_version_id: left || rows[i + 1]?.version_id, new_version_id: r.version_id })}
                                          {action("另存副本", "restore_file_version", p)}
                                          {action("另存到…", "restore_file_version", { ...p, pick: true })}
                                          {action("定位原件", "reveal", p)}
                                          {action("覆盖", "restore_file_version", { ...p, mode: "overwrite" }, "将先备份当前文件，确认覆盖原件？")}
                                        </div>
                                      </div>
                                    </article>
                                  );
                                }) : <p className="storage-paper-empty">选择左侧文档后，这里会显示它的版本时间轴。</p>}
                              </div>
                            </>
                          ) : (
                            <div className="storage-paper-empty storage-paper-empty-large">
                              <span className="storage-empty-icon">▤</span>
                              <strong>选择一个文档开始查看</strong>
                              <p>文档预览、版本差异和恢复操作会在这里呈现。</p>
                            </div>
                          )}
                        </div>
                        <footer className="storage-paper-footer">
                          <span>版本时间轴</span>
                          <div className="storage-timeline">
                            {(rows.length ? rows.slice(0, 4) : []).map((r: any, i: number) => (
                              <span className={`storage-timeline-node ${i === 0 ? "is-current" : ""}`} key={r.version_id}>
                                <i />
                                <b>v{r.version_num}</b>
                                <em>{i === 0 ? "当前" : time(r.captured_at)}</em>
                              </span>
                            ))}
                          </div>
                        </footer>
                      </section>
                    </div>
                  )}
              {list && !list.total && (
                <p>暂无{cloud ? "归档" : "文件快照"}。</p>
              )}
              {list && list.total > 100 && (
                <div className="row storage-pagination">
                  <button
                    disabled={!offset}
                    onClick={() => task(() => load(offset - 100), false)}
                  >
                    上一页
                  </button>
                  <button disabled={offset + 100 >= list.total} onClick={next}>
                    下一页
                  </button>
                </div>
              )}
            </>
          )}{" "}
          {preview && (
            <div className="storage-preview box" role="dialog" aria-label="版本预览">
              <div className="row storage-tools">
                <strong className="grow">
                  {visual?.filename || "版本详情"}{" "}
                  {visual?.truncated ? " · 已截断" : ""}
                </strong>
                {visual?.image && (
                  <>
                    <span>
                      {visual.page + 1} / {visual.pages}
                    </span>
                    {visual.page > 0 &&
                      action("上一页", "preview_file_version", {
                        version_id: visual.version_id,
                        page: visual.page - 1,
                      })}
                    {visual.page + 1 < visual.pages &&
                      action("下一页", "preview_file_version", {
                        version_id: visual.version_id,
                        page: visual.page + 1,
                      })}
                    <button className="storage-action" onClick={() => setSplit(!split)}>
                      {split ? "原版预览" : "纯文本"}
                    </button>
                  </>
                )}
                {visual?.unified_diff && (
                  <button className="storage-action" onClick={() => setSplit(!split)}>
                    {split ? "合并" : "并排"}
                  </button>
                )}
                <button className="storage-action storage-close"
                  onClick={() => {
                    V("");
                    setVisual(null);
                  }}
                >
                  关闭
                </button>
              </div>
              {visual?.warning && <p>{visual.warning}</p>}
              {visual?.image && !split ? (
                <img
                  className="storage-sheet"
                  src={visual.image}
                  alt="历史版本 PDF 页面"
                />
              ) : visual?.unified_diff ? (
                <div className={split ? "storage-pair" : ""}>
                  {(split ? ["旧版", "新版"] : ["差异"]).map((t) => (
                    <div key={t}>
                      <strong>{t}</strong>
                      <pre>
                        {preview
                          .split("\n")
                          .filter(
                            (line) =>
                              t === "差异" ||
                              !line.startsWith(t === "旧版" ? "+" : "-"),
                          )
                          .map((line, i) => (
                            <span
                              key={i}
                              className={
                                line.startsWith("+")
                                  ? "plus"
                                  : line.startsWith("-")
                                    ? "minus"
                                    : ""
                              }
                            >
                              {line + "\n"}
                            </span>
                          ))}
                      </pre>
                    </div>
                  ))}
                </div>
              ) : (
                <pre>{preview}</pre>
              )}
            </div>
          )}
        </fieldset>
      )}
    </section>
  );
}
