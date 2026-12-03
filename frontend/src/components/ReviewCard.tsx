import { Link } from "react-router";

import type { Schemas } from "../api/client";
import { formatCount, formatDay, formatStars, sourceLabel, weekLabel } from "../lib/format";
import { reviewExplorerPath } from "../lib/links";
import { ratingTone, sentimentTone, TEXT } from "../lib/tone";
import { Icon } from "./Icon";
import { ReviewText } from "./ReviewText";
import { Chip, inset } from "./ui";

type Review = Schemas["ReviewOut"];
/**
 * A verbatim review as a quote card (the export's blockquote): rating, theme, the text as
 * given, source and date. `label` is added after the rating, e.g. "Negative example".
 */
export function ReviewCard({
  review: r,
  runWeek,
  label,
  showTheme = true,
}: {
  review: Review;
  runWeek: string;
  label?: string;
  showTheme?: boolean;
}) {
  return (
    <blockquote className={`${inset} p-gutter-md flex flex-col gap-gutter-sm`}>
      <div className="flex items-center justify-between gap-gutter-sm">
        <span
          className={`flex items-center gap-gutter-xs font-mono text-mono-sm tabular-nums ${TEXT[ratingTone(r.rating)]}`}
        >
          <Icon name="star_fill" className="text-[16px]" />
          {formatStars(r.rating)}
          {label && <span>· {label}</span>}
        </span>
        {showTheme && r.theme_name && (
          <Chip tone={sentimentTone(r.sentiment)} title={`Sentiment: ${r.sentiment ?? "none"}`}>
            {r.theme_name}
          </Chip>
        )}
      </div>
      <ReviewText text={r.text} />
      <footer className="flex flex-wrap items-center justify-between gap-gutter-sm text-outline">
        <span className="font-label text-label-sm">
          {sourceLabel(r.source)} · {weekLabel(r.week_id)}
          {r.thumbs_up > 0 && <> · {formatCount(r.thumbs_up)} found it helpful</>}
        </span>
        <span className="flex items-center gap-gutter-md">
          <time dateTime={r.date} className="font-mono text-mono-sm tabular-nums">
            {formatDay(r.date)}
          </time>
          <Link
            to={reviewExplorerPath(runWeek, r)}
            className="font-label text-label-sm text-primary hover:underline print:hidden"
          >
            View in explorer
          </Link>
        </span>
      </footer>
    </blockquote>
  );
}
