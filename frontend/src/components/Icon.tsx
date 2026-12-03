/**
 * Material Symbols (Outlined, weight 400), the export's icon set, as inline SVG.
 *
 * Each icon is imported on its own, so the bundle carries only the icons the dashboard uses
 * (about 0.5 kB each) instead of the 4 MB icon font. To use a new icon, import its SVG below.
 * Sized by font-size (`text-[18px]`) and coloured by `currentColor`, like the font was.
 */
import accountBalanceWallet from "@material-symbols/svg-400/outlined/account_balance_wallet.svg?raw";
import arrowBack from "@material-symbols/svg-400/outlined/arrow_back.svg?raw";
import arrowForward from "@material-symbols/svg-400/outlined/arrow_forward.svg?raw";
import article from "@material-symbols/svg-400/outlined/article.svg?raw";
import autorenew from "@material-symbols/svg-400/outlined/autorenew.svg?raw";
import barChart from "@material-symbols/svg-400/outlined/bar_chart.svg?raw";
import calendarToday from "@material-symbols/svg-400/outlined/calendar_today.svg?raw";
import category from "@material-symbols/svg-400/outlined/category.svg?raw";
import check from "@material-symbols/svg-400/outlined/check.svg?raw";
import checkCircle from "@material-symbols/svg-400/outlined/check_circle.svg?raw";
import chevronLeft from "@material-symbols/svg-400/outlined/chevron_left.svg?raw";
import chevronRight from "@material-symbols/svg-400/outlined/chevron_right.svg?raw";
import construction from "@material-symbols/svg-400/outlined/construction.svg?raw";
import contentCopy from "@material-symbols/svg-400/outlined/content_copy.svg?raw";
import dashboard from "@material-symbols/svg-400/outlined/dashboard.svg?raw";
import dateRange from "@material-symbols/svg-400/outlined/date_range.svg?raw";
import description from "@material-symbols/svg-400/outlined/description.svg?raw";
import download from "@material-symbols/svg-400/outlined/download.svg?raw";
import drafts from "@material-symbols/svg-400/outlined/drafts.svg?raw";
import error from "@material-symbols/svg-400/outlined/error.svg?raw";
import eventUpcoming from "@material-symbols/svg-400/outlined/event_upcoming.svg?raw";
import factCheck from "@material-symbols/svg-400/outlined/fact_check.svg?raw";
import filterAltOff from "@material-symbols/svg-400/outlined/filter_alt_off.svg?raw";
import history from "@material-symbols/svg-400/outlined/history.svg?raw";
import hourglassEmpty from "@material-symbols/svg-400/outlined/hourglass_empty.svg?raw";
import info from "@material-symbols/svg-400/outlined/info.svg?raw";
import iosShare from "@material-symbols/svg-400/outlined/ios_share.svg?raw";
import lightbulb from "@material-symbols/svg-400/outlined/lightbulb.svg?raw";
import link from "@material-symbols/svg-400/outlined/link.svg?raw";
import lock from "@material-symbols/svg-400/outlined/lock.svg?raw";
import lockOpen from "@material-symbols/svg-400/outlined/lock_open.svg?raw";
import mail from "@material-symbols/svg-400/outlined/mail.svg?raw";
import openInNew from "@material-symbols/svg-400/outlined/open_in_new.svg?raw";
import pauseCircle from "@material-symbols/svg-400/outlined/pause_circle.svg?raw";
import postAdd from "@material-symbols/svg-400/outlined/post_add.svg?raw";
import schedule from "@material-symbols/svg-400/outlined/schedule.svg?raw";
import searchOff from "@material-symbols/svg-400/outlined/search_off.svg?raw";
import sort from "@material-symbols/svg-400/outlined/sort.svg?raw";
import starFill from "@material-symbols/svg-400/outlined/star-fill.svg?raw";
import tableChart from "@material-symbols/svg-400/outlined/table_chart.svg?raw";
import thumbUp from "@material-symbols/svg-400/outlined/thumb_up.svg?raw";
import timeline from "@material-symbols/svg-400/outlined/timeline.svg?raw";
import visibilityOff from "@material-symbols/svg-400/outlined/visibility_off.svg?raw";
import warning from "@material-symbols/svg-400/outlined/warning.svg?raw";

const SVG = {
  account_balance_wallet: accountBalanceWallet,
  arrow_back: arrowBack,
  arrow_forward: arrowForward,
  article,
  autorenew,
  bar_chart: barChart,
  calendar_today: calendarToday,
  category,
  check,
  check_circle: checkCircle,
  chevron_left: chevronLeft,
  chevron_right: chevronRight,
  construction,
  content_copy: contentCopy,
  dashboard,
  date_range: dateRange,
  description,
  download,
  drafts,
  error,
  event_upcoming: eventUpcoming,
  fact_check: factCheck,
  filter_alt_off: filterAltOff,
  history,
  hourglass_empty: hourglassEmpty,
  info,
  ios_share: iosShare,
  lightbulb,
  link,
  lock,
  lock_open: lockOpen,
  mail,
  open_in_new: openInNew,
  pause_circle: pauseCircle,
  post_add: postAdd,
  schedule,
  search_off: searchOff,
  sort,
  star_fill: starFill,
  table_chart: tableChart,
  thumb_up: thumbUp,
  timeline,
  visibility_off: visibilityOff,
  warning,
} as const;

export type IconName = keyof typeof SVG;

/** Path data only: the SVG files are from the icon package, but no markup is injected. */
const PATHS = Object.fromEntries(
  Object.entries(SVG).map(([name, svg]) => [name, /<path d="([^"]+)"/.exec(svg)?.[1] ?? ""]),
) as Record<IconName, string>;

/** A Material Symbols icon, decorative unless given a label. */
export function Icon({
  name,
  className = "",
  label,
}: {
  name: IconName;
  className?: string;
  label?: string;
}) {
  return (
    <svg
      viewBox="0 -960 960 960"
      width="1em"
      height="1em"
      fill="currentColor"
      className={`inline-block shrink-0 align-middle ${className}`}
      aria-hidden={label ? undefined : true}
      role={label ? "img" : undefined}
      aria-label={label}
      focusable="false"
    >
      <path d={PATHS[name]} />
    </svg>
  );
}
