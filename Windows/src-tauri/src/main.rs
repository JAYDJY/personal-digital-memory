#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]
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

fn engine(app: &tauri::AppHandle) -> Result<PathBuf, String> {
    Ok(app
        .path()
        .resource_dir()
        .map_err(|e| e.to_string())?
        .join("engine/pdm-engine.exe"))
}

#[tauri::command]
async fn choose() -> Option<String> {
    rfd::AsyncFileDialog::new()
        .pick_folder()
        .await
        .map(|p| p.path().display().to_string())
}

#[tauri::command]
async fn request(app: tauri::AppHandle, body: Value) -> Result<Value, String> {
    let path = engine(&app)?;
    tauri::async_runtime::spawn_blocking(move || {
        let mut cmd = Command::new(path);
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
    .map_err(|_| "任务中断".to_string())?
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
        .set_title("个人数字记忆 · v2.4.0 · M9")
        .map_err(|e| e.to_string())
}

fn main() {
    use tauri_plugin_global_shortcut::{GlobalShortcutExt, ShortcutState};
    tauri::Builder::default()
        .plugin(tauri_plugin_global_shortcut::Builder::new().build())
        .plugin(tauri_plugin_single_instance::init(|app, _, _| show(app)))
        .invoke_handler(tauri::generate_handler![request, choose, ready])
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
                            let _ = app.emit("navigate", page);
                        }
                    });
            }
            let mut bg = Command::new(engine(app.handle()).map_err(std::io::Error::other)?);
            #[cfg(windows)]
            {
                use std::os::windows::process::CommandExt;
                bg.creation_flags(0x08004000);
            }
            let child = bg
                .arg("--background")
                .stdin(Stdio::piped())
                .stdout(Stdio::null())
                .stderr(Stdio::null())
                .spawn()?;
            app.manage(std::sync::Mutex::new(child));
            let open = MenuItem::with_id(app, "open", "打开个人数字记忆", true, None::<&str>)?;
            let quit = MenuItem::with_id(app, "quit", "退出", true, None::<&str>)?;
            let menu = Menu::with_items(app, &[&open, &quit])?;
            TrayIconBuilder::new()
                .icon(app.default_window_icon().unwrap().clone())
                .tooltip("个人数字记忆 · M9")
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
            if let tauri::WindowEvent::CloseRequested { api, .. } = event {
                if w.hide().is_ok() {
                    api.prevent_close();
                }
            }
        })
        .run(tauri::generate_context!())
        .expect("PDM desktop failed");
}
