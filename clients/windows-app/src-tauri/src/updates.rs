use crate::AppController;
use std::sync::{Arc, Mutex};
use tauri::Manager;

#[tauri::command]
pub async fn desktop_update(
    app: tauri::AppHandle,
    version: Option<String>,
) -> Result<String, String> {
    let installing = version.is_some();
    let app_version = app.package_info().version.to_string();
    let result = tauri::async_runtime::spawn_blocking(move || run(version, app_version))
        .await
        .map_err(|_| "Update worker stopped")??;
    if installing && result == "ready" {
        app.state::<Arc<Mutex<AppController>>>()
            .lock()
            .unwrap()
            .shutdown();
        app.exit(0);
    }
    Ok(result)
}

#[cfg(windows)]
fn run(version: Option<String>, app_version: String) -> Result<String, String> {
    use std::os::windows::process::CommandExt;
    let exe = std::env::current_exe().map_err(|e| e.to_string())?;
    let exe_dir = exe.parent().ok_or("Missing install folder")?;
    // Support both NSIS standalone (`<install>\brain\python\python.exe`) and
    // MSI (`<install>\bin\freefall-desktop.exe` + `<install>\brain\python\python.exe`).
    let (root, python) = if exe_dir.join("brain/python/python.exe").is_file() {
        (exe_dir, exe_dir.join("brain/python/python.exe"))
    } else if let Some(parent) = exe_dir.parent()
        && parent.join("brain/python/python.exe").is_file()
    {
        (parent, parent.join("brain/python/python.exe"))
    } else {
        return Err("Bundled runtime required".into());
    };
    let output = std::process::Command::new(python)
        .current_dir(root)
        .env("FLARE_APP_VERSION", &app_version)
        .env("FLARE_APP_EXE", &exe)
        .creation_flags(0x08000000)
        .args(["-I", "-B", "-m", "freefall.desktop_update"])
        .arg(version.unwrap_or_default())
        .arg(std::process::id().to_string())
        .output()
        .map_err(|e| e.to_string())?;
    if !output.status.success() {
        return Err("Update unavailable or verification failed".into());
    }
    Ok(String::from_utf8_lossy(&output.stdout).trim().to_owned())
}

#[cfg(not(windows))]
fn run(_: Option<String>, _: String) -> Result<String, String> {
    Err("Windows only".into())
}
