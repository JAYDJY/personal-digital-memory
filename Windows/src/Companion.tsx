import { useEffect, useState } from "react";
import { Upload, PawPrint, Sun, Moon, Monitor } from "lucide-react";

export type Pet = { name: string; url: string; sheet?: boolean };
const frames: Record<string, [number, number[]]> = {
  空闲: [0, [280, 110, 110, 140, 140, 320]],
  招手: [3, [140, 140, 140, 280]],
  工作: [7, [120, 120, 120, 120, 120, 220]],
  复盘: [8, [150, 150, 150, 150, 150, 280]],
  完成: [4, [140, 140, 140, 140, 280]],
  空结果: [5, [140, 140, 140, 140, 140, 140, 140, 240]],
};
function store(pet?: Pet | null): Promise<Pet | null> {
  return new Promise((resolve, reject) => {
    const req = indexedDB.open("pdm-appearance", 1);
    req.onupgradeneeded = () => req.result.createObjectStore("appearance");
    req.onerror = () => reject(req.error);
    req.onsuccess = () => {
      const db = req.result,
        t = db.transaction(
          "appearance",
          pet === undefined ? "readonly" : "readwrite",
        ),
        s = t.objectStore("appearance");
      const op =
        pet === undefined
          ? s.get("avatar")
          : pet
            ? s.put(pet, "avatar")
            : s.delete("avatar");
      t.oncomplete = () => {
        db.close();
        resolve(pet === undefined ? op.result || null : pet);
      };
      t.onabort = () => {
        db.close();
        reject(t.error);
      };
    };
  });
}
export function useAppearance() {
  const [pet, setPet] = useState<Pet | null>(null);
  const [mode, setMode] = useState(
    localStorage.getItem("theme-mode") || "system",
  );
  const [accent, setAccent] = useState(
    localStorage.getItem("theme-accent") || "#245ed6",
  );
  useEffect(() => {
    store()
      .then(setPet)
      .catch(() => {});
  }, []);
  useEffect(() => {
    localStorage.setItem("theme-mode", mode);
    localStorage.setItem("theme-accent", accent);
    const mq = window.matchMedia("(prefers-color-scheme:dark)");
    function apply() {
      const root = document.documentElement;
      root.dataset.mode =
        mode === "system" ? (mq.matches ? "dark" : "light") : mode;
      root.style.setProperty("--tint", accent);
      const [r, g, b] = [1, 3, 5].map((i) =>
        parseInt(accent.slice(i, i + 2), 16),
      );
      root.style.setProperty(
        "--onAccent",
        r * 0.299 + g * 0.587 + b * 0.114 > 153 ? "#101721" : "#fff",
      );
    }
    apply();
    mq.addEventListener("change", apply);
    return () => mq.removeEventListener("change", apply);
  }, [mode, accent]);
  return {
    pet,
    save: async (next: Pet | null) => setPet(await store(next)),
    mode,
    setMode,
    accent,
    setAccent,
  };
}
export function Companion({
  pet,
  state = "空闲",
}: {
  pet: Pet | null;
  state?: string;
}) {
  const [frame, setFrame] = useState(0),
    [hover, onHover] = useState(false);
  const [visible, setVisible] = useState(!document.hidden);
  const [row, ms] =
    frames[hover && state === "空闲" ? "招手" : state] || frames["空闲"];
  useEffect(() => {
    const change = () => setVisible(!document.hidden);
    document.addEventListener("visibilitychange", change);
    return () => document.removeEventListener("visibilitychange", change);
  }, []);
  useEffect(() => {
    setFrame(0);
    if (
      !visible ||
      !pet?.sheet ||
      matchMedia("(prefers-reduced-motion:reduce)").matches
    )
      return;
    let handle: number;
    function loop(n: number) {
      setFrame(n);
      handle = window.setTimeout(() => loop((n + 1) % ms.length), ms[n]);
    }
    loop(0);
    return () => clearTimeout(handle);
  }, [pet, ms, visible]);
  return (
    <span
      className={
        "companion " + (state === "复盘" || state === "工作" ? "working" : "")
      }
      onMouseEnter={() => onHover(true)}
      onMouseLeave={() => onHover(false)}
      title={"记忆伴侣 · " + state}
    >
      {visible &&
        (pet?.sheet ? (
          <span
            className="sheet"
            style={{
              backgroundImage: 'url("' + pet.url + '")',
              backgroundPosition: (frame * 100) / 7 + "% " + row * 10 + "%",
            }}
          />
        ) : pet ? (
          <img alt={pet.name} src={pet.url} />
        ) : (
          <svg viewBox="0 0 104 98" aria-hidden="true">
            <defs>
              <linearGradient id={"shell" + state} x2="0" y2="1">
                <stop stopColor="#fff" />
                <stop offset="1" stopColor="#bedbff" />
              </linearGradient>
            </defs>
            <path d="M52 28V12" stroke="#779edc" strokeWidth="4" />
            <circle cx="52" cy="10" r="6" fill="var(--accent)" />
            <rect x="2" y="42" rx="8" width="100" height="22" fill="#83a6ea" />
            <rect
              x="11"
              y="21"
              width="82"
              height="64"
              rx="29"
              fill={"url(#shell" + state + ")"}
            />
            <rect x="19" y="33" width="66" height="39" rx="17" fill="#172e59" />
            <g fill="#86f9f3" className="blink">
              <rect
                x="33"
                y="44"
                width="7"
                height={state === "完成" ? 6 : 14}
                rx="4"
              />
              <rect
                x="64"
                y="44"
                width="7"
                height={state === "完成" ? 6 : 14}
                rx="4"
              />
            </g>
            <path
              d={
                state === "空结果"
                  ? "M47 61 Q52 54 57 61"
                  : "M47 58 Q52 65 57 58"
              }
              fill="none"
              stroke="#86f9f3"
              strokeLinecap="round"
              strokeWidth="3"
            />
          </svg>
        ))}
    </span>
  );
}
export function Appearance({
  a,
  api,
}: {
  a: ReturnType<typeof useAppearance>;
  api: (action: string, fields?: any) => Promise<any>;
}) {
  const [preview, setPreview] = useState("空闲"),
    [status, setStatus] = useState(""),
    [pets, setPets] = useState<Pet[]>([]);
  async function save(p: Pet | null) {
    try {
      if (p) {
        const image = new Image();
        image.src = p.url;
        await image.decode();
      }
      await a.save(p);
      setStatus(p ? "已应用 " + p.name : "已恢复默认伴侣");
    } catch {
      setStatus("图片无法读取或保存，请尝试更小的 PNG、GIF 或 WebP 文件。");
    }
  }
  function pick(f: File, sheet: boolean) {
    if (f.size > 16 * 1024 * 1024) {
      setStatus("图片请控制在 16 MB 内");
      return;
    }
    const reader = new FileReader();
    reader.onload = () =>
      save({ name: f.name, url: String(reader.result), sheet });
    reader.onerror = () => setStatus("文件读取失败");
    reader.readAsDataURL(f);
  }
  return (
    <>
      <h1>外观与个性化</h1>
      <section className="box">
        <h2>显示模式</h2>
        <div className="row wrap preferences">
          {["system", "light", "dark"].map((v, i) => {
            const Icon = [Monitor, Sun, Moon][i];
            return (
              <button
                key={v}
                className={a.mode === v ? "primary" : ""}
                onClick={() => a.setMode(v)}
              >
                <Icon />
                {["跟随系统", "浅色", "深色"][i]}
              </button>
            );
          })}
        </div>
        <h2>主题色</h2>
        <div className="row wrap preferences">
          {[
            "#245ed6",
            "#0a7965",
            "#53658e",
            "#864bbc",
            "#aa4663",
            "#b45826",
            "#2f6688",
          ].map((c, i) => (
            <button
              key={c}
              className="swatch"
              title={
                ["晴空", "松石", "暮光", "鸢尾", "玫瑰", "琥珀", "深海"][i]
              }
              style={{
                background: c,
                outline: a.accent === c ? "2px solid var(--accent)" : "none",
              }}
              onClick={() => a.setAccent(c)}
            />
          ))}
          <input
            type="color"
            aria-label="自定义主题色"
            value={a.accent}
            onChange={(e) => a.setAccent(e.target.value)}
          />
          自定义
        </div>
      </section>
      <section className="box">
        <h2>记忆伴侣</h2>
        <div className="row preferences">
          <Companion pet={a.pet} state={preview} />
          <div className="grow">
            <strong>{a.pet?.name || "默认伴侣"}</strong>
            <div className="row wrap preferences">
              {Object.keys(frames).map((s) => (
                <button
                  key={s}
                  className={preview === s ? "primary" : ""}
                  onClick={() => setPreview(s)}
                >
                  {s}
                </button>
              ))}
            </div>
          </div>
        </div>
        <div className="row wrap preferences">
          {[false, true].map((sheet) => (
            <label className="pick" key={String(sheet)}>
              <Upload />
              {sheet ? "导入 V2 精灵图" : "导入头像或动图"}
              <input
                type="file"
                accept={
                  sheet
                    ? "image/webp,image/png"
                    : "image/png,image/apng,image/jpeg,image/gif,image/webp"
                }
                onChange={(e) => {
                  const file = e.target.files?.[0];
                  if (file) pick(file, sheet);
                  e.target.value = "";
                }}
              />
            </label>
          ))}
          <button
            onClick={async () => {
              try {
                const r = await api("pets");
                setPets(r.pets);
                setStatus(
                  r.pets.length ? "选择下方宠物" : "未发现本机 Codex V2 宠物",
                );
              } catch (e) {
                setStatus(String(e));
              }
            }}
          >
            <PawPrint />从 Codex 导入
          </button>
          <button onClick={() => save(null)}>恢复默认</button>
        </div>
        <p>
          头像支持 PNG、JPEG、GIF、APNG 与 WebP。Codex V2 精灵图为 8 列 × 11
          行。图片只保存在本机。
        </p>
        <p role="status">{status}</p>
        <div className="row wrap">
          {pets.map((pet, i) => (
            <button key={i} onClick={() => save({ ...pet, sheet: true })}>
              <Companion pet={{ ...pet, sheet: true }} />
              {pet.name}
            </button>
          ))}
        </div>
      </section>
    </>
  );
}
