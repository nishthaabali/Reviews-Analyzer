import { useEffect, useState } from "react";
import { useLocation } from "react-router";

import { Icon } from "../components/Icon";
import { shareUrl } from "./selection";

const button =
  "inline-flex items-center whitespace-nowrap gap-gutter-sm px-gutter-md py-gutter-sm rounded bg-surface-container-high border border-outline-variant font-label text-label-lg text-on-surface hover:bg-surface-container-highest transition-colors duration-state-change cursor-pointer";

/** Copy a link to this view; the browser's share sheet too, where there is one. */
export function ShareButton({ week }: { week: string }) {
  const { pathname, search } = useLocation();
  const [copied, setCopied] = useState(false);
  const url = shareUrl(window.location.origin, pathname, search, week);
  const canShare = typeof navigator.share === "function";

  useEffect(() => {
    if (!copied) return;
    const t = window.setTimeout(() => setCopied(false), 2000);
    return () => window.clearTimeout(t);
  }, [copied]);

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(url);
      setCopied(true);
    } catch {
      window.prompt("Copy this link", url); // clipboard blocked: let the reader copy it
    }
  };

  return (
    <div className="flex items-center gap-gutter-xs shrink-0">
      <button type="button" className={button} onClick={copy}>
        <Icon name={copied ? "check" : "link"} className="text-[16px]" />
        {copied ? "Link copied" : "Copy link"}
      </button>
      {canShare && (
        <button
          type="button"
          className={button}
          aria-label="Share…"
          title="Share…"
          onClick={() => navigator.share({ title: document.title, url }).catch(() => undefined)}
        >
          <Icon name="ios_share" className="text-[16px]" />
        </button>
      )}
      <span className="sr-only" aria-live="polite">
        {copied ? "Link copied to the clipboard" : ""}
      </span>
    </div>
  );
}
