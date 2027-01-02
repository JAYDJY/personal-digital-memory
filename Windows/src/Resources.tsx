import { useEffect, useState } from "react";
import { invoke } from "@tauri-apps/api/core";
type Sample = { cpu: number | null; memory: number; disk: number };
function size(n?: number) {
  if (n == null || n < 0) return "--";
  if (n < 1024) return n + " B";
  if (n < 1048576) return (n / 1024).toFixed(1) + " KB";
  return n >= 1073741824
    ? (n / 1073741824).toFixed(2) + " GB"
    : (n / 1048576).toFixed(1) + " MB";
}
export function Resources({ cost }: { cost?: number }) {
  const [data, set] = useState<Sample>();
  useEffect(() => {
    if (!("__TAURI_INTERNALS__" in window)) return;
    let live = true,
      pending = false;
    async function update() {
      if (document.hidden || pending) return;
      pending = true;
      try {
        const value = await invoke<Sample>("resource_stats");
        if (live) set(value);
      } catch {
        if (live) set(undefined);
      } finally {
        pending = false;
      }
    }
    update();
    const id = setInterval(update, 3000);
    document.addEventListener("visibilitychange", update);
    return () => {
      live = false;
      clearInterval(id);
      document.removeEventListener("visibilitychange", update);
    };
  }, []);
  const cpu = data?.cpu == null ? "--" : data.cpu.toFixed(1) + "%";
  const price = cost == null ? "--" : "¥" + Number(cost).toFixed(2);
  return (
    <output
      className="meter resource-pill"
      aria-label={`资源状态 CPU ${cpu}，内存 ${size(data?.memory)}，磁盘 ${size(data?.disk)}，本月 ${price}`}
      title={
        "桌面主进程 CPU " +
        cpu +
        " · 工作集 " +
        size(data?.memory) +
        " · 本地数据 " +
        size(data?.disk) +
        " · 本月 " +
        price
      }
    >
      <span className="resource-bars" aria-hidden="true">
        <i />
        <i />
        <i />
      </span>
      <span>CPU {cpu} · 内存 {size(data?.memory)}</span>
      <span className="resource-secondary">· 磁盘 {size(data?.disk)} · 本月 {price}</span>
    </output>
  );
}
