import { useEffect, useId, useState } from "react";
import { Monitor, Moon, PawPrint, Sun, Upload } from "lucide-react";

export type Pet = { name: string; url: string; sheet?: boolean };

const DEFAULT_ACCENT = "#0071e3";
const frames: Record<string, [number, number[]]> = {
  空闲: [0, [280, 110, 110, 140, 140, 320]],
  招手: [3, [140, 140, 140, 280]],
  工作: [7, [120, 120, 120, 120, 120, 220]],
  复盘: [8, [150, 150, 150, 150, 150, 280]],
  完成: [4, [140, 140, 140, 140, 280]],
  空结果: [5, [140, 140, 140, 140, 140, 140, 140, 240]],
};

const accentPresets = [
  { value: "#0071e3", label: "晴空" },
  { value: "#5e5ce6", label: "紫晶" },
  { value: "#34aadc", label: "海湾" },
  { value: "#30a46c", label: "松石" },
  { value: "#ff9f0a", label: "琥珀" },
  { value: "#ff375f", label: "玫瑰" },
  { value: "#1d1d1f", label: "石墨" },
] as const;

const modeOptions = [
  { value: "system", label: "跟随系统", Icon: Monitor },
  { value: "light", label: "浅色", Icon: Sun },
  { value: "dark", label: "深色", Icon: Moon },
] as const;

function normalizeAccent(value: string | null | undefined) {
  const raw = String(value || "").trim().toLowerCase();
  if (/^#[0-9a-f]{3}$/.test(raw)) {
    return "#" + raw.slice(1).split("").map((x) => x + x).join("");
  }
  return /^#[0-9a-f]{6}$/.test(raw) ? raw : DEFAULT_ACCENT;
}

function hexRgb(value: string) {
  const hex = normalizeAccent(value);
  return [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16));
}

function mixHex(first: string, second: string, secondWeight: number) {
  const a = hexRgb(first);
  const b = hexRgb(second);
  const weight = Math.max(0, Math.min(1, secondWeight));
  return (
    "#" +
    a
      .map((channel, index) =>
        Math.round(channel * (1 - weight) + b[index] * weight)
          .toString(16)
          .padStart(2, "0"),
      )
      .join("")
  );
}

function colorIsLight(value: string) {
  const [r, g, b] = hexRgb(value);
  return r * 0.299 + g * 0.587 + b * 0.114 > 153;
}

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
    () => normalizeAccent(localStorage.getItem("theme-accent")),
  );
  const [nickname, updateNickname] = useState(
    () => localStorage.getItem("pet-nickname") || "",
  );

  function setMode(value: string) {
    const next = value === "light" || value === "dark" ? value : "system";
    localStorage.setItem("theme-mode", next);
    updateMode(next);
  }

  function setAccent(value: string) {
    const next = normalizeAccent(value);
    localStorage.setItem("theme-accent", next);
    updateAccent(next);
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
      if (e.key === "theme-mode")
        updateMode(
          e.newValue === "light" || e.newValue === "dark" ? e.newValue : "system",
        );
      if (e.key === "theme-accent") updateAccent(normalizeAccent(e.newValue));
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
    const mq = window.matchMedia?.("(prefers-color-scheme:dark)");
    const apply = () => {
      const root = document.documentElement;
      const accentHex = normalizeAccent(accent);
      const systemDark = !!mq?.matches;
      const isDark = mode === "dark" || (mode === "system" && systemDark);
      const [r, g, b] = hexRgb(accentHex);
      const rail = isDark ? "rgba(15, 23, 42, .66)" : "rgba(255, 255, 255, .62)";
      const surface = isDark ? "#1d2532" : "rgba(255, 255, 255, .82)";
      const border = isDark ? "rgba(255, 255, 255, .13)" : "rgba(15, 23, 42, .08)";
      root.dataset.mode = isDark ? "dark" : "light";
      root.style.setProperty("--tint", accentHex);
      root.style.setProperty("--bc-accent", accentHex);
      root.style.setProperty(
        "--bc-accent-soft",
        `rgba(${r}, ${g}, ${b}, ${isDark ? ".22" : ".12"})`,
      );
      root.style.setProperty("--pdm-accent", accentHex);
      root.style.setProperty(
        "--pdm-accent-soft",
        `rgba(${r}, ${g}, ${b}, ${isDark ? ".24" : ".10"})`,
      );
      // Keep the rail translucent so the ambient background remains visible through the glass.
      root.style.setProperty("--pdm-rail", rail);
      root.style.setProperty("--pdm-canvas", isDark ? "#111722" : "#f6f8fc");
      root.style.setProperty("--pdm-border", border);
      root.style.setProperty("--accent", isDark ? mixHex(accentHex, "#ffffff", 0.5) : mixHex(accentHex, "#12213c", 0.1));
      root.style.setProperty(
        "--soft",
        `rgba(${r}, ${g}, ${b}, ${isDark ? ".19" : ".08"})`,
      );
      root.style.setProperty("--sidebar", rail);
      root.style.setProperty("--surface", surface);
      root.style.setProperty("--onAccent", colorIsLight(accentHex) ? "#101721" : "#fff");
    };
    apply();
    mq?.addEventListener?.("change", apply);
    return () => mq?.removeEventListener?.("change", apply);
  }, [mode, accent]);

  return {
    pet,
    nickname,
    setNickname,
    displayName: nickname.trim() || pet?.name || "骑士",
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
  const [visible, setVisible] = useState(
    typeof document === "undefined" || !document.hidden,
  );
  const [row, ms] =
    frames[hover && state === "空闲" ? "招手" : state] || frames["空闲"];
  useEffect(() => {
    const change = () => setVisible(!document.hidden);
    document.addEventListener("visibilitychange", change);
    return () => document.removeEventListener("visibilitychange", change);
  }, []);
  useEffect(() => {
    setFrame(0);
    const reducedMotion =
      typeof window !== "undefined" &&
      window.matchMedia?.("(prefers-reduced-motion:reduce)").matches;
    if (!visible || !pet?.sheet || reducedMotion) return;
    let handle: number;
    function loop(n: number) {
      setFrame(n);
      handle = window.setTimeout(() => loop((n + 1) % ms.length), ms[n]);
    }
    loop(0);
    return () => clearTimeout(handle);
  }, [pet, ms, visible]);
  const reducedMotion =
    typeof window !== "undefined" &&
    window.matchMedia?.("(prefers-reduced-motion:reduce)").matches;
  return (
    <span
      className={
        "companion companion-orb " +
        (state === "复盘" || state === "工作" ? "working" : "")
      }
      onMouseEnter={() => onHover(true)}
      onMouseLeave={() => onHover(false)}
      title={"记忆伴侣 · " + state}
      aria-label={"记忆伴侣，" + state}
      role="img"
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
                <stop stopColor="var(--bc-accent, var(--tint))" stopOpacity=".4" />
                <stop offset=".3" stopColor="#78c8ef" stopOpacity=".66" />
                <stop stopColor="var(--bc-accent, var(--tint))" offset=".74" stopOpacity=".96" />
                <stop offset="1" stopColor="var(--bc-accent, var(--tint))" stopOpacity=".43" />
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
              {visible && !reducedMotion && (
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

const appearanceStyles = `
.pdm-appearance {
  --appearance-edge: color-mix(in srgb, var(--line, #dfe6ef) 72%, transparent);
  width: 100%;
  max-width: 780px;
  margin: 0 auto;
  padding: 20px 0 30px;
  color: var(--ink, #202f43);
}
.pdm-appearance * { min-width: 0; }
.pdm-appearance .appearance-heading {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  gap: 18px;
  margin-bottom: 20px;
}
.pdm-appearance .appearance-kicker {
  margin: 0 0 7px;
  color: var(--bc-accent, var(--accent, #0071e3));
  font-size: 11px;
  font-weight: 700;
  letter-spacing: .12em;
  text-transform: uppercase;
}
.pdm-appearance h1 {
  margin: 0;
  color: var(--ink, #202f43);
  font-size: clamp(24px, 4vw, 31px);
  letter-spacing: -.035em;
  line-height: 1.1;
}
.pdm-appearance .appearance-intro {
  max-width: 440px;
  margin: 9px 0 0;
  color: var(--muted, #68768a);
  font-size: 13px;
  line-height: 1.65;
}
.pdm-appearance .appearance-sync {
  display: inline-flex;
  align-items: center;
  flex: 0 0 auto;
  gap: 7px;
  padding: 7px 10px;
  border: 1px solid var(--appearance-edge);
  border-radius: 999px;
  color: var(--muted, #68768a);
  background: color-mix(in srgb, var(--surface, #fff) 72%, transparent);
  font-size: 11px;
  white-space: nowrap;
}
.pdm-appearance .appearance-sync i {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: #35b778;
  box-shadow: 0 0 0 4px rgba(53,183,120,.12);
}
.pdm-appearance .appearance-card {
  margin: 14px 0;
  padding: 19px;
  border: 1px solid var(--appearance-edge);
  border-radius: 21px;
  background: color-mix(in srgb, var(--surface, #fff) 78%, transparent);
  box-shadow: inset 0 0 0 1px rgba(255,255,255,.5), 0 14px 34px -24px rgba(25,38,65,.28);
  backdrop-filter: saturate(180%) blur(22px);
  -webkit-backdrop-filter: saturate(180%) blur(22px);
}
.pdm-appearance .section-heading {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 14px;
  margin-bottom: 15px;
}
.pdm-appearance .section-heading h2 {
  margin: 0;
  color: var(--ink, #202f43);
  font-size: 16px;
  letter-spacing: -.015em;
}
.pdm-appearance .section-heading p {
  margin: 4px 0 0;
  color: var(--muted, #68768a);
  font-size: 12px;
}
.pdm-appearance .section-value {
  flex: 0 0 auto;
  padding: 5px 9px;
  border-radius: 999px;
  color: var(--bc-accent, var(--accent, #0071e3));
  background: var(--bc-accent-soft, rgba(0,113,227,.12));
  font-size: 11px;
  font-weight: 650;
}
.pdm-appearance .mode-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 10px;
}
.pdm-appearance .mode-card {
  display: block;
  padding: 9px;
  border: 1px solid var(--appearance-edge);
  border-radius: 15px;
  color: var(--muted, #68768a);
  background: color-mix(in srgb, var(--surface, #fff) 55%, transparent);
  text-align: left;
  transition: border-color .18s ease, box-shadow .18s ease, transform .18s ease;
}
.pdm-appearance .mode-card:hover { transform: translateY(-1px); }
.pdm-appearance .mode-card.selected {
  border-color: color-mix(in srgb, var(--bc-accent, #0071e3) 52%, transparent);
  box-shadow: 0 0 0 3px var(--bc-accent-soft, rgba(0,113,227,.12)), 0 8px 18px -14px rgba(0,113,227,.5);
  color: var(--ink, #202f43);
}
.pdm-appearance .mode-preview {
  display: block;
  height: 55px;
  overflow: hidden;
  position: relative;
  border: 1px solid rgba(28,36,52,.09);
  border-radius: 10px;
  background: #f5f7fb;
}
.pdm-appearance .mode-preview::before {
  content: "";
  display: block;
  width: 31%;
  height: 100%;
  background: #e8ecf4;
  box-shadow: 16px 8px 0 -7px #b8c2d3, 16px 18px 0 -7px #b8c2d3, 16px 28px 0 -7px #b8c2d3;
}
.pdm-appearance .mode-preview::after {
  content: "";
  display: block;
  position: absolute;
  top: 10px;
  right: 10px;
  width: 44%;
  height: 9px;
  border-radius: 6px;
  background: #fff;
  box-shadow: 0 14px 0 #fff, 0 28px 0 #fff;
}
.pdm-appearance .mode-preview.dark { background: #161b26; border-color: rgba(255,255,255,.11); }
.pdm-appearance .mode-preview.dark::before { background: #252e3d; box-shadow: 16px 8px 0 -7px #8392a8, 16px 18px 0 -7px #8392a8, 16px 28px 0 -7px #8392a8; }
.pdm-appearance .mode-preview.dark::after { background: #303b4d; box-shadow: 0 14px 0 #303b4d, 0 28px 0 #303b4d; }
.pdm-appearance .mode-preview.system { background: linear-gradient(90deg, #f5f7fb 0 50%, #161b26 50%); }
.pdm-appearance .mode-preview.system::before { background: #e8ecf4; box-shadow: 16px 8px 0 -7px #b8c2d3, 16px 18px 0 -7px #b8c2d3, 16px 28px 0 -7px #b8c2d3; }
.pdm-appearance .mode-preview.system::after { right: 9px; width: 37%; background: #303b4d; box-shadow: 0 14px 0 #303b4d, 0 28px 0 #303b4d; }
.pdm-appearance .mode-label {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-top: 9px;
  font-size: 12px;
  font-weight: 650;
}
.pdm-appearance .mode-label svg { width: 15px; height: 15px; }
.pdm-appearance .accent-grid {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 9px;
}
.pdm-appearance .accent-choice {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  min-height: 38px;
  padding: 6px 10px 6px 7px;
  border: 1px solid var(--appearance-edge);
  border-radius: 999px;
  color: var(--muted, #68768a);
  background: color-mix(in srgb, var(--surface, #fff) 55%, transparent);
  font-size: 11px;
}
.pdm-appearance .accent-choice.selected {
  border-color: color-mix(in srgb, var(--bc-accent, #0071e3) 48%, transparent);
  color: var(--ink, #202f43);
  box-shadow: 0 0 0 3px var(--bc-accent-soft, rgba(0,113,227,.12));
}
.pdm-appearance .accent-dot {
  width: 23px;
  height: 23px;
  flex: 0 0 23px;
  border-radius: 50%;
  background: var(--swatch);
  box-shadow: inset 0 0 0 1px rgba(255,255,255,.66), 0 3px 7px rgba(25,38,65,.16);
}
.pdm-appearance .custom-accent {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  min-height: 38px;
  padding: 6px 11px 6px 7px;
  border: 1px dashed var(--appearance-edge);
  border-radius: 999px;
  color: var(--muted, #68768a);
  cursor: pointer;
  font-size: 11px;
}
.pdm-appearance .custom-accent input {
  width: 23px;
  height: 23px;
  padding: 0;
  border: 0;
  border-radius: 50%;
  overflow: hidden;
  cursor: pointer;
}
.pdm-appearance .companion-layout {
  display: grid;
  grid-template-columns: minmax(180px, .72fr) minmax(0, 1.28fr);
  gap: 14px;
  align-items: stretch;
}
.pdm-appearance .companion-stage {
  display: grid;
  min-height: 178px;
  place-items: center;
  position: relative;
  overflow: hidden;
  border: 1px solid var(--appearance-edge);
  border-radius: 17px;
  background: radial-gradient(circle at 50% 42%, var(--bc-accent-soft, rgba(0,113,227,.13)), transparent 64%), color-mix(in srgb, var(--surface, #fff) 58%, transparent);
}
.pdm-appearance .companion-stage::after {
  content: "";
  width: 76px;
  height: 12px;
  position: absolute;
  bottom: 24px;
  border-radius: 50%;
  background: rgba(42,56,82,.12);
  filter: blur(8px);
}
.pdm-appearance .companion-stage .companion { position: relative; z-index: 1; width: 112px; height: 112px; }
.pdm-appearance .companion-controls { display: flex; flex-direction: column; justify-content: center; gap: 14px; }
.pdm-appearance .companion-label { display: grid; gap: 7px; color: var(--muted, #68768a); font-size: 11px; font-weight: 650; }
.pdm-appearance .companion-label input {
  width: 100%;
  padding: 10px 12px;
  border: 1px solid var(--appearance-edge);
  border-radius: 11px;
  background: color-mix(in srgb, var(--surface, #fff) 64%, transparent);
  color: var(--ink, #202f43);
  font-size: 13px;
}
.pdm-appearance .state-picker { display: flex; flex-wrap: wrap; gap: 7px; }
.pdm-appearance .state-picker button {
  padding: 6px 9px;
  border: 1px solid var(--appearance-edge);
  border-radius: 999px;
  color: var(--muted, #68768a);
  background: transparent;
  font-size: 11px;
}
.pdm-appearance .state-picker button.selected {
  border-color: color-mix(in srgb, var(--bc-accent, #0071e3) 45%, transparent);
  color: var(--bc-accent, #0071e3);
  background: var(--bc-accent-soft, rgba(0,113,227,.12));
}
.pdm-appearance .import-grid { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 15px; }
.pdm-appearance .import-button,
.pdm-appearance .import-grid > button {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 7px;
  min-height: 38px;
  padding: 7px 12px;
  border: 1px solid var(--appearance-edge);
  border-radius: 11px;
  color: var(--muted, #68768a);
  background: color-mix(in srgb, var(--surface, #fff) 56%, transparent);
  font-size: 11px;
  font-weight: 600;
}
.pdm-appearance .import-button:hover,
.pdm-appearance .import-grid > button:hover { color: var(--bc-accent, #0071e3); border-color: var(--bc-accent, #0071e3); }
.pdm-appearance .import-button { position: relative; overflow: hidden; cursor: pointer; }
.pdm-appearance .import-button input { position: absolute; inset: 0; width: 100%; height: 100%; padding: 0; opacity: 0; cursor: pointer; }
.pdm-appearance .import-grid svg { width: 15px; height: 15px; }
.pdm-appearance .companion-help { margin: 13px 0 0; color: var(--muted, #68768a); font-size: 11px; line-height: 1.65; }
.pdm-appearance .companion-status { min-height: 20px; margin: 9px 0 0; color: var(--bc-accent, #0071e3); font-size: 11px; }
.pdm-appearance .pet-list { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 8px; }
.pdm-appearance .pet-option { display: inline-flex; align-items: center; gap: 7px; padding: 6px 9px; border: 1px solid var(--appearance-edge); border-radius: 11px; background: color-mix(in srgb, var(--surface, #fff) 56%, transparent); color: var(--ink, #202f43); font-size: 11px; }
.pdm-appearance .pet-option .companion { width: 30px; height: 30px; animation: none; }
@media (max-width: 620px) {
  .pdm-appearance .appearance-heading { align-items: flex-start; flex-direction: column; gap: 10px; }
  .pdm-appearance .mode-grid { grid-template-columns: 1fr; }
  .pdm-appearance .mode-preview { height: 48px; }
  .pdm-appearance .companion-layout { grid-template-columns: 1fr; }
  .pdm-appearance .companion-stage { min-height: 145px; }
}
`;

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

  const currentMode = modeOptions.find((item) => item.value === a.mode)?.label || "跟随系统";

  return (
    <div className="pdm-appearance">
      <style>{appearanceStyles}</style>
      <div className="appearance-heading">
        <div>
          <p className="appearance-kicker">PERSONAL DIGITAL MEMORY</p>
          <h1>外观与个性化</h1>
          <p className="appearance-intro">
            调整记忆空间的氛围、强调色与陪伴你的本地精灵。设置会保存在当前设备。
          </p>
        </div>
        <span className="appearance-sync"><i />本机设置已同步</span>
      </div>

      <section className="appearance-card" aria-labelledby="appearance-mode-title">
        <div className="section-heading">
          <div>
            <h2 id="appearance-mode-title">外观模式</h2>
            <p>选择记忆空间在不同光线下的呈现方式</p>
          </div>
          <span className="section-value">{currentMode}</span>
        </div>
        <div className="mode-grid">
          {modeOptions.map(({ value, label, Icon }) => (
            <button
              type="button"
              key={value}
              className={"mode-card " + (a.mode === value ? "selected" : "")}
              aria-pressed={a.mode === value}
              onClick={() => a.setMode(value)}
            >
              <span className={"mode-preview " + value} aria-hidden="true" />
              <span className="mode-label"><Icon />{label}</span>
            </button>
          ))}
        </div>
      </section>

      <section className="appearance-card" aria-labelledby="appearance-accent-title">
        <div className="section-heading">
          <div>
            <h2 id="appearance-accent-title">强调色</h2>
            <p>用于导航、按钮和记忆伴侣的微光</p>
          </div>
          <span className="section-value" style={{ color: a.accent, background: "var(--bc-accent-soft)" }}>●</span>
        </div>
        <div className="accent-grid">
          {accentPresets.map((item) => (
            <button
              type="button"
              key={item.value}
              className={"accent-choice " + (a.accent === item.value ? "selected" : "")}
              aria-label={item.label + "强调色"}
              aria-pressed={a.accent === item.value}
              onClick={() => a.setAccent(item.value)}
            >
              <span className="accent-dot" style={{ "--swatch": item.value } as React.CSSProperties} />
              <span>{item.label}</span>
            </button>
          ))}
          <label className="custom-accent">
            <input
              type="color"
              aria-label="自定义强调色"
              value={a.accent}
              onChange={(e) => a.setAccent(e.target.value)}
            />
            <span>自定义</span>
          </label>
        </div>
      </section>

      <section className="appearance-card" aria-labelledby="companion-title">
        <div className="section-heading">
          <div>
            <h2 id="companion-title">动态伴侣</h2>
            <p>让骑士在侧栏与首页安静守护你的记忆</p>
          </div>
          <span className="section-value">{a.displayName}</span>
        </div>
        <div className="companion-layout">
          <div className="companion-stage">
            <Companion pet={a.pet} state={preview} />
          </div>
          <div className="companion-controls">
            <label className="companion-label">
              伴侣昵称
              <input
                type="text"
                placeholder={a.pet?.name || "骑士"}
                maxLength={20}
                value={a.nickname}
                onChange={(e) => a.setNickname(e.target.value)}
              />
            </label>
            <div>
              <p className="companion-label">动作预览</p>
              <div className="state-picker" role="group" aria-label="动作预览">
                {Object.keys(frames).map((state) => (
                  <button
                    type="button"
                    key={state}
                    className={preview === state ? "selected" : ""}
                    aria-pressed={preview === state}
                    onClick={() => setPreview(state)}
                  >
                    {state}
                  </button>
                ))}
              </div>
            </div>
          </div>
        </div>
        <div className="import-grid">
          {[false, true].map((sheet) => (
            <label className="import-button" key={String(sheet)}>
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
            type="button"
            onClick={async () => {
              try {
                const r = await api("pets");
                setPets(r.pets);
                setStatus(r.pets.length ? "选择下方宠物" : "未发现本机 Codex V2 宠物");
              } catch (e) {
                setStatus(String(e));
              }
            }}
          >
            <PawPrint />从 Codex 导入
          </button>
          <button type="button" onClick={() => save(null)}>恢复默认</button>
        </div>
        <p className="companion-help">
          头像支持 PNG、JPEG、GIF、APNG 与 WebP。Codex V2 精灵图为 8 列 × 11 行，图片只保存在本机。
        </p>
        <p className="companion-status" role="status">{status}</p>
        {pets.length > 0 && (
          <div className="pet-list" aria-label="本机 Codex V2 宠物">
            {pets.map((pet, i) => (
              <button
                type="button"
                className="pet-option"
                key={i}
                onClick={() => save({ ...pet, sheet: true })}
              >
                <Companion pet={{ ...pet, sheet: true }} />
                {pet.name}
              </button>
            ))}
          </div>
        )}
      </section>
    </div>
  );
}
