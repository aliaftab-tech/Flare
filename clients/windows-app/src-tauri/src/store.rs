//! Atomic local persistence for Task History and Saved Routines.

use std::fs;
use std::path::PathBuf;
use std::time::{SystemTime, UNIX_EPOCH};

use crate::state::{RoutineRecord, TaskRecord, config_dir};

const MAX_HISTORY: usize = 200;

pub fn now_ms() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_millis() as u64)
        .unwrap_or(0)
}

pub fn gen_id(prefix: &str) -> String {
    let mut b = [0u8; 6];
    let _ = getrandom::fill(&mut b);
    format!(
        "{prefix}_{:02x}{:02x}{:02x}{:02x}{:02x}{:02x}",
        b[0], b[1], b[2], b[3], b[4], b[5]
    )
}

fn history_path() -> PathBuf {
    config_dir().join("history.json")
}

fn routines_path() -> PathBuf {
    config_dir().join("routines.json")
}

fn write_atomic(path: &PathBuf, json: String) -> Result<(), String> {
    let dir = config_dir();
    fs::create_dir_all(&dir).map_err(|e| format!("cannot create data dir: {e}"))?;
    let tmp = path.with_extension("json.tmp");
    fs::write(&tmp, json).map_err(|e| format!("cannot write file: {e}"))?;
    fs::rename(&tmp, path).map_err(|e| format!("cannot replace file: {e}"))?;
    Ok(())
}

pub fn load_history() -> Vec<TaskRecord> {
    fs::read_to_string(history_path())
        .ok()
        .and_then(|s| serde_json::from_str(&s).ok())
        .unwrap_or_default()
}

pub fn append_history(task: TaskRecord) -> Vec<TaskRecord> {
    let mut items = load_history();
    items.retain(|t| t.id != task.id);
    items.insert(0, task);
    items.truncate(MAX_HISTORY);
    if let Ok(json) = serde_json::to_string_pretty(&items) {
        let _ = write_atomic(&history_path(), json);
    }
    items
}

pub fn clear_history() -> Result<(), String> {
    write_atomic(&history_path(), "[]".into())
}

pub fn load_routines() -> Vec<RoutineRecord> {
    fs::read_to_string(routines_path())
        .ok()
        .and_then(|s| serde_json::from_str(&s).ok())
        .unwrap_or_default()
}

pub fn save_routine(name: String, prompt: String, app: Option<String>) -> Result<Vec<RoutineRecord>, String> {
    let name = name.trim().to_string();
    let prompt = prompt.trim().to_string();
    if name.is_empty() || prompt.is_empty() {
        return Err("Routine name and prompt are required.".into());
    }
    let mut items = load_routines();
    items.insert(
        0,
        RoutineRecord {
            id: gen_id("rt"),
            name,
            prompt,
            app: app.filter(|s| !s.trim().is_empty()),
            created_ms: now_ms(),
        },
    );
    let json = serde_json::to_string_pretty(&items).map_err(|e| format!("serialize failed: {e}"))?;
    write_atomic(&routines_path(), json)?;
    Ok(items)
}

pub fn delete_routine(id: &str) -> Result<Vec<RoutineRecord>, String> {
    let mut items = load_routines();
    items.retain(|r| r.id != id);
    let json = serde_json::to_string_pretty(&items).map_err(|e| format!("serialize failed: {e}"))?;
    write_atomic(&routines_path(), json)?;
    Ok(items)
}
