import { useEffect, useState } from "react";
import { invoke } from "@tauri-apps/api/core";

export function UpdateNotice() {
  const [version, setVersion] = useState("");
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let disposed = false;
    async function check() {
      try {
        const next = await invoke<string>("desktop_update", { version: null });
        if (!disposed) setVersion(next);
      } catch {
        // Offline checks should never interrupt a voice session.
      }
    }
    const initial = setTimeout(check, 2500);
    const interval = setInterval(check, 6 * 3600_000);
    return () => {
      disposed = true;
      clearTimeout(initial);
      clearInterval(interval);
    };
  }, []);

  async function install() {
    setBusy(true);
    try {
      if (await invoke<string>("desktop_update", { version }) !== "ready") {
        throw new Error("Release changed");
      }
    } catch {
      setFailed(true);
      setBusy(false);
    }
  }

  if (!version) return null;
  return (
    <button type="button" disabled={busy} onClick={install}
      title={failed ? "Check your connection and retry, or restart Flare to check again" : "Save your work first. Flare will restart."}
      className="no-drag rounded-full bg-orange-600 px-3 py-1 text-xs font-semibold text-white cursor-pointer">
      {busy ? "Downloading update…" : failed ? "Update failed · Retry" : `New ${version} · Update & restart`}
    </button>
  );
}
