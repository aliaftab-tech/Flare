export function StepGlyph({ status }: { status: string }) {
  if (status === "done") {
    return (
      <span
        className="w-4 h-4 rounded-full shrink-0 flex items-center justify-center"
        style={{ background: "var(--ff-canopy-soft)", color: "var(--ff-canopy)" }}
      >
        <svg width="9" height="9" viewBox="0 0 12 12" fill="none">
          <path
            d="M2 6.3L4.8 9L10 3.2"
            stroke="currentColor"
            strokeWidth="2.1"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
        </svg>
      </span>
    );
  }
  if (status === "active") {
    return (
      <span
        className="w-4 h-4 rounded-full shrink-0 flex items-center justify-center"
        style={{ background: "var(--ff-canopy-soft)" }}
      >
        <span
          className="w-1.5 h-1.5 rounded-full ff-dot-pulse"
          style={{ background: "var(--ff-canopy)" }}
        />
      </span>
    );
  }
  if (status === "waiting") {
    return (
      <span
        className="w-4 h-4 rounded-full shrink-0 box-border"
        style={{ border: "2px solid var(--ff-hold)" }}
      />
    );
  }
  if (status === "failed") {
    return (
      <span
        className="w-4 h-4 rounded-full shrink-0 flex items-center justify-center"
        style={{ background: "rgba(255, 85, 119, 0.16)", color: "var(--ff-cutaway)" }}
      >
        <svg width="8" height="8" viewBox="0 0 12 12" fill="none">
          <path
            d="M3 3L9 9M9 3L3 9"
            stroke="currentColor"
            strokeWidth="2.1"
            strokeLinecap="round"
          />
        </svg>
      </span>
    );
  }
  return (
    <span
      className="w-4 h-4 rounded-full shrink-0 box-border"
      style={{ border: "1.25px solid var(--ff-ink3)" }}
    />
  );
}
