use std::process::{Child, Command};
use std::sync::Mutex;
use tauri::Manager;

/// Holds the Python sidecar process handle for lifecycle management.
struct PythonSidecar(Mutex<Option<Child>>);

#[tauri::command]
fn greet(name: &str) -> String {
    format!("Hello, {}! Your English Coach is ready.", name)
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .plugin(tauri_plugin_shell::init())
        .manage(PythonSidecar(Mutex::new(None)))
        .invoke_handler(tauri::generate_handler![greet])
        .setup(|app| {
            start_python_sidecar(app);
            Ok(())
        })
        .on_window_event(|window, event| {
            if let tauri::WindowEvent::Destroyed = event {
                kill_python_sidecar(window.app_handle());
            }
        })
        .run(tauri::generate_context!())
        .expect("error while running tauri application");
}

fn start_python_sidecar(app: &tauri::App) {
    // Resolve the src-python directory relative to the Tauri src dir.
    // During `tauri dev`, CWD is src-tauri/, so src-python is at ../src-python
    let src_python = std::env::current_dir()
        .unwrap_or_default()
        .parent()
        .map(|p| p.join("src-python"))
        .unwrap_or_else(|| std::path::PathBuf::from("../src-python"));

    // Use the venv Python if available
    let venv_python = if cfg!(windows) {
        src_python.join(".venv").join("Scripts").join("python.exe")
    } else {
        src_python.join(".venv").join("bin").join("python")
    };

    let python_exe = if venv_python.exists() {
        venv_python
    } else {
        std::path::PathBuf::from("python")
    };

    println!("[english-coach] Starting Python sidecar...");
    println!("[english-coach] Python: {:?}", python_exe);
    println!("[english-coach] Working dir: {:?}", src_python);

    let child = Command::new(&python_exe)
        .args(["-m", "uvicorn", "main:app", "--host", "127.0.0.1", "--port", "8741"])
        .current_dir(&src_python)
        .spawn();

    match child {
        Ok(process) => {
            println!("[english-coach] Python sidecar started (PID: {})", process.id());
            let state = app.state::<PythonSidecar>();
            if let Ok(mut guard) = state.0.lock() {
                *guard = Some(process);
            };
        }
        Err(e) => {
            eprintln!("[english-coach] Failed to start Python sidecar: {}", e);
            eprintln!("[english-coach] Make sure the Python venv is set up in src-python/");
        }
    }
}

fn kill_python_sidecar(app: &tauri::AppHandle) {
    let state = app.state::<PythonSidecar>();
    if let Ok(mut guard) = state.0.lock() {
        if let Some(mut child) = guard.take() {
            println!("[english-coach] Shutting down Python sidecar...");
            let _ = child.kill();
            let _ = child.wait();
            println!("[english-coach] Python sidecar terminated.");
        }
    };
}
