import { useEffect, useState, useId } from "react";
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
  const [mode, updateMode] = useState(
    () => localStorage.getItem("theme-mode") || "system",
  );
  const [accent, updateAccent] = useState(
    () => localStorage.getItem("theme-accent") || "#7951da",
  );
  const [nickname, updateNickname] = useState(
    () => localStorage.getItem("pet-nickname") || "",
  );
  function setMode(value: string) {
    localStorage.setItem("theme-mode", value);
    updateMode(value);
  }
  function setAccent(value: string) {
    localStorage.setItem("theme-accent", value);
    updateAccent(value);
  }
  function setNickname(value: string) {
    localStorage.setItem("pet-nickname", value);
    updateNickname(value);
  }
  useEffect(() => {
    let generation = 0;
    function reload() {
      const current = ++generation;
      store()
        .then((value) => {
          if (current === generation) setPet(value);
        })
        .catch(() => {});
    }
    function sync(e: StorageEvent) {
      if (e.key === "pet-avatar") reload();
      if (e.key === "theme-mode") updateMode(e.newValue || "system");
      if (e.key === "theme-accent") updateAccent(e.newValue || "#7951da");
      if (e.key === "pet-nickname") updateNickname(e.newValue || "");
    }
    window.addEventListener("storage", sync);
    reload();
    return () => {
      generation++;
      window.removeEventListener("storage", sync);
    };
  }, []);
  useEffect(() => {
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
    nickname,
    setNickname,
    displayName: nickname.trim() || pet?.name || "记忆伴侣",
    save: async (next: Pet | null) => {
      setPet(await store(next));
      localStorage.setItem("pet-avatar", String(Date.now()));
    },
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
  const gradient = useId();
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
          <svg
            viewBox="0 0 104 104"
            aria-hidden="true"
            style={{ overflow: "visible" }}
          >
            <defs>
              <linearGradient id={gradient}>
                <stop stopColor="var(--tint)" stopOpacity=".4" />
                <stop offset=".3" stopColor="#6fc3eb" stopOpacity=".66" />
                <stop offset=".74" stopColor="var(--tint)" stopOpacity=".96" />
                <stop offset="1" stopColor="var(--tint)" stopOpacity=".43" />
              </linearGradient>
            </defs>
            <g
              fill="none"
              stroke={"url(#" + gradient + ")"}
              strokeWidth={state === "完成" ? 10 : 8.5}
              opacity={state === "空结果" ? 0.58 : 1}
            >
              {[-4, 56, 116].map((angle) => (
                <ellipse
                  key={angle}
                  cx="52"
                  cy="52"
                  rx="44"
                  ry="19"
                  transform={"rotate(" + angle + " 52 52)"}
                />
              ))}
              {visible &&
                !matchMedia("(prefers-reduced-motion:reduce)").matches && (
                  <animateTransform
                    key={state}
                    attributeName="transform"
                    type="rotate"
                    from="0 52 52"
                    to="360 52 52"
                    dur={
                      state === "工作"
                        ? "3s"
                        : state === "复盘"
                          ? "5s"
                          : state === "完成"
                            ? "8s"
                            : hover || state === "招手"
                              ? "10s"
                              : "60s"
                    }
                    repeatCount="indefinite"
                  />
                )}
            </g>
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
            "#7951da",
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
        <label style={{ display: "block", marginTop: 12 }}>
          伴侣昵称
          <input
            type="text"
            placeholder={a.pet?.name || "记忆伴侣"}
            maxLength={20}
            value={a.nickname}
            onChange={(e) => a.setNickname(e.target.value)}
          />
        </label>
        <div className="row preferences">
          <Companion pet={a.pet} state={preview} />
          <div className="grow">
            <strong>{a.displayName}</strong>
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
