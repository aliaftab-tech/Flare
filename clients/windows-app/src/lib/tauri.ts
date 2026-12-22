import { invoke } from "@tauri-apps/api/core";
import { listen, type UnlistenFn } from "@tauri-apps/api/event";

export type AppMode = "dry-run" | "background" | "drive" | "guide";
export type CaptureMode = "full-screen" | "private-app";
export type ThemeMode = "dark" | "light" | "system";
export type CursorSpeed = "slow" | "default" | "fast";
export type BuddyState = "idle" | "listening" | "thinking" | "working" | "paused" | "error" | "done";

export interface AppSettings {
  provider: string;
  model: string;
  live_provider: string;
  speak_replies: boolean;
  mode: AppMode;
  capture_mode: CaptureMode;
  private_app: string | null;
  mic_device: string | null;
  speaker_device: string | null;
  live_hotkey: string;
  ptt_hotkey: string;
  brain_port: number;
  local_base_url: string;
  onboarding_done: boolean;
  drive_consent: boolean;
  accepted_disclosure: string | null;
  autostart: boolean;
  confirmations: boolean;
  theme: ThemeMode;
  cursor_speed?: CursorSpeed;
}

export interface TranscriptEntry {
  role: "user" | "agent" | string;
  text: string;
  is_final: boolean;
}

export interface PendingConfirm {
  confirm_id: string;
  summary: string;
  countdown_s: number;
  target_x?: number | null;
  target_y?: number | null;
}

export interface TaskStepRecord {
  label: string;
  status: "done" | "active" | "waiting" | "todo" | "failed" | string;
  duration_ms: number | null;
  detail: string | null;
}

export interface TaskRecord {
  id: string;
  title: string;
  state: "active" | "done" | "stopped" | "failed" | string;
  mode: string;
  started_ms: number;
  duration_ms: number;
  steps: TaskStepRecord[];
  notes: string[];
}

export interface RoutineRecord {
  id: string;
  name: string;
  prompt: string;
  app: string | null;
  created_ms: number;
}

export interface InkDrawDto {
  shape: "circle" | "rect" | "arrow" | "line" | "text" | "clear" | string;
  params: Record<string, number | string | boolean>;
  color: string | null;
  ttl_ms: number | null;
}

export interface CursorPayload {
  x: number;
  y: number;
  clicking: boolean;
  active: boolean;
}

export interface SayOverlayPayload {
  text: string;
  x?: number | null;
  y?: number | null;
}

export interface BrainStatus {
  state: "stopped" | "starting" | "running" | "error" | string;
  url: string;
  verified: boolean;
  provider: string | null;
  decider: string | null;
  stt: string | null;
  voice_local: boolean;
  error: string | null;
  notes: string[];
}

export interface SessionSnapshot {
  active: boolean;
  live_on: boolean;
  ptt_active: boolean;
  agent_speaking: boolean;
  user_speaking: boolean;
  buddy_state: BuddyState | string;
  label: string;
  detail: string | null;
  last_say: string | null;
  last_error: string | null;
  mic_level: number;
  transcript: TranscriptEntry[];
  current_task: TaskRecord | null;
  recent_tasks: TaskRecord[];
  pending_confirm: PendingConfirm | null;
  drive_consent_needed: boolean;
  disclosure_needed: string | null;
  brain: BrainStatus;
}

export interface ProviderKeyStatus {
  id: string;
  env_var: string;
  label: string;
  stored: boolean;
  from_env: boolean;
  supports_live: boolean;
}

export interface ProviderModel {
  id: string;
  label: string;
}

export interface TargetApp {
  app: string;
  title: string;
  pid: number;
}

export interface AudioDevice {
  name: string;
  is_default: boolean;
}

export interface AudioDevices {
  inputs: AudioDevice[];
  outputs: AudioDevice[];
}

let selectedTheme: ThemeMode = "dark";
window.matchMedia("(prefers-color-scheme: light)").addEventListener("change", () => {
  if (selectedTheme === "system") applyTheme("system");
});
window.addEventListener("storage", (event) => {
  if (event.key === "flare-theme" && ["system", "light", "dark"].includes(event.newValue ?? "")) {
    applyTheme(event.newValue as ThemeMode);
  }
});

export function applyTheme(theme: ThemeMode | undefined) {
  const mode = theme ?? "dark";
  selectedTheme = mode;
  const effective =
    mode === "system"
      ? window.matchMedia("(prefers-color-scheme: light)").matches
        ? "light"
        : "dark"
      : mode;
  document.documentElement.setAttribute("data-theme", effective);
}

export function formatElapsed(ms: number): string {
  const totalSec = Math.max(0, Math.floor(ms / 1000));
  const m = Math.floor(totalSec / 60);
  const s = totalSec % 60;
  return `${m}:${String(s).padStart(2, "0")}`;
}

export const MODE_INFO: Record<AppMode, { title: string; note: string }> = {
  "dry-run": {
    title: "Dry-run",
    note: "Shows what it would do. Nothing is clicked.",
  },
  background: {
    title: "Background",
    note: "Works inside the target app. Your pointer stays put.",
  },
  drive: {
    title: "Drive",
    note: "Controls apps. Move your mouse to take over.",
  },
  guide: {
    title: "Guide",
    note: "Explains, points and draws. You do the clicking.",
  },
};

export const api = {
  getSnapshot: () => invoke<SessionSnapshot>("get_snapshot"),
  getSettings: () => invoke<AppSettings>("get_settings"),
  saveSettings: (settings: AppSettings) => invoke<void>("save_settings", { settings }),
  listProviderKeys: () => invoke<ProviderKeyStatus[]>("list_provider_keys"),
  setProviderKey: (providerId: string, apiKey: string) =>
    invoke<ProviderKeyStatus[]>("set_provider_key", { providerId, apiKey }),
  clearProviderKey: (providerId: string) =>
    invoke<ProviderKeyStatus[]>("clear_provider_key", { providerId }),
  fetchProviderModels: (providerId: string) =>
    invoke<ProviderModel[]>("fetch_provider_models", { providerId }),
  testProviderKey: (providerId: string) =>
    invoke<string>("test_provider_key", { providerId }),
  listAudioDevices: () => invoke<AudioDevices>("list_audio_devices"),
  listTargetApps: () => invoke<TargetApp[]>("list_target_apps"),
  restartBrain: () => invoke<void>("restart_brain"),
  toggleLiveVoice: () => invoke<boolean>("toggle_live_voice"),
  startPtt: () => invoke<void>("start_ptt"),
  endPtt: () => invoke<void>("end_ptt"),
  sendTextTask: (text: string) => invoke<void>("send_text_task", { text }),
  replyConfirm: (confirmId: string, approved: boolean) =>
    invoke<void>("reply_confirm", { confirmId, approved }),
  requestDriveConsent: () => invoke<void>("request_drive_consent"),
  acceptDriveConsent: (accepted: boolean) =>
    invoke<void>("accept_drive_consent", { accepted }),
  acceptDisclosure: (accepted: boolean) =>
    invoke<void>("accept_disclosure", { accepted }),
  stopAll: () => invoke<void>("stop_all"),
  openWindow: (label: string) => invoke<void>("open_window", { label }),
  hideWindow: (label: string) => invoke<void>("hide_window", { label }),
  quitApp: () => invoke<void>("quit_app"),
  listHistory: () => invoke<TaskRecord[]>("list_history"),
  clearHistory: () => invoke<void>("clear_history"),
  listRoutines: () => invoke<RoutineRecord[]>("list_routines"),
  saveRoutine: (name: string, prompt: string, app: string | null) =>
    invoke<RoutineRecord[]>("save_routine", { name, prompt, app }),
  deleteRoutine: (id: string) => invoke<RoutineRecord[]>("delete_routine", { id }),
  runRoutine: (id: string) => invoke<void>("run_routine", { id }),
  clearOverlay: () => invoke<void>("clear_overlay"),
  resizeOrb: (width: number, height: number) => invoke<void>("resize_orb", { width, height }),

  onSnapshot: (cb: (snap: SessionSnapshot) => void): Promise<UnlistenFn> =>
    listen<SessionSnapshot>("freefall:snapshot", (e) => cb(e.payload)),
  onMicLevel: (cb: (level: number) => void): Promise<UnlistenFn> =>
    listen<number>("freefall:mic-level", (e) => cb(e.payload)),
  onInkDraw: (cb: (draw: InkDrawDto) => void): Promise<UnlistenFn> =>
    listen<InkDrawDto>("freefall:ink-draw", (e) => cb(e.payload)),
  onInkClear: (cb: () => void): Promise<UnlistenFn> =>
    listen<void>("freefall:ink-clear", () => cb()),
  onCursor: (cb: (cur: CursorPayload) => void): Promise<UnlistenFn> =>
    listen<CursorPayload>("freefall:cursor", (e) => cb(e.payload)),
  onSayOverlay: (cb: (msg: SayOverlayPayload) => void): Promise<UnlistenFn> =>
    listen<SayOverlayPayload>("freefall:say", (e) => cb(e.payload)),
  onLauncherOpened: (cb: () => void): Promise<UnlistenFn> =>
    listen<void>("freefall:launcher-opened", () => cb()),
  onLauncherClosing: (cb: () => void): Promise<UnlistenFn> =>
    listen<void>("freefall:launcher-closing", () => cb()),
};
