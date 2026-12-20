import { useEffect, useState } from "react";
import { invoke } from "@tauri-apps/api/core";

export function UpdateNotice({ showStatus = false }: { showStatus?: boolean }) {
  const [version, setVersion] = useState("");
  const [checking, setChecking] = useState(false);
  const [checkedOnce, setCheckedOnce] = useState(false);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);

  async function runCheck(disposedRef?: { current: boolean }) {
    setChecking(true);
    try {
      const next = await invoke<string>("desktop_update", { version: null });
      if (!disposedRef?.current) {
        setVersion(next);
        setCheckedOnce(true);
      }
    } catch {
      // Offline checks should never interrupt a voice session.
      if (!disposedRef?.current) setCheckedOnce(true);
    } finally {
      if (!disposedRef?.current) setChecking(false);
    }
  }

  useEffect(() => {
    const disposed = { current: false };
    const initial = setTimeout(() => { void runCheck(disposed); }, showStatus ? 300 : 2500);
    const interval = setInterval(() => { void runCheck(disposed); }, 6 * 3600_000);
    return () => {
      disposed.current = true;
      clearTimeout(initial);
      clearInterval(interval);
    };
  }, [showStatus]);

  async function install() {
    setBusy(true);
    setFailed(false);
    try {
      if (await invoke<string>("desktop_update", { version }) !== "ready") {
        throw new Error("Release changed");
      }
    } catch {
      setFailed(true);
      setBusy(false);
    }
  }

  if (!version) {
    if (!showStatus) return null;
    return (
      <button
        type="button"
        disabled={checking}
        onClick={() => { void runCheck(); }}
        className="no-drag px-3 h-[30px] rounded-lg text-[12px] font-medium border cursor-pointer disabled:opacity-60"
        style={{
          background: "var(--ff-surface-sunken)",
          borderColor: "var(--ff-hairline)",
          color: "var(--ff-ink2)",
        }}
      >
        {checking ? "Checking…" : checkedOnce ? "Up to date · Check" : "Check now"}
      </button>
    );
  }
  return (
    <button type="button" disabled={busy} onClick={install}
      title={failed ? "Check your connection and retry, or restart Flare to check again" : "Save your work first. Flare will restart."}
      className="no-drag rounded-full bg-orange-600 px-3 py-1 text-xs font-semibold text-white cursor-pointer">
      {busy ? "Downloading update…" : failed ? "Update failed · Retry" : `New ${version} · Update & restart`}
    </button>
  );
}
