import { useEffect, useRef, useState } from "react";
import {
  Pause,
  Play,
  RefreshCw,
  Trash2,
  Settings2,
  NotebookPen,
  Save,
} from "lucide-react";
import "./activity.css";

type API = (action: string, fields?: any) => Promise<any>;
type Config = {
  paused: boolean;
  windows: boolean;
  clipboard: boolean;
  clipper: boolean;
  profiles: string[];
  allow: string[];
  exclude: string[];
  domains: string[];
  mode: string;
};
type Entry = {
  event_id: string;
  kind: string;
  source_app: string;
  project: string;
  content: string;
  title: string;
  occurred_at: string;
  url?: string;
  duration_sec?: number;
};
type Session = {
  session_id: string;
  headline: string;
  display_start: string;
  duration_minutes: number;
  item_count: number;
  ended_at: string;
  display_end: string;
  counts: Record<string, number>;
  items: (Entry & {
    display_time: string;
    snippet: string;
    source_table: string;
    kind_label: string;
  })[];
};
const kinds: Record<string, string> = {
  quick_note: "快速手记",
  web_clip: "网页剪藏",
  clipboard: "剪贴板",
  window_focus: "窗口",
  browser_visit: "浏览历史",
};
const parse = (s: string) =>
  s
    .split(/[,，;；\n]/)
    .map((t) => t.trim())
    .filter(Boolean);
export default function Activity({ api }: { api: API }) {
  const [cfg, setCfg] = useState<Config>(),
    [draft, setDraft] = useState<Config>(),
    [profiles, setProfiles] = useState<string[]>([]);
  const [query, Q] = useState(""),
    [kind, K] = useState(""),
    [days, D] = useState(7),
    [offset, O] = useState(0);
  const [rows, Rows] = useState<Entry[]>([]),
    [total, T] = useState(0),
    [flows, Flows] = useState<Session[]>([]);
  const [tab, Tab] = useState("记录"),
    [message, Msg] = useState(""),
    [busy, B] = useState(false),
    [confirm, Confirm] = useState(false);
  const [text, Text] = useState(""),
    [project, J] = useState("");
  const [title, Title] = useState(""),
    [flowType, FlowType] = useState(""),
    [flowIndex, FlowIndex] = useState(0);
  const [from, From] = useState(""),
    [to, To] = useState(""),
    [ascending, Ascending] = useState(false),
    [oldest, Oldest] = useState(false);
  const [apps, Apps] = useState<string[]>([]),
    [appSearch, AppSearch] = useState("");
  const [edits, Edits] = useState<Record<string, string>>({});
  const visible = flows.filter((f) => {
    const end = new Date(f.ended_at);
    const date = new Date(end.getTime() - end.getTimezoneOffset() * 60000)
      .toISOString()
      .slice(0, 10);
    return (!from || date >= from) && (!to || date <= to);
  });
  if (ascending) visible.reverse();
  const flow = visible[flowIndex] || visible[0];
  function copy(x: Entry) {
    task(async () => {
      const detail = x.content ? x : await call("full", { id: x.event_id });
      await navigator.clipboard.writeText(detail.content || detail.title);
      Msg("已复制到剪贴板");
    });
  }
  function link(x: Entry) {
    return (
      x.url &&
      /^https?:\/\//i.test(x.url) && (
        <button
          className="act-button act-link-button"
          title={x.url}
          onClick={() => task(() => call("open", { id: x.event_id }))}
        >
          打开网页
        </button>
      )
    );
  }
  function saveNote() {
    if (!text.trim()) return;
    task(async () => {
      const r = await call("note", { title, text, project });
      if (r.recorded) {
        Text("");
        Title("");
        Q("");
        K("");
        await load("记录", 0, "", days, "");
        Msg("手记已保存");
      } else
        Msg(
          r.deduplicated ? "近期已有相同手记" : "内容可能包含敏感信息，未保存",
        );
    });
  }
  const input = useRef<HTMLTextAreaElement>(null);
  const call = (op: string, args = {}) => api("activity", { op, ...args });
  async function task(fn: () => Promise<void>) {
    if (busy) return;
    B(true);
    Msg("");
    Confirm(false);
    try {
      await fn();
    } catch (e) {
      Msg(String(e));
    } finally {
      B(false);
    }
  }
  async function load(next = tab, off = 0, k = kind, d = days, q = query) {
    if (next === "采集设置") {
      setDraft(cfg);
      Edits({});
      return;
    }
    if (next === "工作流") {
      Flows((await call("sessions", { days: d, kind: flowType })).sessions);
      return;
    }
    const r = await call("list", { kind: k, days: d, query: q, offset: off });
    Rows(r.items);
    T(r.total);
    O(off);
  }
  async function reload() {
    const r = await call("state");
    setCfg(r.config);
    await load("记录");
  }
  useEffect(() => {
    task(reload);
    const focus = () => {
      setDraft(undefined);
      Tab("记录");
      Confirm(false);
      setTimeout(() => input.current?.focus(), 120);
    };
    window.addEventListener("pdm-note", focus);
    return () => window.removeEventListener("pdm-note", focus);
  }, []);
  const enabled =
    cfg &&
    !!(cfg.windows || cfg.clipper || cfg.clipboard || cfg.profiles.length);
  const lists = {
    allow: "应用白名单",
    exclude: "排除应用",
    domains: "排除域名",
  };
  return (
    <div className="pdm-activity">
      <div className="row act-heading">
        <div className="act-heading-copy">
          <p className="act-eyebrow">PROCESS MEMORY · LOCAL CAPTURE</p>
          <h1 className="grow">过程记忆</h1>
        </div>
        <span className="act-collection-state">
          {cfg?.paused
            ? "自动采集已暂停"
            : enabled
              ? "已授权自动采集"
              : "仅手动记录"}
        </span>
        <button
          className="act-button act-pause"
          disabled={busy || !cfg}
          onClick={() =>
            task(async () => {
              const r = await call("pause", { paused: !cfg?.paused });
              setCfg(r.config);
              if (draft) setDraft({ ...draft, paused: r.config.paused });
            })
          }
        >
          {cfg?.paused ? <Play /> : <Pause />}
          {cfg?.paused ? "恢复" : "暂停"}
        </button>
      </div>
      <div className="row tabs act-toolbar">
        {["记录", "工作流", "采集设置"].map((t) => (
          <button
            key={t}
            disabled={busy || !cfg}
            className={"act-tab " + (t === tab ? "active" : "")}
            onClick={() =>
              task(async () => {
                Tab(t);
                if (t !== "采集设置") setDraft(undefined);
                await load(t);
              })
            }
          >
            {t === "采集设置" && <Settings2 />}
            {t}
          </button>
        ))}
        <div className="grow" />
        {tab !== "采集设置" && (
          <>
            <select
              className="act-select act-range-select"
              aria-label="时间范围"
              disabled={busy}
              value={days}
              onChange={(e) => {
                const d = +e.target.value;
                D(d);
                task(() => load(tab, 0, kind, d));
              }}
            >
              {[1, 7, 30, 90, 0].map((d) => (
                <option key={d} value={d}>
                  {d ? "近 " + d + " 天" : "全部时间"}
                </option>
              ))}
            </select>
            <button
              className="act-button act-refresh"
              disabled={busy}
              onClick={() => task(() => (cfg ? load() : reload()))}
            >
              <RefreshCw />
              刷新
            </button>
          </>
        )}
      </div>
      {busy && <p className="act-live-message" role="status">正在处理…</p>}
      {message && <p className="act-live-message" role="status">{message}</p>}
      {tab === "记录" && (
        <>
          <div
            className="box act-note-card"
            onKeyDown={(e) => {
              if (e.nativeEvent.isComposing) return;
              if (e.key === "Enter" && e.ctrlKey) {
                e.preventDefault();
                saveNote();
              }
              if (e.key === "Escape") {
                Title("");
                Text("");
                input.current?.blur();
              }
            }}
          >
            <input
              className="note-title"
              placeholder="标题（可选，留空取正文首行）"
              aria-label="手记标题"
              maxLength={200}
              value={title}
              onChange={(e) => Title(e.target.value)}
            />
            <textarea
              aria-label="手记正文"
              ref={input}
              value={text}
              maxLength={20000}
              onChange={(e) => Text(e.target.value)}
              placeholder="写下此刻的想法或决策…"
            />
            <div className="row act-note-footer">
              <input
                className="grow"
                aria-label="项目名称"
                placeholder="项目名称（可选）"
                maxLength={100}
                value={project}
                onChange={(e) => J(e.target.value)}
              />
              <button
                className="act-button primary act-save-button"
                disabled={busy || !text.trim()}
                onClick={saveNote}
              >
                <NotebookPen />
                保存手记
              </button>
            </div>
            <p>
              {text.trim().length} / 20000 字 · Ctrl + Enter 保存 · Esc 取消
            </p>
          </div>
          <div className="row act-filterbar">
            <select
              className="act-select act-kind-select"
              aria-label="事件类型"
              value={kind}
              disabled={busy}
              onChange={(e) => {
                const k = e.target.value;
                K(k);
                Confirm(false);
                task(() => load("记录", 0, k));
              }}
            >
              <option value="">全部类型</option>
              {Object.entries(kinds).map(([k, v]) => (
                <option key={k} value={k}>
                  {v}
                </option>
              ))}
            </select>
            <input
              className="act-search-input grow"
              aria-label="搜索过程"
              placeholder="搜索标题、正文或网址"
              value={query}
              onChange={(e) => Q(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter") task(() => load());
              }}
            />
            <button className="act-button" disabled={busy} onClick={() => task(() => load())}>
              查找
            </button>
            <button className="act-button act-clear-button" disabled={busy} onClick={() => Confirm(!confirm)}>
              清空
            </button>
          </div>
          {confirm && (
            <div className="box act-confirm-card">
              <p>
                永久清空{kind ? kinds[kind] : "全部过程记忆"}
                ，包括所有日期和未命中搜索的记录。无法撤销。
              </p>
              <div className="row act-confirm-actions">
                <button className="act-button" onClick={() => Confirm(false)}>取消</button>
                <button
                  className="act-button act-danger-button"
                  onClick={() =>
                    task(async () => {
                      await call("clear", { kind, confirm: true });
                      await load();
                    })
                  }
                >
                  确认清空
                </button>
              </div>
            </div>
          )}
          <p className="act-count">共 {total} 条记录</p>
          <div className="act-record-stream">
          {rows.map((x) => (
            <article className="box act-event-card" key={x.event_id}>
              <div className="row act-event-head">
                <div className="grow act-event-meta">
                  <strong>
                    {kinds[x.kind]} · {x.source_app}
                  </strong>
                  <p>
                    {new Date(x.occurred_at).toLocaleString()}　{x.project}
                    {!!x.duration_sec && " · " + x.duration_sec + " 秒"}
                  </p>
                </div>
                <button className="act-button" onClick={() => copy(x)}>复制</button>
                {link(x)}
                <button
                  className="act-button act-danger-button"
                  disabled={busy}
                  onClick={() =>
                    task(async () => {
                      await call("delete", { id: x.event_id });
                      await load(
                        "记录",
                        rows.length === 1 ? Math.max(0, offset - 30) : offset,
                      );
                    })
                  }
                >
                  <Trash2 />
                  删除
                </button>
              </div>
              <details className="act-event-details">
                <summary>{x.title || x.content.slice(0, 100) || x.url}</summary>
                <div className="body">{x.content}</div>
                <p>{x.url}</p>
              </details>
            </article>
          ))}
          </div>
          {total > 30 && (
            <div className="row act-pagination">
              <button
                className="act-button"
                disabled={busy || !offset}
                onClick={() => task(() => load("记录", offset - 30))}
              >
                上一页
              </button>
              <button
                className="act-button"
                disabled={busy || offset + 30 >= total}
                onClick={() => task(() => load("记录", offset + 30))}
              >
                下一页
              </button>
            </div>
          )}
        </>
      )}
      {tab === "工作流" && (
        <>
          <div className="row act-flow-toolbar">
            <select
              className="act-select"
              aria-label="工作流类型"
              value={flowType}
              disabled={busy}
              onChange={(e) => {
                const k = e.target.value;
                FlowType(k);
                FlowIndex(0);
                task(async () =>
                  Flows((await call("sessions", { days, kind: k })).sessions),
                );
              }}
            >
              <option value="">全部类型</option>
              {Object.entries({
                ...kinds,
                file_version: "文档演变",
                document: "文档资料",
                ai_chat: "AI 对话",
                chat: "聊天记录",
              }).map(([k, v]) => (
                <option key={k} value={k}>
                  {v}
                </option>
              ))}
            </select>
            <input
              className="act-date-input"
              type="date"
              aria-label="开始日期"
              value={from}
              max={to}
              onChange={(e) => {
                From(e.target.value);
                FlowIndex(0);
              }}
            />
            至
            <input
              className="act-date-input"
              type="date"
              aria-label="结束日期"
              value={to}
              min={from}
              onChange={(e) => {
                To(e.target.value);
                FlowIndex(0);
              }}
            />
            <button
              className="act-button"
              onClick={() => {
                From("");
                To("");
                FlowIndex(0);
              }}
            >
              清除日期
            </button>
          </div>
          <p className="act-flow-hint">
            按 30 分钟间隔聚合，按结束日期筛选最近 500
            段会话。查看更早记录可选择全部时间。
          </p>
          {!flow && <p>当前范围没有记录。</p>}
          {flow && (
            <div className="act-split">
              <div className="act-flow-list-pane">
                <div className="row act-section-head">
                  <strong className="grow">{visible.length} 个工作流</strong>
                  <button
                    className="act-button act-sort-button"
                    onClick={() => {
                      Ascending(!ascending);
                      FlowIndex(0);
                    }}
                  >
                    {ascending ? "升序 ↑" : "倒序 ↓"}
                  </button>
                </div>
                <div className="act-flow-list">
                {visible.map((f, i) => (
                  <button
                    key={f.session_id}
                    className={"act-session " + (f === flow ? "active" : "")}
                    onClick={() => FlowIndex(i)}
                  >
                    <span>
                      {f.display_start} · {f.item_count} 条
                    </span>
                    <strong>{f.headline}</strong>
                    <span>{f.duration_minutes} 分钟</span>
                  </button>
                ))}
                </div>
              </div>
              <div className="act-flow-detail-pane">
                <div className="row act-section-head">
                  <strong className="grow">会话详情</strong>
                  <button className="act-button act-sort-button" onClick={() => Oldest(!oldest)}>
                    {oldest ? "升序 ↑" : "倒序 ↓"}
                  </button>
                </div>
                <p className="act-flow-range">
                  {flow.display_start} 至 {flow.display_end}
                </p>
                <div className="act-detail-stream">
                {(oldest ? flow.items : [...flow.items].reverse()).map((x) => (
                  <section className="box act-flow-event" key={x.source_table + x.event_id}>
                    <p>
                      {x.display_time} · {x.kind_label} · {x.source_app}
                      {!!x.duration_sec && " · " + x.duration_sec + " 秒"}
                    </p>
                    <strong>{x.title}</strong>
                    <p>{x.snippet}</p>
                    {x.source_table === "activity_events" && (
                      <div className="row act-flow-event-actions">
                        <button className="act-button" onClick={() => copy(x)}>复制</button>
                        {link(x)}
                        <button
                          className="act-button act-danger-button"
                          disabled={busy}
                          onClick={() =>
                            task(async () => {
                              await call("delete", { id: x.event_id });
                              await load();
                            })
                          }
                        >
                          删除
                        </button>
                      </div>
                    )}
                  </section>
                ))}
                </div>
              </div>
            </div>
          )}
        </>
      )}
      {tab === "采集设置" && draft && (
        <div className="act-settings">
          <section className="act-setting-section act-source-section">
            <div className="act-setting-heading">
              <div>
                <p className="act-eyebrow">CAPTURE SOURCES</p>
                <h2>自动来源</h2>
              </div>
              <span className="act-setting-note">默认关闭 · 本地保存</span>
            </div>
            <p>
              默认关闭。保存设置后生效，暂停不删除已有数据。记录保存在本地，可用于检索和复盘。
            </p>
            <div className="act-toggle-grid">
              {(
                [
                  ["windows", "前台应用和窗口标题"],
                  ["clipboard", "剪贴板文本（仅白名单内应用）"],
                  ["clipper", "网页剪藏 · 监听 127.0.0.1:18766"],
                ] as const
              ).map(([k, v]) => (
                <label className="act-toggle-row" key={k}>
                  <input
                    type="checkbox"
                    checked={draft[k]}
                    onChange={(e) => setDraft({ ...draft, [k]: e.target.checked })}
                  />
                  <span>{v}</span>
                </label>
              ))}
            </div>
            <p>
              剪藏需在 Chrome 或 Edge 扩展页加载程序目录中的
              ChromeExtension。自动来源每秒检查一次，不采集截图。
            </p>
            <details className="act-help-details">
              <summary>如何加载网页剪藏扩展？</summary>
              <ol>
                <li>打开 chrome://extensions 或 edge://extensions。</li>
                <li>开启开发者模式，选择“加载已解压的扩展程序”。</li>
                <li>
                  选中应用程序同级的 ChromeExtension
                  目录，保存本页设置并保持应用运行。
                </li>
                <li>
                  打开网页，点击扩展图标保存正文或选段。剪藏发往本机端口，不经过外部服务。
                </li>
              </ol>
            </details>
          </section>
          <section className="act-setting-section act-privacy-section">
            <div className="act-setting-heading">
              <div>
                <p className="act-eyebrow">WINDOW &amp; PRIVACY</p>
                <h2>应用与隐私</h2>
              </div>
            </div>
            <select
              className="act-select act-mode-select"
              value={draft.mode}
              aria-label="窗口记录范围"
              onChange={(e) => setDraft({ ...draft, mode: e.target.value })}
            >
              <option value="whitelist">窗口仅白名单</option>
              <option value="blacklist">窗口除排除应用外全部记录</option>
            </select>
            <div className="row act-app-actions">
              <button
                className="act-button"
                onClick={() => task(async () => Apps((await call("apps")).apps))}
              >
                列出打开的应用
              </button>
              <label className="act-file-label">
                选择其他 EXE
                <input
                  type="file"
                  accept=".exe"
                  onChange={(e) => {
                    const name = e.target.files?.[0]?.name;
                    if (name && name.toLowerCase().endsWith(".exe"))
                      Apps(Array.from(new Set([...apps, name.toLowerCase()])));
                  }}
                />
              </label>
            </div>
            {!!apps.length && (
              <div className="act-app-picker">
                <input
                  className="act-search-input"
                  placeholder="筛选应用名称"
                  value={appSearch}
                  onChange={(e) => AppSearch(e.target.value)}
                />
                <div className="act-apps">
                  {apps
                    .filter((name) => name.includes(appSearch.toLowerCase()))
                    .map((name) => (
                      <div className="row act-app-row" key={name}>
                        <span className="grow">{name}</span>
                        {(["allow", "exclude"] as const).map((k) => (
                          <label className="act-check-label" key={k}>
                            <input
                              type="checkbox"
                              checked={draft[k].some(
                                (x) => x.toLowerCase() === name,
                              )}
                              onChange={(e) => {
                                const arr = draft[k].filter(
                                  (x) => x.toLowerCase() !== name,
                                );
                                if (e.target.checked) arr.push(name);
                                setDraft({ ...draft, [k]: arr });
                                Edits({ ...edits, [k]: arr.join(", ") });
                              }}
                            />
                            {k === "allow" ? "允许" : "排除"}
                          </label>
                        ))}
                      </div>
                    ))}
                </div>
              </div>
            )}
            <div className="act-list-fields">
              {Object.entries(lists).map(([k, v]) => (
                <label className="act-field-label" key={k}>
                  {v}
                  <input
                    placeholder={
                      k === "domains" ? "example.org" : "notepad.exe, Code.exe"
                    }
                    value={edits[k] ?? draft[k as keyof typeof lists].join(", ")}
                    onChange={(e) => {
                      Edits({ ...edits, [k]: e.target.value });
                      setDraft({ ...draft, [k]: parse(e.target.value) });
                    }}
                  />
                </label>
              ))}
            </div>
            <p>
              用逗号分隔。排除优先，白名单为空时不采集剪贴板。敏感过滤无法识别所有秘密，请慎选应用。
            </p>
          </section>
          <section className="act-setting-section act-browser-section">
            <div className="act-setting-heading">
              <div>
                <p className="act-eyebrow">BROWSER HISTORY</p>
                <h2>浏览器访问记录</h2>
              </div>
            </div>
            <p>
              每 5 分钟只读同步所选配置最近 30 天的访问记录，首次每个配置最多 500
              条。
            </p>
            <div className="row act-app-actions">
              <button
                className="act-button"
                disabled={busy}
                onClick={() =>
                  task(async () => {
                    const p = (await call("profiles")).profiles;
                    setProfiles(p);
                    if (!p.length) Msg("未发现 Chrome 或 Edge 历史库");
                  })
                }
              >
                检测本机配置
              </button>
              <button
                className="act-button"
                disabled={busy || !cfg?.profiles.length || cfg.paused}
                onClick={() =>
                  task(async () => Msg((await call("sync")).message))
                }
              >
                同步已保存的配置
              </button>
            </div>
            <div className="act-profile-list">
              {Array.from(new Set([...profiles, ...draft.profiles])).map((k) => (
                <label className="act-toggle-row" key={k}>
                  <input
                    type="checkbox"
                    checked={draft.profiles.includes(k)}
                    onChange={(e) =>
                      setDraft({
                        ...draft,
                        profiles: e.target.checked
                          ? [...draft.profiles, k]
                          : draft.profiles.filter((p) => p !== k),
                      })
                    }
                  />
                  <span>{k}</span>
                </label>
              ))}
            </div>
          </section>
          <button
            disabled={busy}
            className="act-button primary act-settings-save"
            onClick={() =>
              task(async () => {
                const a = await call("save", { config: draft });
                setCfg(a.config);
                setDraft(undefined);
                Tab("记录");
                await load("记录");
                Msg("已保存采集设置");
              })
            }
          >
            <Save />
            保存采集设置
          </button>
        </div>
      )}
    </div>
  );
}
