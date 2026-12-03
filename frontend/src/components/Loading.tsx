/** A placeholder while data loads. Announced once to screen readers. */
export function Loading({ label = "Loading…", lines = 3 }: { label?: string; lines?: number }) {
  return (
    <div role="status" aria-live="polite" className="flex flex-col gap-gutter-sm">
      <span className="sr-only">{label}</span>
      {Array.from({ length: lines }, (_, i) => (
        <div
          key={i}
          aria-hidden="true"
          className="h-4 rounded-sm bg-surface-container-high motion-safe:animate-pulse"
          style={{ width: `${90 - i * 18}%` }}
        />
      ))}
    </div>
  );
}
