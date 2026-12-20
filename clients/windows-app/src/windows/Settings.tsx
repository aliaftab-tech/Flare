import { useEffect, useRef, useState } from "react";
import { getCurrentWindow } from "@tauri-apps/api/window";
import {
  Activity,
  Monitor, Moon, Sun, Power, Server, Mic, Volume2, AudioLines, Speech, ShieldCheck, Command, Headphones,
  Check,
  CheckCircle2,
  ChevronDown,
  Keyboard,
  Layers,
  Lock,
  Minus,
  MoreHorizontal,
  MousePointerClick,
  Plus,
  RefreshCw,
  Settings as SettingsIcon,
  Shield,
  Square,
  X,
} from "lucide-react";
import { DropMark } from "../components/DropBuddy";
import { ProviderLogo } from "../components/ProviderLogos";
import { UpdateNotice } from "../components/UpdateNotice";
import {
  api,
  applyTheme,
  type AppSettings,
  type AudioDevices,
  type CursorSpeed,
  type ProviderKeyStatus,
  type ProviderModel,
  type SessionSnapshot,
  type ThemeMode,
} from "../lib/tauri";

type Tab = "general" | "providers" | "audio" | "shortcuts" | "safety";

const PROVIDER_META: Record<
  string,
  { name: string; freeBadge?: boolean; models: { id: string; label: string }[] }
> = {
  gemini: {
    name: "Gemini",
    freeBadge: true,
    models: [
      { id: "gemini-live-1", label: "Gemini Live 1 (Realtime Voice)" },
      { id: "gemini-3.5-flash-lite", label: "Gemini 3.5 Flash Lite" },
      { id: "gemini-3.5-flash", label: "Gemini 3.5 Flash" },
      { id: "gemini-2.5-pro", label: "Gemini 2.5 Pro" },
    ],
  },
  groq: {
    name: "Groq",
    freeBadge: true,
    models: [
      { id: "meta-llama/llama-4-scout-17b-16e-instruct", label: "Llama 4 Scout Vision" },
      { id: "meta-llama/llama-4-maverick-17b-128e-instruct", label: "Llama 4 Maverick" },
    ],
  },
  openrouter: {
    name: "OpenRouter",
    freeBadge: true,
    models: [
      { id: "qwen/qwen2.5-vl-72b-instruct:free", label: "Qwen 2.5 VL (Free)" },
      { id: "google/gemma-3-27b-it:free", label: "Gemma 3 27B (Free)" },
    ],
  },
  nvidia: {
    name: "NVIDIA NIM",
    freeBadge: true,
    models: [
      { id: "meta/llama-3.2-90b-vision-instruct", label: "Llama 3.2 90B Vision" },
      { id: "qwen/qwen2.5-vl-72b-instruct", label: "Qwen 2.5 VL 72B" },
    ],
  },
  openai: {
    name: "OpenAI",
    models: [
      { id: "gpt-4.1-mini", label: "GPT-4.1 Mini" },
      { id: "gpt-4.1", label: "GPT-4.1" },
      { id: "gpt-4o-mini", label: "GPT-4o Mini" },
    ],
  },
  anthropic: {
    name: "Claude",
    models: [
      { id: "claude-sonnet-4-20250514", label: "Claude Sonnet 4" },
      { id: "claude-haiku-4-5", label: "Claude Haiku" },
    ],
  },
  qwen: {
    name: "Qwen",
    models: [
      { id: "qwen2.5-vl-72b-instruct", label: "Qwen 2.5 VL" },
      { id: "qwen-omni-turbo", label: "Qwen Omni Turbo" },
    ],
  },
};

function GlassSwitch({
  label,
  checked,
  onChange,
}: {
  label: string;
  checked: boolean;
  onChange: (next: boolean) => void;
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-label={label}
      aria-checked={checked}
      onClick={() => onChange(!checked)}
      className="w-[40px] h-[22px] rounded-full p-[2px] transition-colors shrink-0 cursor-pointer flex items-center"
      style={{
        background: checked ? "var(--ff-canopy)" : "var(--ff-switch-off)",
      }}
    >
      <span
        className="w-[18px] h-[18px] rounded-full bg-white shadow transition-transform duration-150"
        style={{ transform: checked ? "translateX(18px)" : "translateX(0px)" }}
      />
    </button>
  );
}

export function Settings() {
  const [tab, setTab] = useState<Tab>("providers");
  const [settings, setSettings] = useState<AppSettings | null>(null);
  const [keys, setKeys] = useState<ProviderKeyStatus[]>([]);
  const [devices, setDevices] = useState<AudioDevices>({ inputs: [], outputs: [] });
  const [snap, setSnap] = useState<SessionSnapshot | null>(null);
  const [micLevel, setMicLevel] = useState(0);
  const [notice, setNotice] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);

  // Add/Edit Key modal state + dynamically discovered models per provider
  const [keyModal, setKeyModal] = useState<string | null>(null);
  const [keyInput, setKeyInput] = useState("");
  const [savingKey, setSavingKey] = useState(false);
  const [menuOpen, setMenuOpen] = useState<string | null>(null);
  const [customModel, setCustomModel] = useState("");
  const [liveModels, setLiveModels] = useState<Record<string, ProviderModel[]>>({});
  const [loadingModelsFor, setLoadingModelsFor] = useState<string | null>(null);

  const win = getCurrentWindow();

  const refreshModels = async (providerId: string): Promise<ProviderModel[]> => {
    setLoadingModelsFor(providerId);
    try {
      const models = await api.fetchProviderModels(providerId);
      if (models.length > 0) {
        setLiveModels((prev) => ({ ...prev, [providerId]: models }));
      }
      return models;
    } catch {
      return [];
    } finally {
      setLoadingModelsFor((cur) => (cur === providerId ? null : cur));
    }
  };

  const loadAll = async () => {
    const [st, ks, devs, sn] = await Promise.all([
      api.getSettings(),
      api.listProviderKeys(),
      api.listAudioDevices(),
      api.getSnapshot(),
    ]);
    setSettings(st);
    setCustomModel(st.model);
    applyTheme(st.theme);
    setKeys(ks);
    setDevices(devs);
    setSnap(sn);
    // Automatically populate real live models for the active provider if a key is present.
    const activeKey = ks.find((k) => k.id === st.provider && (k.stored || k.from_env));
    if (activeKey) {
      refreshModels(st.provider).catch(() => {});
    }
  };

  useEffect(() => {
    loadAll().catch((e) => setErr(String(e)));
    const un = api.onSnapshot(setSnap);
    const unMic = api.onMicLevel(setMicLevel);
    return () => {
      un.then((fn) => fn());
      unMic.then((fn) => fn());
    };
  }, []);

  useEffect(() => {
    const onEscape = (e: KeyboardEvent) => {
      if (e.key !== "Escape") return;
      setMenuOpen(null);
      if (!savingKey) setKeyModal(null);
    };
    window.addEventListener("keydown", onEscape);
    return () => window.removeEventListener("keydown", onEscape);
  }, [savingKey]);

  // Close provider overflow menu on outside click.
  useEffect(() => {
    if (!menuOpen) return;
    const onDown = () => setMenuOpen(null);
    window.addEventListener("mousedown", onDown);
    return () => window.removeEventListener("mousedown", onDown);
  }, [menuOpen]);

  const flash = (msg: string) => {
    setNotice(msg);
    setTimeout(() => setNotice(null), 2600);
  };

  const settingsRevision = useRef(0);
  const save = async (next: AppSettings, msg?: string) => {
    const revision = ++settingsRevision.current;
    setSettings(next);
    applyTheme(next.theme);
    setErr(null);
    try {
      await api.saveSettings(next);
      if (settingsRevision.current === revision) localStorage.setItem("flare-theme", next.theme);
      if (msg) flash(msg);
    } catch (e) {
      setErr(String(e));
    }
  };

  const selectProvider = async (provider: string) => {
    if (!settings) return;
    const model = liveModels[provider]?.[0]?.id ?? "";
    setCustomModel(model);
    const revision = settingsRevision.current + 1;
    await save({ ...settings, provider, model });
    if (model || revision !== settingsRevision.current) return;
    const [first] = await refreshModels(provider);
    if (!first || revision !== settingsRevision.current) return;
    setCustomModel(first.id);
    await save({ ...settings, provider, model: first.id });
  };

  const handleSaveKey = async () => {
    if (!keyModal || !keyInput.trim() || savingKey) return;
    const targetId = keyModal;
    const revision = settingsRevision.current;
    setErr(null);
    setSavingKey(true);
    try {
      const updated = await api.setProviderKey(targetId, keyInput.trim());
      setKeys(updated);
      setKeyInput("");
      setKeyModal(null);
      // Automatically discover live models from this provider (NVIDIA NIM, Groq, OpenRouter, Gemini, OpenAI...)
      const fetched = await refreshModels(targetId);
      if (settings && settingsRevision.current === revision) {
        const autoModel = fetched[0]?.id ?? "";
        const shouldActivate = settings.provider === targetId || !keys.some((k) => k.id === settings.provider && (k.stored || k.from_env));
        if (shouldActivate) {
          setCustomModel(autoModel);
          await save(
            { ...settings, provider: targetId, model: autoModel },
            fetched.length > 0
              ? `${PROVIDER_META[targetId]?.name ?? targetId} verified — ${fetched.length} models loaded.`
              : "API key stored locally in Windows Credential Manager."
          );
        } else {
          flash(
            fetched.length > 0
              ? `${PROVIDER_META[targetId]?.name ?? targetId} backup ready (${fetched.length} models).`
              : "API key stored locally in Windows Credential Manager."
          );
        }
      }
    } catch (e) {
      setErr(String(e));
    } finally {
      setSavingKey(false);
    }
  };

  const handleRemoveKey = async (id: string) => {
    setMenuOpen(null);
    try {
      const updated = await api.clearProviderKey(id);
      setKeys(updated);
      flash("Key removed.");
    } catch (e) {
      setErr(String(e));
    }
  };

  const handleTestKey = async (id: string) => {
    setMenuOpen(null);
    setErr(null);
    try {
      const msg = await api.testProviderKey(id);
      flash(msg);
    } catch (e) {
      setErr(String(e));
    }
  };

  if (!settings) {
    return (
      <div className="w-full h-full ff-workspace ff-glass-settings flex items-center justify-center text-sm" style={{ color: "var(--ff-ink2)" }}>
        Loading Settings...
      </div>
    );
  }

  const tabs: { id: Tab; label: string; icon: typeof SettingsIcon }[] = [
    { id: "general", label: "General", icon: SettingsIcon },
    { id: "providers", label: "Providers", icon: Layers },
    { id: "audio", label: "Audio", icon: Activity },
    { id: "shortcuts", label: "Shortcuts", icon: Keyboard },
    { id: "safety", label: "Safety", icon: Shield },
  ];

  // Keep the provider order stable when a key is saved.
  const orderedIds = ["gemini", "groq", "openrouter", "nvidia", "openai", "anthropic", "qwen"];
  const orderedKeys = orderedIds
    .map((id) => keys.find((k) => k.id === id))
    .filter((x): x is ProviderKeyStatus => Boolean(x));

  const finishOnboarding = async () => {
    await save({ ...settings, onboarding_done: true });
    await api.openWindow("popover");
    await api.hideWindow("settings");
  };

  return (
    <div
      className="w-full h-full rounded-[12px] overflow-hidden ff-workspace ff-glass-settings flex flex-col relative"
      style={{ color: "var(--ff-ink)" }}
    >
      {/* Window Header (draggable, native Min/Max/Close controls) */}
      <header inert={!!keyModal} data-tauri-drag-region className="drag-region h-[48px] px-5 flex items-center justify-between shrink-0">
        <div className="flex items-center gap-2.5">
          <DropMark size={24} />
          <span className="text-[14.5px] font-medium" style={{ color: "var(--ff-ink)" }}>
            Flare
          </span>
          <span className="text-[14.5px]" style={{ color: "var(--ff-ink3)" }}>/</span>
          <span className="text-[14.5px] font-normal" style={{ color: "var(--ff-ink2)" }}>
            Settings
          </span>
        </div>

        <div className="no-drag flex items-center gap-1">
          <button
            type="button"
            onClick={() => win.minimize()}
            className="w-9 h-7 rounded-md flex items-center justify-center ff-hover transition-colors cursor-pointer"
            style={{ color: "var(--ff-ink2)" }}
            title="Minimize"
          >
            <Minus className="w-4 h-4" strokeWidth={1.6} />
          </button>
          <button
            type="button"
            onClick={() => win.toggleMaximize()}
            className="w-9 h-7 rounded-md flex items-center justify-center ff-hover transition-colors cursor-pointer"
            style={{ color: "var(--ff-ink2)" }}
            title="Maximize"
          >
            <Square className="w-3 h-3" strokeWidth={1.6} />
          </button>
          <button
            type="button"
            onClick={() => api.hideWindow("settings")}
            className="w-9 h-7 rounded-md flex items-center justify-center hover:bg-red-500/80 hover:text-white transition-colors cursor-pointer"
            style={{ color: "var(--ff-ink2)" }}
            title="Close"
          >
            <X className="w-4 h-4" strokeWidth={1.6} />
          </button>
        </div>
      </header>

      <div inert={!!keyModal} className="flex min-h-0 flex-1">
      <aside className="ff-rail">
        <div className="ff-eyebrow">Preferences</div>
      <nav aria-label="Settings">
        {tabs.map((item) => {
          const Icon = item.icon;
          const active = tab === item.id;
          return (
            <button
              key={item.id}
              type="button"
              aria-current={active ? "page" : undefined}
              onClick={() => setTab(item.id)}
              className="ff-nav-item"
            >
              <Icon size={17} strokeWidth={1.8} />
              {item.label}
            </button>
          );
        })}
      </nav>
        <div className="ff-engine">
          <span className="ff-state-dot" data-running={snap?.brain.state === "running"} />
          <span className="capitalize">{snap?.brain.state ?? "Offline"}</span>
        </div>
      </aside>

      {/* Main Content Area */}
      <main key={tab} className="ff-pane min-w-0 flex-1 overflow-y-auto" data-page={tab}>
        {/* Compact onboarding banner if not yet completed */}
        {!settings.onboarding_done && (
          <div
            className="mb-4 px-4 py-2.5 rounded-xl flex items-center justify-between gap-3 border"
            style={{
              background: "var(--ff-canopy-soft)",
              borderColor: "rgba(255,112,92,0.35)",
            }}
          >
            <span className="text-[12.5px]" style={{ color: "var(--ff-ink)" }}>
              Welcome to Flare. Add an API key to get started.
            </span>
            <button
              type="button"
              onClick={finishOnboarding}
              className="px-3.5 py-1.5 rounded-lg text-[12px] font-medium text-white ff-canopy-btn shrink-0 cursor-pointer"
            >
              Finish setup
            </button>
          </div>
        )}

        {(notice || err) && (
          <div
            className="mb-4 px-3.5 py-2 rounded-xl text-[12.5px] flex items-center gap-2 border"
            style={{
              background: err ? "rgba(255,91,115,0.12)" : "rgba(82,199,122,0.12)",
              borderColor: err ? "rgba(255,91,115,0.32)" : "rgba(82,199,122,0.32)",
              color: err ? "var(--ff-cutaway)" : "var(--ff-landed)",
            }}
          >
            {!err && <CheckCircle2 className="w-4 h-4 shrink-0" />}
            <span>{err || notice}</span>
          </div>
        )}

        {tab === "providers" && (
          <div className="flex-1 flex flex-col justify-between gap-4">
            <div className="space-y-4">
              <div className="flex items-center justify-between">
                <div>
                  <h1 className="text-[22px] font-medium tracking-[-0.02em]" style={{ color: "var(--ff-ink)" }}>
                    AI providers
                  </h1>
                  <p className="text-[12px] mt-0.5" style={{ color: "var(--ff-ink2)" }}>
                    Choose a provider and manage your API keys.
                  </p>
                </div>
                <div className="flex items-center gap-2 text-[12.5px]" style={{ color: "var(--ff-ink2)" }}>
                  <Lock className="w-3.5 h-3.5" strokeWidth={1.65} />
                  <span>Local storage</span>
                </div>
              </div>

              <div className="ff-providers grid grid-cols-2 gap-3.5">
                {orderedKeys.map((k) => {
                  const meta = PROVIDER_META[k.id] ?? { name: k.label, models: [] };
                  const cardModels = liveModels[k.id]?.length ? liveModels[k.id] : meta.models;
                  const hasCred = k.stored || k.from_env;
                  const isActive = settings.provider === k.id;
                  const brainVerified =
                    isActive && snap?.brain.state === "running" && snap?.brain.verified;

                  const statusText = loadingModelsFor === k.id
                    ? "Loading models..."
                    : brainVerified
                      ? "Verified"
                      : k.stored
                        ? "Key saved locally"
                        : k.from_env
                          ? "Using env var"
                          : "No key added";

                  const statusColor = brainVerified
                    ? "var(--ff-landed)"
                    : hasCred
                      ? "var(--ff-landed)"
                      : "var(--ff-ink3)";

                  return (
                    <div
                      key={k.id}
                      data-selected={isActive}
                      onKeyDown={(e) => {
                        if (e.target === e.currentTarget && hasCred && !isActive && (e.key === "Enter" || e.key === " ")) {
                          e.preventDefault();
                          void selectProvider(k.id);
                        }
                      }}
                      tabIndex={hasCred && !isActive ? 0 : undefined}
                      onClick={() => {
                        if (hasCred && !isActive) {
                          void selectProvider(k.id);
                        }
                      }}
                      className={`rounded-[14px] p-4 min-h-[126px] flex flex-col justify-between relative ${
                        isActive ? "ff-glass-card-active" : "ff-glass-card"
                      } ${hasCred && !isActive ? "cursor-pointer" : ""}`}
                    >
                      <div className="flex items-start justify-between gap-2">
                        <div className="flex items-start gap-3 min-w-0">
                          <div className="ff-logo-tile shrink-0">
                            <ProviderLogo id={k.id} size={23} />
                          </div>
                          <div>
                            <div className="flex items-center gap-2">
                              <span className="text-[16.5px] font-medium leading-tight tracking-[-0.01em]">
                                {meta.name}
                              </span>
                              {meta.freeBadge && (
                                <span
                                  className="px-1.5 py-[1px] rounded text-[9.5px] font-semibold uppercase tracking-wide"
                                  style={{ background: "var(--ff-badge-free-bg)", color: "var(--ff-badge-free-ink)" }}
                                >
                                  Free
                                </span>
                              )}
                            </div>
                            <div className="mt-1 flex items-center gap-1.5 text-[12px]" style={{ color: "var(--ff-ink2)" }}>
                              <span
                                className="w-[6.5px] h-[6.5px] rounded-full shrink-0"
                                style={{ background: statusColor }}
                              />
                              <span>{statusText}</span>
                            </div>
                          </div>
                        </div>

                        {/* Three-dot overflow menu */}
                        <div className="relative" onClick={(e) => e.stopPropagation()} onMouseDown={(e) => e.stopPropagation()}>
                          <button
                            type="button"
                            aria-label={`Options for ${meta.name}`}
                            onClick={() => setMenuOpen(menuOpen === k.id ? null : k.id)}
                            className="w-7 h-7 rounded-md flex items-center justify-center ff-hover transition-colors cursor-pointer"
                            style={{ color: "var(--ff-ink2)" }}
                          >
                            <MoreHorizontal className="w-4 h-4" />
                          </button>
                          {menuOpen === k.id && (
                            <div
                              className="absolute right-0 top-8 w-[166px] rounded-xl p-1 z-40 ff-glass-launcher text-[12.5px]"
                              style={{ borderColor: "var(--ff-hairline-strong)" }}
                            >
                              {!isActive && hasCred && (
                                <button
                                  type="button"
                                  onClick={() => {
                                    setMenuOpen(null);
                                    void selectProvider(k.id);
                                  }}
                                  className="w-full px-2.5 py-1.5 rounded-lg text-left ff-hover cursor-pointer"
                                >
                                  Select provider
                                </button>
                              )}
                              <button
                                type="button"
                                onClick={() => {
                                  setMenuOpen(null);
                                  setKeyInput("");
                                  setKeyModal(k.id);
                                }}
                                className="w-full px-2.5 py-1.5 rounded-lg text-left ff-hover cursor-pointer"
                              >
                                {hasCred ? "Edit API key" : "Add API key"}
                              </button>
                              {hasCred && (
                                <button
                                  type="button"
                                  onClick={() => {
                                    setMenuOpen(null);
                                    refreshModels(k.id).then((ms) =>
                                      flash(ms.length ? `Loaded ${ms.length} live models for ${meta.name}.` : `No extra models returned for ${meta.name}.`)
                                    );
                                  }}
                                  className="w-full px-2.5 py-1.5 rounded-lg text-left ff-hover cursor-pointer"
                                >
                                  Refresh models
                                </button>
                              )}
                              {hasCred && (
                                <button
                                  type="button"
                                  onClick={() => handleTestKey(k.id)}
                                  className="w-full px-2.5 py-1.5 rounded-lg text-left ff-hover cursor-pointer"
                                >
                                  Test connection
                                </button>
                              )}
                              {k.stored && (
                                <button
                                  type="button"
                                  onClick={() => handleRemoveKey(k.id)}
                                  className="w-full px-2.5 py-1.5 rounded-lg text-left hover:bg-red-500/15 cursor-pointer"
                                  style={{ color: "var(--ff-cutaway)" }}
                                >
                                  Remove API key
                                </button>
                              )}
                            </div>
                          )}
                        </div>
                      </div>

                      {/* Bottom row: model selector + coral checkmark on active, or "+ Add key" on inactive */}
                      <div className="pt-3 flex items-center justify-between gap-2">
                        {isActive && hasCred ? (
                          <>
                            <div className="relative flex-1 min-w-0 max-w-[245px]">
                              <select
                                value={settings.model || cardModels[0]?.id || ""}
                                onChange={(e) => {
                                  setCustomModel(e.target.value);
                                  save({ ...settings, model: e.target.value });
                                }}
                                className="w-full appearance-none h-[34px] pl-3 pr-8 rounded-lg text-[12.5px] border outline-none cursor-pointer ff-control"
                              >
                                {settings.model && !cardModels.some((m) => m.id === settings.model) && (
                                  <option value={settings.model}>{settings.model}</option>
                                )}
                                {cardModels.map((m) => (
                                  <option key={m.id} value={m.id}>
                                    {m.label}
                                  </option>
                                ))}
                              </select>
                              <ChevronDown
                                className="w-3.5 h-3.5 absolute right-2.5 top-1/2 -translate-y-1/2 pointer-events-none"
                                style={{ color: "var(--ff-ink2)" }}
                              />
                            </div>
                            <Check className="w-[18px] h-[18px] shrink-0" strokeWidth={2.2} style={{ color: "var(--ff-canopy)" }} />
                          </>
                        ) : (
                          <button
                            type="button"
                            onClick={(e) => {
                              e.stopPropagation();
                              setKeyInput("");
                              setKeyModal(k.id);
                            }}
                            className="ff-add-key"
                            style={{ color: "var(--ff-ink)" }}
                          >
                            <Plus className="w-4 h-4" strokeWidth={1.7} />
                            <span>{hasCred ? "Update key" : "Add key"}</span>
                          </button>
                        )}
                      </div>
                    </div>
                  );
                })}
              </div>
            </div>

            <div
              className="rounded-[12px] px-5 h-[54px] flex items-center justify-between gap-4 border"
              style={{
                background: "var(--ff-card-bg)",
                borderColor: "var(--ff-hairline)",
              }}
            >
              <span className="text-[14px] font-normal" style={{ color: "var(--ff-ink)" }}>
                Model override
              </span>
              <div className="relative w-[270px]">
                <select
                  value={
                    settings.provider === "ollama"
                      ? "__ollama__"
                      : settings.provider === "demo"
                        ? "__demo__"
                        : settings.model || ""
                  }
                  onChange={(e) => {
                    const v = e.target.value;
                    if (v === "__ollama__") {
                      save({ ...settings, provider: "ollama", model: "" }, "Switched to local Ollama.");
                    } else if (v === "__demo__") {
                      save({ ...settings, provider: "demo", model: "" }, "Switched to offline Demo.");
                    } else {
                      setCustomModel(v);
                      save({ ...settings, model: v }, "Model override updated.");
                    }
                  }}
                  className="w-full appearance-none h-[34px] pl-3.5 pr-9 rounded-lg text-[12.5px] border outline-none cursor-pointer ff-control"
                >
                  <option value="">Provider default</option>
                  {(liveModels[settings.provider]?.length ? liveModels[settings.provider] : (PROVIDER_META[settings.provider]?.models ?? [])).map((m) => (
                    <option key={m.id} value={m.id}>
                      {m.label}
                    </option>
                  ))}
                  <option value="__ollama__">Local Ollama (offline)</option>
                  <option value="__demo__">Demo (no key needed)</option>
                  {customModel && !(liveModels[settings.provider]?.length ? liveModels[settings.provider] : (PROVIDER_META[settings.provider]?.models ?? [])).some((m) => m.id === customModel) && (
                    <option value={customModel}>{customModel}</option>
                  )}
                </select>
                <ChevronDown
                  className="w-3.5 h-3.5 absolute right-2.5 top-1/2 -translate-y-1/2 pointer-events-none"
                  style={{ color: "var(--ff-ink2)" }}
                />
              </div>
            </div>
          </div>
        )}

        {/* GENERAL TAB */}
        {tab === "general" && (
          <div className="space-y-4 max-w-[680px]">
            <h1 className="text-[22px] font-medium tracking-[-0.02em]">General</h1>
            <p className="ff-subtitle">Personalize your workspace and startup preferences.</p>

            <section className="ff-appearance ff-glass-card">
              <h2>Appearance</h2>
              <div className="grid grid-cols-3 gap-3">
                {(["light", "dark", "system"] as ThemeMode[]).map(t => {
                  const Icon = t === "light" ? Sun : t === "dark" ? Moon : Monitor;
                  return (
                    <button key={t} type="button" className="ff-theme" aria-pressed={settings.theme === t}
                      onClick={() => save({ ...settings, theme: t })}>
                      <span className={`ff-preview ff-preview-${t}`} aria-hidden="true">
                        <i /><i /><i />
                      </span>
                      <span className="flex items-center justify-center gap-1.5 capitalize">
                        <Icon size={14} /> {t}
                        {settings.theme === t && <Check size={14} />}
                      </span>
                    </button>
                  );
                })}
              </div>
            </section>

            <div className="ff-glass-card rounded-[14px] p-4 flex items-center justify-between gap-4">
              <span className="ff-setting-icon"><MousePointerClick size={18} /></span>
              <div className="flex-1 min-w-0">
                <div className="text-[14px] font-medium">AI cursor speed</div>
                <div className="text-[12px]" style={{ color: "var(--ff-ink2)" }}>
                  Adjust how fast Flare&apos;s Ghost Cursor glides to each target.
                </div>
              </div>
              <div
                className="inline-flex items-center p-0.5 rounded-lg border shrink-0"
                style={{ background: "var(--ff-surface-sunken)", borderColor: "var(--ff-hairline)" }}
              >
                {(
                  [
                    ["slow", "Slow"],
                    ["default", "Default"],
                    ["fast", "Fast"],
                  ] as [CursorSpeed, string][]
                ).map(([val, label]) => {
                  const active = (settings.cursor_speed ?? "default") === val;
                  return (
                    <button
                      key={val}
                      type="button"
                      onClick={() => save({ ...settings, cursor_speed: val }, `Cursor speed set to ${label}.`)}
                      className="px-3 h-[28px] rounded-md text-[12px] font-medium cursor-pointer transition-colors"
                      style={{
                        background: active ? "var(--ff-canopy)" : "transparent",
                        color: active ? "#FFFFFF" : "var(--ff-ink2)",
                      }}
                    >
                      {label}
                    </button>
                  );
                })}
              </div>
            </div>

            <div className="ff-glass-card rounded-[14px] p-4 flex items-center justify-between">
              <span className="ff-setting-icon"><Power size={18} /></span>
              <div>
                <div className="text-[14px] font-medium">Start on Windows login</div>
                <div className="text-[12px]" style={{ color: "var(--ff-ink2)" }}>
                  Launch quietly in the system tray when you sign in.
                </div>
              </div>
              <GlassSwitch
                label="Start on Windows login"
                checked={settings.autostart}
                onChange={(v) => save({ ...settings, autostart: v }, v ? "Added to startup." : "Removed from startup.")}
              />
            </div>

            <div className="ff-glass-card rounded-[14px] p-4 flex items-center justify-between gap-4">
              <span className="ff-setting-icon"><RefreshCw size={18} /></span>
              <div className="flex-1 min-w-0">
                <div className="text-[14px] font-medium">Automatic updates</div>
                <div className="text-[12px]" style={{ color: "var(--ff-ink2)" }}>
                  Checks GitHub Releases with SHA-256 verification and updates in one click.
                </div>
              </div>
              <UpdateNotice showStatus />
            </div>

            <div className="ff-glass-card rounded-[14px] p-4 flex items-center justify-between">
              <span className="ff-setting-icon"><Server size={18} /></span>
              <div>
                <div className="text-[14px] font-medium">Local server URL (Ollama)</div>
                <div className="text-[12px]" style={{ color: "var(--ff-ink2)" }}>
                  OpenAI-compatible endpoint for offline models.
                </div>
              </div>
              <input
                type="text"
                value={settings.local_base_url}
                onChange={(e) => setSettings({ ...settings, local_base_url: e.target.value })}
                onBlur={() => save(settings, "Server URL saved.")}
                className="w-[240px] h-[34px] px-3 rounded-lg text-[12.5px] font-mono border outline-none ff-control"
              />
            </div>
          </div>
        )}

        {/* AUDIO TAB */}
        {tab === "audio" && (
          <div className="space-y-4 max-w-[680px]">
            <h1 className="text-[22px] font-medium tracking-[-0.02em]">Voice & Audio</h1>
            <p className="ff-subtitle">Choose how Flare listens and responds.</p>

            <div className="ff-glass-card rounded-[14px] p-4 flex items-center justify-between gap-4">
              <span className="ff-setting-icon"><AudioLines size={18} /></span>
              <div>
                <div className="text-[14px] font-medium">Live voice engine</div>
                <div className="text-[12px]" style={{ color: "var(--ff-ink2)" }}>
                  Auto uses hands-free mode for NVIDIA, Groq and OpenRouter.
                </div>
              </div>
              <select
                value={settings.live_provider}
                onChange={(e) => save({ ...settings, live_provider: e.target.value }, "Voice engine saved.")}
                className="w-[240px] h-[34px] px-3 rounded-lg text-[12.5px] border outline-none ff-control"
              >
                <option value="auto">Auto (match provider)</option>
                <option value="gemini-live:gemini-live-1">Gemini Live 1 (gemini-live-1)</option>
                <option value="gemini-interactions:gemini-live-duplex-1">Gemini Live Duplex</option>
                <option value="hands-free">Hands-Free VAD (Any provider)</option>
                <option value="openai">OpenAI Realtime</option>
              </select>
            </div>

            <div className="ff-glass-card rounded-[14px] p-4 flex items-center justify-between gap-4">
              <span className="ff-setting-icon"><Mic size={18} /></span>
              <span className="text-[14px]">Microphone</span>
              <select
                value={settings.mic_device || ""}
                onChange={(e) => save({ ...settings, mic_device: e.target.value || null }, "Microphone saved.")}
                className="w-[280px] h-[34px] px-3 rounded-lg text-[12.5px] border outline-none ff-control"
              >
                <option value="">System default</option>
                {devices.inputs.map((d) => <option key={d.name} value={d.name}>{d.name}</option>)}
              </select>
            </div>

            <div className="ff-glass-card rounded-[14px] p-4 flex items-center justify-between gap-4">
              <span className="ff-setting-icon"><Headphones size={18} /></span>
              <span className="text-[14px]">Speaker</span>
              <select
                value={settings.speaker_device || ""}
                onChange={(e) => save({ ...settings, speaker_device: e.target.value || null }, "Speaker saved.")}
                className="w-[280px] h-[34px] px-3 rounded-lg text-[12.5px] border outline-none ff-control"
              >
                <option value="">System default</option>
                {devices.outputs.map((d) => <option key={d.name} value={d.name}>{d.name}</option>)}
              </select>
            </div>

            <div className="ff-glass-card rounded-[14px] p-4 flex items-center justify-between">
              <span className="ff-setting-icon"><Volume2 size={18} /></span>
              <div>
                <div className="text-[14px] font-medium">Speak replies aloud</div>
                <div className="text-[12px]" style={{ color: "var(--ff-ink2)" }}>
                  Hear spoken replies during live sessions.
                </div>
              </div>
              <GlassSwitch
                label="Speak replies aloud"
                checked={settings.speak_replies}
                onChange={(v) => save({ ...settings, speak_replies: v })}
              />
            </div>

            <div className="ff-glass-card rounded-[14px] p-4 space-y-2">
              <div className="flex justify-between text-[12.5px]">
                <span style={{ color: "var(--ff-ink2)" }}>Live input level</span>
                <span className="font-mono" style={{ color: "var(--ff-ink3)" }}>{Math.round(micLevel * 100)}%</span>
              </div>
              <div className="h-[6px] rounded-full overflow-hidden" style={{ background: "var(--ff-meter-track)" }}>
                <div
                  className="h-full rounded-full transition-all duration-75"
                  style={{ width: `${Math.min(100, Math.round(micLevel * 100))}%`, background: "var(--ff-canopy)" }}
                />
              </div>
            </div>
          </div>
        )}

        {/* SHORTCUTS TAB */}
        {tab === "shortcuts" && (
          <div className="space-y-4 max-w-[680px]">
            <h1 className="text-[22px] font-medium tracking-[-0.02em]">Shortcuts</h1>
            <p className="ff-subtitle">Set your global keyboard shortcuts.</p>

            <div className="ff-glass-card rounded-[14px] p-4 flex items-center justify-between gap-4">
              <span className="ff-setting-icon"><Command size={18} /></span>
              <div>
                <div className="text-[14px] font-medium">Launcher & live voice</div>
                <div className="text-[12px]" style={{ color: "var(--ff-ink2)" }}>Open Flare from any app.</div>
              </div>
              <input
                type="text"
                value={settings.live_hotkey}
                onChange={(e) => setSettings({ ...settings, live_hotkey: e.target.value })}
                onBlur={() => save(settings, "Shortcut updated.")}
                className="w-[180px] h-[34px] px-3 rounded-lg text-[12.5px] font-mono border outline-none text-center ff-control"
              />
            </div>

            <div className="ff-glass-card rounded-[14px] p-4 flex items-center justify-between gap-4">
              <span className="ff-setting-icon"><Speech size={18} /></span>
              <div>
                <div className="text-[14px] font-medium">Push-to-Talk (hold)</div>
                <div className="text-[12px]" style={{ color: "var(--ff-ink2)" }}>Hold to speak, release to send command.</div>
              </div>
              <input
                type="text"
                value={settings.ptt_hotkey}
                onChange={(e) => setSettings({ ...settings, ptt_hotkey: e.target.value })}
                onBlur={() => save(settings, "PTT shortcut updated.")}
                className="w-[180px] h-[34px] px-3 rounded-lg text-[12.5px] font-mono border outline-none text-center ff-control"
              />
            </div>

            <div
              className="rounded-[14px] p-4 text-[12.5px] border"
              style={{ background: "rgba(246,183,60,0.08)", borderColor: "rgba(246,183,60,0.28)", color: "var(--ff-hold)" }}
            >
              <strong>Press Esc twice</strong> to stop Flare and release held keys. This shortcut may be unavailable while an administrator window has focus.
            </div>
          </div>
        )}

        {/* SAFETY TAB */}
        {tab === "safety" && (
          <div className="space-y-4 max-w-[680px]">
            <h1 className="text-[22px] font-medium tracking-[-0.02em]">Safety & connection</h1>
            <p className="ff-subtitle">Manage permissions and check the local connection.</p>

            <div className="ff-glass-card rounded-[14px] p-4 flex items-center justify-between">
              <span className="ff-setting-icon"><Shield size={18} /></span>
              <div>
                <div className="text-[14px] font-medium">Allow Drive mode</div>
                <div className="text-[12px]" style={{ color: "var(--ff-ink2)" }}>
                  Permit real mouse and keyboard control on this PC.
                </div>
              </div>
              <GlassSwitch
                label="Allow Drive mode"
                checked={settings.drive_consent}
                onChange={(v) => save({ ...settings, drive_consent: v })}
              />
            </div>

            <div className="ff-glass-card rounded-[14px] p-4 flex items-center justify-between">
              <span className="ff-setting-icon"><ShieldCheck size={18} /></span>
              <div>
                <div className="text-[14px] font-medium">Confirm sensitive actions</div>
                <div className="text-[12px]" style={{ color: "var(--ff-ink2)" }}>
                  Ask before sending, pressing Enter or taking risky actions. Dangerous shell commands stay blocked.
                </div>
              </div>
              <GlassSwitch
                label="Ask before actions"
                checked={settings.confirmations}
                onChange={(v) => save({ ...settings, confirmations: v }, v ? "Confirmations enabled." : "Instant execution enabled.")}
              />
            </div>

            <div className="ff-glass-card rounded-[14px] p-4 space-y-2.5 text-[13px]">
              <div className="flex justify-between">
                <span style={{ color: "var(--ff-ink2)" }}>Brain status</span>
                <span className="capitalize font-medium">{snap?.brain.state ?? "stopped"}</span>
              </div>
              <div className="flex justify-between">
                <span style={{ color: "var(--ff-ink2)" }}>Endpoint</span>
                <span className="font-mono text-[12px]">{snap?.brain.url}</span>
              </div>
              <div className="flex justify-between">
                <span style={{ color: "var(--ff-ink2)" }}>Owner proof</span>
                <span style={{ color: snap?.brain.verified ? "var(--ff-landed)" : "var(--ff-ink3)" }}>
                  {snap?.brain.verified ? "Verified (HMAC-SHA256)" : "Pending"}
                </span>
              </div>
              {settings.accepted_disclosure && (
                <div className="pt-2 border-t text-[11.5px]" style={{ borderColor: "var(--ff-hairline)", color: "var(--ff-ink2)" }}>
                  {settings.accepted_disclosure}
                </div>
              )}
              <div className="pt-2 flex items-center gap-2">
                <button
                  type="button"
                  onClick={() => api.restartBrain().catch((e) => setErr(String(e)))}
                  className="px-3.5 py-1.5 rounded-lg text-[12px] font-medium border flex items-center gap-2 ff-hover cursor-pointer"
                  style={{ borderColor: "var(--ff-hairline-strong)" }}
                >
                  <RefreshCw className="w-3.5 h-3.5" /> Restart brain
                </button>
                {settings.accepted_disclosure && (
                  <button
                    type="button"
                    onClick={() => save({ ...settings, accepted_disclosure: null }, "Disclosure reset.")}
                    className="px-3.5 py-1.5 rounded-lg text-[12px] font-medium border ff-hover cursor-pointer"
                    style={{ borderColor: "var(--ff-hairline-strong)", color: "var(--ff-ink2)" }}
                  >
                    Reset disclosure
                  </button>
                )}
              </div>
            </div>
          </div>
        )}
      </main>
      </div>

      {/* Compact Glass Modal for Add / Edit API Key */}
      {keyModal && (
        <div
          className="absolute inset-0 z-50 flex items-center justify-center p-4"
          style={{ background: "var(--ff-modal-backdrop)", backdropFilter: "blur(8px)" }}
          onClick={() => !savingKey && setKeyModal(null)}
        >
          <div
            role="dialog" aria-modal="true" aria-label="Provider API key"
            className="w-full max-w-[400px] rounded-[18px] p-5 ff-glass-launcher space-y-4"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center gap-3">
              <ProviderLogo id={keyModal} size={24} />
              <div>
                <h2 className="text-[15px] font-medium">
                  {PROVIDER_META[keyModal]?.name ?? keyModal} API key
                </h2>
                <p className="text-[11.5px]" style={{ color: "var(--ff-ink2)" }}>
                  Encrypted locally — models load automatically on save.
                </p>
              </div>
            </div>

            <input
              aria-label="API key" type="password"
              autoFocus
              value={keyInput}
              onChange={(e) => setKeyInput(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter") handleSaveKey();
                if (e.key === "Escape" && !savingKey) setKeyModal(null);
              }}
              placeholder={`Paste ${keys.find((k) => k.id === keyModal)?.env_var ?? "API key"}...`}
              className="w-full h-[38px] px-3.5 rounded-xl text-[13px] border outline-none ff-control"
            />

            <div className="flex items-center justify-end gap-2">
              <button
                type="button"
                disabled={savingKey}
                onClick={() => setKeyModal(null)}
                className="px-4 py-1.5 rounded-lg text-[12.5px] font-medium ff-hover cursor-pointer"
                style={{ color: "var(--ff-ink2)" }}
              >
                Cancel
              </button>
              <button
                type="button"
                disabled={savingKey || !keyInput.trim()}
                onClick={handleSaveKey}
                className="px-4 py-1.5 rounded-lg text-[12.5px] font-medium text-white ff-canopy-btn cursor-pointer"
              >
                {savingKey ? "Loading models..." : "Save & load models"}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
