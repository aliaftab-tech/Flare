//! Optional "Start Freefall on Windows login" using the per-user Run key.
//! Uses `HKCU\Software\Microsoft\Windows\CurrentVersion\Run` — no admin rights needed.

#[cfg(windows)]
const RUN_KEY: &str = r"HKCU\Software\Microsoft\Windows\CurrentVersion\Run";
#[cfg(windows)]
const VALUE_NAME: &str = "Flare";

#[cfg(windows)]
pub fn set_enabled(enabled: bool) -> Result<(), String> {
    use std::os::windows::process::CommandExt;
    use std::process::Command;
    const CREATE_NO_WINDOW: u32 = 0x0800_0000;

    if enabled {
        let exe = std::env::current_exe().map_err(|e| format!("cannot locate exe: {e}"))?;
        let quoted = format!("\"{}\"", exe.display());
        let status = Command::new("reg")
            .args(["add", RUN_KEY, "/v", VALUE_NAME, "/t", "REG_SZ", "/d", &quoted, "/f"])
            .creation_flags(CREATE_NO_WINDOW)
            .status()
            .map_err(|e| format!("cannot update startup registry: {e}"))?;
        if !status.success() {
            return Err("Windows rejected adding Flare to startup.".into());
        }
        Ok(())
    } else {
        let _ = Command::new("reg")
            .args(["delete", RUN_KEY, "/v", VALUE_NAME, "/f"])
            .creation_flags(CREATE_NO_WINDOW)
            .status();
        Ok(())
    }
}

#[cfg(not(windows))]
pub fn set_enabled(_enabled: bool) -> Result<(), String> {
    Ok(())
}
