/**
 * Reports & Exports (implementation-plan.md F5), from the export's Reports & Exports screen.
 *
 * Changed from the export (§3.3, DESIGN_MAP.md): no Regenerate Doc; "Open Google Doc" only
 * when the Doc has the week. Recent Report Runs is replaced by "Past analyses". Export is one
 * small bar: the note as Markdown.
 *
 * Delivery goes through the project's gmail-docs MCP server: the "Google Doc & Gmail" card
 * appends the week to the master Google Doc (creating it once if needed) and saves a Gmail
 * draft, never sent, to the recipients typed there. The card is locked until the operator
 * enters the admin token; viewers without it get a read-only page (api/operator.ts).
 */
import { useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useEffect, useId, useState } from "react";
import { Link } from "react-router";

import type { Schemas } from "../api/client";
import {
  checkToken,
  type DeliveryStatus,
  operatorKeys,
  recipientsProblem,
  setOperatorToken,
  useDeliver,
  useDeliveryStatus,
  useOperatorToken,
} from "../api/operator";
import { ApiError } from "../api/errors";
import { fetchNote, queryKeys, useAnalyses, useReport, useReports } from "../api/queries";
import { Async } from "../components/Async";
import { ErrorPanel } from "../components/ErrorPanel";
import { Icon } from "../components/Icon";
import { Chip, inset, panel, primaryButton, secondaryButton, StatRow } from "../components/ui";
import { downloadText } from "../lib/download";
import {
  formatAvg,
  formatCount,
  formatDateRange,
  formatDay,
  formatInstant,
  weekLabel,
} from "../lib/format";
import type { Tone } from "../lib/tone";
import { analysisPath, useSelection } from "../shell/selection";
import { AnalysisPage } from "./AnalysisPage";

type Analysis = Schemas["AnalysisInfo"];
type Doc = Schemas["DocReport"];

/** Where Gmail keeps drafts (the MCP server's Google account). */
const GMAIL_DRAFTS = "https://mail.google.com/mail/#drafts";

const DOC_STATUS: Record<Doc["status"], { tone: Tone; text: string }> = {
  generated: { tone: "positive", text: "In the Google Doc" },
  pending: { tone: "neutral", text: "Being delivered" },
  failed: { tone: "muted", text: "Doc not available yet" },
  unknown: { tone: "muted", text: "Doc not available yet" },
  not_requested: { tone: "muted", text: "Doc not available yet" },
};

const control =
  "min-w-0 bg-surface-container-low border border-outline-variant rounded px-gutter-md py-gutter-sm font-body text-body-md text-on-surface focus:border-primary";
const disabledPrimary = `${primaryButton} disabled:opacity-40 disabled:cursor-not-allowed disabled:hover:bg-primary-container disabled:hover:text-on-primary-container`;

function DocLink({ doc, compact = false }: { doc: Doc; compact?: boolean }) {
  if (doc.status === "generated" && doc.url) {
    return (
      <a
        href={doc.url}
        target="_blank"
        rel="noopener noreferrer"
        className={
          compact
            ? "inline-flex items-center gap-gutter-xs font-label text-label-md text-primary hover:underline"
            : primaryButton
        }
      >
        <Icon name="open_in_new" className="text-[16px]" />
        Open Google Doc
        <span className="sr-only">(opens in a new tab)</span>
      </a>
    );
  }
  return (
    <span className="font-label text-label-md text-outline">{DOC_STATUS[doc.status].text}</span>
  );
}

/** A short confirmation next to a button, announced to screen readers. */
function useFlash() {
  const [message, setMessage] = useState<string | null>(null);
  useEffect(() => {
    if (!message) return;
    const t = window.setTimeout(() => setMessage(null), 2500);
    return () => window.clearTimeout(t);
  }, [message]);
  return [message, setMessage] as const;
}

function ReportCard({ analysis }: { analysis: Analysis }) {
  const report = useReport(analysis.run_week);
  return (
    <section
      aria-labelledby="report-heading"
      className={`col-span-6 ${panel} p-gutter-xl flex flex-col justify-between gap-gutter-lg`}
    >
      <Async query={report} label="Loading the report…">
        {(r) => (
          <>
            <div className="flex flex-col gap-gutter-md">
              <header className="flex items-center justify-between gap-gutter-md">
                <div className="flex items-center gap-gutter-sm">
                  <Icon name="article" className="text-[22px] text-primary" />
                  <h2
                    id="report-heading"
                    className="font-headline text-headline-md text-on-surface"
                  >
                    Weekly Review Note
                  </h2>
                </div>
                <span role="status">
                  <Chip tone={DOC_STATUS[r.doc.status].tone} dot>
                    {DOC_STATUS[r.doc.status].text}
                  </Chip>
                </span>
              </header>
              <div className={`${inset} p-gutter-md flex flex-col gap-gutter-sm`}>
                <StatRow label="Analysis Period">
                  {formatDateRange(analysis.window.start, analysis.window.end)} (
                  {analysis.window.weeks} Weeks)
                </StatRow>
                {r.note && (
                  <>
                    <StatRow label="Note written">{formatInstant(r.note.created_at)}</StatRow>
                    <StatRow label="Title">{r.note.title}</StatRow>
                    <StatRow label="Length">{formatCount(r.note.word_count)} words</StatRow>
                  </>
                )}
                {r.doc.appended_at && (
                  <StatRow label="Added to the Doc">{formatInstant(r.doc.appended_at)}</StatRow>
                )}
              </div>
              {r.note ? (
                <div className="flex flex-col gap-gutter-xs">
                  <h3 className="font-label text-label-md text-on-surface-variant">Summary</h3>
                  <p className="font-body text-body-md text-on-surface text-pretty">
                    {r.note.summary_line}
                  </p>
                  <h3 className="font-label text-label-md text-on-surface-variant mt-gutter-sm">
                    Themes in the note
                  </h3>
                  <ol className="font-body text-body-md text-on-surface-variant list-decimal list-inside">
                    {r.note.themes.map((t) => (
                      <li key={t}>{t}</li>
                    ))}
                  </ol>
                </div>
              ) : (
                <p className="font-body text-body-md text-outline">
                  The note isn't available for this analysis.
                </p>
              )}
            </div>
            <footer className="pt-gutter-md border-t border-outline-variant flex items-center justify-between gap-gutter-md">
              <DocLink doc={r.doc} />
              <span className="font-label text-label-sm text-outline">
                Delivered weekly by the scheduled run
              </span>
            </footer>
          </>
        )}
      </Async>
    </section>
  );
}

/** The export: one small bar, the note as Markdown. */
function ExportBar({ week }: { week: string }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [flash, setFlash] = useFlash();
  const download = async () => {
    setBusy(true);
    setError(null);
    try {
      const note = await fetchNote(week, "md");
      downloadText(note.filename, note.text, "text/markdown;charset=utf-8");
      setFlash(`Downloaded ${note.filename}`);
    } catch (e) {
      setError(e);
    } finally {
      setBusy(false);
    }
  };
  return (
    <section aria-labelledby="export-heading" className="flex flex-col gap-gutter-sm">
      <div
        className={`${panel} px-gutter-lg py-gutter-sm flex flex-wrap items-center justify-between gap-gutter-md`}
      >
        <div className="flex items-center gap-gutter-sm min-w-0">
          <Icon name="download" className="text-[18px] text-secondary" />
          <h2 id="export-heading" className="font-label text-label-lg text-on-surface">
            Export
          </h2>
          <span className="font-body text-body-sm text-on-surface-variant">
            The validated note, word for word, as Markdown.
          </span>
        </div>
        <div className="flex items-center gap-gutter-md">
          <span className="font-mono text-mono-sm text-outline" aria-live="polite">
            {flash ?? ""}
          </span>
          <button
            type="button"
            className={secondaryButton}
            disabled={busy}
            onClick={() => void download()}
          >
            <Icon name="download" className="text-[16px]" />
            {busy ? "Downloading…" : "Download note (.md)"}
          </button>
        </div>
      </div>
      {error !== null && <ErrorPanel error={error} />}
    </section>
  );
}

// ------------------------------------------------------------------ delivery (MCP)

function UnlockForm({ week, notice }: { week: string; notice: string | null }) {
  const id = useId();
  const [token, setToken] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const unlock = async (e: FormEvent) => {
    e.preventDefault();
    const value = token.trim();
    if (!value) return;
    setBusy(true);
    setError(null);
    try {
      await checkToken(value, week);
      setOperatorToken(value);
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };
  return (
    <form onSubmit={(e) => void unlock(e)} className="flex flex-col gap-gutter-sm">
      <p className="font-body text-body-md text-on-surface-variant text-pretty">
        Append this week to the master Google Doc and save a Gmail draft, through the gmail-docs MCP
        server. For the operator: enter the admin token (PULSE_ADMIN_TOKEN) to unlock.
      </p>
      <label htmlFor={id} className="font-label text-label-md text-on-surface-variant">
        Operator token
      </label>
      <div className="flex flex-wrap items-center gap-gutter-sm">
        <input
          id={id}
          type="password"
          autoComplete="off"
          spellCheck={false}
          value={token}
          onChange={(e) => setToken(e.target.value)}
          className={`${control} flex-1`}
        />
        <button type="submit" className={disabledPrimary} disabled={busy || !token.trim()}>
          <Icon name="lock_open" className="text-[16px]" />
          {busy ? "Checking…" : "Unlock"}
        </button>
      </div>
      <p className="font-label text-label-sm text-outline">
        Kept in this browser tab only, and sent only to the delivery routes.
      </p>
      {notice && error === null && (
        <p role="alert" className="font-body text-body-sm text-negative">
          {notice}
        </p>
      )}
      {error !== null && (
        <p role="alert" className="font-body text-body-sm text-negative">
          {error instanceof ApiError && error.status === 401
            ? "That token was refused."
            : error instanceof Error
              ? error.message
              : "The token couldn't be checked."}
        </p>
      )}
    </form>
  );
}

function DocStep({
  status,
  busy,
  onAppend,
}: {
  status: DeliveryStatus;
  busy: boolean;
  onAppend: () => void;
}) {
  const doc = status.doc;
  const week = status.run_week;
  return (
    <div className={`${inset} p-gutter-md flex flex-col gap-gutter-sm`}>
      <div className="flex items-center justify-between gap-gutter-md">
        <h3 className="flex items-center gap-gutter-xs font-title text-title-md text-on-surface">
          <Icon name="description" className="text-[18px] text-primary" />
          Google Doc
        </h3>
        <Chip
          tone={
            doc.status === "generated" ? "positive" : doc.status === "pending" ? "neutral" : "muted"
          }
          dot
        >
          {
            {
              generated: "In the Doc",
              pending: "Appending…",
              failed: "Last attempt failed",
              unknown: "Needs a check",
              not_requested: "Not in the Doc yet",
            }[doc.status]
          }
        </Chip>
      </div>
      {doc.status === "generated" ? (
        <div className="flex flex-wrap items-center gap-gutter-sm">
          {doc.url && <DocLink doc={doc} compact />}
          {doc.appended_at && (
            <span className="font-mono text-mono-sm text-outline">
              Appended {formatInstant(doc.appended_at)}
            </span>
          )}
        </div>
      ) : doc.status === "unknown" ? (
        <p className="font-body text-body-sm text-on-surface-variant text-pretty">
          The last append didn't confirm, so the week may or may not be in the Doc. Check the Doc,
          then run{" "}
          <code className="font-mono text-mono-sm">
            pulse deliver --week {week} --confirm-append
          </code>{" "}
          if the section is there, or <code className="font-mono text-mono-sm">--force</code> if it
          isn't.
        </p>
      ) : (
        <div className="flex flex-wrap items-center gap-gutter-sm">
          <button
            type="button"
            className={disabledPrimary}
            disabled={busy || doc.status === "pending"}
            onClick={onAppend}
          >
            <Icon name="post_add" className="text-[16px]" />
            {doc.status === "failed" ? "Try again" : "Append to Google Doc"}
          </button>
          <span className="font-label text-label-sm text-outline">
            Creates the master Doc first if there isn't one.
          </span>
        </div>
      )}
    </div>
  );
}

function DraftStep({
  status,
  busy,
  onDraft,
}: {
  status: DeliveryStatus;
  busy: boolean;
  onDraft: (to: string) => void;
}) {
  const id = useId();
  const [to, setTo] = useState("");
  const [touched, setTouched] = useState(false);
  const problem = recipientsProblem(to);
  const email = status.email;
  const docReady = status.doc.status === "generated";
  const pending = email.status === "pending";
  const submit = (e: FormEvent) => {
    e.preventDefault();
    setTouched(true);
    if (problem || !docReady || pending) return;
    onDraft(to.trim());
  };
  return (
    <form onSubmit={submit} className={`${inset} p-gutter-md flex flex-col gap-gutter-sm`}>
      <div className="flex items-center justify-between gap-gutter-md">
        <h3 className="flex items-center gap-gutter-xs font-title text-title-md text-on-surface">
          <Icon name="drafts" className="text-[18px] text-neutral-sentiment" />
          Gmail draft
        </h3>
        <Chip tone={email.status === "drafted" ? "positive" : pending ? "neutral" : "muted"} dot>
          {
            {
              drafted: "Draft saved",
              pending: "Saving…",
              failed: "Last attempt failed",
              unknown: "Needs a check",
              not_requested: "No draft yet",
            }[email.status]
          }
        </Chip>
      </div>
      <label htmlFor={id} className="font-label text-label-md text-on-surface-variant">
        To
      </label>
      <div className="flex flex-wrap items-center gap-gutter-sm">
        <input
          id={id}
          type="text"
          inputMode="email"
          autoComplete="email"
          spellCheck={false}
          placeholder="name@company.com, other@company.com"
          value={to}
          onChange={(e) => setTo(e.target.value)}
          onBlur={() => setTouched(true)}
          aria-invalid={touched && problem !== null}
          aria-describedby={`${id}-hint`}
          className={`${control} flex-1`}
        />
        <button
          type="submit"
          className={disabledPrimary}
          disabled={busy || pending || !docReady || (touched && problem !== null)}
        >
          <Icon name="drafts" className="text-[16px]" />
          {email.status === "drafted" ? "Create another draft" : "Create Gmail draft"}
        </button>
      </div>
      <p id={`${id}-hint`} className="font-label text-label-sm text-outline">
        {touched && problem
          ? problem
          : !docReady
            ? "Append the week to the Google Doc first: the draft links to it."
            : "Comma-separated, up to 10. Empty: delivery.draft_to. Saved as a draft, never sent."}
      </p>
      {email.status === "drafted" && (
        <a
          href={GMAIL_DRAFTS}
          target="_blank"
          rel="noopener noreferrer"
          className="self-start inline-flex items-center gap-gutter-xs font-label text-label-md text-primary hover:underline"
        >
          <Icon name="open_in_new" className="text-[16px]" />
          Open Gmail drafts
          <span className="sr-only">(opens in a new tab)</span>
        </a>
      )}
    </form>
  );
}

function DeliveryCard({ week }: { week: string }) {
  const { token, notice } = useOperatorToken();
  const status = useDeliveryStatus(week, token);
  const deliver = useDeliver(week, token);
  const qc = useQueryClient();
  const [flash, setFlash] = useFlash();

  // a finished delivery changes the public report too (status chip, Doc link, Past analyses)
  const settled = status.data ? `${status.data.doc.status}|${status.data.email.status}` : null;
  useEffect(() => {
    if (settled) void qc.invalidateQueries({ queryKey: queryKeys.report(week) });
  }, [settled, week, qc]);

  const run = (req: Parameters<typeof deliver.mutate>[0], done: string) =>
    deliver.mutate(req, { onSuccess: () => setFlash(done) });

  return (
    <section
      aria-labelledby="delivery-heading"
      className={`col-span-6 ${panel} p-gutter-xl flex flex-col gap-gutter-md`}
    >
      <header className="flex items-center justify-between gap-gutter-md">
        <div className="flex items-center gap-gutter-sm">
          <Icon name="mail" className="text-[22px] text-neutral-sentiment" />
          <h2 id="delivery-heading" className="font-headline text-headline-md text-on-surface">
            Google Doc &amp; Gmail
          </h2>
        </div>
        {token && (
          <button
            type="button"
            className={secondaryButton}
            onClick={() => {
              deliver.reset();
              setOperatorToken(null);
              qc.removeQueries({ queryKey: operatorKeys.delivery(week) });
            }}
          >
            <Icon name="lock" className="text-[16px]" />
            Lock
          </button>
        )}
      </header>
      {!token ? (
        <UnlockForm week={week} notice={notice} />
      ) : (
        <Async query={status} label="Checking the delivery…">
          {(s) => (
            <>
              <p className="font-body text-body-md text-on-surface-variant text-pretty">
                Through the gmail-docs MCP server. Each step runs in the background; this card
                updates when it finishes. Nothing is ever sent.
              </p>
              <DocStep
                status={s}
                busy={deliver.isPending}
                onAppend={() => run({ step: "doc" }, "Doc append queued")}
              />
              <DraftStep
                status={s}
                busy={deliver.isPending}
                onDraft={(to) =>
                  run({ step: "draft", to }, to ? `Draft to ${to} queued` : "Draft queued")
                }
              />
            </>
          )}
        </Async>
      )}
      <p className="font-mono text-mono-sm text-outline" aria-live="polite">
        {flash ?? ""}
      </p>
      {deliver.error !== null && (
        <ErrorPanel error={deliver.error} title="The delivery couldn't start" />
      )}
    </section>
  );
}

// ------------------------------------------------------------------ past analyses

function PastAnalyses({ week }: { week: string }) {
  const analyses = useAnalyses();
  const { latest } = useSelection();
  const items = analyses.data ?? [];
  const reports = useReports(items.map((a) => a.run_week));
  const th = "px-gutter-lg py-gutter-md font-label text-label-md text-on-surface-variant";
  const td = "px-gutter-lg py-gutter-md font-mono text-mono-sm tabular-nums";
  return (
    <section aria-labelledby="past-heading" className={`${panel} overflow-hidden`}>
      <header className="p-gutter-lg border-b border-outline-variant flex items-center justify-between">
        <h2 id="past-heading" className="font-headline text-headline-md text-on-surface">
          Past analyses
        </h2>
        {analyses.data && (
          <span className="font-mono text-mono-sm text-outline">
            {items.length} finalised {items.length === 1 ? "analysis" : "analyses"}
          </span>
        )}
      </header>
      <Async query={analyses} label="Loading past analyses…">
        {() => (
          <div className="w-full overflow-x-auto">
            <table className="w-full text-left border-collapse">
              <thead className="bg-surface-container-high border-b border-outline-variant">
                <tr>
                  <th scope="col" className={th}>
                    Analysis
                  </th>
                  <th scope="col" className={th}>
                    Analysis Period
                  </th>
                  <th scope="col" className={th}>
                    Finalised
                  </th>
                  <th scope="col" className={th}>
                    Processed · Avg
                  </th>
                  <th scope="col" className={th}>
                    Google Doc
                  </th>
                  <th scope="col" className={th}>
                    <span className="sr-only">Open</span>
                  </th>
                </tr>
              </thead>
              <tbody className="divide-y divide-outline-variant">
                {items.map((a, i) => {
                  const r = reports[i];
                  const current = a.run_week === week;
                  return (
                    <tr
                      key={a.run_week}
                      className={
                        current
                          ? "bg-surface-container"
                          : "hover:bg-surface-container transition-colors"
                      }
                    >
                      <td className={`${td} text-on-surface whitespace-nowrap`}>
                        {weekLabel(a.run_week)}
                        {a.run_week === latest && (
                          <span className="ml-gutter-sm">
                            <Chip tone="muted">Latest</Chip>
                          </span>
                        )}
                      </td>
                      <td className={`${td} text-on-surface`}>
                        {formatDateRange(a.window.start, a.window.end)}
                      </td>
                      <td className={`${td} text-on-surface-variant`}>
                        {formatDay(a.finalized_at)}
                      </td>
                      <td className={`${td} text-on-surface-variant`}>
                        {formatCount(a.key_metrics.processed)}
                        {a.key_metrics.avg_rating !== null &&
                          ` · ${formatAvg(a.key_metrics.avg_rating)}`}
                      </td>
                      <td className="px-gutter-lg py-gutter-md">
                        {r?.data ? (
                          <DocLink doc={r.data.doc} compact />
                        ) : r?.isError ? (
                          <span className="font-label text-label-md text-outline">Unavailable</span>
                        ) : (
                          <span className="font-label text-label-md text-outline">…</span>
                        )}
                      </td>
                      <td className="px-gutter-lg py-gutter-md text-right">
                        {current ? (
                          <span className="font-label text-label-md text-outline">Viewing</span>
                        ) : (
                          <Link
                            to={analysisPath(a.run_week)}
                            className="inline-flex items-center gap-gutter-xs font-label text-label-md text-primary hover:underline"
                          >
                            View
                            <span className="sr-only"> the {weekLabel(a.run_week)} analysis</span>
                            <Icon name="arrow_forward" className="text-[16px]" />
                          </Link>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </Async>
    </section>
  );
}

export function ReportsPage() {
  return (
    <AnalysisPage
      title="Reports & Exports"
      description={() => "Deliver to Google Docs and Gmail, or download the note."}
    >
      {(a) => (
        <>
          <ExportBar week={a.run_week} />
          <div className="grid grid-cols-12 gap-gutter-xl items-stretch">
            <ReportCard analysis={a} />
            <DeliveryCard week={a.run_week} />
          </div>
          <PastAnalyses week={a.run_week} />
        </>
      )}
    </AnalysisPage>
  );
}
