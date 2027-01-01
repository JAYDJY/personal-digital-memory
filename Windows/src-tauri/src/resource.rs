//! Main-process metrics. Child WebView and Python processes are not included.
use serde_json::{json, Value};
use std::{
    fs,
    path::{Path, PathBuf},
    sync::Mutex,
    time::{Duration, Instant},
};

#[derive(Default)]
struct Samples {
    process: Option<(Instant, u64)>,
    disk: Option<(Instant, u64)>,
}

impl Samples {
    fn cpu(&mut self, now: Instant, ticks: u64) -> Option<f64> {
        // GetProcessTimes reports kernel and user work in 100 ns units.
        let previous = self.process.replace((now, ticks))?;
        let elapsed = now.saturating_duration_since(previous.0).as_secs_f64();
        if elapsed < 0.05 {
            self.process = Some(previous);
            return None;
        }
        Some(ticks.saturating_sub(previous.1) as f64 / 100_000.0 / elapsed)
    }

    fn disk(&mut self, root: &Path) -> u64 {
        if let Some((then, bytes)) = self.disk {
            if then.elapsed() < Duration::from_secs(30) {
                return bytes;
            }
        }
        let bytes = directory_bytes(root);
        self.disk = Some((Instant::now(), bytes));
        bytes
    }
}

fn directory_bytes(root: &Path) -> u64 {
    let mut pending = vec![root.to_owned()];
    let mut bytes = 0u64;
    while let Some(path) = pending.pop() {
        let Ok(info) = fs::symlink_metadata(&path) else {
            continue;
        };
        #[cfg(windows)]
        {
            use std::os::windows::fs::MetadataExt;
            // Reject junctions and all other reparse points.
            if info.file_attributes() & 0x400 != 0 {
                continue;
            }
        }
        if info.is_file() {
            bytes = bytes.saturating_add(info.len());
        } else if info.is_dir() {
            if let Ok(entries) = fs::read_dir(path) {
                pending.extend(entries.flatten().map(|entry| entry.path()));
            }
        }
    }
    bytes
}

#[cfg(windows)]
fn process() -> Result<(u64, usize), String> {
    use windows_sys::Win32::{
        Foundation::FILETIME,
        System::{
            ProcessStatus::{K32GetProcessMemoryInfo, PROCESS_MEMORY_COUNTERS},
            Threading::{GetCurrentProcess, GetProcessTimes},
        },
    };
    let mut start = FILETIME::default();
    let mut end = FILETIME::default();
    let mut kernel = FILETIME::default();
    let mut user = FILETIME::default();
    let size = std::mem::size_of::<PROCESS_MEMORY_COUNTERS>() as u32;
    let mut mem = PROCESS_MEMORY_COUNTERS {
        cb: size,
        ..Default::default()
    };
    // SAFETY: the pseudo-handle is valid for the current process, and
    // each output refers to distinct storage of the Win32 ABI struct type.
    unsafe {
        let handle = GetCurrentProcess();
        if GetProcessTimes(handle, &mut start, &mut end, &mut kernel, &mut user) == 0
            || K32GetProcessMemoryInfo(handle, &mut mem, size) == 0
        {
            return Err(std::io::Error::last_os_error().to_string());
        }
    }
    let ticks = |t: FILETIME| (u64::from(t.dwHighDateTime) << 32) | u64::from(t.dwLowDateTime);
    Ok((ticks(kernel) + ticks(user), mem.WorkingSetSize))
}

#[cfg(not(windows))]
fn process() -> Result<(u64, usize), String> {
    Err("仅 Windows 版提供运行监测".into())
}

pub async fn sample() -> Result<Value, String> {
    static SAMPLES: Mutex<Samples> = Mutex::new(Samples {
        process: None,
        disk: None,
    });
    tauri::async_runtime::spawn_blocking(|| {
        let mut state = SAMPLES.lock().map_err(|_| "资源监测不可用")?;
        let (ticks, memory) = process()?;
        let cpu = state.cpu(Instant::now(), ticks);
        let base = PathBuf::from(std::env::var_os("LOCALAPPDATA").ok_or("没有本地数据目录")?);
        if !base.is_absolute() {
            return Err("无效的本地目录".to_owned());
        }
        let disk = state.disk(&base.join("个人数字记忆").join("Windows"));
        Ok(json!({"cpu": cpu, "memory": memory, "disk": disk}))
    })
    .await
    .map_err(|e| e.to_string())?
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn rate_is_per_core() {
        let mut samples = Samples::default();
        let now = Instant::now();
        assert_eq!(samples.cpu(now, 1_000_000), None);
        assert_eq!(samples.cpu(now, 1_000_000), None);
        assert_eq!(
            samples.cpu(now + Duration::from_secs(1), 6_000_000),
            Some(50.0)
        );
        assert_eq!(
            samples.cpu(now + Duration::from_secs(2), 26_000_000),
            Some(200.0)
        );
    }

    #[test]
    fn disk_cache_and_link_boundary() {
        let mut samples = Samples::default();
        let root = std::env::temp_dir().join(format!(
            "pdm-metric-{}-{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        fs::create_dir(&root).unwrap();
        fs::create_dir(root.join("repo")).unwrap();
        fs::write(root.join("repo/data"), b"test").unwrap();
        #[cfg(unix)]
        std::os::unix::fs::symlink(&root, root.join("repo/cycle")).unwrap();
        assert_eq!(samples.disk(&root), 4);
        fs::write(root.join("db"), b"db").unwrap();
        assert_eq!(samples.disk(&root), 4);
        assert_eq!(directory_bytes(&root), 6);
        fs::remove_dir_all(root).unwrap();
    }
}
