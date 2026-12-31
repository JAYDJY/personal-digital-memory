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
};
type Session = {
  session_id: string;
  headline: string;
  display_start: string;
  duration_minutes: number;
  item_count: number;
  items: { title: string; display_time: string; snippet: string }[];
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
      return;
    }
    if (next === "工作流") {
      Flows((await call("sessions", { days: d })).sessions);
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
      <div className="row">
        <h1 className="grow">过程记忆</h1>
        <span>
          {cfg?.paused
            ? "自动采集已暂停"
            : enabled
              ? "已授权自动采集"
              : "仅手动记录"}
        </span>
        <button
          disabled={busy || !cfg}
          onClick={() =>
            task(async () => {
              const r = await call("pause", { paused: !cfg?.paused });
              setCfg(r.config);
              if (draft) setDraft({...draft,paused:r.config.paused});
            })
          }
        >
          {cfg?.paused ? <Play /> : <Pause />}
          {cfg?.paused ? "恢复" : "暂停"}
        </button>
      </div>
      <div className="row tabs">
        {["记录", "工作流", "采集设置"].map((t) => (
          <button
            key={t}
            disabled={busy || !cfg}
            className={t === tab ? "primary" : ""}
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
              disabled={busy}
              onClick={() => task(() => (cfg ? load() : reload()))}
            >
              <RefreshCw />
              刷新
            </button>
          </>
        )}
      </div>
      {busy && <p role="status">正在处理…</p>}
      {message && <p role="status">{message}</p>}
      {tab === "记录" && (
        <>
          <div className="box">
            <textarea
              aria-label="手记正文"
              ref={input}
              value={text}
              maxLength={20000}
              onChange={(e) => Text(e.target.value)}
              placeholder="写下此刻的想法或决策…"
            />
            <div className="row">
              <input
                className="grow"
                aria-label="项目名称"
                placeholder="项目名称（可选）"
                maxLength={100}
                value={project}
                onChange={(e) => J(e.target.value)}
              />
              <button
                className="primary"
                disabled={busy || !text.trim()}
                onClick={() =>
                  task(async () => {
                    const r = await call("note", { text, project });
                    if (r.recorded) {
                      Text("");
                      Q("");
                      K("");
                      await load("记录", 0, "", days, "");
                      Msg("手记已保存");
                    } else
                      Msg(
                        r.deduplicated
                          ? "近期已有相同手记"
                          : "内容可能包含敏感信息，未保存",
                      );
                  })
                }
              >
                <NotebookPen />
                保存手记
              </button>
            </div>
          </div>
          <div className="row">
            <select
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
              className="grow"
              aria-label="搜索过程"
              placeholder="搜索标题、正文或网址"
              value={query}
              onChange={(e) => Q(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter") task(() => load());
              }}
            />
            <button disabled={busy} onClick={() => task(() => load())}>
              查找
            </button>
            <button disabled={busy} onClick={() => Confirm(!confirm)}>
              清空
            </button>
          </div>
          {confirm && (
            <div className="box">
              <p>
                永久清空{kind ? kinds[kind] : "全部过程记忆"}
                ，包括所有日期和未命中搜索的记录。无法撤销。
              </p>
              <div className="row">
                <button onClick={() => Confirm(false)}>取消</button>
                <button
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
          <p>共 {total} 条记录</p>
          {rows.map((x) => (
            <div className="box" key={x.event_id}>
              <div className="row">
                <div className="grow">
                  <strong>
                    {kinds[x.kind]} · {x.source_app}
                  </strong>
                  <p>
                    {new Date(x.occurred_at).toLocaleString()}　{x.project}
                  </p>
                </div>
                <button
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
              <details>
                <summary>{x.title || x.content.slice(0, 100) || x.url}</summary>
                <div className="body">{x.content}</div>
                <p>{x.url}</p>
              </details>
            </div>
          ))}
          {total > 30 && (
            <div className="row">
              <button
                disabled={busy || !offset}
                onClick={() => task(() => load("记录", offset - 30))}
              >
                上一页
              </button>
              <button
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
          <p>按 30 分钟间隔划分，显示最近 50 段工作流。</p>
          {!flows.length && <p>当前范围没有记录。</p>}
          {flows.map((f) => (
            <details className="box" key={f.session_id}>
              <summary>
                {f.headline} · {f.item_count} 条
              </summary>
              <p>
                {f.display_start} · {f.duration_minutes} 分钟
              </p>
              {f.items.map((x, i) => (
                <section key={i}>
                  <strong>
                    {x.display_time}　{x.title}
                  </strong>
                  <p>{x.snippet}</p>
                </section>
              ))}
            </details>
          ))}
        </>
      )}
      {tab === "采集设置" && draft && (
        <div className="box">
          <h2>自动来源</h2>
          <p>
            默认关闭。保存设置后生效，暂停不删除已有数据。记录保存在本地，可用于检索和复盘。
          </p>
          {(
            [
              ["windows", "前台应用和窗口标题"],
              ["clipboard", "剪贴板文本（仅白名单内应用）"],
              ["clipper", "网页剪藏 · 监听 127.0.0.1:18766"],
            ] as const
          ).map(([k, v]) => (
            <label key={k}>
              <input
                type="checkbox"
                checked={draft[k]}
                onChange={(e) => setDraft({ ...draft, [k]: e.target.checked })}
              />
              {v}
            </label>
          ))}
          <p>
            剪藏需在 Chrome 或 Edge 扩展页加载程序目录中的
            ChromeExtension。自动来源每秒检查一次，不采集截图。
          </p>
          <h2>应用与隐私</h2>
          <select
            value={draft.mode}
            aria-label="窗口记录范围"
            onChange={(e) => setDraft({ ...draft, mode: e.target.value })}
          >
            <option value="whitelist">窗口仅白名单</option>
            <option value="blacklist">窗口除排除应用外全部记录</option>
          </select>
          {Object.entries(lists).map(([k, v]) => (
            <label key={k}>
              {v}
              <input
                placeholder={
                  k === "domains" ? "example.org" : "notepad.exe, Code.exe"
                }
                defaultValue={draft[k as keyof typeof lists].join(", ")}
                onChange={(e) =>
                  setDraft({ ...draft, [k]: parse(e.target.value) })
                }
              />
            </label>
          ))}
          <p>
            用逗号分隔。排除优先，白名单为空时不采集剪贴板。敏感过滤无法识别所有秘密，请慎选应用。
          </p>
          <h2>浏览器访问记录</h2>
          <p>
            每 5 分钟只读同步所选配置最近 30 天的访问记录，首次每个配置最多 500
            条。
          </p>
          <div className="row">
            <button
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
              disabled={busy || !cfg?.profiles.length || cfg.paused}
              onClick={() =>
                task(async () => Msg((await call("sync")).message))
              }
            >
              同步已保存的配置
            </button>
          </div>
          {Array.from(new Set([...profiles, ...draft.profiles])).map((k) => (
            <label key={k}>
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
              {k}
            </label>
          ))}
          <button
            disabled={busy}
            className="primary"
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
