//! Non-secret application preferences, history/routine DTOs, and live UI snapshots.
//!
//! API keys are NEVER stored here — they live in Windows Credential Manager
//! via [`crate::secrets`].

use std::fs;
use std::path::PathBuf;

use serde::{Deserialize, Serialize};

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, Default)]
#[serde(rename_all = "kebab-case")]
pub enum AppMode {
    DryRun,
    Background,
    #[default]
    Drive,
    Guide,
}

impl AppMode {
    pub fn to_protocol(self) -> freefall_protocol::Mode {
        match self {
            AppMode::DryRun => freefall_protocol::Mode::DryRun,
            AppMode::Background => freefall_protocol::Mode::Background,
            AppMode::Drive => freefall_protocol::Mode::Drive,
            AppMode::Guide => freefall_protocol::Mode::Guide,
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, Default)]
#[serde(rename_all = "kebab-case")]
pub enum CaptureMode {
    #[default]
    FullScreen,
    PrivateApp,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, Default)]
#[serde(rename_all = "kebab-case")]
pub enum ThemeMode {
    #[default]
    Dark,
    Light,
    System,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(default)]
pub struct AppSettings {
    /// Active planner provider key name: "gemini", "openai", "anthropic", "ollama", "demo".
    pub provider: String,
    /// Optional explicit model override (empty = brain default for provider).
    pub model: String,
    /// Live voice provider: "gemini", "openai", or "auto".
    pub live_provider: String,
    /// Speak AI replies aloud in Live voice mode.
    pub speak_replies: bool,
    /// Execution mode.
    pub mode: AppMode,
    /// Screen capture scope.
    pub capture_mode: CaptureMode,
    /// Selected executable stem for Private mode (e.g. "Notepad").
    pub private_app: Option<String>,
    /// Optional microphone device name (None = system default).
    pub mic_device: Option<String>,
    /// Optional speaker device name (None = system default).
    pub speaker_device: Option<String>,
    /// Global shortcut to toggle Voice Orb + Live Duplex Voice.
    pub live_hotkey: String,
    /// Global shortcut for Push-to-Talk (hold to talk, release to send).
    pub ptt_hotkey: String,
    /// Brain WebSocket port on loopback.
    pub brain_port: u16,
    /// Base URL for local OpenAI-compatible servers (e.g., Ollama).
    pub local_base_url: String,
    /// Whether the user has completed the initial onboarding wizard.
    pub onboarding_done: bool,
    /// Whether the user explicitly consented to Drive mode (mouse/keyboard control).
    pub drive_consent: bool,
    /// Hosted services string accepted by the user (re-prompted if changed).
    pub accepted_disclosure: Option<String>,
    /// Launch automatically when signing in to Windows.
    pub autostart: bool,
    /// Ask for interactive confirmation before Enter/send/risky actions.
    /// Default false for instant Skydive-like execution (hard safety deny rules always stay active).
    pub confirmations: bool,
    /// UI theme ("dark", "light", "system").
    pub theme: ThemeMode,
    /// AI Ghost Cursor glide speed ("slow", "default", "fast").
    pub cursor_speed: String,
}

impl Default for AppSettings {
    fn default() -> Self {
        Self {
            provider: "gemini".into(),
            model: String::new(),
            live_provider: "auto".into(),
            speak_replies: false,
            mode: AppMode::Drive,
            capture_mode: CaptureMode::FullScreen,
            private_app: None,
            mic_device: None,
            speaker_device: None,
            live_hotkey: "Alt+Space".into(),
            ptt_hotkey: "Control+Shift+Space".into(),
            brain_port: 8765,
            local_base_url: "http://127.0.0.1:11434/v1".into(),
            onboarding_done: false,
            drive_consent: false,
            accepted_disclosure: None,
            autostart: false,
            confirmations: false,
            theme: ThemeMode::Dark,
            cursor_speed: "default".into(),
        }
    }
}

pub fn config_dir() -> PathBuf {
    let base = std::env::var_os("APPDATA")
        .map(PathBuf::from)
        .unwrap_or_else(|| {
            std::env::var_os("USERPROFILE")
                .map(|p| PathBuf::from(p).join("AppData").join("Roaming"))
                .unwrap_or_else(|| PathBuf::from("."))
        });
    base.join("Freefall")
}

pub fn settings_path() -> PathBuf {
    config_dir().join("settings.json")
}

pub fn load_settings() -> AppSettings {
    let path = settings_path();
    match fs::read_to_string(&path) {
        Ok(text) => serde_json::from_str(&text).unwrap_or_default(),
        Err(_) => AppSettings::default(),
    }
}

pub fn save_settings(settings: &AppSettings) -> Result<(), String> {
    let dir = config_dir();
    fs::create_dir_all(&dir).map_err(|e| format!("cannot create settings dir: {e}"))?;
    let json = serde_json::to_string_pretty(settings).map_err(|e| format!("cannot serialize settings: {e}"))?;
    let path = settings_path();
    let tmp = dir.join("settings.json.tmp");
    fs::write(&tmp, json).map_err(|e| format!("cannot write settings: {e}"))?;
    fs::rename(&tmp, &path).map_err(|e| format!("cannot save settings: {e}"))?;
    Ok(())
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct TranscriptEntry {
    pub role: String,
    pub text: String,
    pub is_final: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct PendingConfirm {
    pub confirm_id: String,
    pub summary: String,
    pub countdown_s: f64,
    #[serde(default)]
    pub target_x: Option<i32>,
    #[serde(default)]
    pub target_y: Option<i32>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct TaskStepRecord {
    pub label: String,
    /// "done" | "active" | "waiting" | "todo" | "failed"
    pub status: String,
    pub duration_ms: Option<u64>,
    pub detail: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct TaskRecord {
    pub id: String,
    pub title: String,
    /// "active" | "done" | "stopped" | "failed"
    pub state: String,
    pub mode: String,
    pub started_ms: u64,
    pub duration_ms: u64,
    pub steps: Vec<TaskStepRecord>,
    pub notes: Vec<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct RoutineRecord {
    pub id: String,
    pub name: String,
    pub prompt: String,
    pub app: Option<String>,
    pub created_ms: u64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct InkDrawDto {
    pub shape: String,
    pub params: serde_json::Map<String, serde_json::Value>,
    pub color: Option<String>,
    pub ttl_ms: Option<u64>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct BrainStatus {
    pub state: String, // "stopped" | "starting" | "running" | "error"
    pub url: String,
    pub verified: bool,
    pub provider: Option<String>,
    pub decider: Option<String>,
    pub stt: Option<String>,
    pub voice_local: bool,
    pub error: Option<String>,
    pub notes: Vec<String>,
}

impl Default for BrainStatus {
    fn default() -> Self {
        Self {
            state: "stopped".into(),
            url: "ws://127.0.0.1:8765/v1/session".into(),
            verified: false,
            provider: None,
            decider: None,
            stt: None,
            voice_local: false,
            error: None,
            notes: Vec::new(),
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SessionSnapshot {
    pub active: bool,
    pub live_on: bool,
    pub ptt_active: bool,
    pub agent_speaking: bool,
    pub user_speaking: bool,
    /// Exact macOS BuddyState: "idle" | "listening" | "thinking" | "working" | "paused" | "error" | "done"
    pub buddy_state: String,
    pub label: String,
    pub detail: Option<String>,
    pub last_say: Option<String>,
    pub last_error: Option<String>,
    pub mic_level: f32,
    pub transcript: Vec<TranscriptEntry>,
    pub current_task: Option<TaskRecord>,
    pub recent_tasks: Vec<TaskRecord>,
    pub pending_confirm: Option<PendingConfirm>,
    pub drive_consent_needed: bool,
    pub disclosure_needed: Option<String>,
    pub brain: BrainStatus,
}

impl Default for SessionSnapshot {
    fn default() -> Self {
        Self {
            active: false,
            live_on: false,
            ptt_active: false,
            agent_speaking: false,
            user_speaking: false,
            buddy_state: "idle".into(),
            label: "Ready".into(),
            detail: None,
            last_say: None,
            last_error: None,
            mic_level: 0.0,
            transcript: Vec::new(),
            current_task: None,
            recent_tasks: Vec::new(),
            pending_confirm: None,
            drive_consent_needed: false,
            disclosure_needed: None,
            brain: BrainStatus::default(),
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ProviderKeyStatus {
    pub id: String,
    pub env_var: String,
    pub label: String,
    pub stored: bool,
    pub from_env: bool,
    pub supports_live: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ProviderModelDto {
    pub id: String,
    pub label: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct TargetAppDto {
    pub app: String,
    pub title: String,
    pub pid: u32,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AudioDeviceDto {
    pub name: String,
    pub is_default: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AudioDevicesDto {
    pub inputs: Vec<AudioDeviceDto>,
    pub outputs: Vec<AudioDeviceDto>,
}
