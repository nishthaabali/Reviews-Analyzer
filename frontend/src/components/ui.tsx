/**
 * Small building blocks from the export: panels, panel headers, chips and links. Class names
 * are the export's own (design/…/code.html).
 */
import type { ReactNode } from "react";
import { Link } from "react-router";

import { CHIP, type Tone } from "../lib/tone";
import { Icon, type IconName } from "./Icon";

export const panel = "bg-surface-container-low border border-outline-variant rounded-lg";
export const inset = "bg-surface-container border border-outline-variant rounded";
export const secondaryButton =
  "inline-flex items-center gap-gutter-sm px-gutter-md py-gutter-sm rounded bg-surface-container-high border border-outline-variant font-label text-label-md text-on-surface hover:bg-surface-container-highest disabled:opacity-40 disabled:cursor-not-allowed transition-colors duration-state-change cursor-pointer";
export const primaryButton =
  "inline-flex items-center gap-gutter-sm px-gutter-lg py-gutter-sm rounded bg-primary-container text-on-primary-container hover:bg-primary hover:text-on-primary font-label text-label-lg transition-colors duration-state-change cursor-pointer";

/** A titled panel (`<section>` labelled by its heading). */
export function Panel({
  id,
  title,
  subtitle,
  action,
  className = "",
  children,
}: {
  id: string;
  title: ReactNode;
  subtitle?: ReactNode;
  action?: ReactNode;
  className?: string;
  children: ReactNode;
}) {
  return (
    <section
      aria-labelledby={id}
      className={`${panel} p-gutter-lg flex flex-col gap-gutter-lg ${className}`}
    >
      <header className="flex items-start justify-between gap-gutter-md">
        <div className="min-w-0">
          <h2 id={id} className="font-headline text-headline-md text-on-surface">
            {title}
          </h2>
          {subtitle && <p className="font-body text-body-sm text-on-surface-variant">{subtitle}</p>}
        </div>
        {action && <div className="shrink-0">{action}</div>}
      </header>
      {children}
    </section>
  );
}

/** "Explore all >", in the export's link style. */
export function MoreLink({
  to,
  children,
  icon = "chevron_right",
}: {
  to: string;
  children: ReactNode;
  icon?: IconName;
}) {
  return (
    <Link
      to={to}
      className="inline-flex items-center gap-gutter-xs text-primary hover:underline font-label text-label-md print:hidden"
    >
      {children}
      <Icon name={icon} className="text-[16px]" />
    </Link>
  );
}

/** A rounded chip, coloured by tone, with an optional dot. */
export function Chip({
  tone,
  dot = false,
  title,
  children,
}: {
  tone: Tone;
  dot?: boolean;
  title?: string;
  children: ReactNode;
}) {
  return (
    <span
      title={title}
      className={`inline-flex items-center gap-gutter-xs px-gutter-sm py-gutter-xs rounded-full border font-label text-label-sm whitespace-nowrap ${CHIP[tone]}`}
    >
      {dot && <span className="w-1.5 h-1.5 rounded-full bg-current" aria-hidden="true" />}
      {children}
    </span>
  );
}

/** A label and value on one line, as in the export's detail boxes. */
export function StatRow({ label, children }: { label: ReactNode; children: ReactNode }) {
  return (
    <div className="flex justify-between gap-gutter-md font-mono text-mono-sm tabular-nums">
      <span className="text-on-surface-variant whitespace-nowrap">{label}</span>
      <span className="text-on-surface text-right">{children}</span>
    </div>
  );
}

/** A chart legend swatch. */
export function Swatch({ className, label }: { className: string; label: ReactNode }) {
  return (
    <span className="flex items-center gap-gutter-xs">
      <span className={`w-2.5 h-2.5 rounded-sm ${className}`} aria-hidden="true" />
      <span className="font-label text-label-sm text-on-surface-variant">{label}</span>
    </span>
  );
}
