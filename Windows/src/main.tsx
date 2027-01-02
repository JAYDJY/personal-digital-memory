import React, { useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import "./design-tokens.css";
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
import { listen } from "@tauri-apps/api/event";
import {
  Cloud,
  FolderClock,
  Activity as Pulse,
  Palette,
  Copy,
  SunMoon,
  Settings,
  CodeXml,
  Eye,
  Download,
  NotebookPen,
} from "lucide-react";
import { Appearance, Companion, useAppearance } from "./Companion";
import Activity from "./Activity";
import Storage from "./Storage";
import "./style.css";
import "./studio.css";
import { Resources } from "./Resources";
import { House, PanelLeft, CircleArrowUp, Info } from "lucide-react";
const sections = [10, 3, 4, 12, 5, 9, 13];
const parameter = new URLSearchParams(location.search).get("settings");
const settings = parameter !== null;
const section = (v: string) => (sections.includes(+v) ? +v : 10);
const channel = new BroadcastChannel("pdm-navigation");

const pages = [
  "记忆检索",
  "项目时间线",
  "智能复盘",
  "数据来源与授权",
  "模型与预算",
  "MCP 跨工具共享",
  "文件历史",
  "过程记忆",
  "云归档",
  "外观与个性化",
  "通用与路径",
  "首页",
  "云归档策略",
  "权限与关于",
];
const icons = [
  Search,
  History,
  Sparkles,
  Database,
  Settings2,
  Network,
  FolderClock,
  Pulse,
  Cloud,
  Palette,
  Settings,
];
const labels: Record<string, string> = {
  dsh: "DSH",
  deepseek_export: "DeepSeek",
  other_ai: "其他 AI",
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
  version_id?: string;
  ref_code?: string;
};
type Provider = {
  id: string;
  label: string;
  default_model: string;
  preset_models: { id: string; label: string; efforts?: string[] }[];
};
const budgetLabels = {
  per_call_limit_cny: "单次上限",
  daily_limit_cny: "每日上限",
  monthly_limit_cny: "每月上限",
};
const defaultBudget = {
  per_call_limit_cny: 0.05,
  daily_limit_cny: 1,
  monthly_limit_cny: 10,
};
type State = {
  autostart?: boolean;
  autoSync?: boolean;
  usage?: {
    daily_cost_cny: number;
    monthly_cost_cny: number;
    cloud_tokens: number;
  };
  wechatPath?: string;
  sources: Record<string, string[]>;
  keys: string[];
  projects: string[];
  providers: Provider[];
  command: string;
  root: string;
  mcp: { enabled: boolean; allowed_projects: string[] };
  model: {
    budget?: typeof defaultBudget;
    mode: string;
    cloud: { provider: string; model: string; base_url: string };
    ollama: { model: string };
  };
};
function friendlyTime(value: string) {
  const time = new Date(value);
  const now = new Date();
  if (!Number.isNaN(time.getTime())) {
    const hour = time.toLocaleTimeString("zh-CN", {
      hour: "2-digit",
      minute: "2-digit",
      hour12: false,
    });
    if (time.toDateString() === now.toDateString()) return "今天 " + hour;
    now.setDate(now.getDate() - 1);
    if (time.toDateString() === now.toDateString()) return "昨天 " + hour;
  }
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
const macOS =
  native &&
  (navigator.platform === "MacIntel" ||
    navigator.platform === "MacPPC" ||
    /Mac OS X|Macintosh/.test(navigator.userAgent));
function previewFallback(action: string, fields: Record<string, any> = {}) {
  const config = {
    authorized_dirs: [],
    excluded_dirs: [],
    shortcuts: {},
    enabled: false,
    include_code_files: false,
    max_file_size_mb: 50,
    allowed_extensions: ["txt", "md", "json"],
  };
  const cloud = {
    enabled: false,
    provider: "gdrive_rclone",
    remote_path: "PersonalDigitalMemory/restic_repo",
    provider_settings: {},
    sync_targets: [],
    allowed_upload_dirs: [],
    allowed_upload_projects: [],
    only_on_ac_power: false,
    pause_on_low_battery: false,
    low_battery_threshold: 20,
    max_file_size_mb: 50,
    allowed_extensions: ["txt", "md", "json"],
  };
  if (action === "state")
    return {
      ok: true,
      sources: {},
      keys: [],
      projects: [],
      providers: [
        { id: "deepseek", label: "DeepSeek", default_model: "", preset_models: [] },
      ],
      command: "",
      root: "预览模式 · 本地数据未连接",
      mcp: { enabled: false, allowed_projects: [] },
      model: {
        budget: defaultBudget,
        mode: "offline",
        cloud: { provider: "deepseek", model: "", base_url: "" },
        ollama: { model: "" },
      },
      usage: { daily_cost_cny: 0, monthly_cost_cny: 0, cloud_tokens: 0 },
      config,
      cloud,
      summary: { total_versions: 0, local_used_bytes: 0, freed_bytes: 0 },
      backend: "restic",
      tracked_files: 0,
      total_versions: 0,
      default_extensions: ["txt", "md", "json"],
      google: false,
      baidu: { authorized: false },
      quark: { authorized: false },
    };
  if (action === "timeline" || action === "search")
    return {
      ok: true,
      items: [],
      total: 0,
      estimated_tokens: 0,
      estimated_cost_cny: 0,
    };
  if (action === "models") return { ok: true, models: [], message: "预览模式" };
  if (action === "pets") return { ok: true, pets: [] };
  if (action === "activity") {
    if (fields.op === "state")
      return {
        ok: true,
        config: {
          paused: false,
          windows: false,
          clipboard: false,
          clipper: false,
          profiles: [],
          allow: [],
          exclude: [],
          domains: [],
          mode: "manual",
        },
      };
    if (fields.op === "sessions") return { ok: true, sessions: [] };
    return { ok: true, items: [], total: 0 };
  }
  if (action === "storage") {
    if (fields.op === "state")
      return {
        ok: true,
        config,
        cloud,
        summary: { total_versions: 0, local_used_bytes: 0, freed_bytes: 0 },
        backend: "restic",
        tracked_files: 0,
        total_versions: 0,
        default_extensions: ["txt", "md", "json"],
        projects: [],
        google: false,
        baidu: { authorized: false },
        quark: { authorized: false },
      };
    if (fields.op === "progress")
      return {
        ok: true,
        paused: false,
        counts: { queued: 0, uploading: 0, completed: 0, failed: 0 },
        current: [],
      };
    if (fields.op === "list_file_versions") return { ok: true, versions: [] };
    if (fields.op === "search_tiered_versions") return { ok: true, items: [] };
    if (fields.op === "preview_file_version")
      return { ok: true, preview: "预览模式暂无本地文件内容" };
    if (fields.op === "diff_file_versions")
      return { ok: true, unified_diff: "预览模式暂无版本差异" };
    return {
      ok: true,
      total: 0,
      files: [],
      archives: [],
      queue: [],
      queued_count: 0,
      message: "预览模式未连接本地引擎",
    };
  }
  return { ok: true, message: "预览模式未连接本地引擎" };
}
async function api(action: string, fields = {}) {
  const body = { action, ...fields };
  let data;
  if (native) {
    data = await invoke<any>("request", { body });
  } else {
    try {
      const response = await fetch("/preview", {
        method: "POST",
        body: JSON.stringify(body),
      });
      const text = await response.text();
      data = text.trim() ? JSON.parse(text) : previewFallback(action, fields);
    } catch {
      data = previewFallback(action, fields);
    }
  }
  if (data.error && !data.ok) throw Error(data.error + " " + (data.type || ""));
  return data;
}
function App() {
  const appearance = useAppearance();
  const [budget, setBudget] = useState(defaultBudget),
    [models, setModels] = useState<string[]>([]);
  const [feedback, feedbackState] = useState("空闲");
  const [stream, setStream] = useState(""),
    [thinking, setThinking] = useState(""),
    [raw, setRaw] = useState(false);
  const [cost, setCost] = useState(0),
    [tokens, setTokens] = useState(0);
  const [version, setVersion] = useState("");
  const [ratio, setRatio] = useState(54);
  function citation(x: Item) {
    return (
      <div className="row wrap referenceActions">
        <button
          onClick={() =>
            navigator.clipboard
              .writeText(
                [
                  x.ref_code,
                  x.title || x.project,
                  x.display_time || x.timestamp,
                  x.source_file,
                  x.quote || x.snippet || x.full_text,
                ]
                  .filter(Boolean)
                  .join("\n"),
              )
              .then(() => N("已复制引用"))
              .catch(() => N("无法复制，请选择原文手动复制"))
          }
        >
          <Copy />
          复制引用
        </button>
        {x.version_id && (
          <button
            onClick={() => {
              go(6);
              setVersion(x.version_id!);
            }}
          >
            查看文件版本
          </button>
        )}
        {page === 0 && (
          <button
            onClick={() => {
              C([open]);
              P(2);
              E(-1);
              H(false);
              N("已选中这条证据，请核对后生成复盘");
            }}
          >
            仅复盘这条
          </button>
        )}
      </div>
    );
  }
  const [compact, collapse] = useState(false);
  const [home, homeSet] = useState(!settings);
  const [page, P] = useState(settings ? section(parameter!) : 2),
    [s, S] = useState<State>(),
    [busy, B] = useState(""),
    [notice, N] = useState("");
  const [q, Q] = useState(""),
    [days, D] = useState(settings ? 0 : 30),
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
  const [endpoint, setEndpoint] = useState(""),
    [plan, setPlan] = useState("");
  const [mode, M] = useState("offline"),
    [provider, V] = useState("deepseek"),
    [model, W] = useState(""),
    [key, K] = useState(""),
    [local, U] = useState("");
  const petState = busy ? (busy.includes("复盘") ? "复盘" : "工作") : feedback;
  const currentProvider = s?.providers.find((x) => x.id === provider);
  const [shortModel, effort] = model.split("@");
  const efforts = currentProvider?.preset_models.find(
    (x) => x.id === shortModel,
  )?.efforts;
  function fetchModels() {
    run("正在拉取模型列表", async () => {
      const r = await api("models", {
        baseUrl: endpoint,
        provider: mode === "ollama" ? "ollama" : provider,
        key: mode === "cloud" ? key : "",
      });
      const ids: string[] = (r.models || [])
        .map((m: any) => (typeof m === "string" ? m : m.id || m.name))
        .filter(Boolean);
      setModels(ids);
      N(
        r.message ||
          (ids.length ? "已加载 " + ids.length + " 个模型" : "未找到可用模型"),
      );
    });
  }
  useEffect(() => {
    if (feedback === "空闲") return;
    const timer = setTimeout(() => feedbackState("空闲"), 2500);
    return () => clearTimeout(timer);
  }, [feedback]);
  useEffect(() => {
    if (!native || settings) return;
    const sub = listen<{ phase: string; delta: string }>(
      "review-progress",
      ({ payload: r }) => {
        if (r.phase === "content") setStream((t) => t + r.delta);
        if (r.phase === "thinking") setThinking((t) => t + r.delta);
      },
    );
    return () => {
      sub.then((f) => f());
    };
  }, []);
  function navigate(target: string) {
    if (busy) return;
    if (target === "settings") go(10);
    if (target === "note") {
      go(7);
      window.setTimeout(() => window.dispatchEvent(new Event("pdm-note")), 120);
    }
    if (target === "search") {
      go(0);
      window.setTimeout(
        () =>
          document
            .querySelector<HTMLInputElement>('input[aria-label="检索关键词"]')
            ?.focus(),
        160,
      );
    }
  }
  const navRef = React.useRef(navigate);
  navRef.current = navigate;
  useEffect(() => {
    function hotkey(e: KeyboardEvent) {
      if (!e.ctrlKey || e.shiftKey || e.altKey) return;
      const target = (
        { n: "note", ",": "settings", k: "search" } as Record<string, string>
      )[e.key.toLowerCase()];
      if (target) {
        e.preventDefault();
        navRef.current(target);
      }
    }
    window.addEventListener("keydown", hotkey);
    const sub =
      native && !settings
        ? listen<string>("navigate", (e) => navRef.current(e.payload))
        : undefined;
    return () => {
      window.removeEventListener("keydown", hotkey);
      sub?.then((f) => f());
    };
  }, []);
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
    setEndpoint(
      a.model.cloud.provider === "custom" ? a.model.cloud.base_url : "",
    );
    setBudget(a.model.budget || defaultBudget);
    setModels([]);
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
    if (native && !settings && s && !busy)
      invoke("ready").catch(() => N("无法确认窗口状态"));
  }, [s, busy]);
  function reset() {
    R(null);
    setStream("");
    setThinking("");
    setRaw(false);
    setTokens(0);
    setCost(0);
    A("");
    C([]);
    E(-1);
    H(false);
  }
  const homeRef = React.useRef(home);
  homeRef.current = home;
  const goRef = React.useRef(go);
  goRef.current = go;
  useEffect(() => {
    if (!settings)
      channel.onmessage = (e) => {
        if ([0, 6, 7, 8].includes(e.data)) goRef.current(e.data);
      };
    if (!native) return;
    const sub = settings
      ? listen<string>("settings-section", (e) =>
          goRef.current(section(e.payload)),
        )
      : listen<string>("settings-changed", () => {
          api("state")
            .then(S)
            .catch((e) => N(String(e)));
          if (homeRef.current) timeline().catch((e) => N(String(e)));
        });
    return () => {
      channel.onmessage = null;
      sub.then((f) => f());
    };
  }, []);
  function go(p: number) {
    if (!settings && sections.includes(p)) {
      if (native)
        invoke("open_settings", { section: String(p) }).catch((e) =>
          N(String(e)),
        );
      else window.open("?settings=" + p, "pdm-settings");
      return;
    }
    if (settings && !sections.includes(p)) {
      channel.postMessage(p);
      N("请返回主窗口查看");
      return;
    }
    setVersion("");
    const start = p === 11;
    homeSet(start);
    if (start) p = 2;
    document.querySelector("main")?.scrollTo(0, 0);
    if (s) {
      M(s.model.mode);
      setBudget(s.model.budget || defaultBudget);
      setModels([]);
      V(s.model.cloud.provider);
      W(s.model.cloud.model);
      U(s.model.ollama.model);
      L(s.mcp.allowed_projects);
    }
    P(p);
    N("");
    reset();
    Q("");
    D(start ? 30 : 0);
    K("");
    J("");
    if (p < 3 || p === 3 || p === 4 || p === 5 || p === 10)
      run("读取本地记忆", refresh);
  }
  async function search() {
    homeSet(false);
    await run("正在本地核验原文", async () => {
      reset();
      const r = await api("search", { query: q, days, project });
      const verified: Item[] = r.items.filter((i: Item) => i.verified);
      R(verified);
      feedbackState(verified.length ? "完成" : "空结果");
      setTokens(r.estimated_tokens || 0);
      setCost(r.estimated_cost_cny || 0);
      C(verified.map((_, i) => i));
      if (page === 0) E(0);
    });
  }
  function review() {
    run("根据已选证据生成复盘", async () => {
      H(false);
      A("");
      setThinking("");
      setStream("");
      setRaw(false);
      const r = await api("review", {
        query: q,
        items: results
          ?.filter((_, i) => selected.includes(i))
          .map(({ evidence_id }) => ({ evidence_id })),
        days,
        provider: s?.model.cloud.provider,
        mode: s?.model.mode,
        confirmed: confirmCloud,
        baseUrl: s?.model.cloud.base_url,
      });
      A(
        r.answer_markdown
          .replace(/\n> 提示：可在左侧勾选.*$/, "")
          .replace("已在左侧列表列出", "见右侧证据列表"),
      );
      feedbackState("完成");
      setThinking(r.thinking_text || "");
      setStream("");
      if (r.usage && s) S({ ...s, usage: r.usage });
      N(r.message);
      H(false);
    });
  }
  function clearIndex(scope: string) {
    const name = scope === "all" ? "全部来源" : labels[scope];
    if (
      !window.confirm(
        "确认清理「" +
          name +
          "」的导入索引？自动同步和 MCP 共享将关闭，原文件、目录授权、文件快照和过程记忆保留。",
      )
    )
      return;
    run("清理索引", async () => {
      const result = await api("clearIndex", { source: scope, confirm: true });
      await refresh();
      N(result.message);
    });
  }
  function sync(action: string, fields = {}) {
    run("同步授权目录", async () => {
      const result = await api(action, fields);
      feedbackState("完成");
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
  const list = page === 1 ? items : (results ?? items.slice(0, 8));
  const cloud = s?.model.mode === "cloud";
  const toggle = (n: number) => {
    C(
      selected.includes(n) ? selected.filter((x) => x !== n) : [...selected, n],
    );
    A("");
    setThinking("");
    setStream("");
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
        baseUrl: endpoint,
        budget,
      });
      await refresh();
      N("设置已保存");
    });
  }
  return (
    <div
      className={[
        "app",
        settings ? "prefs" : "studio",
        compact ? "compact" : "",
        home ? "home" : "",
        `page-${page}`,
      ].join(" ")}
      style={macOS ? { paddingTop: 16 } : undefined}
    >
      <aside className="app-sidebar" aria-label="主导航">
        {!compact && (
          <div className="logo">{settings ? "设置" : "个人数字记忆"}</div>
        )}
        {(settings ? sections : [11, 0, 2, 7, 6, 8]).map((i) => {
          const Icon = [...icons, House, Cloud, Info][i];
          return (
            <button
              key={i}
              title={pages[i]}
              aria-label={pages[i]}
              className={(home ? 11 : page) === i ? "active" : ""}
              disabled={!!busy}
              onClick={() => go(i)}
            >
              <Icon />
              {!compact && pages[i]}
            </button>
          );
        })}
        <div className="grow" />
        {!settings && (
          <>
            {!home && (
              <button className="mini" onClick={() => go(9)}>
                <Companion pet={appearance.pet} state={petState} />
                {!compact && (
                  <span>
                    {appearance.displayName}
                    <small>{petState}</small>
                  </span>
                )}
              </button>
            )}
            <hr />
            <button title="外观与个性化" onClick={() => go(9)}>
              <Palette />
              {!compact && "外观与个性化"}
            </button>
            <button title="设置" onClick={() => go(10)}>
              <Settings />
              {!compact && "设置"}
            </button>
          </>
        )}
      </aside>
      <main className="app-main">
        <header className="unified-toolbar">
          <button title="切换侧栏" onClick={() => collapse(!compact)}>
            <PanelLeft />
          </button>
          <strong>{home ? "个人数字记忆" : pages[page]}</strong>
          {!settings && (
            <>
              <div className="grow" />
              <button
                disabled={!!busy}
                title="快速手记 · Ctrl+N"
                onClick={() => navigate("note")}
              >
                <NotebookPen />
                手记
              </button>
              <button
                title="切换深浅模式"
                onClick={() =>
                  appearance.setMode(
                    document.documentElement.dataset.mode === "dark"
                      ? "light"
                      : "dark",
                  )
                }
              >
                <SunMoon />
              </button>
              <Resources cost={s?.usage?.monthly_cost_cny} />
              <span className="status">
                <i />
                {modes[s?.model.mode || "offline"]}
              </span>
              <button disabled={!!busy || !count} onClick={() => sync("sync")}>
                <RefreshCw />
                同步
              </button>
            </>
          )}{" "}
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
          {s && page === 12 && <Storage api={api} cloud policyOnly />}
          {s && page === 13 && (
            <>
              <h1>权限与关于</h1>
              <div className="box grid">
                <h2>个人数字记忆 · 2.4.1 · M9.1.1.2</h2>
                <p>
                  已授权 {count}{" "}
                  个数据目录。撤销目录权限后原文件和已有索引会保留。
                </p>
                <button onClick={() => go(3)}>数据来源与授权</button>
                <button onClick={() => go(7)}>窗口、剪贴板与浏览器采集</button>
                <button onClick={() => go(5)}>MCP 跨工具共享</button>
                <p>
                  在线复盘会将问题和已选证据片段发送给配置的模型服务。离线模式无需密钥。
                </p>
              </div>
            </>
          )}
          {s && page === 6 && (
            <Storage api={api} cloud={false} initialVersion={version} />
          )}
          {s && page === 7 && <Activity api={api} />}
          {s && page === 8 && <Storage api={api} cloud={true} />}
          {s && page === 9 && <Appearance a={appearance} api={api} />}
          {s && page === 10 && (
            <>
              <h1>通用与路径</h1>
              <div className="box grid">
                <h2>应用行为</h2>
                <label>
                  <input
                    type="checkbox"
                    checked={!!s.autostart}
                    onChange={(e) => {
                      const enabled = e.target.checked;
                      run("更新启动设置", async () => {
                        await api("autostart", { enabled });
                        S({ ...s, autostart: enabled });
                      });
                    }}
                  />
                  登录 Windows 后自动启动
                </label>
                <p>
                  关闭窗口后继续在托盘运行，右键托盘图标可完全退出。全局快捷键
                  Ctrl+Alt+Space 检索、Ctrl+Alt+N 手记、Ctrl+Alt+,
                  设置。窗口内支持 Ctrl+K、Ctrl+N 与 Ctrl+,。
                </p>
                <h2>本地数据</h2>
                <p>{s.root}</p>
                <button
                  onClick={() =>
                    navigator.clipboard
                      .writeText(s.root)
                      .then(() => N("已复制路径"))
                      .catch(() => N("无法复制，请手动选择路径"))
                  }
                >
                  <Copy />
                  复制路径
                </button>
                <div className="row wrap">
                  <button onClick={() => go(3)}>来源管理</button>
                  <button onClick={() => go(7)}>采集权限</button>
                  <button onClick={() => go(12)}>云归档策略</button>
                </div>
              </div>
              <div className="box">
                <h2>个人数字记忆 · 2.4.1</h2>
                <p>{macOS ? "macOS" : "Windows x64"} · M9.1.1.2</p>
                <p>
                  安装版与便携版共用当前用户的数据目录。卸载前请确认本地记录已备份。
                </p>
              </div>
            </>
          )}
          {s && page < 3 && (
            <>
              {page !== 1 && (
                <section className="hero">
                  {home && (
                    <>
                      <button
                        className="heroPet"
                        onClick={() => go(9)}
                        title="调整外观与伴侣"
                      >
                        <Companion pet={appearance.pet} state={petState} />
                      </button>
                      <h1>
                        {
                          ["夜深了", "上午好", "下午好", "晚上好"][
                            Math.floor(new Date().getHours() / 6)
                          ]
                        }
                        ，今天想回忆什么？
                      </h1>
                    </>
                  )}
                  <form
                    onSubmit={(e) => {
                      e.preventDefault();
                      search();
                    }}
                  >
                    <select
                      aria-label="当前任务"
                      value={page}
                      onChange={(e) => {
                        P(+e.target.value);
                        reset();
                      }}
                    >
                      <option value="0">记忆检索</option>
                      <option value="2">智能复盘</option>
                    </select>
                    {home && (
                      <select
                        aria-label="时间范围"
                        value={days}
                        onChange={(e) => D(+e.target.value)}
                      >
                        {[1, 7, 30, 90, 0].map((n) => (
                          <option key={n} value={n}>
                            {n ? "近 " + n + " 天" : "全部时间"}
                          </option>
                        ))}
                      </select>
                    )}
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
                          : "向你的个人记忆提问，例如「这两天我做了什么」…"
                      }
                    />
                    <button
                      className="primary"
                      aria-label={page === 0 ? "检索" : "查找证据"}
                      disabled={!q.trim() && page === 0}
                    >
                      {home ? (
                        <CircleArrowUp />
                      ) : page === 0 ? (
                        "检索"
                      ) : (
                        "查找证据"
                      )}
                    </button>
                  </form>
                  <div className="row wrap chips">
                    {page === 2
                      ? [
                          ["近 24 小时做了什么", 1],
                          ["近 7 天复盘", 7],
                          ["本周文档变化", 7],
                        ].map(([title, n]) => (
                          <button
                            key={title}
                            onClick={() => {
                              homeSet(false);
                              Q(title === "本周文档变化" ? "文档变化" : "");
                              D(Number(n));
                              reset();
                              J("");
                              run("读取复盘证据", async () => {
                                const r = await api("search", {
                                  query:
                                    title === "本周文档变化" ? "文档变化" : "",
                                  days: n,
                                });
                                const rows = r.items.filter(
                                  (x: Item) => x.verified,
                                );
                                R(rows);
                                C(rows.map((_: Item, i: number) => i));
                                setTokens(r.estimated_tokens || 0);
                                setCost(r.estimated_cost_cny || 0);
                              });
                            }}
                          >
                            {title}
                          </button>
                        ))
                      : [
                          ...new Set([
                            ...items.map((x) => x.project),
                            ...s.projects,
                          ]),
                        ]
                          .filter(Boolean)
                          .slice(0, 3)
                          .map((p) => (
                            <button
                              key={p}
                              title={p}
                              onClick={() => {
                                Q(p);
                                reset();
                                document
                                  .querySelector<HTMLInputElement>(
                                    'input[aria-label="检索关键词"]',
                                  )
                                  ?.focus();
                              }}
                            >
                              {p}
                            </button>
                          ))}
                  </div>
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
                    {[0, 1, 7, 30, 90].map((n) => (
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
              {!count && !results && total === 0 ? (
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
                  {results?.length === 0 && page === 0 && (
                    <button
                      onClick={() => {
                        P(2);
                        reset();
                      }}
                    >
                      <Sparkles />
                      转到智能复盘
                    </button>
                  )}
                  <div
                    className={
                      page === 2 && results?.length ? "reviewSplit" : ""
                    }
                    style={{ "--left": ratio + "%" } as React.CSSProperties}
                  >
                    {page === 2 && results && results.length > 0 && (
                      <>
                        <div className="box review">
                          <h2>结构化复盘</h2>
                          <div className="row wrap">
                            <button
                              onClick={() => {
                                C(
                                  selected.length === results.length
                                    ? []
                                    : results.map((_, i) => i),
                                );
                                H(false);
                                A("");
                                setThinking("");
                                setStream("");
                              }}
                            >
                              {selected.length === results.length
                                ? "取消全选"
                                : "全选"}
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
                          {!answer && !stream && !thinking && (
                            <p>
                              在右侧核对一手证据并勾选需要的记录，再生成复盘。
                            </p>
                          )}
                          {tokens > 0 && cloud && (
                            <p>
                              全部证据预计 {tokens} tokens · 约 ¥
                              {cost.toFixed(4)}
                            </p>
                          )}
                          {cloud && (
                            <label>
                              <input
                                type="checkbox"
                                checked={confirmCloud}
                                onChange={(e) => H(e.target.checked)}
                              />
                              同意将问题和已选证据的脱敏片段发送给{" "}
                              {s.model.cloud.provider === "custom"
                                ? s.model.cloud.base_url
                                : s.model.cloud.provider}
                              ，可能产生费用
                            </label>
                          )}
                          {thinking && (
                            <details>
                              <summary>模型思考 · {thinking.length} 字</summary>
                              <pre>{thinking}</pre>
                            </details>
                          )}
                          {stream && !answer && <article>{stream}</article>}
                          {answer && (
                            <div className="row wrap preferences">
                              <button onClick={() => setRaw(!raw)}>
                                {raw ? <Eye /> : <CodeXml />}
                                {raw ? "预览" : "Markdown 源码"}
                              </button>
                              <button
                                onClick={() =>
                                  navigator.clipboard
                                    .writeText(answer)
                                    .then(() => N("已复制复盘"))
                                    .catch(() => N("请切换源码后手动复制"))
                                }
                              >
                                <Copy />
                                复制
                              </button>
                            </div>
                          )}
                          {answer && (
                            <article>
                              {raw ? (
                                <pre>{answer}</pre>
                              ) : (
                                <Markdown
                                  skipHtml
                                  disallowedElements={["img", "a"]}
                                  unwrapDisallowed
                                >
                                  {answer}
                                </Markdown>
                              )}
                            </article>
                          )}
                        </div>
                        <div
                          className="grip"
                          role="separator"
                          aria-label="调整证据栏宽度"
                          aria-orientation="vertical"
                          aria-valuemin={42}
                          aria-valuemax={65}
                          aria-valuenow={ratio}
                          tabIndex={0}
                          onKeyDown={(e) => {
                            if (
                              e.key === "ArrowLeft" ||
                              e.key === "ArrowRight"
                            ) {
                              e.preventDefault();
                              setRatio(
                                Math.max(
                                  42,
                                  Math.min(
                                    65,
                                    ratio + (e.key === "ArrowLeft" ? -2 : 2),
                                  ),
                                ),
                              );
                            }
                          }}
                          onPointerDown={(e) =>
                            e.currentTarget.setPointerCapture(e.pointerId)
                          }
                          onPointerMove={(e) => {
                            if (!e.currentTarget.hasPointerCapture(e.pointerId))
                              return;
                            const box =
                              e.currentTarget.parentElement!.getBoundingClientRect();
                            setRatio(
                              Math.max(
                                42,
                                Math.min(
                                  65,
                                  (100 * (e.clientX - box.left)) / box.width,
                                ),
                              ),
                            );
                          }}
                        />
                      </>
                    )}
                    {!list.length && (
                      <p>
                        当前范围内没有可显示的记忆。请检查来源、时间范围或关键词。
                      </p>
                    )}
                    <div
                      className={results && page === 0 ? "splitEvidence" : ""}
                    >
                      <div>
                        {list.map((x, i) => (
                          <div
                            key={x.id || x.evidence_id}
                            className="box entry"
                          >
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
                                  <p>{labels[x.source] || x.source}</p>
                                </div>
                                <time>
                                  {x.display_time || friendlyTime(x.timestamp)}
                                </time>
                                {(x.verified || x.evidence_valid) && (
                                  <ShieldCheck />
                                )}
                                <ChevronRight />
                              </button>
                            </div>
                            {open === i && !(results && page === 0) && (
                              <article>
                                {x.quote ||
                                  x.full_text ||
                                  x.snippet ||
                                  "原文未通过核验"}
                                <p>{x.source_file}</p>
                                {results && citation(x)}
                              </article>
                            )}
                          </div>
                        ))}
                      </div>
                      {results && page === 0 && list[open] && (
                        <article className="reader">
                          <h2>{list[open].title || list[open].project}</h2>
                          <p>{list[open].source_file}</p>
                          {citation(list[open])}
                          {list[open].full_text ||
                            list[open].quote ||
                            list[open].snippet ||
                            "原文未通过核验"}
                        </article>
                      )}
                    </div>
                  </div>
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
                        {labels[k] || k}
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
                  <button
                    onClick={async () => {
                      if (!native) return;
                      const path = await invoke<string | null>("choose");
                      if (path)
                        run("预览目录", async () => {
                          setPlan(
                            (await api("preview", { path, source })).message,
                          );
                        });
                    }}
                  >
                    预览目录
                  </button>
                </div>
                <p>
                  首次体验可选择只含 TXT 或 Markdown
                  的目录。微信仅支持用户提供的导出记录和接收的文档。
                </p>
                {plan && (
                  <details open>
                    <summary>预览结果</summary>
                    <pre style={{ maxHeight: 250, overflow: "auto" }}>
                      {plan}
                    </pre>
                    <button onClick={() => setPlan("")}>关闭预览</button>
                  </details>
                )}
                {source === "wechat" && (
                  <div>
                    {s.wechatPath && <p>检测到微信文件目录 · {s.wechatPath}</p>}
                    <p>
                      聊天导出文件与接收文档请分开选择。不会读取微信加密数据库。
                    </p>
                    <button onClick={() => go(6)}>
                      前往文件历史追踪微信文档
                    </button>
                  </div>
                )}
                <label className="row preferences">
                  <input
                    type="checkbox"
                    checked={!!s.autoSync}
                    onChange={(e) => {
                      const enabled = e.target.checked;
                      run("设置自动同步", async () => {
                        await api("autoSync", { enabled });
                        S({ ...s, autoSync: enabled });
                        N(
                          enabled ? "已开启授权目录自动同步" : "已关闭自动同步",
                        );
                      });
                    }}
                  />
                  自动同步已授权的数据来源
                </label>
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
              <details className="box">
                <summary>清理导入索引</summary>
                <p>
                  清理会关闭自动同步和 MCP
                  共享。之后手动同步可重新导入已授权目录。
                </p>
                <div className="row wrap">
                  <button onClick={() => clearIndex(source)}>
                    清理 {labels[source]} 索引
                  </button>
                  <button onClick={() => clearIndex("all")}>
                    清理全部导入索引
                  </button>
                </div>
              </details>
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
                  <select
                    value={mode}
                    onChange={(e) => {
                      M(e.target.value);
                      K("");
                      setModels([]);
                    }}
                  >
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
                    <input
                      list="ollama"
                      value={local}
                      onChange={(e) => U(e.target.value)}
                    />
                    <datalist id="ollama">
                      {models.map((m) => (
                        <option key={m} value={m} />
                      ))}
                    </datalist>
                  </label>
                ) : (
                  <>
                    <label>
                      供应商
                      <select
                        value={provider}
                        onChange={(e) => {
                          V(e.target.value);
                          setModels([]);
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
                    {provider === "custom" && (
                      <label>
                        自定义 OpenAI 兼容地址，仅 HTTPS 或本机
                        <input
                          value={endpoint}
                          placeholder="https://example.com/v1"
                          onChange={(e) => {
                            setEndpoint(e.target.value);
                            K("");
                            setModels([]);
                          }}
                        />
                      </label>
                    )}
                    <label>
                      模型名称
                      <input
                        list="preset"
                        value={model}
                        onChange={(e) => W(e.target.value)}
                      />
                      <datalist id="preset">
                        {models.map((m) => (
                          <option key={"live" + m} value={m} />
                        ))}
                        {s.providers
                          .find((p) => p.id === provider)
                          ?.preset_models.map((m) => (
                            <option key={m.id} value={m.id}>
                              {m.label}
                            </option>
                          ))}
                      </datalist>
                    </label>
                    {!!efforts?.length && (
                      <label>
                        推理档位
                        <select
                          value={effort || ""}
                          onChange={(e) =>
                            W(
                              shortModel +
                                (e.target.value ? "@" + e.target.value : ""),
                            )
                          }
                        >
                          <option value="">默认</option>
                          {efforts.map((e) => (
                            <option key={e}>{e}</option>
                          ))}
                        </select>
                      </label>
                    )}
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
                {mode !== "offline" && (
                  <button onClick={fetchModels}>
                    <Download />
                    拉取模型列表
                  </button>
                )}
                <h2>预算上限 · 人民币</h2>
                <div className="row wrap">
                  {(
                    Object.keys(defaultBudget) as Array<
                      keyof typeof defaultBudget
                    >
                  ).map((k) => (
                    <label className="budget" key={k}>
                      {budgetLabels[k]}
                      <input
                        type="number"
                        min={0}
                        step="0.01"
                        value={budget[k]}
                        onChange={(e) =>
                          setBudget({
                            ...budget,
                            [k]: Math.max(0, Number(e.target.value)),
                          })
                        }
                      />
                    </label>
                  ))}
                </div>
                {s.usage && (
                  <p>
                    今日 ¥{Number(s.usage.daily_cost_cny || 0).toFixed(4)} ·
                    本月 ¥{Number(s.usage.monthly_cost_cny || 0).toFixed(4)} ·
                    云端 {s.usage.cloud_tokens || 0} tokens
                  </p>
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
              <div className="row">
                <h2>客户端配置</h2>
                <button
                  onClick={() =>
                    navigator.clipboard
                      .writeText(
                        JSON.stringify(
                          {
                            mcpServers: {
                              memory: { command: s.command, args: ["--mcp"] },
                            },
                          },
                          null,
                          2,
                        ),
                      )
                      .then(() => N("已复制 MCP 配置"))
                      .catch(() => N("请手动复制配置"))
                  }
                >
                  <Copy />
                  复制配置
                </button>
              </div>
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
