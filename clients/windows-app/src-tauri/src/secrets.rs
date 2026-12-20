//! Encrypted API key storage backed by Windows Credential Manager.
//!
//! Keys are never written to plaintext files and never logged. When spawning
//! the Python brain, [`brain_env_vars`] reads keys into memory and passes them
//! directly to the child process environment.

use crate::state::ProviderKeyStatus;

pub struct ProviderSpec {
    pub id: &'static str,
    pub env_var: &'static str,
    pub label: &'static str,
    pub supports_live: bool,
}

pub const PROVIDERS: [ProviderSpec; 7] = [
    ProviderSpec {
        id: "gemini",
        env_var: "GEMINI_API_KEY",
        label: "Google Gemini",
        supports_live: true,
    },
    ProviderSpec {
        id: "groq",
        env_var: "GROQ_API_KEY",
        label: "Groq (Free Cloud)",
        supports_live: false,
    },
    ProviderSpec {
        id: "openrouter",
        env_var: "OPENROUTER_API_KEY",
        label: "OpenRouter (Free Models)",
        supports_live: false,
    },
    ProviderSpec {
        id: "nvidia",
        env_var: "NVIDIA_API_KEY",
        label: "NVIDIA NIM (Free Cloud)",
        supports_live: false,
    },
    ProviderSpec {
        id: "openai",
        env_var: "OPENAI_API_KEY",
        label: "OpenAI",
        supports_live: true,
    },
    ProviderSpec {
        id: "anthropic",
        env_var: "ANTHROPIC_API_KEY",
        label: "Anthropic Claude",
        supports_live: false,
    },
    ProviderSpec {
        id: "qwen",
        env_var: "DASHSCOPE_API_KEY",
        label: "Qwen (DashScope)",
        supports_live: true,
    },
];

fn target_name(env_var: &str) -> String {
    format!("Freefall/{env_var}")
}

pub fn spec_for(provider_id: &str) -> Option<&'static ProviderSpec> {
    PROVIDERS.iter().find(|p| p.id.eq_ignore_ascii_case(provider_id))
}

#[cfg(windows)]
mod imp {
    use std::ffi::c_void;
    use std::ptr;

    use windows::Win32::Foundation::ERROR_NOT_FOUND;
    use windows::Win32::Security::Credentials::{
        CRED_PERSIST_LOCAL_MACHINE, CRED_TYPE_GENERIC, CREDENTIALW, CredDeleteW, CredFree, CredReadW, CredWriteW,
    };
    use windows::core::{PCWSTR, PWSTR};

    fn to_wide_null(s: &str) -> Vec<u16> {
        s.encode_utf16().chain(std::iter::once(0)).collect()
    }

    pub fn write(target: &str, secret: &str) -> Result<(), String> {
        let mut target_w = to_wide_null(target);
        let bytes = secret.as_bytes();
        let cred = CREDENTIALW {
            Type: CRED_TYPE_GENERIC,
            TargetName: PWSTR(target_w.as_mut_ptr()),
            CredentialBlobSize: bytes.len() as u32,
            CredentialBlob: bytes.as_ptr() as *mut u8,
            Persist: CRED_PERSIST_LOCAL_MACHINE,
            ..Default::default()
        };
        // SAFETY: all pointers outlive CredWriteW synchronously.
        unsafe { CredWriteW(&cred, 0) }.map_err(|e| format!("Credential Manager write failed: {e}"))
    }

    pub fn read(target: &str) -> Option<String> {
        let target_w = to_wide_null(target);
        let mut out: *mut CREDENTIALW = ptr::null_mut();
        // SAFETY: CredReadW allocates `out`, freed with CredFree before returning.
        let ok = unsafe { CredReadW(PCWSTR(target_w.as_ptr()), CRED_TYPE_GENERIC, None, &mut out) };
        if let Err(err) = ok {
            if err.code() == ERROR_NOT_FOUND.to_hresult() {
                return None;
            }
            return None;
        }
        if out.is_null() {
            return None;
        }
        let secret = unsafe {
            let cred = &*out;
            let len = cred.CredentialBlobSize as usize;
            let val = if len == 0 || cred.CredentialBlob.is_null() {
                None
            } else {
                let slice = std::slice::from_raw_parts(cred.CredentialBlob, len);
                std::str::from_utf8(slice).ok().map(str::to_string)
            };
            CredFree(out as *const c_void);
            val
        };
        secret.filter(|s| !s.trim().is_empty())
    }

    pub fn delete(target: &str) -> Result<(), String> {
        let target_w = to_wide_null(target);
        // SAFETY: target_w is null-terminated and lives across the call.
        match unsafe { CredDeleteW(PCWSTR(target_w.as_ptr()), CRED_TYPE_GENERIC, None) } {
            Ok(()) => Ok(()),
            Err(err) if err.code() == ERROR_NOT_FOUND.to_hresult() => Ok(()),
            Err(err) => Err(format!("Credential Manager delete failed: {err}")),
        }
    }
}

#[cfg(not(windows))]
mod imp {
    use std::collections::HashMap;
    use std::sync::{Mutex, OnceLock};

    fn store() -> &'static Mutex<HashMap<String, String>> {
        static STORE: OnceLock<Mutex<HashMap<String, String>>> = OnceLock::new();
        STORE.get_or_init(|| Mutex::new(HashMap::new()))
    }

    pub fn write(target: &str, secret: &str) -> Result<(), String> {
        store().lock().unwrap().insert(target.to_string(), secret.to_string());
        Ok(())
    }

    pub fn read(target: &str) -> Option<String> {
        store().lock().unwrap().get(target).cloned()
    }

    pub fn delete(target: &str) -> Result<(), String> {
        store().lock().unwrap().remove(target);
        Ok(())
    }
}

pub fn set_key(provider_id: &str, key: &str) -> Result<(), String> {
    let spec = spec_for(provider_id).ok_or_else(|| format!("unknown provider: {provider_id}"))?;
    let trimmed = key.trim();
    if trimmed.is_empty() {
        return imp::delete(&target_name(spec.env_var));
    }
    imp::write(&target_name(spec.env_var), trimmed)
}

pub fn clear_key(provider_id: &str) -> Result<(), String> {
    let spec = spec_for(provider_id).ok_or_else(|| format!("unknown provider: {provider_id}"))?;
    imp::delete(&target_name(spec.env_var))
}

pub fn get_key(env_var: &str) -> Option<String> {
    imp::read(&target_name(env_var)).or_else(|| std::env::var(env_var).ok().filter(|v| !v.trim().is_empty()))
}

pub fn list_status() -> Vec<ProviderKeyStatus> {
    PROVIDERS
        .iter()
        .map(|p| {
            let stored = imp::read(&target_name(p.env_var)).is_some();
            let from_env = std::env::var(p.env_var)
                .ok()
                .is_some_and(|v| !v.trim().is_empty());
            ProviderKeyStatus {
                id: p.id.into(),
                env_var: p.env_var.into(),
                label: p.label.into(),
                stored,
                from_env,
                supports_live: p.supports_live,
            }
        })
        .collect()
}

pub fn has_any_key() -> bool {
    PROVIDERS.iter().any(|p| get_key(p.env_var).is_some())
}

/// Environment variables injected directly into the brain child process.
pub fn brain_env_vars() -> Vec<(String, String)> {
    let mut vars = Vec::new();
    for p in &PROVIDERS {
        if let Some(val) = get_key(p.env_var) {
            vars.push((p.env_var.to_string(), val));
        }
    }
    vars
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn provider_specs_have_unique_ids_and_env_vars() {
        let mut ids = std::collections::HashSet::new();
        let mut envs = std::collections::HashSet::new();
        for p in &PROVIDERS {
            assert!(ids.insert(p.id), "duplicate id {}", p.id);
            assert!(envs.insert(p.env_var), "duplicate env {}", p.env_var);
        }
    }
}
