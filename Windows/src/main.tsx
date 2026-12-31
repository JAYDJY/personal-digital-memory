import React, { useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import { invoke } from "@tauri-apps/api/core";
import Markdown from "react-markdown";
import {
  Search,
  History,
  Sparkles,
  FolderPlus,
  Settings2,
  Network,
  ArrowUpRight,
  ArrowRight,
  ShieldCheck,
  FileText,
  RefreshCw,
  ChevronLeft,
  ChevronRight,
  Trash2,
  Lock,
  Database,
  Check,
  LoaderCircle,
  Plus,
  BookOpen,
} from "lucide-react";
import "./style.css";

const pages = [
  "记忆检索",
  "项目时间线",
  "智能复盘",
  "数据来源",
  "模型设置",
  "MCP 共享",
];
const icons = [Search, History, Sparkles, Database, Settings2, Network];
const labels: Record<string, string> = {
  documents: "本地文档",
  wechat: "微信导出",
  codex: "Codex",
  antigravity: "Antigravity",
  kimi: "Kimi",
  qwen: "通义千问",
  chatgpt: "ChatGPT",
  doubao: "豆包",
  cursor: "Cursor",
};
const modes: Record<string, string> = {
  offline: "离线汇总",
  ollama: "本机 Ollama",
  cloud: "云端模型",
};
type Item = {
  id: string;
  evidence_id: string;
  source: string;
  project: string;
  title: string;
  quote: string;
  full_text: string;
  snippet: string;
  display_time: string;
  timestamp: string;
  source_file: string;
  verified: boolean;
  evidence_valid: boolean;
};
type Provider = {
  id: string;
  label: string;
  default_model: string;
  preset_models: { id: string; label: string }[];
};
type State = {
  sources: Record<string, string[]>;
  keys: string[];
  projects: string[];
  providers: Provider[];
  command: string;
  root: string;
  mcp: { enabled: boolean; allowed_projects: string[] };
  model: {
    mode: string;
    cloud: { provider: string; model: string };
    ollama: { model: string };
  };
};
function friendlyTime(value: string) {
  const time = new Date(value);
  return Number.isNaN(time.getTime())
    ? value
    : time.toLocaleString("zh-CN", {
        year: "numeric",
        month: "2-digit",
        day: "2-digit",
        hour: "2-digit",
        minute: "2-digit",
        hour12: false,
      });
}
const native = "__TAURI_INTERNALS__" in window;
async function api(action: string, fields = {}) {
  const body = { action, ...fields };
  const data = native
    ? await invoke<any>("request", { body })
    : await (
        await fetch("/preview", { method: "POST", body: JSON.stringify(body) })
      ).json();
  if (data.error) throw Error(data.error + " " + (data.type || ""));
  return data;
}
function App() {
  const [page, P] = useState(0),
    [s, S] = useState<State>(),
    [busy, B] = useState(""),
    [notice, N] = useState("");
  const [q, Q] = useState(""),
    [days, D] = useState(0),
    [project, J] = useState(""),
    [items, I] = useState<Item[]>([]),
    [total, T] = useState(0),
    [offset, O] = useState(0);
  const [results, R] = useState<Item[] | null>(null),
    [selected, C] = useState<number[]>([]),
    [answer, A] = useState(""),
    [open, E] = useState(-1);
  const [source, F] = useState("documents"),
    [allowed, L] = useState<string[]>([]),
    [confirmCloud, H] = useState(false);
  const [mode, M] = useState("offline"),
    [provider, V] = useState("deepseek"),
    [model, W] = useState(""),
    [key, K] = useState(""),
    [local, U] = useState("");
  async function run(text: string, fn: () => Promise<void>) {
    if (busy) return;
    B(text);
    N("");
    try {
      await fn();
    } catch (e) {
      N(String(e));
    } finally {
      B("");
    }
  }
  async function timeline(p = "", o = 0) {
    const t = await api("timeline", { project: p, offset: o });
    I(t.items);
    T(t.total);
    O(o);
    E(-1);
  }
  async function refresh() {
    const a: State = await api("state");
    S(a);
    L(a.mcp.allowed_projects);
    M(a.model.mode);
    V(a.model.cloud.provider);
    W(a.model.cloud.model);
    U(a.model.ollama.model);
    K("");
    J("");
    reset();
    await timeline();
  }
  useEffect(() => {
    run("打开本地记忆库", refresh);
  }, []);
  useEffect(() => {
    if (native && s && !busy)
      invoke("ready").catch(() => N("无法确认窗口状态"));
  }, [s, busy]);
  function reset() {
    R(null);
    A("");
    C([]);
    E(-1);
    H(false);
  }
  function go(p: number) {
    document.querySelector("main")?.scrollTo(0, 0);
    if (s) {
      M(s.model.mode);
      V(s.model.cloud.provider);
      W(s.model.cloud.model);
      U(s.model.ollama.model);
      L(s.mcp.allowed_projects);
    }
    P(p);
    N("");
    reset();
    Q("");
    D(0);
    K("");
    J("");
    if (p < 3) run("读取时间线", () => timeline());
  }
  async function search() {
    await run("正在本地核验原文", async () => {
      reset();
      const r = await api("search", { query: q, days, project });
      const verified: Item[] = r.items.filter((i: Item) => i.verified);
      R(verified);
      C(verified.map((_, i) => i));
      if (page === 0) E(0);
    });
  }
  function review() {
    run("根据已选证据生成复盘", async () => {
      const r = await api("review", {
        query: q,
        items: results
          ?.filter((_, i) => selected.includes(i))
          .map(({ evidence_id }) => ({ evidence_id })),
        days,
        provider: s?.model.cloud.provider,
        mode: s?.model.mode,
        confirmed: confirmCloud,
      });
      A(
        r.answer_markdown
          .replace(/\n> 提示：可在左侧勾选.*$/, "")
          .replace("已在左侧列表列出", "见下方列表"),
      );
      N(r.message);
      H(false);
    });
  }
  function sync(action: string, fields = {}) {
    run("同步授权目录", async () => {
      const result = await api(action, fields);
      await refresh();
      N(
        action === "remove"
          ? "已撤销目录访问并关闭 MCP 共享，已有索引仍保留。"
          : "新增 " +
              result.inserted +
              " 条记录，跳过 " +
              result.skipped_files +
              " 个未变文件。" +
              (result.errors?.length
                ? "部分文件未导入，请检查格式和访问权限。"
                : ""),
      );
    });
  }
  const count = s ? Object.values(s.sources).flat().length : 0;
  const list = page === 1 ? items : (results ?? items.slice(0, 4));
  const cloud = s?.model.mode === "cloud";
  const toggle = (n: number) => {
    C(
      selected.includes(n) ? selected.filter((x) => x !== n) : [...selected, n],
    );
    A("");
    H(false);
  };
  function save(forget = false) {
    run("保存模型配置", async () => {
      await api("settings", {
        provider,
        model,
        mode: forget ? "offline" : mode,
        localModel: local,
        key,
        forget,
      });
      await refresh();
      N("设置已保存");
    });
  }
  return (
    <div className="app">
      <aside>
        <div className="logo">
          <img src="/icon.png" />
          个人数字记忆
        </div>
        {pages.map((p, i) => {
          const Icon = icons[i];
          return (
            <React.Fragment key={p}>
              {(i === 0 || i === 3) && <small>{i ? "管理" : "工作台"}</small>}
              <button
                className={i === page ? "active" : ""}
                disabled={!!busy}
                onClick={() => go(i)}
              >
                <Icon />
                {p}
              </button>
            </React.Fragment>
          );
        })}
        <div className="foot">
          <div>
            <Lock />
            本地存储
          </div>
          <span>Windows · M9.1</span>
        </div>
      </aside>
      <main>
        <header>
          <strong>{pages[page]}</strong>
          <div className="grow" />
          <span className="status">
            <i />
            {modes[s?.model.mode || "offline"]}
          </span>
          <button disabled={!!busy || !count} onClick={() => sync("sync")}>
            <RefreshCw />
            同步
          </button>
        </header>
        {busy && (
          <div className="bar">
            <LoaderCircle />
            {busy}
          </div>
        )}
        {notice && (
          <div className="bar">
            {notice}
            <button onClick={() => N("")}>关闭</button>
          </div>
        )}
        {!s && !busy && (
          <button onClick={() => run("重试", refresh)}>重新加载</button>
        )}
        <fieldset disabled={!!busy}>
          {s && page < 3 && (
            <>
              {page !== 1 && (
                <section className="hero">
                  <div className="art" aria-hidden="true">
                    {Array.from({ length: 17 }, (_, i) => (
                      <b
                        key={i}
                        style={{
                          transform:
                            "rotate(" +
                            (i * 6 - 48) +
                            "deg) translateX(" +
                            i * 3 +
                            "px)",
                        }}
                      />
                    ))}
                  </div>
                  <h1>
                    {page === 0 ? "想找回哪段记忆？" : "回顾这段时间的进展"}
                  </h1>
                  <p>
                    {page === 0
                      ? "从你的文档和对话中检索，每条结果都回到原文核验。"
                      : "先选出本地证据，再决定用哪些内容生成复盘。"}
                  </p>
                  <form
                    onSubmit={(e) => {
                      e.preventDefault();
                      search();
                    }}
                  >
                    <Search />
                    <input
                      aria-label="检索关键词"
                      value={q}
                      onChange={(e) => {
                        Q(e.target.value);
                        reset();
                      }}
                      placeholder={
                        page === 0
                          ? "搜索项目、关键词或对话内容"
                          : "输入复盘主题，留空查看近期记录"
                      }
                    />
                    <button
                      className="primary"
                      disabled={!count || (!q.trim() && page === 0)}
                    >
                      {page === 0 ? "检索" : "查找证据"}
                      <ArrowRight />
                    </button>
                  </form>
                </section>
              )}
              <div className="row filters">
                <select
                  aria-label="项目"
                  value={project}
                  onChange={(e) => {
                    const p = e.target.value;
                    J(p);
                    reset();
                    run("筛选项目", () => timeline(p));
                  }}
                >
                  <option value="">全部项目</option>
                  {s.projects.map((p) => (
                    <option key={p}>{p}</option>
                  ))}
                </select>
                {page !== 1 && (
                  <select
                    aria-label="时间范围"
                    value={days}
                    onChange={(e) => {
                      D(+e.target.value);
                      reset();
                    }}
                  >
                    {[0, 7, 30, 90].map((n) => (
                      <option key={n} value={n}>
                        {n ? "近 " + n + " 天" : "全部时间"}
                      </option>
                    ))}
                  </select>
                )}
                <div className="grow" />
                <span>
                  {count} 个目录 · {total} 条记忆
                </span>
              </div>
              {!count ? (
                <div className="box start">
                  <div className="tile">
                    <FolderPlus />
                  </div>
                  <div className="grow">
                    <h2>添加第一份记忆</h2>
                    <p>选择一个文档或对话导出目录。只读取你授权的文件。</p>
                  </div>
                  <button className="primary" onClick={() => go(3)}>
                    <Plus />
                    添加来源
                  </button>
                </div>
              ) : (
                <>
                  <div className="row">
                    <h2>
                      {page === 1
                        ? "项目时间线"
                        : results
                          ? "已核验证据 · " + results.length
                          : "最近记忆"}
                    </h2>
                    <div className="grow" />
                    {!results && page !== 1 && (
                      <button onClick={() => go(1)}>
                        查看全部 <ArrowUpRight />
                      </button>
                    )}
                    {results && page === 0 && results.length > 0 && (
                      <button
                        onClick={() => {
                          P(2);
                          E(-1);
                        }}
                      >
                        <Sparkles />
                        用结果复盘
                      </button>
                    )}
                  </div>
                  {page === 2 && results && results.length > 0 && (
                    <div className="box review">
                      <div className="row">
                        <button
                          onClick={() => {
                            C(selected.length ? [] : results.map((_, i) => i));
                            H(false);
                            A("");
                          }}
                        >
                          {selected.length ? "取消全选" : "全选"}
                        </button>
                        已选 {selected.length} 条<div className="grow" />
                        <button
                          className="primary"
                          disabled={
                            !selected.length || (cloud && !confirmCloud)
                          }
                          onClick={review}
                        >
                          <Sparkles />
                          生成复盘
                        </button>
                      </div>
                      {cloud && (
                        <label>
                          <input
                            type="checkbox"
                            checked={confirmCloud}
                            onChange={(e) => H(e.target.checked)}
                          />
                          同意将问题和已选证据的脱敏片段发送给{" "}
                          {s.model.cloud.provider}，可能产生费用
                        </label>
                      )}
                      {answer && (
                        <article>
                          <Markdown
                            skipHtml
                            disallowedElements={["img", "a"]}
                            unwrapDisallowed
                          >
                            {answer}
                          </Markdown>
                        </article>
                      )}
                    </div>
                  )}
                  {!list.length && (
                    <p>
                      当前范围内没有可显示的记忆。请检查来源、时间范围或关键词。
                    </p>
                  )}
                  {list.map((x, i) => (
                    <div key={x.id || x.evidence_id} className="box entry">
                      <div className="row">
                        {page === 2 && results && (
                          <input
                            type="checkbox"
                            checked={selected.includes(i)}
                            onChange={() => toggle(i)}
                          />
                        )}
                        <button
                          className="item"
                          onClick={() => E(open === i ? -1 : i)}
                        >
                          <div className="tile">
                            <FileText />
                          </div>
                          <div className="grow">
                            <strong>{x.title || x.project}</strong>
                            <p>
                              {labels[x.source] || x.source}　·　
                              {x.display_time || friendlyTime(x.timestamp)}
                            </p>
                          </div>
                          {(x.verified || x.evidence_valid) && <ShieldCheck />}
                          <ChevronRight />
                        </button>
                      </div>
                      {open === i && (
                        <article>
                          {x.quote ||
                            x.full_text ||
                            x.snippet ||
                            "原文未通过核验"}
                          <p>{x.source_file}</p>
                        </article>
                      )}
                    </div>
                  ))}
                  {page === 1 && total > 25 && (
                    <div className="row">
                      <button
                        disabled={!offset}
                        onClick={() =>
                          run("翻页", () => timeline(project, offset - 25))
                        }
                      >
                        <ChevronLeft />
                        上一页
                      </button>
                      {offset / 25 + 1}
                      <button
                        disabled={offset + 25 >= total}
                        onClick={() =>
                          run("翻页", () => timeline(project, offset + 25))
                        }
                      >
                        下一页
                        <ChevronRight />
                      </button>
                    </div>
                  )}
                </>
              )}
            </>
          )}
          {s && page === 3 && (
            <>
              <h1>数据来源</h1>
              <p>
                选择来源类型和专用文件夹。将递归读取支持的文件，索引存储在本机。
              </p>
              <div className="box">
                <div className="row">
                  <select value={source} onChange={(e) => F(e.target.value)}>
                    {Object.keys(s.sources).map((k) => (
                      <option key={k} value={k}>
                        {labels[k]}
                      </option>
                    ))}
                  </select>
                  <button
                    className="primary"
                    onClick={async () => {
                      const path = native
                        ? await invoke<string | null>("choose")
                        : null;
                      if (path) sync("add", { source, path });
                    }}
                  >
                    <FolderPlus />
                    选择文件夹并导入
                  </button>
                </div>
                <p>
                  首次体验可选择只含 TXT 或 Markdown
                  的目录。微信仅支持导出文件。PDF 和旧版 Office 暂未适配。
                </p>
              </div>
              {Object.entries(s.sources).flatMap(([k, paths]) =>
                paths.map((path) => (
                  <div className="box row" key={k + path}>
                    <BookOpen />
                    <div className="grow">
                      {labels[k]}
                      <p>{path}</p>
                    </div>
                    <button
                      title="撤销访问并停用 MCP，保留索引"
                      onClick={() => sync("remove", { source: k, path })}
                    >
                      <Trash2 />
                      撤销授权
                    </button>
                  </div>
                )),
              )}
              <p>
                撤销授权会隐藏相应记录，并关闭 MCP
                共享。原件和已有索引不会删除。
              </p>
              <p>数据库位置　{s.root}</p>
            </>
          )}
          {s && page === 4 && (
            <>
              <h1>模型设置</h1>
              <p>检索始终在本地进行。复盘只使用你勾选的证据。</p>
              <div className="box grid">
                <label>
                  复盘方式
                  <select value={mode} onChange={(e) => M(e.target.value)}>
                    {Object.entries(modes).map(([k, v]) => (
                      <option value={k} key={k}>
                        {v}
                      </option>
                    ))}
                  </select>
                </label>
                {mode === "offline" ? (
                  <p>离线模式整理已核验的内容，不调用模型。</p>
                ) : mode === "ollama" ? (
                  <label>
                    本机模型 · 127.0.0.1:11434
                    <input value={local} onChange={(e) => U(e.target.value)} />
                  </label>
                ) : (
                  <>
                    <label>
                      供应商
                      <select
                        value={provider}
                        onChange={(e) => {
                          V(e.target.value);
                          K("");
                          W(
                            s.providers.find((p) => p.id === e.target.value)!
                              .default_model,
                          );
                        }}
                      >
                        {s.providers.map((p) => (
                          <option key={p.id} value={p.id}>
                            {p.label}
                          </option>
                        ))}
                      </select>
                    </label>
                    <label>
                      模型名称
                      <input
                        list="preset"
                        value={model}
                        onChange={(e) => W(e.target.value)}
                      />
                      <datalist id="preset">
                        {s.providers
                          .find((p) => p.id === provider)
                          ?.preset_models.map((m) => (
                            <option key={m.id} value={m.id}>
                              {m.label}
                            </option>
                          ))}
                      </datalist>
                    </label>
                    <label>
                      API 密钥 · Windows 当前用户加密保护
                      <input
                        type="password"
                        autoComplete="off"
                        value={key}
                        onChange={(e) => K(e.target.value)}
                        placeholder={
                          s.keys.includes(provider)
                            ? "已保存，留空不变"
                            : "填写密钥"
                        }
                      />
                    </label>
                    {s.keys.includes(provider) && (
                      <button onClick={() => save(true)}>
                        删除该密钥并切回离线
                      </button>
                    )}
                  </>
                )}
                <button className="primary" onClick={() => save()}>
                  <Check />
                  保存设置
                </button>
              </div>
              <p>关闭窗口后会驻留托盘，从托盘菜单可完全退出。</p>
            </>
          )}
          {s && page === 5 && (
            <>
              <h1>MCP 共享</h1>
              <p>只读访问，默认关闭。仅勾选允许外部客户端查询的项目。</p>
              <div className="box grid">
                {s.projects.length === 0 && (
                  <p>导入含项目归属的记录后即可授权。</p>
                )}
                {s.projects.map((p) => (
                  <label key={p}>
                    <input
                      type="checkbox"
                      checked={allowed.includes(p)}
                      onChange={() =>
                        L(
                          allowed.includes(p)
                            ? allowed.filter((x) => x !== p)
                            : [...allowed, p],
                        )
                      }
                    />
                    {p}
                  </label>
                ))}
                <div className="row">
                  <button
                    className="primary"
                    onClick={() =>
                      run("保存授权", async () => {
                        await api("mcp", { projects: allowed });
                        await refresh();
                        N("授权已保存");
                      })
                    }
                  >
                    保存授权
                  </button>
                  <span>当前{s.mcp.enabled ? "已开启" : "已关闭"}</span>
                </div>
              </div>
              <h2>客户端配置</h2>
              <pre>
                {JSON.stringify(
                  {
                    mcpServers: {
                      memory: { command: s.command, args: ["--mcp"] },
                    },
                  },
                  null,
                  2,
                )}
              </pre>
            </>
          )}
        </fieldset>
      </main>
    </div>
  );
}
createRoot(document.getElementById("root")!).render(<App />);
