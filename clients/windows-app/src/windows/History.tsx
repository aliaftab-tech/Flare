import { useEffect, useMemo, useState } from "react";
import { BookmarkPlus, History as HistoryIcon, ListRestart, Play, Search, Trash2 } from "lucide-react";
import { StepGlyph } from "../components/StepGlyph";
import {
  api,
  applyTheme,
  formatElapsed,
  type RoutineRecord,
  type TaskRecord,
} from "../lib/tauri";

type ViewMode = "history" | "routines";

function dayBucket(tsMs: number): "Today" | "Yesterday" | "Earlier" {
  const d = new Date(tsMs);
  const now = new Date();
  const startToday = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  const startYesterday = startToday - 86_400_000;
  if (d.getTime() >= startToday) return "Today";
  if (d.getTime() >= startYesterday) return "Yesterday";
  return "Earlier";
}

export function History() {
  const [view, setView] = useState<ViewMode>("history");
  const [tasks, setTasks] = useState<TaskRecord[]>([]);
  const [routines, setRoutines] = useState<RoutineRecord[]>([]);
  const [query, setQuery] = useState("");
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [newName, setNewName] = useState("");
  const [newPrompt, setNewPrompt] = useState("");

  const load = async () => {
    const [h, r] = await Promise.all([api.listHistory(), api.listRoutines()]);
    setTasks(h);
    setRoutines(r);
    if (!selectedId && h.length > 0) {
      setSelectedId(h[0].id);
    }
  };

  useEffect(() => {
    api.getSettings().then((s) => applyTheme(s.theme)).catch(() => {});
    load().catch(() => {});
    const un = api.onSnapshot((snap) => setTasks(snap.recent_tasks));
    return () => {
      un.then((fn) => fn());
    };
  }, []);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    return q ? tasks.filter((t) => t.title.toLowerCase().includes(q)) : tasks;
  }, [tasks, query]);

  const groups = useMemo(() => {
    const map: Record<string, TaskRecord[]> = { Today: [], Yesterday: [], Earlier: [] };
    for (const t of filtered) map[dayBucket(t.started_ms)].push(t);
    return (["Today", "Yesterday", "Earlier"] as const)
      .map((label) => ({ label, items: map[label] }))
      .filter((g) => g.items.length > 0);
  }, [filtered]);

  const activeTask = filtered.find((t) => t.id === selectedId) ?? filtered[0] ?? null;

  const saveAsRoutine = async (t: TaskRecord) => {
    const updated = await api.saveRoutine(t.title.slice(0, 32), t.title, null);
    setRoutines(updated);
    setNotice("Saved to Routines.");
    setTimeout(() => setNotice(null), 2200);
  };

  const handleAddRoutine = async () => {
    if (!newName.trim() || !newPrompt.trim()) return;
    const updated = await api.saveRoutine(newName, newPrompt, null);
    setRoutines(updated);
    setNewName("");
    setNewPrompt("");
    setNotice("Routine created.");
    setTimeout(() => setNotice(null), 2200);
  };

  return (
    <div
      className="ff-library w-full h-full flex overflow-hidden"
      style={{ background: "var(--ff-surface)", color: "var(--ff-ink)" }}
    >

      <aside
        className="w-[240px] shrink-0 border-r flex flex-col"
        style={{ background: "var(--ff-surface-sunken)", borderColor: "var(--ff-hairline)" }}
      >
        <div className="ff-library-title"><HistoryIcon size={18} /> Activity</div>
        <div className="p-3 border-b space-y-2.5" style={{ borderColor: "var(--ff-hairline)" }}>
          <div className="grid grid-cols-2 gap-1 p-0.5 rounded-lg" style={{ background: "var(--ff-hairline)" }}>
            <button
              type="button"
              aria-pressed={view === "history"} onClick={() => setView("history")}
              className="py-1 rounded-md text-[12px] font-medium cursor-pointer"
              style={{
                background: view === "history" ? "var(--ff-surface)" : "transparent",
                color: "var(--ff-ink)",
              }}
            >
              History
            </button>
            <button
              type="button"
              aria-pressed={view === "routines"} onClick={() => setView("routines")}
              className="py-1 rounded-md text-[12px] font-medium cursor-pointer"
              style={{
                background: view === "routines" ? "var(--ff-surface)" : "transparent",
                color: "var(--ff-ink)",
              }}
            >
              Routines
            </button>
          </div>

          {view === "history" && (
            <div
              className="flex items-center gap-2 px-2.5 h-[30px] rounded-lg border"
              style={{ background: "var(--ff-surface)", borderColor: "var(--ff-hairline-strong)" }}
            >
              <Search className="w-3.5 h-3.5" style={{ color: "var(--ff-ink3)" }} />
              <input
                type="text"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder="Search tasks"
                className="flex-1 min-w-0 bg-transparent text-[12px] outline-none"
              />
            </div>
          )}
        </div>

        <div className="flex-1 overflow-y-auto p-2 space-y-3">
          {view === "history" ? (
            groups.length === 0 ? (
              <div className="px-2 py-8 text-center text-[12px]" style={{ color: "var(--ff-ink3)" }}>
                {query.trim() ? "No tasks match" : "No tasks yet"}
              </div>
            ) : (
              groups.map((g) => (
                <div key={g.label}>
                  <div className="px-2 pb-1 text-[10.5px] font-semibold uppercase tracking-wide" style={{ color: "var(--ff-ink3)" }}>
                    {g.label}
                  </div>
                  <div className="space-y-0.5">
                    {g.items.map((t) => (
                      <button
                        key={t.id}
                        type="button"
                        aria-current={activeTask?.id === t.id ? "true" : undefined}
                        title={t.title}
                        onClick={() => setSelectedId(t.id)}
                        className="w-full px-2 py-1.5 rounded-lg flex items-center gap-2 text-left cursor-pointer"
                        style={{
                          background: activeTask?.id === t.id ? "var(--ff-canopy-soft)" : "transparent",
                        }}
                      >
                        <StepGlyph status={t.state === "done" ? "done" : t.state === "active" ? "active" : "failed"} />
                        <div className="flex-1 min-w-0">
                          <div className="text-[12.5px] font-medium truncate">{t.title}</div>
                          <div className="text-[10.5px]" style={{ color: "var(--ff-ink3)" }}>
                            {new Date(t.started_ms).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}
                          </div>
                        </div>
                        <span className="text-[10.5px] font-mono tabular-nums" style={{ color: "var(--ff-ink3)" }}>
                          {formatElapsed(t.duration_ms)}
                        </span>
                      </button>
                    ))}
                  </div>
                </div>
              ))
            )
          ) : (
            <div className="space-y-1">
              {routines.length === 0 ? (
                <div className="px-2 py-8 text-center text-[12px]" style={{ color: "var(--ff-ink3)" }}>
                  No saved routines
                </div>
              ) : (
                routines.map((r) => (
                  <div
                    key={r.id}
                    className="p-2.5 rounded-lg border space-y-1.5"
                    style={{ background: "var(--ff-surface)", borderColor: "var(--ff-hairline)" }}
                  >
                    <div className="text-[12.5px] font-semibold truncate">{r.name}</div>
                    <div className="text-[11px] truncate" style={{ color: "var(--ff-ink2)" }}>
                      {r.prompt}
                    </div>
                    <div className="flex items-center gap-1.5 pt-1">
                      <button
                        type="button"
                        onClick={() => api.runRoutine(r.id).catch(() => {})}
                        className="px-2.5 py-1 rounded-md text-[11px] font-semibold text-white flex items-center gap-1 ff-canopy-btn cursor-pointer"
                      >
                        <Play className="w-3 h-3 fill-current" /> Run
                      </button>
                      <button
                        type="button"
                        onClick={() => api.deleteRoutine(r.id).then(setRoutines)}
                        className="p-1 rounded-md hover:bg-red-500/15 cursor-pointer"
                        style={{ color: "var(--ff-ink3)" }}
                        title="Delete routine"
                      >
                        <Trash2 className="w-3.5 h-3.5" />
                      </button>
                    </div>
                  </div>
                ))
              )}
            </div>
          )}
        </div>

        {view === "history" && tasks.length > 0 && (
          <div className="p-2 border-t" style={{ borderColor: "var(--ff-hairline)" }}>
            <button
              type="button"
              onClick={() => api.clearHistory().then(() => setTasks([]))}
              className="w-full py-1.5 rounded-lg text-[11.5px] hover:bg-red-500/12 cursor-pointer"
              style={{ color: "var(--ff-ink3)" }}
            >
              Clear history
            </button>
          </div>
        )}
      </aside>

      {/* Detail pane */}
      <main className="flex-1 p-6 overflow-y-auto">
        {notice && (
          <div
            className="mb-4 px-3 py-2 rounded-lg text-[12px] font-medium"
            style={{ background: "var(--ff-canopy-soft)", color: "var(--ff-canopy)" }}
          >
            {notice}
          </div>
        )}

        {view === "routines" ? (
          <div className="space-y-4 max-w-md">
            <div>
              <h2 className="text-[18px] font-semibold">Saved Routines</h2>
              <p className="text-[12.5px] mt-0.5" style={{ color: "var(--ff-ink2)" }}>
                Save frequent commands and run them in one click.
              </p>
            </div>
            <div className="ff-routine-form space-y-3 p-5 rounded-xl border" style={{ background: "var(--ff-surface-sunken)", borderColor: "var(--ff-hairline)" }}>
              <input
                type="text"
                value={newName}
                onChange={(e) => setNewName(e.target.value)}
                aria-label="Routine name" placeholder="Name your routine"
                className="w-full rounded-lg px-3 py-2 text-[13px] border outline-none"
                style={{ background: "var(--ff-surface)", borderColor: "var(--ff-hairline-strong)" }}
              />
              <textarea
                value={newPrompt}
                onChange={(e) => setNewPrompt(e.target.value)}
                aria-label="Routine instructions" placeholder="What should Flare do?"
                rows={3}
                className="w-full rounded-lg px-3 py-2 text-[13px] border outline-none resize-none"
                style={{ background: "var(--ff-surface)", borderColor: "var(--ff-hairline-strong)" }}
              />
              <button
                type="button"
                disabled={!newName.trim() || !newPrompt.trim()} onClick={handleAddRoutine}
                className="px-4 py-2 rounded-lg text-[13px] font-semibold text-white ff-canopy-btn cursor-pointer"
              >
                Save routine
              </button>
            </div>
          </div>
        ) : activeTask ? (
          <div className="space-y-4">
            <div className="flex items-start justify-between gap-4">
              <div className="min-w-0">
                <span className="ff-task-state" data-state={activeTask.state}>{activeTask.state}</span>
                <h2 className="text-[20px] leading-tight font-semibold break-words">{activeTask.title}</h2>
                <p className="text-[12px] mt-0.5" style={{ color: "var(--ff-ink2)" }}>
                  {new Date(activeTask.started_ms).toLocaleString()} • {activeTask.mode} • {formatElapsed(activeTask.duration_ms)}
                </p>
              </div>
              <button
                type="button"
                onClick={() => saveAsRoutine(activeTask)}
                className="px-3 py-1.5 rounded-lg text-[12px] font-medium border flex items-center gap-1.5 shrink-0 cursor-pointer"
                style={{ background: "var(--ff-surface-sunken)", borderColor: "var(--ff-hairline-strong)" }}
              >
                <BookmarkPlus className="w-3.5 h-3.5" style={{ color: "var(--ff-canopy)" }} />
                Save routine
              </button>
            </div>

            {activeTask.notes.length > 0 && (
              <div
                className="p-3.5 rounded-xl text-[12.5px] leading-relaxed"
                style={{ background: "var(--ff-surface-sunken)", color: "var(--ff-ink2)" }}
              >
                {activeTask.notes.join(" ")}
              </div>
            )}

            <div className="ff-timeline">
              <div className="text-[11px] font-semibold uppercase tracking-wide" style={{ color: "var(--ff-ink3)" }}>
                Steps · {activeTask.steps.length}
              </div>
              {!activeTask.steps.length && <p className="ff-subtitle">No steps recorded.</p>}
              {activeTask.steps.map((s, i) => (
                <div
                  key={i}
                  className="px-3 py-2.5 rounded-xl border flex items-center gap-2.5"
                  style={{ background: "var(--ff-surface-sunken)", borderColor: "var(--ff-hairline)" }}
                >
                  <StepGlyph status={s.status} />
                  <span className="flex-1 text-[13px]">{s.label}</span>
                  <span className="text-[11px] font-mono tabular-nums" style={{ color: "var(--ff-ink3)" }}>
                    {s.detail || (s.duration_ms != null ? `${(s.duration_ms / 1000).toFixed(1)} s` : "")}
                  </span>
                </div>
              ))}
            </div>
          </div>
        ) : (
          <div className="ff-empty">
            <ListRestart size={32} />
            <h2>{query ? "No matching tasks" : "No activity yet"}</h2>
            <p>{query ? "Try a shorter search." : "Run a command to see its steps here."}</p>
            <button type="button" onClick={() => query ? setQuery("") : api.openWindow("popover")}>
              {query ? "Clear search" : "Open launcher"}
            </button>
          </div>
        )}
      </main>
    </div>
  );
}
