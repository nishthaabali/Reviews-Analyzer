import { useId, useState } from "react";

/** Reviews longer than this are clamped to four lines, with "Show more". */
export const LONG_REVIEW = 280;

/**
 * A review's text exactly as the API returns it. A long one is clamped on screen, never cut:
 * the whole text is always in the page (and in print), and "Show more" expands it.
 */
export function ReviewText({ text }: { text: string }) {
  const [open, setOpen] = useState(false);
  const id = useId();
  const long = text.length > LONG_REVIEW;
  return (
    <div className="flex flex-col gap-gutter-xs items-start">
      <p
        id={id}
        className={`font-body text-body-md text-on-surface text-pretty whitespace-pre-line break-words ${long && !open ? "line-clamp-4 print:line-clamp-none" : ""}`}
      >
        {text}
      </p>
      {long && (
        <button
          type="button"
          aria-expanded={open}
          aria-controls={id}
          onClick={() => setOpen(!open)}
          className="font-label text-label-md text-primary hover:underline cursor-pointer print:hidden"
        >
          {open ? "Show less" : "Show more"}
        </button>
      )}
    </div>
  );
}
