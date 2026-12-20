# Flare Desktop App for Windows

Native Tauri v2 + React + Tailwind v4 desktop client for **Flare** (by **Ali Aftab**).

## Development

```powershell
cd clients\windows-app
npm install
npm run build
```

## Release Build & NSIS Installer

```powershell
$env:CARGO_TARGET_DIR = "C:\ft"
npx tauri build --bundles nsis
```
