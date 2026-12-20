//! Supervises the local Python brain subprocess (`freefall.cli serve`).
//!
//! Reuses [`freefall_windows::brain::StartedBrain`] and owner-token logic so
//! the brain proves its identity before any screen frame or audio chunk leaves
//! the client, and exits cleanly when the desktop app closes.

use std::net::SocketAddr;
use std::path::{Path, PathBuf};
use std::process::Command;

use freefall_client_core::owner;
use freefall_windows::brain::{self, StartedBrain};

use crate::secrets;
use crate::state::AppSettings;

#[cfg(windows)]
const CREATE_NO_WINDOW: u32 = 0x0800_0000;

pub struct BrainHandle {
    pub started: StartedBrain,
    pub url: String,
    pub owner_token: String,
}

fn find_repo_root(start: &Path) -> Option<PathBuf> {
    let mut cur = start.to_path_buf();
    for _ in 0..8 {
        if cur.join("pyproject.toml").is_file() && cur.join("src").join("freefall").is_dir() {
            return Some(cur);
        }
        if !cur.pop() {
            break;
        }
    }
    None
}

enum BrainRuntime {
    Bundled(PathBuf),
    DevVenv { python: PathBuf, root: PathBuf },
    SystemPython { python: PathBuf, root: PathBuf },
}

fn locate_runtime(exe: &Path) -> Result<BrainRuntime, String> {
    // 1. Installed package layout: <install>\bin\freefall-desktop.exe -> <install>\brain\python\python.exe
    if let Some(py) = brain::bundled_python(exe) {
        return Ok(BrainRuntime::Bundled(py));
    }
    // Also check direct sibling layout: <install>\freefall-desktop.exe -> <install>\brain\python\python.exe
    if let Some(parent) = exe.parent() {
        let sibling_py = parent.join("brain").join("python").join("python.exe");
        if sibling_py.is_file() {
            return Ok(BrainRuntime::Bundled(sibling_py));
        }
    }
    // 2. Developer checkout layout (relative to cwd or exe).
    let search_roots = [
        std::env::current_dir().ok(),
        exe.parent().map(Path::to_path_buf),
    ];
    for start in search_roots.into_iter().flatten() {
        if let Some(root) = find_repo_root(&start) {
            let venv_py = root.join(".venv").join("Scripts").join("python.exe");
            if venv_py.is_file() {
                return Ok(BrainRuntime::DevVenv { python: venv_py, root });
            }
            return Ok(BrainRuntime::SystemPython {
                python: PathBuf::from("python"),
                root,
            });
        }
    }
    Err("Could not find bundled Python brain or a Flare checkout (.venv).".into())
}

fn build_command(runtime: &BrainRuntime, addr: SocketAddr, token: &str, settings: &AppSettings) -> Command {
    let mut cmd = match runtime {
        BrainRuntime::Bundled(python) => brain::command(python, addr, token),
        BrainRuntime::DevVenv { python, root } | BrainRuntime::SystemPython { python, root } => {
            let mut c = Command::new(python);
            c.current_dir(root)
                .args(["-B", "-m", "freefall.cli", "serve", "--host"])
                .arg(addr.ip().to_string())
                .arg("--port")
                .arg(addr.port().to_string())
                .arg("--only-named-hosted")
                .env("FREEFALL_EXIT_WITH_APP", "1")
                .env(owner::TOKEN_ENV, token);
            c
        }
    };

    // Inject API keys in-memory from Windows Credential Manager (never written to disk).
    for (k, v) in secrets::brain_env_vars() {
        cmd.env(k, v);
    }

    // Pass selected provider/model via the official `--app-provider` flag.
    // Note: if the user selected `gemini-live-1` (realtime WebSocket voice model),
    // keep the REST planner/grounder on `gemini:gemini-3.5-flash-lite` and route
    // Live Voice explicitly to `gemini-live:gemini-live-1` so both typing & live voice work!
    let primary_spec = if !settings.provider.trim().is_empty() {
        let chosen_model = settings.model.trim();
        let model_spec = if !chosen_model.is_empty() && !chosen_model.starts_with("gemini-live") {
            let prefix = if settings.provider.trim().eq_ignore_ascii_case("ollama") {
                "openai-compatible"
            } else {
                settings.provider.trim()
            };
            format!("{prefix}:{chosen_model}")
        } else {
            match settings.provider.trim() {
                "demo" => "fake:demo".into(),
                "gemini" => "gemini:gemini-3.5-flash-lite".into(),
                "groq" => "groq:meta-llama/llama-4-scout-17b-16e-instruct".into(),
                "openrouter" => "openrouter:qwen/qwen2.5-vl-72b-instruct:free".into(),
                "nvidia" => "nvidia:meta/llama-3.2-90b-vision-instruct".into(),
                "openai" => "openai:gpt-4.1-mini".into(),
                "anthropic" => "anthropic:claude-sonnet-4-20250514".into(),
                "ollama" => "openai-compatible:qwen2.5-vl".into(),
                other => other.to_string(),
            }
        };
        if chosen_model.starts_with("gemini-live") {
            cmd.env("FREEFALL_LIVE_PROVIDER", format!("gemini-live:{chosen_model}"));
        }
        cmd.arg("--app-provider").arg(&model_spec);
        Some(model_spec)
    } else {
        None
    };

    // Fast offline safety decider by default (avoids an extra cloud round-trip per action).
    cmd.arg("--decider").arg("local");

    // Auto-failover chain: if primary provider hits 429/quota/outage, seamlessly
    // fail over to any other configured free cloud provider (Groq -> OpenRouter -> NVIDIA NIM -> Gemini).
    if !settings.provider.trim().eq_ignore_ascii_case("demo") {
        let mut fallbacks: Vec<&str> = Vec::new();
        let p = settings.provider.trim();
        if p != "groq" && secrets::get_key("GROQ_API_KEY").is_some() {
            fallbacks.push("groq:meta-llama/llama-4-scout-17b-16e-instruct");
        }
        if p != "openrouter" && secrets::get_key("OPENROUTER_API_KEY").is_some() {
            fallbacks.push("openrouter:qwen/qwen2.5-vl-72b-instruct:free");
        }
        if p != "nvidia" && secrets::get_key("NVIDIA_API_KEY").is_some() {
            fallbacks.push("nvidia:meta/llama-3.2-90b-vision-instruct");
        }
        if p != "gemini" && secrets::get_key("GEMINI_API_KEY").is_some() {
            fallbacks.push("gemini:gemini-3.5-flash-lite");
        }
        if !fallbacks.is_empty() {
            cmd.env("FREEFALL_FALLBACK_PROVIDERS", fallbacks.join(","));
        }
    }

    // Use the verified ultra-fast Gemini 3.5 Flash Lite grounder (or active primary spec)
    // in Live Voice, automatically protected by FREEFALL_FALLBACK_PROVIDERS.
    if std::env::var_os("FREEFALL_GROUNDER").is_none() {
        if settings.provider.trim().eq_ignore_ascii_case("gemini") {
            cmd.env("FREEFALL_GROUNDER", "gemini:gemini-3.5-flash-lite");
        } else if let Some(ref spec) = primary_spec
            && !spec.starts_with("fake:")
        {
            cmd.env("FREEFALL_GROUNDER", spec);
        }
    }

    // Wire best available speech-to-text for Push-to-Talk & Hands-Free VAD voice:
    // Groq free Whisper (<300ms!) -> OpenAI -> Gemini audio -> Windows offline SAPI (works even with ONLY NVIDIA NIM key!)
    if !settings.provider.trim().eq_ignore_ascii_case("demo") {
        if secrets::get_key("GROQ_API_KEY").is_some() {
            cmd.arg("--stt").arg("groq:whisper-large-v3-turbo");
        } else if secrets::get_key("OPENAI_API_KEY").is_some() {
            cmd.arg("--stt").arg("openai:gpt-4o-mini-transcribe");
        } else if secrets::get_key("GEMINI_API_KEY").is_some() {
            cmd.arg("--stt").arg("gemini:gemini-3.5-flash-lite");
        } else {
            cmd.arg("--stt").arg("windows:sapi");
        }
    }

    if settings.provider.eq_ignore_ascii_case("ollama") && !settings.local_base_url.trim().is_empty() {
        cmd.env("FREEFALL_OPENAI_COMPATIBLE_BASE_URL", settings.local_base_url.trim());
    }

    // Keep the brain completely headless (no console window flash on Windows).
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(CREATE_NO_WINDOW);
    }

    cmd
}

/// Start a dedicated, owner-token-verified brain subprocess on loopback.
pub fn start_owned_brain(settings: &AppSettings) -> Result<BrainHandle, String> {
    let exe = std::env::current_exe().unwrap_or_default();
    let runtime = locate_runtime(&exe)?;
    let requested: SocketAddr = format!("127.0.0.1:{}", settings.brain_port)
        .parse()
        .map_err(|_| format!("invalid brain port: {}", settings.brain_port))?;

    // Find an available loopback port starting at the configured port.
    let addr = match owner::place(requested, &|a| owner::listener(a, std::time::Duration::from_millis(700))) {
        Ok(owner::Place::Start { addr, .. }) => addr,
        Ok(owner::Place::Use(existing)) => {
            // Someone else runs a brain on this port; pick the next free port for our own verified brain.
            let mut found = None;
            for offset in 1..=16u16 {
                let candidate = SocketAddr::new(existing.ip(), existing.port().saturating_add(offset));
                if !brain::listening(candidate) {
                    found = Some(candidate);
                    break;
                }
            }
            found.ok_or("no free loopback port found for the Flare brain")?
        }
        Err(e) => return Err(e),
    };

    let token = owner::random_hex()?;
    let cmd = build_command(&runtime, addr, &token, settings);
    let started = StartedBrain::start(cmd, addr, brain::START_WAIT)?;
    Ok(BrainHandle {
        started,
        url: owner::url(addr),
        owner_token: token,
    })
}
