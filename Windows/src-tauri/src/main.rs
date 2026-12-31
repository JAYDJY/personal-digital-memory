#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]
use serde_json::Value;
use std::{
    io::Write,
    path::PathBuf,
    process::{Command, Stdio},
};
use tauri::{
    menu::{Menu, MenuItem},
    tray::TrayIconBuilder,
    Manager,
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
            .stderr(Stdio::null())
            .spawn()
            .map_err(|_| "无法启动引擎，请完整解压程序。")?;
        let sent = child
            .stdin
            .take()
            .ok_or("输入管道不可用")?
            .write_all(body.to_string().as_bytes());
        let output = child.wait_with_output().map_err(|_| "无法读取引擎结果")?;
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
        .set_title("个人数字记忆 · v2.3.1 · M9.1")
        .map_err(|e| e.to_string())
}

fn main() {
    tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|app, _, _| show(app)))
        .invoke_handler(tauri::generate_handler![request, choose, ready])
        .setup(|app| {
            let open = MenuItem::with_id(app, "open", "打开个人数字记忆", true, None::<&str>)?;
            let quit = MenuItem::with_id(app, "quit", "退出", true, None::<&str>)?;
            let menu = Menu::with_items(app, &[&open, &quit])?;
            TrayIconBuilder::new()
                .icon(app.default_window_icon().unwrap().clone())
                .tooltip("个人数字记忆 · M9.1")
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
