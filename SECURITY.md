# Security Policy — Flare for Windows

Because Flare can observe your screen and send mouse and keyboard input on Windows, security is treated as a first-class invariant.

## Security Guarantees

- **Encrypted Credential Storage:** Provider API keys are stored in Windows Credential Manager and passed only in-memory to the local brain process (never written to JSON/TOML or passed via argv).
- **Authenticated Loopback Brain:** Every desktop launch generates a fresh random HMAC-SHA256 owner token so no unrelated process on localhost can impersonate the brain.
- **Password Field Exclusion:** Windows UI Automation checks `IsPassword` and refuses to read or act on password fields and their descendants.
- **Hard Command Deny Rules:** Destructive shell patterns (`rm -rf`, `sudo`, PowerShell `del`/`format`/`iex`/`-enc`) stay blocked even when interactive confirmations are disabled.
- **Immediate User Override:** Moving your mouse, typing, or pressing `Esc × 2` halts active tasks and continuous scrolling immediately.

## Reporting a Vulnerability

Please report security issues privately to the maintainer (**Ali Aftab**) with reproduction steps and impact details before public disclosure.
