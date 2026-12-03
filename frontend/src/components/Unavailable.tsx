import { availabilityText } from "../lib/format";

/**
 * Shown in place of a value the API returned as `null`, with its `availability` reason.
 * Missing data is never shown as 0 and never hidden (implementation-plan.md §3.1).
 */
export function Unavailable({ reason }: { reason?: string | null }) {
  const text = reason ? availabilityText(reason) : "Not available";
  return (
    <span className="font-label text-label-md text-outline italic" title={text}>
      {text}
    </span>
  );
}
