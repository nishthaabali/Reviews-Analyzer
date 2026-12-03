/**
 * The application shell from the Stitch export: sidebar, top bar and workspace.
 *
 * Changed from the export (implementation-plan.md §3.3): the top bar's **Run Analysis**
 * button is replaced by the analysis status (display only), and the sidebar's "Illustrative
 * Dataset" note by the schedule. Added: the analysis selector and Copy link. There is no
 * sign-in: everyone with the link sees the same dashboard.
 */
import { Link, NavLink, Outlet } from "react-router";

import { useAnalysis } from "../api/queries";
import { Icon } from "../components/Icon";
import { formatInstant } from "../lib/format";
import { AnalysisSelector } from "./AnalysisSelector";
import { NewAnalysisBanner } from "./NewAnalysisBanner";
import { analysisPath, useSelection, useSubPath } from "./selection";
import { ShareButton } from "./ShareButton";
import { StatusIndicator } from "./StatusIndicator";

const NAV = [
  { label: "Overview", icon: "dashboard", sub: "" },
  { label: "Themes & Insights", icon: "category", sub: "/themes" },
  { label: "Review Analytics", icon: "bar_chart", sub: "/analytics" },
  { label: "Weekly Trends", icon: "timeline", sub: "/trends" },
  { label: "Reports & Exports", icon: "description", sub: "/reports" },
] as const;

function Brand() {
  return (
    <Link
      to="/"
      className="flex items-center gap-gutter-md px-gutter-sm py-gutter-xs rounded hover:bg-surface-container-low transition-colors duration-state-change"
    >
      <div className="w-8 h-8 rounded bg-primary-container text-on-primary-container flex items-center justify-center shrink-0">
        <svg
          width="18"
          height="18"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          strokeWidth="2.2"
          strokeLinecap="round"
          strokeLinejoin="round"
          aria-hidden="true"
        >
          <path d="M3 12h4l3-7 4 14 3-7h4" />
        </svg>
      </div>
      <span className="font-headline text-headline-sm text-on-surface leading-tight">
        Review Intelligence
      </span>
    </Link>
  );
}

function Sidebar({ week, pinned }: { week: string | undefined; pinned: boolean }) {
  const sub = useSubPath();
  const { status } = useSelection();
  const schedule = status.data?.schedule;
  const item =
    "flex items-center gap-gutter-md px-gutter-md py-gutter-sm rounded border transition-colors duration-state-change";
  return (
    <aside className="w-60 shrink-0 min-h-screen bg-surface-container-lowest border-r border-outline-variant flex flex-col justify-between print:hidden">
      <div className="p-gutter-lg flex flex-col gap-gutter-xl">
        <Brand />
        <nav aria-label="Primary" className="flex flex-col gap-gutter-xs">
          {NAV.map((n) => {
            const active = n.sub === "" ? sub === "" : sub.startsWith(n.sub);
            const to = week ? (n.sub === "" && !pinned ? "/" : analysisPath(week, n.sub)) : null;
            const content = (
              <>
                <Icon name={n.icon} className="text-[18px]" />
                <span className="font-label text-label-lg">{n.label}</span>
              </>
            );
            if (!to) {
              // no analysis yet: only Overview, with its empty state
              return n.sub === "" ? (
                <NavLink
                  key={n.label}
                  to="/"
                  className={`${item} bg-surface-container-high text-primary border-outline-variant`}
                >
                  {content}
                </NavLink>
              ) : (
                <span
                  key={n.label}
                  aria-disabled="true"
                  className={`${item} text-outline border-transparent opacity-50`}
                >
                  {content}
                </span>
              );
            }
            return (
              <NavLink
                key={n.label}
                to={to}
                aria-current={active ? "page" : undefined}
                className={
                  active
                    ? `${item} bg-surface-container-high text-primary border-outline-variant`
                    : `${item} text-on-surface-variant hover:bg-surface-container-low hover:text-on-surface border-transparent`
                }
              >
                {content}
              </NavLink>
            );
          })}
        </nav>
      </div>
      {schedule && (
        <div className="p-gutter-lg border-t border-outline-variant">
          <div className="bg-surface-container-low border border-outline-variant rounded p-gutter-md flex flex-col gap-gutter-xs">
            <span className="font-label text-label-sm text-on-surface-variant">
              Updated automatically
            </span>
            <span className="font-body text-body-sm text-outline">
              A new analysis runs every {schedule.weekday[0]?.toUpperCase()}
              {schedule.weekday.slice(1)} at {schedule.time} IST.
            </span>
          </div>
        </div>
      )}
    </aside>
  );
}

function TopBar({ week, latest }: { week: string | undefined; latest: string | null }) {
  const { status } = useSelection();
  const analysis = useAnalysis(week);
  const a = analysis.data;
  return (
    <header className="h-16 bg-surface-container-lowest border-b border-outline-variant px-gutter-xl flex items-center justify-between gap-gutter-lg shrink-0 print:hidden">
      <div className="flex items-center gap-gutter-lg shrink-0">
        {a && (
          <>
            <div className="flex items-center gap-gutter-sm whitespace-nowrap">
              <div className="w-8 h-8 rounded bg-secondary-container text-on-secondary-container border border-outline-variant flex items-center justify-center shrink-0">
                <Icon name="account_balance_wallet" className="text-[18px]" />
              </div>
              <div className="flex flex-col">
                <span className="font-title text-title-md text-on-surface leading-tight">
                  {a.product.name ?? "Unnamed product"}
                </span>
                {a.product.package && (
                  <span className="font-label text-label-sm text-outline">{a.product.package}</span>
                )}
              </div>
            </div>
            <div className="h-5 w-px bg-outline-variant" aria-hidden="true" />
            <AnalysisSelector analysis={a} latest={latest} />
          </>
        )}
      </div>
      <div className="flex items-center justify-end gap-gutter-lg min-w-0 flex-1">
        {/* status and freshness, stacked: replaces the export's Run Analysis button */}
        <div className="flex flex-col items-end gap-px min-w-0">
          <StatusIndicator status={status.data} failed={status.isError} />
          {a && (
            <span className="font-mono text-mono-sm text-outline tabular-nums whitespace-nowrap">
              Updated {formatInstant(a.finalized_at)}
            </span>
          )}
        </div>
        {week && a && <ShareButton week={week} />}
      </div>
    </header>
  );
}

export function AppShell() {
  const { week, pinned, latest } = useSelection();
  return (
    <div className="min-h-screen flex bg-surface">
      <Sidebar week={week} pinned={pinned} />
      <div className="flex-1 min-w-0 flex flex-col min-h-screen">
        <TopBar week={week} latest={latest} />
        <main className="flex-1 p-gutter-xl flex flex-col gap-gutter-xl max-w-[1440px] w-full">
          {week && <NewAnalysisBanner week={week} latest={latest} pinned={pinned} />}
          <Outlet />
        </main>
      </div>
    </div>
  );
}
