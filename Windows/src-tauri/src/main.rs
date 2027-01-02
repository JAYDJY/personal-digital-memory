#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]
mod resource;
use serde_json::Value;
use std::{
    io::{BufRead, BufReader, Write},
    path::PathBuf,
    process::{Command, Stdio},
};
use tauri::{
    menu::{Menu, MenuItem},
    tray::TrayIconBuilder,
    Emitter, Manager,
};

#[cfg(windows)]
fn engine(app: &tauri::AppHandle) -> Result<PathBuf, String> {
    Ok(app
        .path()
        .resource_dir()
        .map_err(|e| e.to_string())?
        .join("engine/pdm-engine.exe"))
}

#[cfg(not(windows))]
fn engine(app: &tauri::AppHandle) -> Result<PathBuf, String> {
    let resource_dir = app.path().resource_dir().map_err(|e| e.to_string())?;
    let bundled = resource_dir.join("engine/engine.py");
    if bundled.is_file() {
        return Ok(bundled);
    }

    let development = PathBuf::from(
        "/Users/dingjinyu/Desktop/毕设/M7_Work/PersonalDigitalMemory/Windows/engine.py",
    );
    if development.is_file() {
        return Ok(development);
    }
    Err("找不到本地引擎，请完整解压程序。".to_owned())
}

#[cfg(windows)]
fn engine_command(path: PathBuf) -> Command {
    Command::new(path)
}

#[cfg(not(windows))]
fn engine_command(path: PathBuf) -> Command {
    let mut command = Command::new("python3");
    command
        .arg("-B")
        .arg(path)
        .env_remove("http_proxy")
        .env_remove("https_proxy")
        .env_remove("all_proxy")
        .env_remove("HTTP_PROXY")
        .env_remove("HTTPS_PROXY")
        .env_remove("ALL_PROXY")
        .env("PYTHONDONTWRITEBYTECODE", "1");
    command
}

#[tauri::command]
async fn choose() -> Option<String> {
    rfd::AsyncFileDialog::new()
        .pick_folder()
        .await
        .map(|p| p.path().display().to_string())
}

#[tauri::command]
async fn request(
    window: tauri::WebviewWindow,
    app: tauri::AppHandle,
    body: Value,
) -> Result<Value, String> {
    let action = body["action"].as_str().unwrap_or_default().to_string();
    let path = engine(&app)?;
    let result = tauri::async_runtime::spawn_blocking(move || {
        let mut cmd = engine_command(path);
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            cmd.creation_flags(0x08000000);
        }
        let mut child = cmd
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()
            .map_err(|_| "无法启动引擎，请完整解压程序。")?;
        let errors = child.stderr.take().ok_or("无法建立进度管道")?;
        let reader = std::thread::spawn(move || {
            for line in BufReader::new(errors).lines().map_while(Result::ok) {
                if let Some(data) = line.strip_prefix("__PDM_STREAM__:") {
                    if let Ok(event) = serde_json::from_str::<Value>(data) {
                        let _ = app.emit("review-progress", event);
                    }
                }
            }
        });
        let sent = child
            .stdin
            .take()
            .ok_or("输入管道不可用")?
            .write_all(body.to_string().as_bytes());
        let output = child.wait_with_output().map_err(|_| "无法读取引擎结果")?;
        let _ = reader.join();
        if sent.is_err() || !output.status.success() {
            return Err("本地引擎退出，请检查安装目录。".to_string());
        }
        serde_json::from_slice::<Value>(&output.stdout).map_err(|_| "引擎返回格式异常".to_string())
    })
    .await
    .map_err(|_| "任务中断".to_string())??;
    if window.label() == "settings"
        && result.get("error").is_none()
        && matches!(
            action.as_str(),
            "settings"
                | "mcp"
                | "add"
                | "remove"
                | "sync"
                | "autoSync"
                | "autostart"
                | "clearIndex"
        )
    {
        let _ = window.emit_to("main", "settings-changed", action);
    }
    Ok(result)
}

#[cfg(windows)]
fn start_background_engine(app: &tauri::AppHandle) {
    let path = match engine(app) {
        Ok(path) => path,
        Err(error) => {
            eprintln!("PDM background engine unavailable: {error}");
            return;
        }
    };
    let mut command = engine_command(path);
    use std::os::windows::process::CommandExt;
    command
        .creation_flags(0x08004000)
        .arg("--background")
        .stdin(Stdio::piped())
        .stdout(Stdio::null())
        .stderr(Stdio::null());
    match command.spawn() {
        Ok(child) => {
            app.manage(std::sync::Mutex::new(child));
        }
        Err(error) => eprintln!("PDM background engine unavailable: {error}"),
    }
}

#[cfg(not(windows))]
fn start_background_engine(_app: &tauri::AppHandle) {
    // The Windows-only monitor and storage watcher use Win32 APIs. macOS
    // requests launch the Python engine on demand, so skipping this optional
    // worker is the safe fallback when those APIs are unavailable.
}

fn show(app: &tauri::AppHandle) {
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.show();
        let _ = window.unminimize();
        let _ = window.set_focus();
    }
}

#[tauri::command]
fn ready(window: tauri::WebviewWindow) -> Result<(), String> {
    window
        .set_title(if window.label() == "settings" {
            "个人数字记忆 · 设置"
        } else {
            "个人数字记忆 · v2.4.1 · M9.1.1.2"
        })
        .map_err(|e| e.to_string())
}

#[tauri::command]
async fn resource_stats() -> Result<Value, String> {
    resource::sample().await
}

#[tauri::command]
async fn open_settings(app: tauri::AppHandle, section: String) -> Result<(), String> {
    static OPEN: std::sync::Mutex<()> = std::sync::Mutex::new(());
    if section.is_empty()
        || section.len() > 32
        || !section
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || c == b'-' || c == b'_')
    {
        return Err("无效设置页面".into());
    }
    tauri::async_runtime::spawn_blocking(move || -> tauri::Result<()> {
        let _guard = OPEN.lock().unwrap_or_else(|err| err.into_inner());
        if let Some(window) = app.get_webview_window("settings") {
            window.show()?;
            window.unminimize()?;
            window.set_focus()?;
            window.emit_to("settings", "settings-section", section)?;
        } else {
            tauri::WebviewWindowBuilder::new(
                &app,
                "settings",
                tauri::WebviewUrl::App(format!("index.html?settings={section}").into()),
            )
            .title("个人数字记忆 · 设置")
            .inner_size(960.0, 720.0)
            .min_inner_size(860.0, 560.0)
            .center()
            .build()?;
        }
        Ok(())
    })
    .await
    .map_err(|e| e.to_string())?
    .map_err(|e| e.to_string())
}

fn main() {
    use tauri_plugin_global_shortcut::{GlobalShortcutExt, ShortcutState};
    tauri::Builder::default()
        .plugin(tauri_plugin_global_shortcut::Builder::new().build())
        .plugin(tauri_plugin_single_instance::init(|app, _, _| show(app)))
        .invoke_handler(tauri::generate_handler![
            request,
            choose,
            ready,
            resource_stats,
            open_settings
        ])
        .setup(|app| {
            if std::env::args().any(|arg| arg == "--background") {
                if let Some(w) = app.get_webview_window("main") {
                    let _ = w.hide();
                }
            }
            for (keys, page) in [
                ("Ctrl+Alt+Space", "search"),
                ("Ctrl+Alt+N", "note"),
                ("Ctrl+Alt+Comma", "settings"),
            ] {
                let _ = app
                    .global_shortcut()
                    .on_shortcut(keys, move |app, _, event| {
                        if event.state() == ShortcutState::Pressed {
                            show(app);
                            let _ = app.emit_to("main", "navigate", page);
                        }
                    });
            }
            start_background_engine(app.handle());
            let open = MenuItem::with_id(app, "open", "打开个人数字记忆", true, None::<&str>)?;
            let quit = MenuItem::with_id(app, "quit", "退出", true, None::<&str>)?;
            let menu = Menu::with_items(app, &[&open, &quit])?;
            TrayIconBuilder::new()
                .icon(app.default_window_icon().unwrap().clone())
                .tooltip("个人数字记忆 · v2.4.1 · M9.1.1.2")
                .menu(&menu)
                .on_menu_event(|app, event| match event.id.as_ref() {
                    "open" => show(app),
                    "quit" => app.exit(0),
                    _ => {}
                })
                .build(app)?;
            Ok(())
        })
        .on_window_event(|w, event| {
            if w.label() == "settings" {
                if matches!(event, tauri::WindowEvent::Destroyed) {
                    let _ = w.app_handle().emit_to("main", "settings-changed", "closed");
                }
                return;
            }
            if let tauri::WindowEvent::CloseRequested { api, .. } = event {
                if w.hide().is_ok() {
                    api.prevent_close();
                }
            }
        })
        .run(tauri::generate_context!())
        .expect("PDM desktop failed");
}
